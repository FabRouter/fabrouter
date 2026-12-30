"""Find the planes, cylinders, cones, spheres and tori behind a triangle mesh.

A CAD export puts every mesh vertex on the true surface, so the surfaces are recovered from the vertices exactly:
weld, planar facets, then curved regions grown from their neighbours. Triangles that fit no simple surface are
counted as free-form, never hidden."""

from __future__ import annotations

import collections
import math
import time

import numpy as np
from scipy.optimize import least_squares
from scipy.spatial import cKDTree

SMOOTH = math.cos(math.radians(35))


def cross(a, b):
    return np.array([a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]])


def unit(v):
    return v / (np.linalg.norm(v) or 1.0)


def perp(a):
    x = np.eye(3)[np.argmin(np.abs(a))]
    return unit(cross(a, x))


class NotConvertible(Exception):
    pass


def some(x, k=200):
    return x if len(x) <= k else x[:: len(x) // k + 1]


class Welded:
    """The mesh with shared vertices: V points, F triangles, N normals, A areas, C centres, nb neighbours by edge."""

    def __init__(s, tris):
        p = tris.reshape(-1, 3).astype(float)
        s.diag = float(np.linalg.norm(p.max(0) - p.min(0)))
        s.tol = max(3e-4, 4e-6 * s.diag)
        u, inv = np.unique(p, axis=0, return_inverse=True)
        inv = inv.ravel()
        par = np.arange(len(u))

        def f(i):
            while par[i] != i:
                par[i] = par[par[i]]
                i = par[i]
            return i

        for a, b in cKDTree(u).query_pairs(max(1e-4, 1e-6 * s.diag)):
            par[f(b)] = f(a)
        root = np.array([f(i) for i in range(len(u))])
        keep, ix = np.unique(root, return_inverse=True)
        s.V = u[keep]
        F = ix[inv].reshape(-1, 3)
        F = F[(F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])]
        s.F = F
        c = np.cross(s.V[F[:, 1]] - s.V[F[:, 0]], s.V[F[:, 2]] - s.V[F[:, 0]])
        ln = np.linalg.norm(c, axis=1)
        s.A = ln / 2
        s.N = c / np.where(ln > 0, ln, 1)[:, None]
        e = [np.linalg.norm(s.V[F[:, (i + 1) % 3]] - s.V[F[:, i]], axis=1) for i in range(3)]
        s.sliver = ln / np.maximum.reduce(e) < 2e-4  # height too small for a trustworthy normal
        he = {}
        for t, (a, b, d) in enumerate(F.tolist()):
            for x, y in ((a, b), (b, d), (d, a)):
                if (x, y) in he:
                    raise NotConvertible("the mesh is not a clean closed surface")
                he[(x, y)] = t
        if any((y, x) not in he for x, y in he):
            raise NotConvertible("the mesh has open edges")
        s.he = he
        s.nb = np.array([[he[(b, a)], he[(d, b)], he[(a, d)]] for a, b, d in F.tolist()])
        s.C = s.V[F].mean(1)

    def comp(s, mask, seed, smooth=True):
        """Triangles of `mask` reachable from seed over edges that do not fold sharply."""
        out = np.zeros(len(s.F), bool)
        if not mask[seed]:
            return out
        out[seed] = True
        fr = np.array([seed])
        while len(fr):
            n = s.nb[fr]
            ok = mask[n] & ~out[n]
            if smooth:
                ok &= (np.einsum("ij,ikj->ik", s.N[fr], s.N[n]) > SMOOTH) | s.sliver[n] | s.sliver[fr][:, None]
            fr = np.unique(n[ok])
            out[fr] = True
        return out


# ---- surfaces: dist(points) signed distance, normal(points) outward from axis/centre
class Cylinder:
    k = "cylinder"

    def __init__(s, p, a, r):
        s.p, s.a, s.r = np.array(p, float), unit(np.array(a, float)), float(r)

    def rad(s, x):
        d = x - s.p
        return d - np.outer(d @ s.a, s.a)

    def dist(s, x):
        return np.linalg.norm(s.rad(x), axis=1) - s.r

    def normal(s, x):
        q = s.rad(x)
        return q / np.maximum(np.linalg.norm(q, axis=1), 1e-12)[:, None]

    def fit(s, x):
        u = perp(s.a)
        v = cross(s.a, u)
        L = max(1.0, np.ptp((x - s.p) @ s.a))
        mk = lambda q: Cylinder(s.p + q[0] * u + q[1] * v, s.a + (q[2] * u + q[3] * v) / L, s.r + q[4])
        return mk(least_squares(lambda q: mk(q).dist(some(x)), np.zeros(5), xtol=1e-12, ftol=1e-12, max_nfev=12).x)


