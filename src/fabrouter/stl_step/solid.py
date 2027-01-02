"""Turn the surfaces found in a mesh into one closed solid: borders between regions, exact curves, faces, sewing."""

from __future__ import annotations

import collections
import math
import pathlib
import tempfile
import time

import cadquery as cq
import numpy as np
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
from OCP.BRepCheck import BRepCheck_Analyzer, BRepCheck_Status, BRepCheck_Wire
from OCP.BRepLib import BRepLib
from OCP.BRepTools import BRepTools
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
from OCP.Geom2dAPI import Geom2dAPI_Interpolate
from OCP.GeomAbs import GeomAbs_C2
from OCP.GeomAPI import GeomAPI_Interpolate
from OCP.gp import gp_Ax2, gp_Ax3, gp_Dir, gp_Pnt, gp_Pnt2d
from OCP.ShapeFix import ShapeFix_Face, ShapeFix_Shape
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.TColgp import TColgp_HArray1OfPnt, TColgp_HArray1OfPnt2d
from OCP.TColStd import TColStd_HArray1OfReal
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
from scipy.spatial import cKDTree

from fabrouter import occ  # noqa: F401 - makes Faces() and Edges() quick
from fabrouter.stl_step.patches import _pieces
from fabrouter.stl_step.surfaces import (
    NotConvertible,
    Sphere,
    Welded,
    circ2,
    perp,
    segment,
    unit,
)

P = lambda v: gp_Pnt(float(v[0]), float(v[1]), float(v[2]))
D = lambda v: gp_Dir(float(v[0]), float(v[1]), float(v[2]))
KINK = math.cos(math.radians(45))


