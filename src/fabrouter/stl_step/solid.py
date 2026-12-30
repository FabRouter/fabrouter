"""Turn the surfaces found in a mesh into one closed solid: borders between regions, exact curves, faces, sewing."""

from __future__ import annotations

import collections
import math

import cadquery as cq
import numpy as np
from fabrouter.stl_step.surfaces import (
    NotConvertible,
    Welded,
    circ2,
    perp,
    segment,
    unit,
)
from OCP.BRep import BRep_Builder
from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
from OCP.BRepLib import BRepLib
from OCP.Geom import (
    Geom_Circle,
    Geom_ConicalSurface,
    Geom_CylindricalSurface,
    Geom_Ellipse,
    Geom_Line,
    Geom_Plane,
    Geom_SphericalSurface,
    Geom_ToroidalSurface,
)
from OCP.GeomAPI import GeomAPI_Interpolate
from OCP.gp import gp_Ax2, gp_Ax3, gp_Dir, gp_Pnt
from OCP.ShapeFix import ShapeFix_Face, ShapeFix_Shape
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.TColgp import TColgp_HArray1OfPnt
from OCP.TopAbs import TopAbs_FORWARD, TopAbs_REVERSED
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import (
    TopoDS,
    TopoDS_Edge,
    TopoDS_Face,
    TopoDS_Shell,
    TopoDS_Vertex,
    TopoDS_Wire,
)

P = lambda v: gp_Pnt(float(v[0]), float(v[1]), float(v[2]))
D = lambda v: gp_Dir(float(v[0]), float(v[1]), float(v[2]))
KINK = math.cos(math.radians(45))