class Cone:
    k = "cone"

    def __init__(s, apex, a, h):
        s.p, s.a, s.h = np.array(apex, float), unit(np.array(a, float)), float(h)  # opens along +a

    def _z(s, x):
        d = x - s.p
        z = d @ s.a
        q = d - np.outer(z, s.a)
        return z, q, np.linalg.norm(q, axis=1)

    def dist(s, x):
        z, _, r = s._z(x)
        return r * math.cos(s.h) - z * math.sin(s.h)

    def normal(s, x):
        z, q, r = s._z(x)
        return q / np.maximum(r, 1e-12)[:, None] * math.cos(s.h) - s.a * math.sin(s.h)

    def fit(s, x):
        u = perp(s.a)
        v = cross(s.a, u)
        S = max(1.0, float(np.abs((x - s.p) @ s.a).max()))
        mk = lambda q: Cone(s.p + q[0] * u + q[1] * v + q[2] * s.a, s.a + (q[3] * u + q[4] * v) / S, s.h + q[5] / S)
        return mk(least_squares(lambda q: mk(q).dist(some(x)), np.zeros(6), xtol=1e-12, ftol=1e-12, max_nfev=12).x)


class Sphere:
    k = "sphere"

    def __init__(s, c, r):
        s.p, s.r, s.a = np.array(c, float), float(r), None

    def dist(s, x):
        return np.linalg.norm(x - s.p, axis=1) - s.r

    def normal(s, x):
        d = x - s.p
        return d / np.maximum(np.linalg.norm(d, axis=1), 1e-12)[:, None]

    @staticmethod
    def of(x):
        o = x.mean(0)
        q = x - o
        w, *_ = np.linalg.lstsq(np.c_[2 * q, np.ones(len(q))], (q * q).sum(1), rcond=None)
        return Sphere(w[:3] + o, math.sqrt(max(w[3] + w[:3] @ w[:3], 0)))

    def fit(s, x):
        return Sphere.of(x)


class Torus:
    k = "torus"

    def __init__(s, c, a, R, r):
        s.p, s.a, s.R, s.r = np.array(c, float), unit(np.array(a, float)), float(R), float(r)

    def _t(s, x):
        d = x - s.p
        z = d @ s.a
        q = d - np.outer(z, s.a)
        rho = np.linalg.norm(q, axis=1)
        return z, q / np.maximum(rho, 1e-12)[:, None], rho

    def dist(s, x):
        z, _, rho = s._t(x)
        return np.hypot(rho - s.R, z) - s.r

    def normal(s, x):
        z, e, rho = s._t(x)
        n = e * (rho - s.R)[:, None] + np.outer(z, s.a)
        return n / np.maximum(np.linalg.norm(n, axis=1), 1e-12)[:, None]

    def fit(s, x):
        return s


def circ2(q):
    o = q.mean(0)
    p = q - o
    w, *_ = np.linalg.lstsq(np.c_[2 * p, np.ones(len(p))], (p * p).sum(1), rcond=None)
    return w[:2] + o, math.sqrt(max(w[2] + w[:2] @ w[:2], 0))