def split_wraps(m, reg, surf, sgn, other=0):
    """A face that goes all the way round has a seam; cut it along two lines into halves (merged again at the end).
    other=1, 2...: at another place than the first choice."""
    for k in range(len(surf)):  # areas of one surface that meet in a point at most are separate faces
        T = np.where(reg == k)[0]
        if len(T) > 1:
            for piece in _pieces(T, m.nb, lambda t, i: True)[1:]:
                reg[piece] = len(surf)
                surf.append(surf[k])
                sgn.append(sgn[k])
    cut = set()  # corners on the seams so far: surfaces that share a circle are cut at the same place
    for k in range(len(surf)):
        s = surf[k]
        if isinstance(s, tuple) or s.k == "free":
            continue
        T = np.where(reg == k)[0]
        if not len(T):
            continue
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
        av = np.arctan2(Y, X)
        used = av[ok & np.isin(vs, list(cut))]
        if len(used):
            cost = cost - 0.5 * (np.abs(np.angle(np.exp(1j * (VV[:, None] - used)))).min(1) < 2e-5)
        o = np.argsort(cost, kind="stable")
        c1 = VV[o[0]]
        if other:
            same = o[cost[o] <= max(0.0, cost[o[0]])]
            c1 = VV[same[(other * max(1, len(same) // 5)) % len(same)]]
        far = np.abs(np.angle(np.exp(1j * (VV - c1))))
        pick = [j for j in o if far[j] > math.radians(100)] or [int(far.argmax())]
        c2 = VV[pick[0]]
        x = (ta - c1) % (2 * math.pi)
        half = x > (c2 - c1) % (2 * math.pi)
        if half.all() or not half.any():
            continue
        for c in (c1, c2):
            cut.update(vs[ok & (np.abs(np.angle(np.exp(1j * (av - c)))) < 2e-5)].tolist())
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


def ls_ids(lp):
    return [x[0] for x in lp]


def _on_surface(B, e, f, s, tol):
    """Give edge e its curve in the (u, v) plane of the free-form surface s."""
    c = BRepAdaptor_Curve(e)
    n = 4 * max(4, c.NbIntervals(GeomAbs_C2)) + 1
    t = np.linspace(c.FirstParameter(), c.LastParameter(), min(n, 400))
    uv = s.where(np.array([c.Value(x).Coord() for x in t]))
    P2, T = TColgp_HArray1OfPnt2d(1, len(t)), TColStd_HArray1OfReal(1, len(t))
    for i, (q, x) in enumerate(zip(uv, t)):
        P2.SetValue(i + 1, gp_Pnt2d(*map(float, q)))
        T.SetValue(i + 1, float(x))
    if np.linalg.norm(np.diff(uv, axis=0), axis=1).min() < 1e-9:
        raise NotConvertible("a smooth face folds over at its border")
    it = Geom2dAPI_Interpolate(P2, T, False, 1e-12)
    it.Perform()
    if it.IsDone():
        B.UpdateEdge(TopoDS.Edge_s(e), it.Curve(), f, max(tol, 1e-4))


def _denser(X, closed, s1, s2, tol):
    """The border corners X of two surfaces, with points of both surfaces in every step much longer than the others:
    a curve through the corners alone swings out there."""
    free = [s for s in (s1, s2) if not isinstance(s, tuple) and s.k == "free" and s.exact]
    Z = np.r_[X, X[:1]] if closed else X
    size = np.linalg.norm(np.diff(Z, axis=0), axis=1)
    if len(size) < (3 if free else 2):
        return X
    usual = float(np.median(size if free else np.sort(size)[:-1]))
    if size.max() < (2 if free else 4) * usual:
        return X

    def off(s, x):
        if isinstance(s, tuple):
            return (x - s[1]) @ s[2], np.tile(s[2], (len(x), 1))
        n = s.normal(x)
        return ((x - s.at(s.where(x))) * n).sum(1) if s.k == "free" else s.dist(x), n

    out = []
    for a, b, h in zip(Z[:-1], Z[1:], size):
        out.append(a[None])
        n = min(int(h / usual), 12)
        if n < 2:
            continue
        if free:
            w = free[0].where(np.array([a, b]))
            x = free[0].at(w[0] + np.linspace(0, 1, n + 1)[1:-1, None] * (w[1] - w[0]))
        else:  # closer together towards the ends, where the short steps are
            w = usual * (2.0 ** np.arange(1, 30) - 1)
            w = w[w < 0.45 * h] / h
            x = a + np.r_[w, 0.5, 1 - w[::-1]][:, None] * (b - a)
        for _ in range(12 if max(np.abs(off(s, x)[0]).max() for s in (s1, s2)) > tol / 4 else 0):
            (d1, n1), (d2, n2) = off(s1, x), off(s2, x)
            c = (n1 * n2).sum(1)
            if (np.abs(c) > 0.98).any():  # touching, not crossing: along the surface's own lines is the best there is
                break
            p, q = (d1 - c * d2) / (1 - c * c), (d2 - c * d1) / (1 - c * c)
            x = x - p[:, None] * n1 - q[:, None] * n2
        if max(np.abs(off(s, x)[0]).max() for s in (s1, s2)) < tol and np.linalg.norm(x - (a + b) / 2, axis=1).max() < h:
            out.append(x)
    return np.concatenate(out if closed else [*out, X[-1:]])


def _merge(sol, tolv, diag):
    """Halves of round faces and neighbours on one surface joined into single faces, except where the joined face can no
    longer be drawn: a seam sometimes defeats the CAD kernel's mesher. Such a face stays in its parts."""
    from fabrouter.stl_step import fit

    keep, own = [], sol.Faces()
    for _ in range(4):
        un = ShapeUpgrade_UnifySameDomain(sol.wrapped, True, True, True)
        un.SetLinearTolerance(4 * tolv)
        un.SetAngularTolerance(1e-4)
        for e in keep:
            un.KeepShape(e)
        un.Build()
        out = cq.Shape.cast(un.Shape())
        BRepLib.SameParameter_s(out.wrapped, 1e-7, True)
        fs, tol = out.Faces(), max(0.003, 2e-5 * diag)
        back = _saved(out).Faces()
        if len(back) != len(fs):
            back = fs
        made, past = collections.defaultdict(list), un.History()  # which faces each joined one was made of
        for f in own:
            new = past.Modified(f.wrapped)
            if new.Size():  # looping over this list is very slow; a face becomes one face here
                made[cq.Shape.cast(new.First())].append(f)

        def fine(f):
            """Valid, and drawn at every fineness."""
            ok = BRepCheck_Analyzer(f.wrapped).IsValid() and fit.drawn(f, tol, diag) is not None
            return ok and (f.geomType() == "PLANE" or fit.draws(f))

        bad = [f for f, g in zip(fs, back) if len(made[f]) > 1 and not (fine(f) and fine(g))]
        parts = [f for b in bad for f in made[b]]
        ends = collections.Counter(e for f in parts for e in f.Edges())
        more = [e.wrapped for e, n in ends.items() if n > 1 and not any(e.wrapped.IsSame(k) for k in keep)]
        if not more:
            break
        keep += more
    return out


def _groups(reg, n):
    """The triangles of each of the n regions."""
    return np.split(np.argsort(reg, kind="stable"), np.cumsum(np.bincount(reg, minlength=n))[:-1])


def _settled(m, reg, surf):
    """The corners, each moved the hair onto all the surfaces it lies between: an STL rounds them, and a seam that is a
    millionth off already draws wrong in some programs."""
    V = m.V.copy()
    on = [np.unique(m.F[T]) for T in _groups(reg, len(surf))]
    many = np.bincount(np.concatenate(on), minlength=len(V)) > 1
    on = [i[many[i]] for i in on]
    limit = min(m.tol, 2e-3)
    for _ in range(3):
        rows = [[] for _ in range(len(V))]
        for s, i in zip(surf, on):
            if not len(i):
                continue
            if isinstance(s, tuple):
                d, n = (V[i] - s[1]) @ s[2], np.tile(s[2], (len(i), 1))
            elif s.k == "free":
                if not s.exact:
                    continue
                w = s.where(V[i])
                n = np.cross(s.at(w, 1, 0), s.at(w, 0, 1))
                n /= np.maximum(np.linalg.norm(n, axis=1), 1e-15)[:, None]
                d = ((V[i] - s.at(w)) * n).sum(1)
            else:
                d, n = s.dist(V[i]), s.normal(V[i])
            for a, b, c in zip(i.tolist(), d, n):
                if abs(b) < limit:
                    rows[a].append((b, c))
        for a, q in enumerate(rows):
            if q:
                step = -np.linalg.pinv(np.array([c for _, c in q]), rcond=0.05) @ np.array([b for b, _ in q])
                if np.linalg.norm(V[a] + step - m.V[a]) < limit:
                    V[a] += step
    return V


def build(m, reg, surf, sgn):
    """The solid and {"open", "bad": surfaces whose face came out wrong, ...}."""
    V = _settled(m, reg, surf)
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
    tris = _groups(reg, len(surf))
    away = np.full(len(V), 2 * tolv)  # how far each corner lies from the surfaces it belongs to
    for r, s in enumerate(surf):
        vs = np.unique(m.F[tris[r]])
        if len(vs):
            d = np.abs((V[vs] - s[1]) @ s[2] if isinstance(s, tuple) else s.dist(V[vs]))
            away[vs] = np.maximum(away[vs], np.minimum(1.5 * d, 0.05))

    def vtx(i):
        if i not in vert:
            v = TopoDS_Vertex()
            B.MakeVertex(v, P(V[i]), float(away[i]))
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

    def strays(z, X, closed, s1, s2):
        """Whether an arc leaves the two faces between the border's points, far more than straight lines would: a huge
        circle goes through points that all lie near the two ends of a long straight border."""
        off = lambda x: max(float(np.abs((x - s[1]) @ s[2] if isinstance(s, tuple) else s.dist(x)).max()) for s in (s1, s2))
        on = np.array([z[0].Value(t).Coord() for t in np.linspace(z[1], z[2], 17)])
        return off(on) > max(0.02, 10 * tolv, 3 * off((X + np.roll(X, -1, 0))[: None if closed else -1] / 2))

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
            for q in (s1, s2):  # exactly in the flat's plane: a hair's tilt already confuses the CAD kernel
                if isinstance(q, tuple) and abs(q[2] @ nrm) > 1 - 1e-9:
                    nrm = q[2] * math.copysign(1.0, q[2] @ nrm)
                    co = co - ((co - q[1]) @ q[2]) * q[2]
                    break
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
                if z and strays(z, X, closed, s1, s2):
                    break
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
        Q = _denser(X, closed, s1, s2, tolv)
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

    faces, home = [], []
    for r, ls in loops.items():
        s = surf[r]
        f = TopoDS_Face()
        T = tris[r]
        if isinstance(s, tuple):
            g = Geom_Plane(P(s[1]), D(s[2]))
            flip = False
        elif s.k == "free":
            g = s.geom()
            flip = sgn[r] < 0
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
                z = max(float(((m.C[T] - s.p) @ a).mean()), 1e-3)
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
                    near = float(away[ids].max())
                    if len(ids) > 2:  # between the corners, the curve can lie further off than at them
                        x = np.array([c.Value(z).Coord() for z in np.linspace(t0, t1, 17)])
                        for q in (s, surf[other]):
                            d = np.abs((x - q[1]) @ q[2] if isinstance(q, tuple) else q.dist(x)).max()
                            near = max(near, min(1.2 * float(d), 0.05))
                    B.MakeEdge(e, c, near)
                    B.Add(e, vtx(ids[0]).Oriented(TopAbs_FORWARD))
                    B.Add(e, vtx(ids[0] if closed else ids[-1]).Oriented(TopAbs_REVERSED))
                    B.Range(e, t0, t1)
                    if closed:
                        e.Closed(True)
                    edge[und] = (e, ids[0], ids[1])
                    es.append(e)
            if not isinstance(s, tuple) and s.k == "free":
                for e in es:
                    _on_surface(B, e, f, s, float(away[ls_ids(lp)].max()))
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
        home.append(r)
    sh = TopoDS_Shell()
    B.MakeShell(sh)
    for f in faces:
        B.Add(sh, f)
    BRepLib.SameParameter_s(sh, 1e-5, True)
    # one shell per connected piece of surface
    from fabrouter.mesh import _solid_from_shells

    sew = BRepBuilderAPI_Sewing(max(4 * tolv, 2 * float(away.max())))
    sew.Add(sh)
    sew.Perform()
    q = cq.Shape.cast(sew.SewedShape())
    shells = [x.wrapped for x in (q.Shells() or [])]
    if not shells:
        raise NotConvertible("no closed surface came out")
    sol = _undrawn(_solid_from_shells(shells))
    bad, sewn = set(), []
    for r, f in zip(home, faces):
        g = sew.ModifiedSubShape(f)
        sewn.append((r, g))
        if not BRepCheck_Analyzer(f).IsValid() or not BRepCheck_Analyzer(g).IsValid():
            bad.add(r)
    info = {"open": sew.NbFreeEdges(), "edges": dict(stats), "bad": bad, "faces": sewn}
    if len(sol.Solids()) == 1 and not info["open"]:  # with gaps it is built again anyway
        try:
            u2 = _undrawn(_merge(sol, tolv, m.diag))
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


def _undrawn(shape):
    """Without the drawing kept with it: one that has gone stale makes a correct shape count as invalid."""
    BRepTools.Clean_s(shape.wrapped)
    return shape


def _saved(sol):
    """The shape as it comes back from a STEP file: its curves are written anew there."""
    with tempfile.TemporaryDirectory() as d:
        path = str(pathlib.Path(d) / "a.step")
        cq.exporters.export(cq.Workplane(obj=sol), path)
        back = cq.importers.importStep(path).vals()
    return back[0] if len(back) == 1 else cq.Compound.makeCompound(back)


def whole(sol, diag):
    """Whether every face can also be drawn: the CAD kernel now and then fails to on a face that is correct, and where
    its seam lies decides it."""
    from fabrouter.stl_step import fit

    return all(fit.drawn(f, max(0.003, 2e-5 * diag), diag) is not None for f in cq.Shape.cast(sol.wrapped).Faces())


def sound(shape, diag):
    """Whether a shape read back from a file is valid and every face can be drawn."""
    return _undrawn(shape).isValid() and whole(shape, diag)


def lasts(sol, diag):
    """How many saves a shape comes through, of the two it has before it: a face whose border needed an 11 mm gap to
    close was valid in the first file and fell apart in the second, the one that is handed over."""
    back = _saved(sol)
    return 0 if not sound(back, diag) else 2 if _undrawn(_saved(back)).isValid() else 1


def _loosest(faces):
    """Which of these faces have the border that needs the widest gap to close."""
    gap = [max(BRep_Tool.Tolerance_s(e.wrapped) for e in f.Edges()) for f in faces]
    return [i for i, g in enumerate(gap) if g == max(gap)]


FACETED = 0.08  # the most of the surface that may stay as the mesh's own flats; what does is reported


def _crossing(f):
    """The ends of the first two edges in the face's border that run into each other."""
    for w in f.Wires():
        a, b = TopoDS_Edge(), TopoDS_Edge()
        BRepCheck_Wire(w.wrapped).SelfIntersect(f.wrapped, a, b, False)
        if not a.IsNull() and not b.IsNull():
            return [[p.toTuple() for p in (cq.Edge(e).startPoint(), cq.Edge(e).endPoint())] for e in (a, b)]
    return []


def _faulty(f):
    """The ends of each edge of a flat face that the kernel finds fault with, or that misses the surface beyond it."""
    an, out = BRepCheck_Analyzer(f.wrapped), []
    for e in f.Edges():
        wrong = BRep_Tool.Tolerance_s(e.wrapped) > 0.06  # a border is fitted to 0.05 at worst
        res = an.Result(e.wrapped)
        res.InitContextIterator()
        while res.MoreShapeInContext() and not wrong:
            if res.ContextualShape().IsSame(f.wrapped):
                wrong = any(x != BRepCheck_Status.BRepCheck_NoError for x in res.StatusOnShape())
            res.NextShapeInContext()
        if wrong:
            out.append([p.toTuple() for p in (e.startPoint(), e.endPoint())])
    return out


def _spoilt(m, reg, surf, bad, cross, faulty):
    """Which curved surfaces to give up for the mesh's own triangles: those whose face came out wrong or, where only
    flats did, the one along each of their faulty edges; else the smallest one next to each flat (of those along its
    edges that cross, when they do)."""
    curved = {r for r in bad if not isinstance(surf[r], tuple)}
    if curved:
        return curved
    out = set()
    for r in bad:
        near = [int(q) for q in np.unique(reg[m.nb[reg == r]]) if not isinstance(surf[q], tuple)]
        at = {q: cKDTree(m.V[m.F[reg == q]].reshape(-1, 3)) for q in near} if faulty.get(r) else {}
        named = {q for ends in faulty.get(r, ()) for q in near if at[q].query(ends)[0].max() < 1e-3}
        if named:
            out |= named
            continue
        for ends in cross.get(r, ()):
            along = [q for q in near if cKDTree(m.V[m.F[reg == q]].reshape(-1, 3)).query(ends)[0].max() < 1e-3]
            near = along or near
        if near:
            out.add(min(near, key=lambda q: m.A[reg == q].sum()))
    return out


def _halve(m, T, reg, surf, sgn):
    """One round face as two, cut along its axis; False if it has none."""
    T = np.where(T)[0]
    s = surf[reg[T[0]]]
    if isinstance(s, tuple) or s.a is None:
        return False
    x = perp(s.a)
    d = m.C[T] - s.p
    w = np.exp(1j * np.arctan2(d @ np.cross(s.a, x), d @ x))
    w = np.angle(w * np.conj((w * m.A[T]).sum() + 1e-12))
    half = T[w > np.median(w)]
    if not 0 < len(half) < len(T):
        return False
    side = sgn[reg[T[0]]]
    reg[half] = len(surf)
    surf.append(s)
    sgn.append(side)
    return True


def _part(m, T, reg, surf, sgn):
    """One smooth face as two, cut across its length: what is wrong with it is in one place. False if it is small."""
    T = np.where(T)[0]
    s = surf[reg[T[0]]]
    if len(T) < 60 or getattr(s, "k", "") != "free":
        return False
    x = m.C[T] - m.C[T].mean(0)
    x = x @ np.linalg.svd(x, full_matrices=False)[2][0]
    side, one = sgn[reg[T[0]]], True
    for h in (x > np.median(x), x <= np.median(x)):
        for bit in _pieces(T[h], m.nb, lambda t, i: True):
            if not one:  # the first keeps its number
                reg[bit] = len(surf)
                surf.append(s)
                sgn.append(side)
            one = False
    return True


def _flatten(m, reg, surf, sgn, T):
    """The triangles T as flat faces, those in one plane together."""
    todo = set(np.where(T)[0].tolist())
    while todo:
        t = todo.pop()
        k, st = len(surf), [t]
        surf.append(("plane", m.C[t], m.N[t]))
        sgn.append(1)
        while st:
            a = st.pop()
            reg[a] = k
            for q in m.nb[a].tolist():
                if q in todo and m.N[q] @ m.N[t] > 1 - 1e-10 and np.abs((m.V[m.F[q]] - m.C[t]) @ m.N[t]).max() < 1e-5:
                    todo.discard(q)
                    st.append(q)


def convert(tris: np.ndarray, budget: float = 40.0) -> tuple[cq.Shape | None, dict]:
    """The solid and {"maybe_round"}, or None and {"refused"}: why there is no trustworthy answer."""
    m = Welded(tris)
    reg, surf, sgn, ff, _ = segment(m, budget)
    flats = _meant_flat(m, reg, surf) | _balls(m, reg, surf)
    if flats.any():
        _flatten(m, reg, surf, sgn, flats)
    v = m.V[m.F]
    mv = float(np.einsum("ij,ij->i", v[:, 0], np.cross(v[:, 1], v[:, 2])).sum() / 6)
    if ff > FACETED:
        return None, {"refused": f"{ff:.0%} of the surface is free-form"}
    # what replacing flat triangles by round surfaces may change, from how far each triangle sits off its surface
    room = 0.0
    for k, s in enumerate(surf):
        if not isinstance(s, tuple):
            T = reg == k
            room += float((np.abs(s.dist(m.C[T])) * m.A[T]).sum())
    first, end = (reg, surf, sgn), time.process_time() + budget
    for parts in (True, False):  # what is wrong with a smooth face, in ever smaller parts of it; or else all of it
        reg, surf, sgn = first[0].copy(), list(first[1]), list(first[2])
        flat, cut, other, halved = np.zeros(len(reg), bool), np.zeros(len(reg), int), 0, False
        for _ in range(16):
            r2, s2, g2 = reg.copy(), list(surf), list(sgn)
            r2 = split_wraps(m, r2, s2, g2, other)
            sol, info = build(m, r2, s2, g2)
            closed = sol.isValid() and not info["open"]
            good = closed and whole(sol, m.diag)
            saves = lasts(sol, m.diag) if good else 0
            if saves == 2 or time.process_time() > end:
                break
            bad, cross = info["bad"], {}
            if good:  # but not once it is saved: cut those faces in two
                fs = [f for _, f in info["faces"]]
                once = _saved(cq.Compound.makeCompound([cq.Shape.cast(f) for f in fs]))
                back, twice, bad = once.Faces(), _saved(once).Faces(), set()
                if len(back) == len(twice) == len(fs):
                    bad = {r for (r, _), f, g in zip(info["faces"], back, twice)
                           if not sound(f, m.diag) or not _undrawn(g).isValid()}
                    if saves == 1 and not bad:  # each face lasts on its own, but not all of them together
                        bad = {info["faces"][i][0] for i in _loosest(back)}
                cross = {r: _crossing(f) for (r, _), f in zip(info["faces"], back) if r in bad and isinstance(s2[r], tuple)}
                two = {r for r in bad if cut[r2 == r].max() < 3 and _halve(m, r2 == r, reg, surf, sgn)}
                for r in two:
                    cut += r2 == r
                bad -= two
                if two and not bad:
                    continue
            elif not bad and closed:
                bad = {r for r, f in info["faces"] if not whole(cq.Shape.cast(f), m.diag)}
            shapes = {} if closed else dict(info["faces"])
            faulty = {r: _faulty(cq.Shape.cast(shapes[r])) for r in bad if r in shapes and isinstance(s2[r], tuple)}
            out = _spoilt(m, r2, s2, bad, cross, faulty)
            if not out and closed and other < 3:
                other += 1
                continue
            two = {r for r in out if cut[r2 == r].max() < 3 and parts and _part(m, r2 == r, reg, surf, sgn)}
            for r in two:
                cut += r2 == r
                halved = True
            if two and out == two:
                continue
            T = np.isin(r2, list(out - two))
            if not T.any() or m.A[flat | T].sum() > FACETED * m.A.sum():
                break
            flat |= T
            _flatten(m, reg, surf, sgn, T)
        if not halved or sol.isValid() and not info["open"] or time.process_time() > end:
            break
    ff += float(m.A[flat].sum() / m.A.sum())
    why = None
    far, more = _coarse_by(m, reg, surf)
    if not _undrawn(sol).isValid() or info["open"]:
        why = "the rebuilt surface is not closed"
    elif abs(sol.Volume() - mv) > 1.3 * (room + abs(more)) + 1e-4 * abs(mv):
        why = f"volume differs from the STL ({100 * (sol.Volume() / mv - 1):+.2f}%)"
    elif abs(sol.Area() - m.A.sum()) > 0.02 * m.A.sum():
        why = "surface area differs from the STL"
    if why:
        return None, {"refused": why}
    info = {"maybe_round": broken(m, reg, surf), **({"faceted": round(ff, 4)} if ff > 0.002 else {})}
    if far > 0.05:
        info["sag"] = [round(far, 4), round(more, 3)]
    return sol, info


def _balls(m, reg, surf):
    """A ring whose large radius is next to nothing is a ball, and the CAD kernel takes no ring below zero. Changes those
    in place; returns the triangles of any that are neither."""
    lost = np.zeros(len(reg), bool)
    for k, s in enumerate(surf):
        if isinstance(s, tuple) or s.k != "torus" or s.R > 2 * m.tol:
            continue
        T = np.where(reg == k)[0]
        if not len(T):
            continue
        x = m.V[np.unique(m.F[T])]
        ball = Sphere(s.p, s.r)
        ball = min((ball, ball.fit(x)), key=lambda b: np.abs(b.dist(x)).max())
        if np.abs(ball.dist(x)).max() < max(0.003, 2 * m.tol, 1.5 * np.abs(s.dist(x)).max()):
            surf[k] = ball
        elif s.R <= 0:
            lost[T] = True
    return lost


def _meant_flat(m, reg, surf):
    """The triangles of cylinders that were flats to begin with. One file is drawn to one fineness: where it takes a
    small hole in steps of 9 degrees, a large round face in steps of 30, standing off further too, was never round."""
    steps = []
    for k, s in enumerate(surf):
        if isinstance(s, tuple) or s.k != "cylinder":
            continue
        T = np.where(reg == k)[0]
        q = m.nb[T]
        w = np.arccos(np.clip(np.einsum("ij,ikj->ik", m.N[T], m.N[q]), -1, 1))
        w = w[np.isin(q, T) & (w > 1e-3)]
        if len(w):
            turn = float(np.median(w))
            steps.append((k, len(w) // 2, turn, s.r * (1 - math.cos(turn / 2))))
    fine = [(turn, off) for _, folds, turn, off in steps if folds >= 12]
    coarse = [(k, turn, off) for k, _, turn, off in steps if turn > math.radians(14) and off > 0.05]
    flat = [k for k, turn, off in coarse if any(turn > 2.5 * t and off > 2.5 * d for t, d in fine)]
    return np.isin(reg, flat)


def _coarse_by(m, reg, surf):
    """(mm, mm3) by which the triangles cut across surfaces that all their corners settle exactly: the part is right
    there and the mesh is not."""
    w = np.array([(i, j, 6 - i - j) for i in range(7) for j in range(7 - i)]) / 6
    far = more = 0.0
    for k, s in enumerate(surf):
        T = np.where(reg == k)[0]
        if isinstance(s, tuple) or (s.k == "free" and not s.exact) or not len(T):
            continue
        x = np.einsum("wk,tkd->twd", w, m.V[m.F[T]])
        q = x.reshape(-1, 3)
        q = s.at(s.where(q)) if s.k == "free" else q - s.dist(q)[:, None] * s.normal(q)
        d = (q.reshape(x.shape) - x) @ m.N[T][:, :, None]
        inner = (w > 0).all(1)
        # no more than the folds around each triangle speak for
        q = m.nb[T]
        fold = np.arccos(np.clip(np.einsum("ij,ikj->ik", m.N[T], m.N[q]), -1, 1))
        size = np.linalg.norm(m.V[m.F[T]] - np.roll(m.V[m.F[T]], 1, 1), axis=2).max(1)
        d = np.where(np.abs(d) > 0.05 + size[:, None, None] * np.minimum(fold.max(1), 0.8)[:, None, None] / 4, 0, d)
        each = np.sort(np.abs(d).max((1, 2)))
        if each[-1] > max(0.2, 12 * each[int(0.75 * len(each))]):  # nor what no other triangle there suggests
            return 0.0, 0.0
        far = max(far, float(each[-1]))
        more += float((d[:, inner, 0].mean(1) * m.A[T]).sum())
    return far, more


def main() -> None:
    """In a process of its own: python -m fabrouter.stl_step.solid mesh.npy out.step seconds. Prints what it found."""
    import json
    import sys

    src, out, seconds = sys.argv[1:4]
    try:
        shape, info = convert(np.load(src, allow_pickle=False), float(seconds))
        if shape is not None:
            cq.exporters.export(cq.Workplane(obj=shape), out)
    except Exception as e:  # noqa: BLE001 - any failure here means "try the other converter"
        info = {"refused": str(e)[:120] or type(e).__name__}
    print("RESULT " + json.dumps(info), flush=True)


if __name__ == "__main__":
    main()