def split_wraps(m, reg, surf, sgn):
    """A face that goes all the way round has a seam; cut it along two lines into halves (merged again at the end)."""
    for k in range(len(surf)):
        s = surf[k]
        if isinstance(s, tuple):
            continue
        T = np.where(reg == k)[0]
        a = s.a if s.a is not None else np.array([0, 0, 1.0])
        u = perp(a)
        w = np.cross(a, u)
        vs = np.unique(m.F[T])
        d = m.V[vs] - s.p
        X, Y = d @ u, d @ w
        ok = np.hypot(X, Y) > 1e-5
        ang = np.sort(np.arctan2(Y[ok], X[ok]))
        gap = np.diff(np.r_[ang, ang[0] + 2 * math.pi])
        q = m.C[T] - s.p
        ta = np.arctan2(q @ w, q @ u)
        if gap.max() > math.radians(50) or len(T) < 6:
            continue  # does not go round
        V = np.unique(np.round(ang, 5))
        ai = dict(zip(vs[ok].tolist(), np.arctan2(Y[ok], X[ok]).tolist()))
        inside = set(T.tolist())
        E = []
        for t in T.tolist():
            for i in range(3):
                a_, b_ = m.F[t, i], m.F[t, (i + 1) % 3]
                if m.nb[t, i] in inside and a_ in ai and b_ in ai:
                    E.append((ai[a_], ai[b_]))
        E = np.array(E) if E else np.zeros((0, 2))
        _lo, _hi = E.min(1, initial=9), E.max(1, initial=-9)

        def crossings(c):  # inner mesh edges strictly crossed by the half-plane at angle c: 0 = a clean cut
            x = np.angle(np.exp(1j * (E - c)))
            return int(((x[:, 0] * x[:, 1] < -1e-9) & (np.abs(x).max(1) < 1.2)).sum())

        cost = np.array([crossings(c) for c in V[:: max(1, len(V) // 120)]])
        VV = V[:: max(1, len(V) // 120)]
        o = np.argsort(cost, kind="stable")
        c1 = VV[o[0]]
        far = np.abs(np.angle(np.exp(1j * (VV - c1))))
        pick = [j for j in o if far[j] > math.radians(100)] or [int(far.argmax())]
        c2 = VV[pick[0]]
        x = (ta - c1) % (2 * math.pi)
        half = x > (c2 - c1) % (2 * math.pi)
        if half.all() or not half.any():
            continue
        # connected pieces of each half become their own regions
        for side in (False, True):
            left = set(T[half == side].tolist())
            first = side is False
            while left:
                st = [left.pop()]
                comp = [st[0]]
                while st:
                    for z in m.nb[st.pop()].tolist():
                        if z in left:
                            left.discard(z)
                            comp.append(z)
                            st.append(z)
                if first:
                    first = False
                else:
                    reg[comp] = len(surf)
                    surf.append(s)
                    sgn.append(sgn[k])
    return reg


def loops_of(m, reg):
    """Border loops of every region as lists of (vertex, neighbour region) following the outward-facing side."""
    F, nb = m.F, m.nb
    out = collections.defaultdict(list)
    seen = set()
    for t in range(len(F)):
        for i in range(3):
            if reg[nb[t, i]] == reg[t] or (t, i) in seen:
                continue
            lp = []
            tt, ii = t, i
            while (tt, ii) not in seen:
                seen.add((tt, ii))
                lp.append((int(F[tt, ii]), int(reg[nb[tt, ii]])))
                j = (ii + 1) % 3
                x = tt
                while reg[nb[x, j]] == reg[t]:
                    v = F[x, j]
                    y = nb[x, j]
                    j = int(np.where(F[y] == v)[0][0])
                    x = y
                tt, ii = x, j
            out[int(reg[t])].append(lp)
    return out


def build(m, reg, surf, sgn):
    reg = split_wraps(m, reg.copy(), surf, sgn)
    V = m.V
    B = BRep_Builder()
    tolv = m.tol
    loops = loops_of(m, reg)
    corner = set()
    for r, ls in loops.items():
        for lp in ls:
            n = len(lp)
            for i in range(n):
                a, b, c = lp[i - 1], lp[i], lp[(i + 1) % n]
                if a[1] != b[1]:
                    corner.add(b[0])
                else:
                    d1, d2 = V[b[0]] - V[a[0]], V[c[0]] - V[b[0]]
                    if unit(d1) @ unit(d2) < KINK:
                        corner.add(b[0])
        s = surf[r]
        if not isinstance(s, tuple) and s.k == "cone":
            vs = np.unique(m.F[reg == r])
            corner |= set(vs[np.linalg.norm(V[vs] - s.p, axis=1) < 10 * tolv].tolist())
    vert, edge, stats = {}, {}, collections.Counter()

    def vtx(i):
        if i not in vert:
            v = TopoDS_Vertex()
            B.MakeVertex(v, P(V[i]), 2 * tolv)
            vert[i] = v
        return vert[i]

    def axis_circle(s, X):
        if isinstance(s, tuple) or s.a is None:
            return None
        d = X - s.p
        z = d @ s.a
        if np.ptp(z) > 2 * tolv:
            return None
        rho = np.linalg.norm(d - np.outer(z, s.a), axis=1)
        if np.ptp(rho) > 2 * tolv or rho.mean() < 1e-3:
            return None
        return s.p + s.a * z.mean(), s.a, float(rho.mean())

    def curve(X, closed, r1, r2):
        """(Geom curve, t0, t1) through the border points X, using what the two surfaces allow."""
        s1, s2 = surf[r1], surf[r2]
        n = len(X)
        ext = X[-1] - X[0]
        if not closed:
            L = np.linalg.norm(ext)
            dv = np.linalg.norm(np.cross(X - X[0], ext / L), axis=1).max() if n > 2 and L > 0 else 0
            n == 2 and not isinstance(s1, tuple) and not isinstance(s2, tuple)
            c = axis_circle(s1, X) or axis_circle(s2, X)
            if n > 2 and dv < tolv:
                c = None if dv < 1e-5 or n > 3 else c
            if c is None and dv < tolv:
                stats["line"] += 1
                return Geom_Line(P(X[0]), D(ext)), 0.0, float(L)
        else:
            c = axis_circle(s1, X) or axis_circle(s2, X)
        if c is None and n >= 4:  # flat round border (e.g. a tube's cross-section)
            o = X.mean(0)
            nrm = np.linalg.svd(X - o)[2][2]
            u = perp(nrm)
            w = np.cross(nrm, u)
            if np.abs((X - o) @ nrm).max() < tolv:
                ce, r = circ2(np.c_[(X - o) @ u, (X - o) @ w])
                if np.abs(np.hypot((X - o) @ u - ce[0], (X - o) @ w - ce[1]) - r).max() < tolv and r < 10 * m.diag:
                    c = (o + ce[0] * u + ce[1] * w, nrm, r)

        def arc(mk, co, nrm, xd):
            nonlocal X
            u = xd
            w = np.cross(nrm, u)
            f = lambda q: mk[1](q @ u, q @ w)
            t = np.unwrap([f(x - co) for x in X])
            if closed:
                t = np.r_[t, 0]
                t[-1] = f(X[0] - co)
                t = np.unwrap(t)
            if len(t) >= 2 and t[1] < t[0]:  # turn the axis over so the curve runs our way
                return None
            t1 = t[0] + 2 * math.pi if closed else t[-1]
            return mk[0], float(t[0]), float(t1)

        if c:
            co, nrm, r = c
            for sg in (1, -1):
                nn = nrm * sg
                xd = perp(nn)
                q = X - co
                if not closed:
                    xd = (
                        unit(-(q[0] - (q[0] @ nn) * nn + q[-1] - (q[-1] @ nn) * nn))
                        if np.linalg.norm(q[0] + q[-1]) > 1e-3 * r
                        else xd
                    )
                xd = unit(xd - (xd @ nn) * nn)
                g = Geom_Circle(gp_Ax2(P(co), D(nn), D(xd)), r)
                z = arc((g, lambda a, b: math.atan2(b, a)), co, nn, xd)
                if z:
                    stats["circle"] += 1
                    return z
        # a plane cutting a cylinder at a slant: an ellipse
        for a, b in ((s1, s2), (s2, s1)):
            if isinstance(a, tuple) and not isinstance(b, tuple) and b.k == "cylinder" and n >= 3:
                nrm = a[2]
                cs = float(b.a @ nrm)
                if abs(cs) > 1e-2 and abs(cs) < 1 - 1e-9:
                    co = b.p + b.a * float((a[1] - b.p) @ nrm / cs)
                    mj = unit(b.a - cs * nrm)
                    for sg in (1, -1):
                        g = Geom_Ellipse(gp_Ax2(P(co), D(nrm * sg), D(mj)), b.r / abs(cs), b.r)
                        z = arc((g, lambda x, y, R=b.r / abs(cs), r=b.r: math.atan2(y / r, x / R)), co, nrm * sg, mj)
                        if (
                            z
                            and max(
                                np.linalg.norm(
                                    np.array(
                                        [
                                            g.Value(
                                                math.atan2(
                                                    ((q - co) @ np.cross(nrm * sg, mj)) / b.r,
                                                    ((q - co) @ mj) * abs(cs) / b.r,
                                                )
                                            ).Coord()
                                        ]
                                    )
                                    - q
                                )
                                for q in X
                            )
                            < 4 * tolv
                        ):
                            stats["ellipse"] += 1
                            return z
        Q = X
        arr = TColgp_HArray1OfPnt(1, len(Q))
        for i, q in enumerate(Q):
            arr.SetValue(i + 1, P(q))
        if n == 2 and not closed:
            stats["line"] += 1
            return Geom_Line(P(X[0]), D(ext)), 0.0, float(np.linalg.norm(ext))
        it = GeomAPI_Interpolate(arr, closed, 1e-7)
        it.Perform()
        if not it.IsDone():
            raise NotConvertible("a border curve could not be fitted")
        g = it.Curve()
        stats["spline"] += 1
        return g, g.FirstParameter(), g.LastParameter()

    faces = []
    for r, ls in loops.items():
        s = surf[r]
        f = TopoDS_Face()
        T = reg == r
        if isinstance(s, tuple):
            g = Geom_Plane(P(s[1]), D(s[2]))
            flip = False
        else:
            a = s.a if s.a is not None else np.array([0, 0, 1.0])
            q = m.C[T] - s.p
            q = q - np.outer(q @ a, a)
            q = q / np.maximum(np.linalg.norm(q, axis=1), 1e-9)[:, None]
            mid = (q * m.A[T][:, None]).sum(0)
            xd = -unit(mid) if np.linalg.norm(mid) > 1e-6 else perp(a)
            xd = unit(xd - (xd @ a) * a)  # seam opposite the face
            flip = sgn[r] < 0
            ax = lambda o: gp_Ax3(P(o), D(a), D(xd))
            if s.k == "cylinder":
                g = Geom_CylindricalSurface(ax(s.p), s.r)
            elif s.k == "cone":
                z = float(((m.C[T] - s.p) @ a).mean())
                g = Geom_ConicalSurface(ax(s.p + a * z), s.h, z * math.tan(s.h))
            elif s.k == "sphere":
                g = Geom_SphericalSurface(ax(s.p), s.r)
            else:
                g = Geom_ToroidalSurface(ax(s.p), s.R, s.r)
        B.MakeFace(f, g, TopLoc_Location(), 1e-6)
        wires = []
        for lp in ls:
            n = len(lp)
            st = [i for i in range(n) if lp[i][0] in corner]
            w = TopoDS_Wire()
            B.MakeWire(w)
            es = []
            if not st:
                seqs = [([x[0] for x in lp], True, lp[0][1])]
            else:
                seqs = [
                    (
                        [lp[(st[j] + k) % n][0] for k in range(((st[(j + 1) % len(st)] - st[j]) % n or n) + 1)],
                        False,
                        lp[st[j]][1],
                    )
                    for j in range(len(st))
                ]
            for ids, closed, other in seqs:
                if not closed and ids[0] == ids[-1]:
                    ids = ids[:-1]
                    closed = True
                frozenset(zip(ids, ids[1:])) if len(ids) > 1 else None
                und = frozenset(frozenset(p) for p in zip(ids, ids[1:] + ids[:1] if closed else ids[1:]))
                if und in edge:
                    e, i0, first = edge[und]
                    es.append(TopoDS.Edge_s(e.Reversed()))
                else:
                    c, t0, t1 = curve(V[ids], closed, r, other)
                    e = TopoDS_Edge()
                    B.MakeEdge(e, c, 2 * tolv)
                    B.Add(e, vtx(ids[0]).Oriented(TopAbs_FORWARD))
                    B.Add(e, vtx(ids[0] if closed else ids[-1]).Oriented(TopAbs_REVERSED))
                    B.Range(e, t0, t1)
                    if closed:
                        e.Closed(True)
                    edge[und] = (e, ids[0], ids[1])
                    es.append(e)
            for e in es:
                B.Add(w, TopoDS.Edge_s(e.Reversed()) if flip else e)
            w.Closed(True)
            wires.append(w)
        for w in wires:
            B.Add(f, w)
        fx = ShapeFix_Face(f)
        fx.SetPrecision(1e-5)
        fx.SetMaxTolerance(0.05)
        fx.FixOrientationMode = 0
        fx.FixWireTool().FixAddPCurveMode = 1
        fx.Perform()
        f = fx.Face()
        faces.append(TopoDS.Face_s(f.Reversed()) if flip else f)
    sh = TopoDS_Shell()
    B.MakeShell(sh)
    for f in faces:
        B.Add(sh, f)
    BRepLib.SameParameter_s(sh, 1e-5, True)
    # one shell per connected piece of surface
    from fabrouter.mesh import _solid_from_shells

    sew = BRepBuilderAPI_Sewing(4 * tolv)
    sew.Add(sh)
    sew.Perform()
    q = cq.Shape.cast(sew.SewedShape())
    shells = [x.wrapped for x in (q.Shells() or [])]
    if not shells:
        raise NotConvertible("no closed surface came out")
    sol = _solid_from_shells(shells)
    info = {"open": sew.NbFreeEdges(), "edges": dict(stats)}
    if len(sol.Solids()) == 1:
        try:
            un = ShapeUpgrade_UnifySameDomain(sol.wrapped, True, True, True)
            un.SetLinearTolerance(4 * tolv)
            un.SetAngularTolerance(1e-4)
            un.Build()
            u2 = cq.Shape.cast(un.Shape())
            if u2.isValid() and abs(u2.Volume() - sol.Volume()) < 1e-4 * abs(sol.Volume()) + 1e-6:
                sol = u2.Solids()[0]
        except Exception as e:
            info["unify"] = str(e)[:60]
    if not sol.isValid():
        fx = ShapeFix_Shape(sol.wrapped)
        fx.Perform()
        s2 = cq.Shape.cast(fx.Shape())
        if s2.isValid() and s2.Solids():
            sol = s2.Solids()[0]
            info["healed"] = True
    return sol, info


def broken(m, reg, surf):
    """Separate flat faces lying evenly round one axis (gear or grip teeth): each may have been a slice of a round face."""
    near = collections.defaultdict(set)
    for t in range(len(m.F)):
        for q in m.nb[t]:
            near[int(reg[t])].add(int(reg[q]))
    ax = []
    bad = set()
    for s in surf:
        if not isinstance(s, tuple) and s.k == "cylinder" and all(abs(s.a @ a) < 1 - 1e-6 for a in ax):
            ax.append(s.a)
    flat = []
    for k, s in enumerate(surf):
        T = np.where(reg == k)[0]
        if isinstance(s, tuple) and 1 <= len(T) <= 4:
            flat.append((k, m.N[T[np.argmax(m.A[T])]], m.V[np.unique(m.F[T])], round(float(m.A[T].sum()), 1)))
    for a in ax[:12]:
        G = collections.defaultdict(list)
        for k, n, x, A in flat:
            if abs(n @ a) < 1e-4:
                t = np.cross(a, n)
                w = x @ t
                G[A, round(float(np.ptp(w)), 2)].append((k, n, t, (w.max() + w.min()) / 2, float((x @ n).mean())))
        for L in G.values():
            if len(L) < 8:
                continue
            K = np.array([z[0] for z in L])
            N = np.array([z[1] for z in L])
            T = np.array([z[2] for z in L])
            w = np.array([z[3] for z in L])
            h = np.array([z[4] for z in L])
            used = np.zeros(len(L), bool)
            for p in range(len(L)):
                if used[p]:
                    continue
                for q in range(p + 1, min(len(L), p + 40)):
                    if used[q] or not 0.02 < abs(N[p] @ T[q]) < 0.9:
                        continue
                    z = np.linalg.solve(
                        np.array([T[p], T[q], a]), np.array([w[p], w[q], 0.0])
                    )  # both midlines meet here
                    rr = h - N @ z
                    on = (np.abs(T @ z - w) < 0.01) & (np.abs(rr - rr[p]) < 0.01) & ~used
                    ks = set(K[on].tolist())
                    if len(ks) >= 8 and not any(near[x] & ks - {x} for x in ks):
                        used |= on
                        bad |= ks
                        break
    return len(bad)


def convert(tris: np.ndarray, budget: float = 40.0) -> tuple[cq.Shape | None, dict]:
    """The solid and {"maybe_round"}, or None and {"refused"}: why there is no trustworthy answer."""
    m = Welded(tris)
    reg, surf, sgn, ff, _ = segment(m, budget)
    v = m.V[m.F]
    mv = float(np.einsum("ij,ij->i", v[:, 0], np.cross(v[:, 1], v[:, 2])).sum() / 6)
    if ff > 0.02:
        return None, {"refused": f"{ff:.0%} of the surface is free-form"}
    # what replacing flat triangles by round surfaces may change, from how far each triangle sits off its surface
    room = 0.0
    for k, s in enumerate(surf):
        if not isinstance(s, tuple):
            T = reg == k
            room += float((np.abs(s.dist(m.C[T])) * m.A[T]).sum())
    sol, info = build(m, reg, surf, sgn)
    why = None
    if not sol.isValid() or info["open"]:
        why = "the rebuilt surface is not closed"
    elif abs(sol.Volume() - mv) > 1.3 * room + 1e-4 * abs(mv):
        why = f"volume differs from the STL ({100 * (sol.Volume() / mv - 1):+.2f}%)"
    elif abs(sol.Area() - m.A.sum()) > 0.02 * m.A.sum():
        why = "surface area differs from the STL"
    elif ff > 0.002:
        why = f"{ff:.1%} of the surface is free-form"
    else:
        sh = cq.Shape.cast(sol.wrapped).Shells()
        pick = np.random.default_rng(0).choice(len(m.V), min(30, len(m.V)), False)
        far = max(min(cq.Vertex.makeVertex(*map(float, m.V[i])).distance(x) for x in sh) for i in pick)
        if far > 5 * m.tol:
            why = f"a point of the STL is {far:.3f} mm off"
    if why:
        return None, {"refused": why}
    return sol, {"maybe_round": broken(m, reg, surf)}
