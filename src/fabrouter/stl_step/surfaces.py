"""Find the planes, cylinders, cones, spheres and tori behind a triangle mesh.

A CAD export puts every mesh vertex on the true surface, so the surfaces are recovered from the vertices exactly:
weld, planar facets, then curved regions grown from their neighbours. Triangles that fit no simple surface are
counted as free-form, never hidden."""

from __future__ import annotations

import collections
import contextlib
import math
import time

import numpy as np
from scipy.spatial import cKDTree

from fabrouter.stl_step import patches, ruled, swept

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
def descend(s, x, step):
    """The surface like s nearest to the corners x: least squares with exact slopes. `step` gives the slope of each
    distance in every setting, and a way to change the settings."""
    d = s.dist(x)
    e, lam = d @ d, 1e-9
    for _ in range(12):
        J, mk = step(s, x)
        H, g = J.T @ J, J.T @ d
        D = np.diag(H) + 1e-12 * np.trace(H)
        for _ in range(6):
            new = mk(-np.linalg.solve(H + np.diag(lam * D), g))
            d2 = new.dist(x)
            e2 = d2 @ d2
            if e2 < e:
                break
            lam = max(lam * 30, 1e-6)
        else:
            return s
        done = e2 > e * (1 - 1e-3) or e2 < 1e-15 * len(x)
        s, d, e, lam = new, d2, e2, max(lam / 30, 1e-12)
        if done:
            return s
    return s


class Cylinder:
    k = "cylinder"

    def __init__(s, p, a, r):
        s.p, s.a, s.r = np.array(p, float), unit(np.array(a, float)), float(r)

    def rad(s, x):
        d = x - s.p
        return d - (d @ s.a)[:, None] * s.a

    def dist(s, x):
        return np.linalg.norm(s.rad(x), axis=1) - s.r

    def normal(s, x):
        q = s.rad(x)
        return q / np.maximum(np.linalg.norm(q, axis=1), 1e-12)[:, None]

    def _step(s, x):
        u = perp(s.a)
        v = cross(s.a, u)
        z = (x - s.p) @ s.a
        L = max(1.0, float(np.ptp(z)))
        n = s.normal(x)
        nu, nv = n @ u, n @ v
        J = np.c_[-nu, -nv, -z / L * nu, -z / L * nv, -np.ones(len(x))]
        return J, lambda q: Cylinder(s.p + q[0] * u + q[1] * v, s.a + (q[2] * u + q[3] * v) / L, s.r + q[4])

    def fit(s, x):
        return descend(s, some(x), Cylinder._step)


class Cone:
    k = "cone"

    def __init__(s, apex, a, h):
        s.p, s.a, s.h = np.array(apex, float), unit(np.array(a, float)), float(h)  # opens along +a

    def _z(s, x):
        d = x - s.p
        z = d @ s.a
        q = d - z[:, None] * s.a
        return z, q, np.linalg.norm(q, axis=1)

    def dist(s, x):
        z, _, r = s._z(x)
        return r * math.cos(s.h) - z * math.sin(s.h)

    def normal(s, x):
        z, q, r = s._z(x)
        return q / np.maximum(r, 1e-12)[:, None] * math.cos(s.h) - s.a * math.sin(s.h)

    def _step(s, x):
        u = perp(s.a)
        v = cross(s.a, u)
        z, q, r = s._z(x)
        S = max(1.0, float(np.abs(z).max()))
        n = q / np.maximum(r, 1e-12)[:, None]
        nu, nv, c, h = n @ u, n @ v, math.cos(s.h), math.sin(s.h)
        t = -(z * c + r * h) / S
        J = np.c_[-c * nu, -c * nv, np.full(len(x), h), t * nu, t * nv, t]
        return J, lambda q: Cone(
            s.p + q[0] * u + q[1] * v + q[2] * s.a, s.a + (q[3] * u + q[4] * v) / S, s.h + q[5] / S
        )

    def fit(s, x):
        return descend(s, some(x), Cone._step)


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
        q = d - z[:, None] * s.a
        rho = np.linalg.norm(q, axis=1)
        return z, q / np.maximum(rho, 1e-12)[:, None], rho

    def dist(s, x):
        z, _, rho = s._t(x)
        return np.hypot(rho - s.R, z) - s.r

    def normal(s, x):
        z, e, rho = s._t(x)
        n = e * (rho - s.R)[:, None] + z[:, None] * s.a
        return n / np.maximum(np.linalg.norm(n, axis=1), 1e-12)[:, None]

    def fit(s, x):  # about the axis it was found on: that one is known better than a small piece can tell
        z, _, rho = s._t(x)
        ce, r = circ2(np.c_[rho, z])
        return Torus(s.p + s.a * ce[1], s.a, ce[0], r)

    def _step(s, x):
        u = perp(s.a)
        v = cross(s.a, u)
        z, e, rho = s._t(x)
        d = x - s.p
        h = np.maximum(np.hypot(rho - s.R, z), 1e-12)
        cr, cz = (rho - s.R) / h, z / h
        n = e * cr[:, None] + s.a * cz[:, None]
        S = s.R + s.r
        tilt = [(cz * (d @ w) - cr * z * (e @ w)) / S for w in (u, v)]
        J = np.c_[-(n @ u), -(n @ v), -(n @ s.a), tilt[0], tilt[1], -cr, -np.ones(len(x))]
        return J, lambda q: Torus(
            s.p + q[0] * u + q[1] * v + q[2] * s.a, s.a + (q[3] * u + q[4] * v) / S, s.R + q[5], s.r + q[6]
        )

    def free_fit(s, x):  # its axis too: for a piece large enough to tell
        return descend(s, some(x), Torus._step)