def segment(m: Welded, budget: float = 40.0):
    """(region of each triangle, surfaces, side each faces, free-form share of the area, free-form facets).
    `budget` is processor seconds."""
    stop = time.process_time() + budget
    near2 = {}
    n = len(m.F)
    V, F, N = m.V, m.F, m.N
    ptol = max(1e-4, 2e-6 * m.diag)
    fac = -np.ones(n, int)
    planes = []
    c2 = math.cos(math.radians(2))
    X = V[F]
    for t in np.argsort(-np.where(m.sliver, 0, m.A)).tolist():  # planar facets, largest triangle first
        if fac[t] >= 0:
            continue
        k = len(planes)
        o, nn = V[F[t, 0]], N[t]
        planes.append((o, nn))
        fac[t] = k
        fr = np.array([t])
        if m.sliver[t]:
            continue
        while len(fr):
            q = np.unique(m.nb[fr])
            q = q[fac[q] < 0]
            if not len(q):
                break
            q = q[(np.abs((X[q] - o) @ nn).max(1) < ptol) & ((N[q] @ nn > c2) | m.sliver[q])]
            fac[q] = k
            fr = q
    free = np.ones(n, bool)
    reg = -np.ones(n, int)
    surf = []
    sgn = []
    NB = m.nb
    SL = m.sliver
    C24 = math.cos(math.radians(24))
    TOT = np.bincount(F.ravel(), minlength=len(V))

    def member(sf, T, tol, sg):
        """Which triangles T lie on the surface."""
        x = X[T].reshape(-1, 3)
        on = free[T] & (np.abs(sf.dist(x)).reshape(-1, 3).max(1) < tol)
        T1 = np.where(on)[0]
        if not len(T1):
            return on
        # a chord triangle on the surface: its normal stays close to the surface's
        t = T[T1]
        k = (np.einsum("ij,ij->i", sf.normal(m.C[t]), N[t]) * sg > C24) | SL[t]
        # and a chord spans a small angle: a wide flat face touching the surface at its corners is not part of it
        q = sf.normal(X[t].reshape(-1, 3)).reshape(-1, 3, 3)
        k &= (
            np.minimum(
                np.minimum(np.einsum("ij,ij->i", q[:, 0], q[:, 1]), np.einsum("ij,ij->i", q[:, 1], q[:, 2])),
                np.einsum("ij,ij->i", q[:, 2], q[:, 0]),
            )
            > SMOOTH
        )
        on[T1] = k
        return on

    def grow(sf, seed, tol):
        """The surface's triangles connected to the seed, measuring only the neighbourhood it grows into."""
        sg = 1 if float(sf.normal(m.C[seed : seed + 1])[0] @ N[seed]) > 0 else -1
        val = np.zeros(n, np.int8)
        out = np.zeros(n, bool)
        ask = np.array([seed])
        fr = None
        rings = 3
        while True:
            for _ in range(rings):  # a few rings at once: fewer, larger measurements
                z = np.unique(np.r_[ask, NB[ask].ravel()])
                z = z[(val[z] == 0) & free[z]]
                if len(z) <= len(ask) or len(z) > 3000:
                    break
                ask = z
            ask = ask[val[ask] == 0]
            val[ask] = np.where(member(sf, ask, tol, sg), 1, 2)
            rings = min(rings + 1, 8)
            if fr is None:
                if val[seed] != 1:
                    return out, sg
                out[seed] = True
                fr = np.array([seed])
            wait = []
            while len(fr):
                nn = NB[fr]
                ok = ~out[nn] & free[nn]
                ok &= (np.einsum("ij,ikj->ik", N[fr], N[nn]) > SMOOTH) | SL[nn] | SL[fr][:, None]
                un = (val[nn] == 0) & ok
                if un.any():
                    wait.append(fr[un.any(1)])
                fr = np.unique(nn[ok & (val[nn] == 1)])
                out[fr] = True
            if not wait:
                return out, sg
            fr = np.unique(np.concatenate(wait))
            ask = np.unique(NB[fr])
            ask = ask[(val[ask] == 0) & free[ask]]
            if not len(ask):
                return out, sg

    def settle(sf, seed, minfac, ring=False, sure=False):
        if time.process_time() > stop:
            raise NotConvertible("too complex: ran out of time")
        # cheap look at the seed's surroundings before testing the whole mesh
        if seed not in near2:
            a = {seed, *m.nb[seed].tolist()}
            b = a | {z for q in a for z in m.nb[q].tolist()}
            b |= {z for q in b for z in m.nb[q].tolist()}
            near2[seed] = np.array(sorted(b))
        b = near2[seed]
        b = b[free[b]]
        if len(b) < 2:
            return None
        hit = np.abs(sf.dist(V[F[b]].reshape(-1, 3)).reshape(-1, 3)).max(1) < 4 * m.tol
        if hit.sum() < 2 or len(set(fac[b[hit]].tolist())) < min(minfac, 3):
            return None
        try:
            for tol in (4 * m.tol, m.tol, m.tol):
                g, sg = grow(sf, seed, tol)
                if len(set(fac[g & ~m.sliver].tolist())) < minfac:
                    return None
                x = V[np.unique(F[g])]
                exact = np.abs(sf.dist(x)).max() < 2e-5
                sf = snap(sf if exact else sf.fit(x), x)
                if exact and tol == m.tol:
                    break
            g, sg = grow(sf, seed, m.tol)
        except NotConvertible:
            raise
        except Exception:
            return None
        fs = set(fac[g & ~m.sliver].tolist())
        if len(fs) < minfac:
            return None
        if not sure and sf.k in ("cylinder", "cone") and not honest(sf, g, fs):
            return None
        if sf.k in ("torus", "sphere") and not even(sf, g, fs):
            return None
        if ring:  # sphere/torus must curve both ways: some vertex lies strictly inside the region
            cnt = np.bincount(F[g].ravel(), minlength=len(V))
            tot = TOT
            if not ((cnt == tot) & (cnt > 0)).any():
                return None
            if sf.k == "torus":  # three rings of facets at least: two flat-sided rings always fit some torus
                z, _, rho = sf._t(V[np.unique(F[g])])
                an = np.sort(np.arctan2(z, rho - sf.R))
                if (np.diff(an) > 5e-3).sum() < 3:
                    return None
        return sf, g, sg

    def even(sf, g, fs):
        # facets of a doubly curved surface all turn through a similar angle; a tall strip next to them does not
        W = []
        for f in fs:
            q = sf.normal(V[np.unique(F[g & (fac == f)])])
            W.append(math.acos(min(1.0, float((q @ q.T).min()))))
        W = np.array(W)
        return W.max() < 2.6 * np.median(W) + 1e-3

    def honest(sf, g, fs):
        # strips of one export step are about equally wide; a flat side with two corners is not a cylinder
        u = perp(sf.a)
        w = cross(sf.a, u)
        W = []
        for f in fs:
            d = V[np.unique(F[g & (fac == f)])] - sf.p
            an = np.arctan2(d @ w, d @ u)
            an = an[np.hypot(d @ w, d @ u) > 1e-6]
            an = np.angle(np.exp(1j * (an - np.angle(np.exp(1j * an).mean()))))
            W.append(np.ptp(an))
        W = np.sort(W)
        md = np.median(W)
        if len(fs) >= 12:
            return True
        if md < 1e-4 or W[-1] > 2.2 * md + 1e-3:
            return False
        if len(fs) == 3 and W[0] < 0.4 * md:
            return False
        if sf.k == "cylinder":  # folds inside a cylinder run along its axis (on a cone they converge)
            good = tot = 0.0
            for f in fs:
                for f2, t, q, a, b in fedge[f]:
                    if f < f2 and g[t] and g[q]:
                        d = V[b] - V[a]
                        L = np.linalg.norm(d)
                        tot += L
                        good += L * (np.linalg.norm(cross(d / L, sf.a)) < 2e-3 + 4e-5 / L)
            if tot and good < 0.5 * tot:
                return False
            if (
                len(fs) <= 4
            ):  # a flat between two rounds looks like a short, much larger round: the bend at its ends tells
                S = set(fs)
                step = float(
                    np.median(
                        [math.acos(min(1, N[t] @ N[q])) for f in fs for f2, t, q, a, b in fedge[f] if f2 in S] or [0]
                    )
                )
                for f in fs:
                    for f2, t, q, a, b in fedge[f]:
                        if f2 in S or step == 0:
                            continue
                        d = V[b] - V[a]
                        L = np.linalg.norm(d)
                        B = math.acos(np.clip(N[t] @ N[q], -1, 1))
                        if (
                            L < 1e-6
                            or np.linalg.norm(cross(d / L, sf.a)) > 2e-3 + 4e-5 / L
                            or not 0.65 * step < B < 0.35
                        ):
                            continue
                        nxt = [
                            math.acos(np.clip(N[t2] @ N[q2], -1, 1)) for f3, t2, q2, a2, b2 in fedge[f2] if f3 != f
                        ]
                        if not any(1e-3 < z < 0.6 and abs(B - (step + z) / 2) < 0.12 * B for z in nxt):
                            return False
        return True

    dirs = [np.eye(3)[i] for i in range(3)]
    big = collections.Counter()
    for i in range(n):
        big[fac[i]] += m.A[i]
    for f, _ in big.most_common(12):
        dirs.append(planes[f][1])

    def snap(sf, x):
        """Prefer round numbers and shared directions when the vertices agree equally well."""
        cand = sf
        if sf.k in ("cylinder", "cone"):
            for d in dirs:
                c = float(sf.a @ d)
                if abs(c) > 1 - 2e-5:
                    d = d * np.sign(c)
                    if sf.k == "cylinder":
                        u = perp(d)
                        v = cross(d, u)
                        ce, r = circ2(np.c_[x @ u, x @ v])
                        cand = Cylinder(ce[0] * u + ce[1] * v + d * (sf.p @ d), d, r)
                    else:
                        cand = Cone(sf.p, d, sf.h)
                    break
            if np.abs(cand.dist(x)).max() > m.tol:
                cand = sf
        if hasattr(cand, "r"):
            r = cand.r
            for k in (1, 2, 3):
                if abs(round(r, k) - r) < 6e-4:
                    cand.r = round(r, k)
                    break
            if np.abs(cand.dist(x)).max() > m.tol:
                cand.r = r
        return cand

    def take(res):
        sf, g, sg = res
        reg[g] = len(surf)
        free[g] = False
        surf.append(sf)
        sgn.append(sg)

    # fold edges between facets, longest first
    folds = []
    for (a, b), t in m.he.items():
        if a < b:
            q = m.he[(b, a)]
            if fac[t] != fac[q] and not m.sliver[t] and not m.sliver[q]:
                c = float(N[t] @ N[q])
                if SMOOTH < c < 1 - 1e-7:
                    folds.append((float(np.linalg.norm(V[a] - V[b])), t, q, a, b))
    folds.sort(reverse=True)
    fedge = collections.defaultdict(list)
    for _, t, q, a, b in folds:
        fedge[fac[t]].append((fac[q], t, q, a, b))
        fedge[fac[q]].append((fac[t], q, t, b, a))
    nf = collections.Counter()
    hard = set()
    for (a, b), t in m.he.items():
        if a < b:
            q = m.he[(b, a)]
            if fac[t] == fac[q]:
                continue
            cs = float(N[t] @ N[q])
            if cs <= SMOOTH and not (m.sliver[t] or m.sliver[q]):
                hard |= {a, b}
            elif cs < 1 - 6e-6:
                nf[a] += 1
                nf[b] += 1
    dbl = np.zeros(len(V), bool)
    dbl[[v for v, k in nf.items() if k >= 3 and v not in hard]] = True  # curved both ways

    def cylinders(ok, act, done=None):
        tried = set()
        for L, t, q, a, b in folds:
            key = (min(fac[t], fac[q]), max(fac[t], fac[q]))
            if (
                not free[t]
                or not free[q]
                or key in tried
                or not (ok[t] and ok[q])
                or (done is not None and done[t] and done[q])
            ):
                continue
            tried.add(key)
            ax = unit(V[b] - V[a])
            u = perp(ax)
            v = cross(ax, u)
            x = V[np.unique(np.r_[F[t], F[q]])]
            if len(np.unique(np.round(np.c_[x @ u, x @ v], 4), axis=0)) < 3:
                continue
            ce, r = circ2(np.c_[x @ u, x @ v])
            if not 0.05 < r < 5 * m.diag:
                continue
            res = settle(Cylinder(ce[0] * u + ce[1] * v, ax, r), t, 3)
            if res:
                act(res)

    # 1 spheres and tori first: strips of them can pass for small cylinders or cones. Seeds are vertices whose whole neighbourhood is smooth and unclaimed
    ring = collections.defaultdict(list)
    for t, f in enumerate(F.tolist()):
        for v in f:
            ring[v].append(t)

    def seeds():
        for v, ts in ring.items():
            ts = np.array(ts)
            if (
                free[ts].all()
                and len(set(fac[ts].tolist())) >= 3
                and (N[ts] @ unit(N[ts].sum(0)) > math.cos(math.radians(30))).all()
            ):
                yield v, ts

    for v, ts in list(seeds()):
        if not free[ts].all():
            continue
        x = V[np.unique(F[ts])]
        sp = Sphere.of(x)
        if len(x) >= 5 and 0.05 < sp.r < m.diag and np.abs(sp.dist(x)).max() < m.tol:
            g = settle(sp, int(ts[0]), 5, True)
            if g and np.abs(g[0].dist(V[np.unique(F[ts[0]])])).max() < m.tol:
                take(g)
    left = [(v, ts) for v, ts in seeds() if dbl[v]]
    axes = []
    if left:
        plain = ~dbl[F].any(1)
        seen = np.zeros(n, bool)

        def note(res):
            if not seen[res[1]].all():
                axes.append((res[0].p, res[0].a))
                seen[res[1]] = True

        cylinders(plain, note, seen)
    if left:  # circles bordering planar facets also give axes
        for f in {int(fac[q]) for _, t, q, _, _ in folds for q in (t, q)} | set(fac[np.unique(m.nb[free])].tolist()):
            g = np.where(fac == f)[0]
            pts = [
                e
                for t in g
                for i, e in enumerate(((F[t, 0], F[t, 1]), (F[t, 1], F[t, 2]), (F[t, 2], F[t, 0])))
                if fac[m.nb[t, i]] != f and free[m.nb[t, i]]
            ]
            nx = collections.defaultdict(list)
            [nx[a].append(b) for a, b in pts]
            d = planes[f][1]
            u = perp(d)
            w = cross(d, u)
            for a, b in pts[:400]:
                if len(nx[b]) != 1:
                    continue
                P = V[[a, b, nx[b][0]]]
                if np.linalg.norm(np.cross(P[1] - P[0], P[2] - P[1])) < 1e-7:
                    continue
                ce, r = circ2(np.c_[P @ u, P @ w])
                if r < m.diag:
                    axes.append((ce[0] * u + ce[1] * w, d))
        uniq = {}
        for p, a in axes:
            a = a * (1 if a[np.argmax(np.abs(a))] > 0 else -1)
            p = p - (p @ a) * a
            uniq.setdefault(tuple(np.round(np.r_[p, a], 2)), (p, a))
        axes = list(uniq.values())
    dead = set()
    AP = np.array([p for p, _ in axes]).reshape(-1, 3)
    AA = np.array([a for _, a in axes]).reshape(-1, 3)
    for v, ts in left:
        if not free[ts].all() or v in dead or not len(axes):
            continue
        x = V[np.unique(F[ts])]
        best = None
        tries = 0
        D = x[None] - AP[:, None]
        Z = np.einsum("kij,kj->ki", D, AA)
        RH = np.linalg.norm(D - Z[..., None] * AA[:, None], axis=2)
        # the vertex normal of a surface of revolution meets its axis
        vn = unit(N[ts].sum(0))
        off = np.abs(np.einsum("ij,ij->i", np.cross(AA, vn), V[v] - AP)) / np.maximum(
            np.linalg.norm(np.cross(AA, vn), axis=1), 1e-9
        )
        for i in np.where(off < 0.05 * np.maximum(RH.mean(1), 0.2))[0][:80]:
            p, a = AP[i], AA[i]
            z, rho = Z[i], RH[i]
            cands = []
            if np.ptp(rho) < m.tol:
                cands.append(Cylinder(p, a, rho.mean()))
            else:
                k, c0 = np.polyfit(z, rho, 1) if np.ptp(z) > 1e-3 else (0, 0)  # straight profile = cone
                if abs(k) > 1e-3 and np.abs(k * z + c0 - rho).max() < m.tol / 2:
                    cands.append(Cone(p - a * c0 / k, a * np.sign(k), math.atan(abs(k))))
                ce, r = circ2(np.c_[rho, z])  # round profile = torus
                if (
                    0.05 < r < m.diag
                    and ce[0] > 1e-3
                    and np.abs(np.hypot(rho - ce[0], z - ce[1]) - r).max() < m.tol / 2
                ):
                    cands.append(Torus(p + a * ce[1], a, ce[0], r))
            for cd in cands:
                res = settle(cd, int(ts[0]), 5, cd.k == "torus")
                tries += 1
                if res and (best is None or res[1].sum() > best[1].sum()):
                    best = res
                if tries >= 6:
                    break
        if best:
            take(best)
        else:
            dead |= set(F[ts].ravel().tolist())
    # 2 cylinders: the fold between two strips is parallel to the axis
    cylinders(np.ones(n, bool), take)
    # 3 cylinders meshed without straight strips: along known directions, a patch's vertices share one circle
    ud = []
    for d in dirs + [q.a for q in surf if q.a is not None]:
        if all(abs(d @ e) < 1 - 1e-6 for e in ud):
            ud.append(d)
    failed = np.zeros(n, bool)
    for t in np.argsort(-m.A):
        if not free[t] or failed[t] or m.sliver[t]:
            continue
        nb1 = [q for q in m.nb[t] if free[q] and SMOOTH < N[t] @ N[q]]
        if not any(N[t] @ N[q] < 1 - 1e-6 for q in nb1):
            continue
        g = {int(t), *map(int, nb1)}
        for q in nb1:
            g |= {int(z) for z in m.nb[q] if free[z] and SMOOTH < N[z] @ N[q]}
        g = list(g)
        x = V[np.unique(F[g])]
        best = None
        for d in ud[:24]:
            if np.abs(N[g] @ d).max() > 0.45:
                continue
            u = perp(d)
            w = cross(d, u)
            q = np.c_[x @ u, x @ w]
            if len(np.unique(np.round(q, 3), axis=0)) < 5:
                continue
            ce, r = circ2(q)
            if 0.05 < r < 2 * m.diag and np.abs(np.hypot(*(q - ce).T) - r).max() < m.tol:
                res = settle(Cylinder(ce[0] * u + ce[1] * w, d, r), int(t), 4, False, True)
                if res and (best is None or res[1].sum() > best[1].sum()):
                    best = res
        if best:
            take(best)
        else:
            failed[g] = True
    # 4 cones: three neighbouring strips give the axis, their planes meet in the apex
    fn = collections.defaultdict(set)
    for _, t, q, _, _ in folds:
        fn[fac[t]].add((fac[q], t, q))
        fn[fac[q]].add((fac[t], q, t))
    tried = set()
    for L, t, q, _, _ in folds:
        if not free[t] or not free[q] or (fac[t], fac[q]) in tried:
            continue
        tried.add((fac[t], fac[q]))
        for f3, _, q3 in list(fn[fac[q]]):
            if f3 == fac[t] or not free[q3]:
                continue
            n1, n2, n3 = planes[fac[t]][1], planes[fac[q]][1], planes[f3][1]
            c = cross(n1 - n2, n2 - n3)
            if np.linalg.norm(c) < 1e-9:
                continue
            ax = unit(c)
            sn = float(ax @ n1)
            if abs(sn) < 1e-3 or abs(sn) > 0.9999:
                continue
            try:
                ap = np.linalg.solve(
                    np.array([n1, n2, n3]), np.array([planes[g][1] @ planes[g][0] for g in (fac[t], fac[q], f3)])
                )
            except np.linalg.LinAlgError:
                continue
            if (m.C[t] - ap) @ ax < 0:
                ax = -ax
            z = V[F[t]] - ap
            h = float(np.median(np.arctan2(np.linalg.norm(z - np.outer(z @ ax, ax), axis=1), z @ ax)))
            if not 0.01 < h < 1.56:
                continue
            res = settle(Cone(ap, ax, h), t, 3)
            if res:
                take(res)
                break
    # what is left: planar facets. A facet that still folds gently into another leftover facet is free-form.
    gentle = set()
    for _, t, q, _, _ in folds:
        if free[t] and free[q] and N[t] @ N[q] > math.cos(math.radians(20)):
            gentle |= {fac[t], fac[q]}
    for f in sorted(set(fac[free].tolist())):
        g = free & (fac == f)
        reg[g] = len(surf)
        surf.append(("plane", *planes[f]))
        sgn.append(1)
    ff = np.isin(fac, list(gentle)) & free
    # slivers join the neighbour across their longest edge
    for t in np.where(m.sliver)[0]:
        if surf[reg[t]][0] == "plane" if isinstance(surf[reg[t]], tuple) else False:
            P = V[F[t]]
            i = int(np.argmax([np.linalg.norm(P[(i + 1) % 3] - P[i]) for i in range(3)]))
            reg[t] = reg[m.nb[t, i]]
    return reg, surf, sgn, float(m.A[ff].sum() / m.A.sum()), len(gentle)