def _bends(ends, tol, most):
    """Tori that carry a round pipe from one of its ends (centre, direction, radius) to another of the same radius,
    those between the first ends first."""
    if len(ends) < 2:
        return []
    c, a, r = (np.array([e[k] for e in ends], float) for k in range(3))
    i, j = np.triu_indices(len(ends), 1)
    same = np.abs(r[i] - r[j]) < 2 * tol
    i, j = i[same][:200000], j[same][:200000]
    d = c[j] - c[i]
    up = np.cross(a[i], a[j])
    turned = np.linalg.norm(up, axis=1) > 1e-3
    up = np.where(turned[:, None], up, np.cross(a[i], d))  # half a turn: the ends lie side by side
    up /= np.maximum(np.linalg.norm(up, axis=1), 1e-12)[:, None]
    side, k = np.cross(up, a[i]), np.einsum("ij,ij->i", d, a[j])  # the middle is c[i] + R * side
    R = np.where(turned, k / np.where(turned, np.einsum("ij,ij->i", side, a[j]), 1), np.einsum("ij,ij->i", d, side) / 2)
    mid = c[i] + R[:, None] * side
    ok = np.abs(np.einsum("ij,ij->i", d, up)) < 2 * tol  # both in one plane, equally far from the middle
    ok &= np.abs(np.linalg.norm(c[j] - mid, axis=1) - np.abs(R)) < 2 * tol
    ok &= (np.abs(R) > r[i]) & (np.abs(R) < most) & (turned | (np.abs(k) < 2 * tol))
    out = {}
    ok = np.where(ok)[0]
    for q in ok[np.argsort(j[ok], kind="stable")]:
        n = up[q] * np.sign(up[q][np.argmax(np.abs(up[q]))])
        out.setdefault(tuple(np.round(np.r_[mid[q], n, abs(R[q]), r[i[q]]], 2)), Torus(mid[q], n, abs(R[q]), r[i[q]]))
    return list(out.values())


def _quantile(x, share):
    """np.quantile for one short row of numbers, many times faster."""
    x = np.sort(x)
    at = share * (len(x) - 1)
    k = int(at)
    return float(x[k] + (at - k) * (x[min(k + 1, len(x) - 1)] - x[k]))


def _coarse(m, T):
    """How far a mesh cuts across the smooth surface it stands for, about: a fold of w between edges of length L is a sag
    of L w / 8."""
    q = m.nb[T]
    w = np.arccos(np.clip(np.einsum("ij,ikj->ik", m.N[T], m.N[q]), -1, 1))
    w[~np.isin(q, T)] = 0
    size = np.linalg.norm(m.V[m.F[T]] - np.roll(m.V[m.F[T]], 1, 1), axis=2)
    return float(np.median(np.sort(size, 1)[:, 1] * w.max(1)) / 8)


class _Late(Exception):
    """The search for simple surfaces has used its share of the time."""


def circ2(q):
    """Centre and radius of the circle that fits the points q best."""
    o = q.mean(0)
    x, y = (q - o).T
    b = x * x + y * y
    xx, yy, xy, xb, yb = x @ x, y @ y, x @ y, x @ b / 2, y @ b / 2
    det = xx * yy - xy * xy
    if det <= 1e-24 * (xx + yy) ** 2:
        return o, float("inf")
    c = np.array([yy * xb - xy * yb, xx * yb - xy * xb]) / det
    return c + o, math.sqrt(b.mean() + c @ c)


def _ids(x, size):
    """np.unique for indices below size, several times faster on a mesh of ordinary size."""
    if x.size * 100 < size:
        x = np.sort(x, axis=None)
        new = np.ones(len(x), bool)
        np.not_equal(x[1:], x[:-1], out=new[1:])
        return x[new]
    seen = np.zeros(size, bool)
    seen[x] = True
    return np.flatnonzero(seen)


def segment(m: Welded, budget: float = 40.0):
    """(region of each triangle, surfaces, side each faces, free-form share of the area, free-form facets).
    `budget` is processor seconds."""
    stop = time.process_time() + budget
    enough_time = stop - 0.3 * budget
    in_rounds = False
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
    C24, C45, C75 = (math.cos(math.radians(x)) for x in (24, 45, 75))
    TOT = np.bincount(F.ravel(), minlength=len(V))
    whole = np.bincount(fac, weights=m.A, minlength=len(planes))
    late = False
    # how exactly this file states its corners, seen on its largest flats
    rough = []
    for f in np.argsort(-whole)[:20]:
        x = V[np.unique(F[fac == f])]
        if len(x) >= 5:
            q = x - x.mean(0)
            rough.append(_quantile(np.abs(q @ np.linalg.svd(q, full_matrices=False)[2][2]), 0.8))
    step = next((10.0**-k for k in range(2, 7) if np.abs(V - np.round(V, k)).max() < 1e-7 * np.abs(V).max()), 0.0)
    noise = max(8e-6, 3e-7 * float(np.abs(V).max()), 1.5 * step, 4 * float(np.median(rough)) if rough else 0.0)
    noise = min(noise, m.tol)

    of = []

    def facet(f):
        """The triangles of one flat facet."""
        if not of:
            of.extend(np.split(np.argsort(fac, kind="stable"), np.cumsum(np.bincount(fac, minlength=len(planes)))[:-1]))
        return of[f]

    def facing(AP, AA):
        """For axes through AP along AA: a quick look at which of them a line may meet, as the exact test is slow."""
        W, sq, pa = np.cross(AP, AA), (AP * AP).sum(1), (AP * AA).sum(1)

        def look(x, a, room):
            c = AA @ a
            far = np.abs(AA @ np.cross(a, x) - W @ a)
            rho = np.sqrt(np.maximum(x @ x - 2 * (AP @ x) + sq - (AA @ x - pa) ** 2, 0))
            return np.where(far < room * np.maximum(rho, 0.2) * np.sqrt(np.maximum(1 - c * c, 0)) + 1e-6)[0]

        return look

    C7, C12 = math.cos(math.radians(7)), math.cos(math.radians(12))

    def around(t):
        """Where a mesh is fine, a surface that is not at t is not right next to it either: three rings, as long as they
        hardly turn. On a coarse mesh it is t alone."""
        out = fr = np.array([t])
        for _ in range(3):
            q = NB[fr]
            q = q[(np.einsum("ij,ikj->ik", N[fr], N[q]) > C7) & (N[q] @ N[t] > C12) & free[q]]
            fr = np.setdiff1d(q, out)
            if not len(fr):
                break
            out = np.r_[out, fr]
        return out

    def member(sf, T, tol, sg, wide=False):
        """Which triangles T lie on the surface."""
        x = X[T].reshape(-1, 3)
        on = free[T] & (np.abs(sf.dist(x)).reshape(-1, 3).max(1) < tol)
        T1 = np.where(on)[0]
        if not len(T1):
            return on
        # a chord triangle on the surface: its normal stays close to the surface's
        t = T[T1]
        k = (np.einsum("ij,ij->i", sf.normal(m.C[t]), N[t]) * sg > (C45 if wide else C24)) | SL[t]
        # and a chord spans a small angle: a wide flat face touching the surface at its corners is not part of it
        q = sf.normal(X[t].reshape(-1, 3)).reshape(-1, 3, 3)
        k &= (
            np.minimum(
                np.minimum(np.einsum("ij,ij->i", q[:, 0], q[:, 1]), np.einsum("ij,ij->i", q[:, 1], q[:, 2])),
                np.einsum("ij,ij->i", q[:, 2], q[:, 0]),
            )
            > (C75 if wide else SMOOTH)
        )
        on[T1] = k
        return on

    def grow(sf, seed, tol, wide=False):
        """The surface's triangles connected to the seed, measuring only the neighbourhood it grows into."""
        sg = 1 if float(sf.normal(m.C[seed : seed + 1])[0] @ N[seed]) > 0 else -1
        val = np.zeros(n, np.int8)
        out = np.zeros(n, bool)
        ask = np.array([seed])
        fr = None
        rings = 3
        while True:
            for _ in range(rings):  # a few rings at once: fewer, larger measurements
                z = _ids(np.r_[ask, NB[ask].ravel()], n)
                z = z[(val[z] == 0) & free[z]]
                if len(z) <= len(ask) or len(z) > 3000:
                    break
                ask = z
            ask = ask[val[ask] == 0]
            val[ask] = np.where(member(sf, ask, tol, sg, wide), 1, 2)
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
                ok &= (np.einsum("ij,ikj->ik", N[fr], N[nn]) > (C75 if wide else SMOOTH)) | SL[nn] | SL[fr][:, None]
                un = (val[nn] == 0) & ok
                if un.any():
                    wait.append(fr[un.any(1)])
                fr = _ids(nn[ok & (val[nn] == 1)], n)
                out[fr] = True
            if not wait:
                return out, sg
            fr = _ids(np.concatenate(wait), n)
            ask = _ids(NB[fr], n)
            ask = ask[(val[ask] == 0) & free[ask]]
            if not len(ask):
                return out, sg

    def closely(sf, seed, ts, minfac):
        """The surface through the seed and its neighbours to the precision of the file, or None."""
        sf = trusted(sf, V[_ids(F[ts], len(V))])
        for _ in range(3):
            if np.abs(sf.dist(V[F[seed]])).max() > 2 * noise:
                return None
            g, _ = grow(sf, seed, 2 * noise)
            if len(_ids(fac[g & ~SL], len(planes))) < minfac:
                return None
            x = V[_ids(F[g], len(V))]
            sf = sf.fit(x)
            if np.abs(sf.dist(x)).max() < noise:
                return snap(sf, x)
        return None

    def settle(sf, seed, minfac, ring=False, sure=False):
        if time.process_time() > enough_time:
            if in_rounds:
                raise _Late
            return None
        # cheap look at the seed's surroundings before testing the whole mesh
        if seed not in near2:
            a = {seed, *m.nb[seed].tolist()}
            b = a | {z for q in a for z in m.nb[q].tolist()}
            b |= {z for q in b for z in m.nb[q].tolist()}
            near2[seed] = np.array(sorted(b))
        if sf.k == "cone" and not 0.012 < sf.h < 1.52:
            return None
        b = near2[seed]
        b = b[free[b]]
        if len(b) < 2:
            return None
        hit = np.abs(sf.dist(V[F[b]].reshape(-1, 3)).reshape(-1, 3)).max(1) < 4 * m.tol
        if hit.sum() < 2 or len(set(fac[b[hit]].tolist())) < min(minfac, 3):
            return None
        try:
            tight = closely(sf, seed, b[hit], minfac)
            if tight:
                sf = tight
            elif in_rounds and not late:
                return None  # what fits exactly comes first; the second round makes allowance for the rest
            for tol in () if tight else (4 * m.tol, m.tol, m.tol):
                g, sg = grow(sf, seed, tol)
                if len(_ids(fac[g & ~SL], len(planes))) < minfac:
                    return None
                x = V[_ids(F[g], len(V))]
                exact = np.abs(sf.dist(x)).max() < 2e-5
                sf = snap(sf if exact else trusted(sf, x), x)
                if exact and tol == m.tol:
                    break
                if (np.abs(sf.dist(x)) < 2 * noise).mean() < 0.3:  # most corners miss it: not the surface behind them
                    return None
            g, sg = grow(sf, seed, m.tol)
            if tight and g.any():  # two surfaces a hair apart: keep to the one the seed is on
                if (np.abs(sf.dist(V[_ids(F[g], len(V))])) < noise).mean() < 0.8:
                    g, sg = grow(sf, seed, 2 * noise)
            if sf.k in ("torus", "sphere") and len(set(fac[g].tolist())) >= 20:  # beyond doubt: its long chords too
                g, sg = grow(sf, seed, m.tol, True)
        except NotConvertible:
            raise
        except Exception:
            return None
        if sf.k == "cone" and not 0.015 < sf.h < 1.5:  # a flat or a cylinder in disguise
            return None
        if sf.k == "torus" and g.any():  # corners of the faces next to it can pull it off: go by those that agree
            x = V[_ids(F[g], len(V))]
            d = np.abs(sf.dist(x))
            if d.max() > noise:
                for share in (0.8, 0.8, 0.65):
                    near = x[d <= max(_quantile(d, share), noise / 4)]
                    if len(near) < 20:
                        break
                    with contextlib.suppress(Exception):
                        new = snap(sf.free_fit(near), near)
                        d2 = np.abs(new.dist(x))
                        if (d2 < noise).mean() >= (d < noise).mean() and np.median(d2) <= np.median(d):
                            sf, d = new, d2
        if g.any():  # corners that fit exactly, beyond the few that any surface of this kind can be put through
            x = V[_ids(F[g], len(V))]
            spare = (np.abs(sf.dist(x)) < noise).sum() - {"cylinder": 5, "sphere": 4, "cone": 6, "torus": 7}[sf.k]
            if sf.a is not None and known(sf.a):
                spare += 2
            elif sf.k != "cylinder" and (spare < 12 or (sf.k == "cone" and sf.h > 1.4)):
                return None
            if spare < (3 if sf.k == "cylinder" else 4 if sf.k == "cone" and known(sf.a) else 5):
                return None
            if sf.k == "torus" and np.abs(sf.dist(x)).max() > noise and abs(sf.r - round(sf.r, 2)) > 1e-6:
                return None  # nearly a ring, some corners off it, no round size: a smooth face that only resembles one
            if sf.k in ("cylinder", "cone"):  # and seen from more sides than the three that any circle goes through
                u = perp(sf.a)
                d = x - sf.p
                an = np.round(np.arctan2(d @ cross(sf.a, u), d @ u) / 2e-4).astype(int)
                fits = np.abs(sf.dist(x)) < noise
                sides = len(set(an[fits].tolist()))
                meant = known(sf.a, True) or (sf.k == "cylinder" and abs(sf.r - round(sf.r, 2)) < 1e-6)
                if sides < 4 or ((sides < 7 or not meant) and not fits.all()):
                    return None
        if not g.any() or np.median(np.abs(sf.dist(V[_ids(F[g], len(V))]))) > noise:  # close is not enough: the file is more exact
            return None
        part = np.bincount(fac[g], weights=m.A[g], minlength=len(planes)) < 0.5 * whole
        g &= ~part[fac]  # a flat face is on the surface as a whole or not at all
        if not g[seed]:
            return None
        fs = set(fac[g & ~m.sliver].tolist())
        if len(fs) < minfac:
            return None
        if not sure and sf.k in ("cylinder", "cone") and not honest(sf, g, fs):
            return None
        if sf.k == "torus" and sf.r > sf.R and not known(sf.a):  # real, but rare: only about an axis seen elsewhere
            return None
        if sf.k in ("torus", "sphere") and not even(sf, g, fs):
            return None
        if sf.k == "torus" and sf.R > 3 * sf.r:  # a piece of a huge ring that a cylinder explains as well
            x = V[_ids(F[g], len(V))]
            _, e, _ = sf._t(x.mean(0)[None])
            with contextlib.suppress(Exception):
                if np.abs(Cylinder(sf.p + sf.R * e[0], cross(sf.a, e[0]), sf.r).fit(x).dist(x)).max() < 3 * m.tol:
                    return None
        if sf.k == "torus" and (np.abs(N[g] @ sf.a) > 1 - 1e-6).any() and abs(sf.r - round(sf.r, 2)) > 1e-6:
            z, _, rho = sf._t(V[_ids(F[g], len(V))])  # a flat between two alike roundings: some ring fits those four
            if (np.diff(np.sort(np.arctan2(z, rho - sf.R))) > 5e-3).sum() < 4:  # circles, and means nothing
                return None
        if ring:  # sphere/torus must curve both ways: some vertex lies strictly inside the region
            cnt = np.bincount(F[g].ravel(), minlength=len(V))
            tot = TOT
            if not ((cnt == tot) & (cnt > 0)).any():
                return None
            if sf.k == "torus":  # three rings of facets at least: two flat-sided rings always fit some torus
                z, _, rho = sf._t(V[_ids(F[g], len(V))])
                an = np.sort(np.arctan2(z, rho - sf.R))
                if (np.diff(an) > 5e-3).sum() < 3:
                    return None
                u = perp(sf.a)
                d = V[_ids(F[g], len(V))] - sf.p
                an = np.sort(np.arctan2(d @ cross(sf.a, u), d @ u))  # and three cross-sections: two always fit one
                if (np.diff(an) > 2e-3).sum() < 2:
                    return None
        return sf, g, sg

    def trusted(sf, x):
        """The best fit to the corners x that agree with each other: some may sit a little off, most are exact."""
        sf = sf.fit(x)
        for k, share in enumerate((0.65, 0.65, 0.5, 0.5, 0.5, 0.0, 0.0)):
            d = np.abs(sf.dist(x))
            if d.max() < noise or (k > 1 and _quantile(d, 0.3) > (30 if k == 2 else 5) * noise):
                break  # exact, or not closing in on anything
            near = x[d <= max(_quantile(d, share) if share else 0.0, noise)]
            if len(near) < 6:
                break
            sf = sf.fit(near)
        return sf

    count = np.bincount(fac, minlength=len(planes))
    flats = np.array([planes[f][1] for f in np.where((count >= 3) | (whole > 0.01 * whole.sum()))[0]]).reshape(-1, 3)

    def known(a, also=False):
        """Whether the direction a is seen elsewhere: a main direction of the part or the axis of a cylinder
        (also=True: or the direction of any flat of several triangles)."""
        if also and len(flats) and np.abs(flats @ a).max() > 1 - 1e-8:
            return True
        return any(abs(a @ d) > 1 - 1e-6 for d in dirs) or any(
            q.k == "cylinder" and abs(a @ q.a) > 1 - 1e-6 for q in surf
        )

    def even(sf, g, fs):
        # facets of a doubly curved surface all turn through a similar angle; a tall strip next to them does not
        W = []
        for f in fs:
            t = facet(f)
            q = sf.normal(V[np.unique(F[t[g[t]]])])
            W.append(math.acos(min(1.0, float((q @ q.T).min()))))
        W = np.array(W)
        if len(fs) >= 40:
            return True
        return W.max() < 2.6 * np.median(W) + 1e-3

    def honest(sf, g, fs):
        # strips of one export step are about equally wide; a flat side with two corners is not a cylinder
        u = perp(sf.a)
        w = cross(sf.a, u)
        W = []
        for f in fs:
            t = facet(f)
            d = V[np.unique(F[t[g[t]]])] - sf.p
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
                        nxt = [math.acos(np.clip(N[t2] @ N[q2], -1, 1)) for f3, t2, q2, a2, b2 in fedge[f2] if f3 != f]
                        if not any(1e-3 < z < 0.6 and abs(B - (step + z) / 2) < 0.12 * B for z in nxt):
                            return False
        return True

    dirs = [np.eye(3)[i] for i in range(3)]
    big = collections.Counter()
    for i in range(n):
        big[fac[i]] += m.A[i]
    for f, _ in big.most_common(12):
        dirs.append(planes[f][1])

    def about(p, a, r, x, sf):
        """The cylinder of direction a and radius r through the corners x that lie on sf."""
        x = x[np.abs(sf.dist(x)) <= max(noise, _quantile(np.abs(sf.dist(x)), 0.65))]
        u = perp(a)
        v = cross(a, u)
        q, c = np.c_[x @ u, x @ v], np.array([p @ u, p @ v])
        for _ in range(6):
            d = q - c
            L = np.maximum(np.linalg.norm(d, axis=1), 1e-12)
            c = c + np.linalg.lstsq(d / L[:, None], L - r, rcond=None)[0]
        return Cylinder(c[0] * u + c[1] * v + a * (p @ a), a, r)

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
            else:
                a = np.where(np.abs(sf.a) < 1e-4, 0.0, sf.a)
                if sf.k == "cylinder" and (a != sf.a).any():
                    cand = about(sf.p, unit(a), sf.r, x, sf)
            if _quantile(np.abs(cand.dist(x)), 0.65) > max(noise, _quantile(np.abs(sf.dist(x)), 0.65)):
                cand = sf
        if hasattr(cand, "r"):
            r = cand.r
            was = _quantile(np.abs(cand.dist(x)), 0.65)
            for k in (1, 2, 3):
                if abs(round(r, k) - r) < 6e-4:
                    old = cand
                    if cand.k == "cylinder":
                        cand = about(cand.p, cand.a, round(r, k), x, cand)
                    else:
                        cand.r = round(r, k)
                    if _quantile(np.abs(cand.dist(x)), 0.65) > max(noise, was):
                        cand = old
                        cand.r = r
                    break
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

    def cylinders(ok, act, done=None, patience=np.inf):
        """All cylinders, those with the longest strips first; stops after `patience` misses in a row."""
        tried, misses = set(), 0
        skip = np.zeros(n, bool)
        for L, t, q, a, b in folds:
            key = (min(fac[t], fac[q]), max(fac[t], fac[q]))
            if (
                not free[t]
                or not free[q]
                or key in tried
                or (skip[t] and skip[q])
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
                misses = 0
            else:
                skip[around(t)] = True
                misses += 1
                if misses > patience:
                    return

    def known_axes(axes, ends=None):
        """Every axis of rotation in sight: those given, and the circles where flat facets meet curved ones. With `ends`:
        only the circles round flats of several triangles, which go there with their middle and radius."""
        axes = list(axes)
        for f in {int(fac[q]) for _, t, q, _, _ in folds for q in (t, q)} | set(fac[np.unique(m.nb[free])].tolist()):
            g = facet(f)
            if ends is not None and len(g) < 4:
                continue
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
                    if ends is not None:
                        ends.append((ce[0] * u + ce[1] * w + (P[0] @ d) * d, d, r))
        uniq = {}
        votes = collections.Counter()
        for p, a in axes:
            a = a * (1 if a[np.argmax(np.abs(a))] > 0 else -1)
            p = p - (p @ a) * a
            k = tuple(np.round(np.r_[p, a], 2))
            uniq.setdefault(k, (p, a))
            votes[k] += 1
        # the most trusted first: along a main direction of the part, then the most often seen
        main = {k: any(abs(a @ d) > 1 - 1e-6 for d in dirs) for k, (_, a) in uniq.items()}
        return [uniq[k] for k in sorted(uniq, key=lambda k: (not main[k], -votes[k]))]

    # 0 walls along a free outline, and what runs along them: pieces of those pass for all kinds of simpler things
    for T, path in swept.outlines(m, free, dirs, 1.5e-3, 3 * noise):
        if not free[T].all():
            continue
        may, new, wall = free.copy(), [], []
        for way in ("along", "rims") if path.closed else ("rims", "along"):
            if way == "rims":
                got = new = swept.rims(m, may, T, path, 1.5e-3, [])
            else:
                got = wall = swept.along(m, may, T, path, 1.5e-3, first=True)
            for T2, _, _ in got:
                may[T2] = False
        if sum(m.A[np.intersect1d(T, T2)].sum() for T2, _, _ in wall) < 0.9 * m.A[T].sum():
            continue
        for T2, sf, side in new + wall:
            reg[T2] = len(surf)
            free[T2] = False
            surf.append(sf)
            sgn.append(side)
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
    if left:  # the bends of pipes, from the straight parts and flat ends next to them
        ends = []
        known_axes([], ends)
        many = collections.Counter(tuple(np.round(np.r_[c, np.abs(a), r], 2)) for c, a, r in ends)
        # the four corners of any long flat are on a circle too
        ends = [e for e in ends if many[tuple(np.round(np.r_[e[0], np.abs(e[1]), e[2]], 2))] >= 5]
        size = np.linalg.norm(V[F] - V[np.roll(F, 1, 1)], axis=2)
        far = np.zeros(n, bool)

        def straight(res):
            sf, g, _ = res
            far[g] = True
            z, k = np.unique(((V[np.unique(F[g])] - sf.p) @ sf.a).round(3), return_counts=True)
            z = z[k >= 5]  # a whole row of corners: single ones lie further on
            ends.extend((sf.p + e * sf.a, sf.a, sf.r) for e in (z[:1].tolist() + z[-1:].tolist()))

        cylinders(~dbl[F].all(1) | (size.max(1) > 4 * size.min(1)), straight, far, 100)
        one = {tuple(np.round(np.r_[c, np.abs(a), r], 2)): (c, a, r) for c, a, r in ends}
        for sf in _bends(list(one.values()), m.tol, m.diag)[:200]:
            on = free & (np.abs(sf.dist(V)) < m.tol)[F].all(1)
            while on.sum() >= 8:
                t = int(np.flatnonzero(on)[np.argmax(m.A[on])])
                res = settle(sf, t, 5, True)
                if res:
                    take(res)
                on[t] = False
                on[around(t)] = False
                on &= free
        left = [(v, ts) for v, ts in left if free[ts].all()]
    if left:
        plain = ~dbl[F].any(1)
        seen = np.zeros(n, bool)

        def note(res):
            if not seen[res[1]].all():
                axes.append((res[0].p, res[0].a))
                seen[res[1]] = True

        cylinders(plain, note, seen)
        axes = known_axes(axes)
    dead = set()
    AP = np.array([p for p, _ in axes]).reshape(-1, 3)
    AA = np.array([a for _, a in axes]).reshape(-1, 3)
    look = facing(AP, AA)
    for v, ts in left:
        if not free[ts].all() or v in dead or not len(axes):
            continue
        x = V[np.unique(F[ts])]
        best = None
        tries = 0
        # the vertex normal of a surface of revolution meets its axis
        vn = unit(N[ts].sum(0))
        some_ax = look(V[v], vn, 0.06 + 0.3 * np.linalg.norm(x - V[v], axis=1).max())
        P1, A1 = AP[some_ax], AA[some_ax]
        D = x[None] - P1[:, None]
        Z = np.einsum("kij,kj->ki", D, A1)
        RH = np.linalg.norm(D - Z[..., None] * A1[:, None], axis=2)
        off = np.abs(np.einsum("ij,ij->i", np.cross(A1, vn), V[v] - P1)) / np.maximum(
            np.linalg.norm(np.cross(A1, vn), axis=1), 1e-9
        )
        for i in np.where(off < 0.05 * np.maximum(RH.mean(1), 0.2))[0][:80]:
            p, a = P1[i], A1[i]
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
            dead |= set(F[ts].ravel().tolist()) | set(F[around(int(ts[0]))].ravel().tolist())

    def gentle_now():
        out = np.zeros(n, bool)
        for _, t, q, _, _ in folds:
            if free[t] and free[q]:
                out[t] = out[q] = True
        return out

    def rounds():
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
                failed[around(int(t))] = True

        # 4 cones, tori and cylinders whose strips are uneven: turned about an axis that is already known
        def enough(res):
            """Any three flats that meet in a point touch some cone: without a direction seen elsewhere, ask for more."""
            seen = any(abs(res[0].a @ d) > 1 - 1e-6 for d in ud)
            k = len(set(fac[res[1] & ~m.sliver].tolist()))
            if k == 3 and seen:  # enough when all eight corners fit exactly
                x, c = V[np.unique(F[res[1]])], res[0]
                if len(x) < 8 or np.abs(c.dist(x)).max() > noise:
                    return False  # and a reason to be there: a round angle, or a hole or pin on the same axis
                half = math.degrees(c.h) * 2 if c.k == "cone" else 0.0
                return abs(half - round(half)) < 2e-3 or any(
                    q.a is not None
                    and abs(q.a @ c.a) > 1 - 1e-6
                    and np.linalg.norm(np.cross(q.p - c.p, c.a)) < 1e-3
                    for q in surf
                )
            return k >= (4 if seen else 7)

        todo = gentle_now()
        if todo.any():
            ax = known_axes([(q.p, q.a) for q in surf if q.a is not None])
            AP = np.array([p for p, _ in ax]).reshape(-1, 3)
            AA = np.array([a for _, a in ax]).reshape(-1, 3)
            look = facing(AP, AA)
            for t in np.argsort(-m.A):
                if not len(ax) or not todo[t] or not free[t] or m.sliver[t]:
                    continue
                g = {int(t)}
                for _ in range(2):
                    g |= {int(z) for q in g for z in m.nb[q] if free[z] and N[z] @ N[q] > SMOOTH}
                x = V[np.unique(F[list(g)])]
                if len(x) < 5:
                    continue
                q = look(m.C[t], N[t], 0.16)
                P1, A1 = AP[q], AA[q]
                c = np.cross(A1, N[t])  # a surface turned about an axis faces that axis
                d = m.C[t] - P1
                miss = np.abs(np.einsum("ij,ij->i", c, d)) / np.maximum(np.linalg.norm(c, axis=1), 1e-9)
                rho = np.linalg.norm(d - np.einsum("ij,ij->i", d, A1)[:, None] * A1, axis=1)
                q = miss < 0.15 * np.maximum(rho, 0.2)
                P1, A1 = P1[q], A1[q]
                if not len(P1):
                    todo[t] = False
                    continue
                D = x[None] - P1[:, None]
                Z = np.einsum("kij,kj->ki", D, A1)
                RH = np.linalg.norm(D - Z[..., None] * A1[:, None], axis=2)
                q = np.stack([RH, Z], 2)
                mid = q.mean(1)
                q = q - mid[:, None]
                xx, yy, xy = (q[:, :, 0] ** 2).sum(1), (q[:, :, 1] ** 2).sum(1), (q[:, :, 0] * q[:, :, 1]).sum(1)
                an = np.arctan2(2 * xy, xx - yy) / 2
                along = np.stack([np.cos(an), np.sin(an)], 1)  # the straight line that fits each profile best
                off = np.abs(q[:, :, 1] * along[:, :1] - q[:, :, 0] * along[:, 1:]).max(1)
                best = None
                for i in np.argsort(off)[:3]:
                    dr, dz = along[i]
                    if off[i] > m.tol or abs(dz) < 1e-3:
                        break
                    if abs(dr) < 1e-5:
                        cd = Cylinder(P1[i], A1[i], RH[i].mean())
                    else:
                        k = dr / dz
                        cd = Cone(P1[i] + A1[i] * (mid[i, 1] - mid[i, 0] / k), A1[i] * np.sign(k), math.atan(abs(k)))
                    res = settle(cd, int(t), 3, False, True)
                    if res and enough(res) and (best is None or res[1].sum() > best[1].sum()):
                        best = res
                if best is None and len(x) >= 7:  # a round profile: the best circle through it, for every axis at once
                    bb = (q * q).sum(2)
                    xb, yb = (q[:, :, 0] * bb).sum(1) / 2, (q[:, :, 1] * bb).sum(1) / 2
                    det = np.maximum(xx * yy - xy * xy, 1e-18)
                    ce = np.stack([(yy * xb - xy * yb) / det, (xx * yb - xy * xb) / det], 1)
                    rr = np.sqrt(bb.mean(1) + (ce * ce).sum(1))
                    miss = np.abs(np.linalg.norm(q - ce[:, None], axis=2) - rr[:, None]).max(1)
                    for i in np.where(miss < 2 * m.tol)[0][:4]:
                        ce, r = circ2(np.c_[RH[i], Z[i]])
                        if (
                            0.05 < r < m.diag
                            and ce[0] > 1e-3
                            and np.abs(np.hypot(RH[i] - ce[0], Z[i] - ce[1]) - r).max() < m.tol / 2
                        ):
                            best = settle(Torus(P1[i] + A1[i] * ce[1], A1[i], ce[0], r), int(t), 5, True)
                            if best:
                                break
                if best:
                    take(best)
                else:
                    todo[around(int(t))] = False
        if late:
            return
        # 5 other cones: three neighbouring strips give the axis, their planes meet in the apex
        fn = collections.defaultdict(set)
        for _, t, q, _, _ in folds:
            fn[fac[t]].add((fac[q], t, q))
            fn[fac[q]].add((fac[t], q, t))
        tried = set()
        skip = np.zeros(n, bool)
        for L, t, q, _, _ in folds:
            if not free[t] or not free[q] or (fac[t], fac[q]) in tried or (skip[t] and skip[q]):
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
                if not res:
                    continue
                if enough(res):
                    take(res)
                    break
            else:
                skip[around(t)] = True

    tol, in_rounds = m.tol, True
    try:
        rounds()
        if gentle_now().any():  # again for what is left, now allowing for corners the CAD program placed a little off
            m.tol, late = max(2.5e-3, 1e-5 * m.diag), True
            rounds()
    except _Late:
        pass  # what is left can still become smooth patches
    m.tol, late = tol, False
    # 6 where two faces meet, CAD programs place the corners a few thousandths of a millimetre off: a leftover next to
    # a surface, touching it with every corner to within that, belongs to it. The same for slivers of one flat face.
    loose = max(5e-3, 2e-5 * m.diag)

    def spans(sf, T):
        """How far each triangle reaches round the surface, as an angle."""
        q = sf.normal(X[T].reshape(-1, 3)).reshape(-1, 3, 3)
        return np.arccos(np.clip(np.min([np.einsum("ij,ij->i", q[:, i], q[:, i - 1]) for i in range(3)], 0), -1, 1))

    # first the side of a pipe bent in one plane: one strip, entirely flat, from each round face to the next
    count = np.bincount(fac[free], minlength=len(planes))
    for f in np.where(count > 2)[0]:
        T = facet(f)
        near = [int(r) for r in np.unique(reg[NB[T]]) if r >= 0 and surf[r].k != "free"]
        if len(near) < 2 or not free[T].all():
            continue
        share = np.full(len(T), -1)
        for r in near:
            sf = surf[r]
            on = (np.abs(sf.dist(X[T].reshape(-1, 3))).reshape(-1, 3).max(1) < m.tol) & (share < 0)
            on &= np.einsum("ij,ij->i", sf.normal(m.C[T]), N[T]) * sgn[r] > C24
            if on.any():  # no wider than the other strips there: a wide one is a real flat
                share[on] = np.where(spans(sf, T[on]) < 1.6 * np.median(spans(sf, np.where(reg == r)[0])), r, -1)
        if (share >= 0).all() and len(set(share.tolist())) > 1:
            reg[T] = share
            free[T] = False
    todo = gentle_now()
    while todo.any():
        got = 0
        for f in set(fac[todo & free].tolist()):
            T = facet(f)[free[facet(f)]]
            x = V[F[T]]
            near = {int(z) for z in reg[NB[T]].ravel() if z >= 0}
            for r in near:
                if m.A[T].sum() > m.A[reg == r].sum():  # a flat end, with all its corners on the rounding about it
                    continue
                sf = surf[r]
                d = np.abs(sf.dist(x.reshape(-1, 3))).reshape(-1, 3)
                q = sf.normal(x.reshape(-1, 3)).reshape(-1, 3, 3)
                turn = np.min([np.einsum("ij,ij->i", q[:, i], q[:, (i + 1) % 3]) for i in range(3)], 0)
                fits = (np.einsum("ij,ij->i", sf.normal(m.C[T]), N[T]) * sgn[r] >= C24) & (turn >= SMOOTH)
                if not fits.all() or d.max() > loose and (d.max() > 2 * loose or (np.sort(d, 1)[:, 1] > m.tol).any()):
                    continue
                reg[T] = r
                free[T] = False
                got += 1
                break
        if not got:
            break
    near = math.cos(math.radians(1))
    size = np.bincount(fac, weights=m.A, minlength=len(planes))
    todo = gentle_now()
    for f in sorted(set(fac[todo & free].tolist()), key=lambda f: size[f]):
        T = np.where((fac == f) & free)[0]
        x = V[F[T]].reshape(-1, 3)
        for g in sorted({int(fac[z]) for z in NB[T].ravel() if free[z] and fac[z] != f}, key=lambda g: -size[g]):
            o, nn = planes[g]
            if size[g] > size[f] and (N[T] @ nn > near).all() and np.abs((x - o) @ nn).max() < loose:
                fac[T] = g
                size[g] += size[f]
                break
    of.clear()
    # 7 smooth faces of no simple kind
    if gentle_now().any():
        size = np.bincount(fac[free], weights=m.A[free], minlength=len(planes))

        def runs(mask):
            """Connected areas of gently folding flats."""
            c30 = math.cos(math.radians(30))
            return [
                T
                for T in patches._pieces(
                    np.where(mask)[0], NB, lambda t, i: fac[t] == fac[NB[t, i]] or N[t] @ N[NB[t, i]] > c30
                )
                if len(set(fac[T].tolist())) >= 4
            ]

        # A part designed in facets: most of it lies in flats of three triangles and more, whose folds run in several
        # directions. The triangles of a smooth face lie in one plane by twos, or in strips with their folds side by side;
        # where a coarse mesh has larger flats of it, they meet at a few degrees, not at the angles somebody draws.
        many = np.bincount(fac[free & ~SL], minlength=len(planes)) >= 3
        lines = collections.defaultdict(list)
        for _, t, q, a, b in folds:
            if free[t] and free[q] and N[t] @ N[q] > math.cos(math.radians(30)):
                for f in {int(fac[t]), int(fac[q])}:
                    if many[f]:
                        lines[f].append(unit(V[b] - V[a]))
        sided = [f for f, d in lines.items() if np.abs(np.array(d) @ d[0]).min() < math.cos(math.radians(20))]
        drawn = [T for T in runs(free) if m.A[T[np.isin(fac[T], sided)]].sum() > 0.5 * m.A[T].sum()]
        run, steep, area = np.full(n, -1), 0.0, 0.0
        for i, T in enumerate(drawn):
            run[T] = i
        turns = collections.defaultdict(list)
        for _, t, q, _, _ in folds:
            if run[t] >= 0 and run[t] == run[q] and fac[t] != fac[q]:
                turns[int(run[t])].append(float(N[t] @ N[q]))
        for i, T in enumerate(drawn):
            area += m.A[T].sum()
            steep += m.A[T].sum() * (np.median(turns[i] or [1.0]) < math.cos(math.radians(9)))
        for T in drawn if steep > 0.5 * area else ():
            for f in np.unique(fac[T]).tolist():
                g = T[fac[T] == f]
                reg[g] = len(surf)
                free[g] = False
                surf.append(("plane", *planes[f]))
                sgn.append(1)

        # first lofted faces, exactly; only where the mesh is coarse, elsewhere a smooth patch is as good
        rough = [T for T in runs(free) if _coarse(m, T) > 0.03]
        if rough:
            may = np.zeros(n, bool)
            may[np.concatenate(rough)] = True
            count = np.bincount(reg[reg >= 0], minlength=len(surf))
            may |= (reg >= 0) & (np.r_[count, 0][reg] <= 8)  # or taken for a scrap of something simpler
            for k in np.where(count > 8)[0]:  # on a fine mesh: a small round spot with a lofted face all about it
                T = np.where(reg == k)[0]
                q = NB[T][reg[NB[T]] != k]
                if getattr(surf[k], "k", "") in ("cylinder", "cone") and may[q].mean() > 0.6 and m.A[T].sum() < 0.02 * m.A.sum():
                    may[T] = True
            limit = time.process_time() + 0.5 * (stop - time.process_time())
            goal = max(1e-5, 1.2e-7 * float(np.abs(V).max()))

            def left():
                return time.process_time() < limit

            found = ruled.walls(m, may | free, dirs, goal, left)
            paths = [(T, swept.Path.bezier(sf.wall, sf.along)) for T, sf, _ in found]
            weak = free | may
            for T, _ in paths:
                weak[T] = False
            for k, sf in enumerate(surf):  # a few corners of a wall that bends are on some cylinder too
                T = np.where(reg == k)[0]
                if getattr(sf, "k", "") == "cylinder" and len(T) and abs(sf.r - round(sf.r, 2)) > 1e-6:
                    x = (V[np.unique(F[T])] @ ruled.across(sf.a)).round(2)
                    weak[T] |= len(np.unique(x, axis=0)) <= 6
            for T, path in swept.outlines(m, weak, dirs, 1.5e-3):
                if left() and weak[T].all():
                    new = swept.along(m, weak, T, path, 1.5e-3)
                    found += new
                    for T2, _, _ in new:
                        weak[T2] = False
                    if new:
                        paths.append((T, path))
            if paths:  # and the roundings along them, also where something simpler passes close by
                for k, sf in enumerate(surf):
                    T = np.where((reg == k) & ~weak)[0]
                    if len(T) and hasattr(sf, "dist"):
                        ids, ix = np.unique(F[T], return_inverse=True)
                        weak[T[(np.abs(sf.dist(V[ids])) > 3 * noise)[ix.reshape(-1, 3)].any(1)]] = True
                for T, _, _ in found:
                    may[T] = weak[T] = False
                strips = [np.where(reg == k)[0] for k, q in enumerate(surf) if getattr(q, "k", "") == "cylinder"]
                for T, path in paths:
                    for new in swept.rims(m, weak, T, path, 1.5e-3, [q for q in strips if len(q)]):
                        found.append(new)
                        may[new[0]] = weak[new[0]] = False
            for T, sf, side in found + ruled.find(m, may, goal, left):
                reg[T] = len(surf)
                free[T] = False
                surf.append(sf)
                sgn.append(side)
            exact = [k for k, q in enumerate(surf) if getattr(q, "k", "") == "free" and q.exact]
            for k in sorted(exact, key=lambda k: -m.A[reg == k].sum()):  # small faces that lie on a big one altogether
                T = np.where(reg == k)[0]
                for j in np.unique(reg[NB[T]]) if len(T) else ():
                    q, s = np.where(reg == j)[0], surf[j] if j >= 0 else None
                    if j == k or getattr(s, "k", "") not in ("cylinder", "cone", "free"):
                        continue
                    if m.A[q].sum() > 0.2 * m.A[T].sum() or surf[k].dist(V[np.unique(F[q])]).max() > 5 * goal:
                        continue
                    if ((surf[k].normal(m.C[q]) * N[q]).sum(1) * sgn[k] > 0.9).all():
                        reg[q] = k
        for _ in range(5):  # again without what is done: next to tiny triangles, a large one first looks like a flat
            got = 0
            for T in runs(free):
                fs = np.unique(fac[T])
                md = np.median(size[fs])  # a real flat among the strips stays one
                count = np.bincount(fac[T], minlength=len(planes))[fs]
                big = fs[(size[fs] > 8 * md) & ((count > 1) | (size[fs] > 40 * md))]
                rest = np.zeros(n, bool)
                rest[T] = True
                rest &= ~np.isin(fac, big)
                for T2 in runs(rest):
                    row = ruled.strip(m, T2)
                    for T3, sf, side in [(T2, *row)] if row else patches.joined(
                        m, T2, max(2e-3, 2 * m.tol), loose * 2, lambda: time.process_time() < stop
                    ):
                        reg[T3] = len(surf)
                        free[T3] = False
                        surf.append(sf)
                        sgn.append(side)
                        got += 1
            if not got or time.process_time() > stop:
                break
        for k, s in enumerate(surf):
            if getattr(s, "k", "") == "free" and not s.exact:
                got = ruled.strip(m, np.where(reg == k)[0])
                if got:
                    surf[k], sgn[k] = got
    # what is left: planar facets. A run of them that keeps folding gently is free-form; two or three are flats.
    up = {}

    def top(f):
        while up.setdefault(f, f) != f:
            up[f] = up[up[f]]  # shorter for the next one
            f = up[f]
        return f

    for _, t, q, _, _ in folds:
        if free[t] and free[q] and N[t] @ N[q] > math.cos(math.radians(20)):
            up[top(fac[t])] = top(fac[q])
    size = collections.Counter(top(f) for f in list(up))
    gentle = {f for f in up if size[top(f)] >= 5}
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
