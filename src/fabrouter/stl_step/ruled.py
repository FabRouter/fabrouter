"""Lofted faces: straight lines between two smooth curves, S(u, v) = (1 - v) A(u) + v B(u).

CAD programs make them for lofts and tapered blades. The corners of the mesh lie on the true surface, and a few dozen of
them settle its curves completely, even where the triangles in between cut across by a millimetre: a right answer passes
through far more corners than it has freedom for, a wrong one does not."""

from __future__ import annotations

import functools
import heapq
import itertools
import math

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra
from scipy.spatial import cKDTree

from fabrouter.stl_step.patches import Free, _flatten, _pieces

TOP = 6  # highest degree of the two curves: with more freedom, two neighbouring faces can pass for one


@functools.lru_cache(None)
def _ways(n):
    return np.array([math.comb(n, k) for k in range(n + 1)], float)[:, None]


def _bern(t, n, d=0):
    """The n + 1 Bernstein polynomials (or their derivatives) at t, one per column."""
    out = np.empty((n + 1, len(t)))
    if d:
        b = _bern(t, n - 1).T
        out[0], out[1:] = 0.0, b
        out[:-1] -= b
        out *= n
        return out.T
    out[0] = 1.0
    for k in range(1, n + 1):
        np.multiply(out[k - 1], t, out[k])
    s = p = 1 - t
    for k in range(n - 1, -1, -1):
        out[k] *= p
        p = p * s
    out *= _ways(n)
    return out.T


@functools.lru_cache(None)
def _powers(n):
    """Control points of a curve to its coefficients in powers of (t - 1/2): one table then gives point and slopes."""
    x = np.cos(np.pi * (np.arange(n + 1) + 0.5) / (n + 1)) / 2
    return np.linalg.solve(np.vander(x, n + 1, increasing=True), _bern(x + 0.5, n))


def _raise(C):
    """The same curve with one more control point."""
    n = len(C)
    k = np.arange(n + 1)[:, None] / n
    z = np.zeros((1, 3))
    return np.r_[C, z] * (1 - k) + np.r_[z, C] * k


def _foot(A, B, X, u, v, steps=12):
    """The points of the surface closest to X: (u, v, normal, signed distance)."""
    n = len(A) - 1
    for _ in range(steps):
        b, d, w = _bern(u, n), _bern(u, n, 1), v[:, None]
        a, c = b @ A, b @ B
        r = X - a * (1 - w) - c * w
        su, sv = (d @ A) * (1 - w) + (d @ B) * w, c - a
        e, f, g = (su * su).sum(1), (su * sv).sum(1), (sv * sv).sum(1)
        p, q = (r * su).sum(1), (r * sv).sum(1)
        det = np.maximum(e * g - f * f, 1e-12 * e * g + 1e-30)
        du, dv = np.clip((g * p - f * q) / det, -0.2, 0.2), np.clip((e * q - f * p) / det, -0.3, 0.3)
        u, v = np.clip(u + du, -0.3, 1.3), np.clip(v + dv, -2.0, 3.0)
        if max(np.abs(du).max(), np.abs(dv).max()) < 1e-12:
            break
    m = np.cross(su, sv)
    m /= np.maximum(np.linalg.norm(m, axis=1), 1e-15)[:, None]
    b, w = _bern(u, n), v[:, None]
    r = X - (b @ A) * (1 - w) - (b @ B) * w
    off, side = np.linalg.norm(r, axis=1), (r * m).sum(1)
    return u, v, m, np.where(off > 2 * np.abs(side) + 1e-6, off, side)  # beyond the end of the surface: all of it


def _slopes(n, u, v, N):
    b = _bern(u, n)
    return np.concatenate(
        [((b * w[:, None])[:, :, None] * N[:, None, :]).reshape(len(u), -1) for w in (1 - v, v)], axis=1
    )


def _stepper(J, r):
    """The smallest step x with J x = r, for a damping: J' (J J' + damping)^-1 r. Taken from J itself: J J' has no inverse
    here (many descriptions fit), and with next to no damping its answer is rounding, another one on every processor."""
    U, s, W = np.linalg.svd(J, full_matrices=False)
    c, k = U.T @ r, (s @ s) / len(J)
    return lambda lam: (c * s / (s * s + lam * k + 1e-300)) @ W


def _solve(A, B, X, u, v, steps, goal):
    """Move the control points until the surface passes through X (as little as possible: many descriptions fit)."""
    n, lam, slow = len(A) - 1, 1e-4, 0
    u, v, N, r = _foot(A, B, X, u, v)
    for _ in range(steps):
        step = _stepper(_slopes(n, u, v, N), r)
        for _ in range(12):
            st = step(lam).reshape(2, n + 1, 3)
            new = _foot(A + st[0], B + st[1], X, u, v)
            if new[3] @ new[3] < r @ r:
                break
            lam = max(lam * 6, 1e-14)
        else:
            break
        slow = slow + 1 if new[3] @ new[3] > 0.98 * (r @ r) else 0
        A, B, (u, v, N, r), lam = A + st[0], B + st[1], new, max(lam / 6, 1e-16)
        if slow > 4 or np.abs(r).max() < goal / 4:
            break
    return A, B, u, v, N, r


def _starts(X, uv, n=3, turns=24):
    """First guesses: the straight lines run in one direction of the unrolled face."""
    out = []
    for th in np.arange(turns) * math.pi / turns:
        c, s = math.cos(th), math.sin(th)
        p = uv @ np.array([[c, s], [-s, c]])
        lo, hi = p.min(0), p.max(0)
        pad = 0.03 * (hi - lo) + 1e-9
        u, v = ((p - lo + pad) / (hi - lo + 2 * pad)).T
        b = _bern(u, n)
        M = np.c_[b * (1 - v)[:, None], b * v[:, None]]
        C = np.linalg.solve(M.T @ M + 1e-6 * np.eye(2 * n + 2), M.T @ X)
        r = _foot(C[: n + 1], C[n + 1 :], X, u, v)[3]
        out.append((float(r @ r), C[: n + 1], C[n + 1 :], u, v))
    return sorted(out, key=lambda z: z[0])


def _fit(X, uv, goal, left, tries=4):
    """(A, B, u, v, corners to spare) of a surface through all the corners X to within `goal`, the simplest one that any
    of the first guesses leads to; or None."""
    best, top = None, TOP
    if np.linalg.svd(X - X.mean(0), compute_uv=False)[2] < 0.01:
        return None  # flat
    try:
        for _, A, B, u, v in _starts(X, uv)[:tries]:
            for n in range(len(A) - 1, top + 1):
                if not left():
                    return best
                if n > len(A) - 1:
                    A, B = _raise(A), _raise(B)
                A, B, u, v, N, r = _solve(A, B, X, u, v, 30 if n < TOP else 60, goal)
                off = np.abs(r).max()
                if off < goal:
                    s = np.linalg.svd(_slopes(n, u, v, N), compute_uv=False)
                    spare = len(X) - int((s > 1e-5 * s[0]).sum())
                    if spare >= 14:
                        best, top = (A, B, u, v, spare), n - 1
                    break
                if off > {3: 4e-4, 4: 2.5e-4, 5: 2e-5}.get(n, 0) * np.ptp(X, axis=0).max():
                    break
    except np.linalg.LinAlgError:
        pass
    return best


class Ruled(Free):
    """The surface over its corners' range and a little more, u and v from 0 to 1."""

    exact = True

    def __init__(s, A, B, u, v, F):
        n = len(A) - 1
        lo, hi = np.array([u.min(), v.min()]), np.array([u.max(), v.max()])
        pad = 0.01 * (hi - lo)
        lo, hi = lo - pad, hi + pad
        t = (1 - np.cos(np.pi * (np.arange(n + 1) + 0.5) / (n + 1))) / 2
        b = _bern(lo[0] + t * (hi[0] - lo[0]), n)
        a, c = b @ A, b @ B
        back = np.linalg.inv(_bern(t, n))
        s.A, s.B = (back @ (a * (1 - w) + c * w) for w in (lo[1], hi[1]))
        s.tu = s.tv = np.array([0.0, 1.0])
        s.C = np.stack([s.A, s.B], 1)
        s._seed((np.c_[u, v] - lo) / (hi - lo), F)

    def at(s, uv, du=0, dv=0):
        b, w = _bern(uv[:, 0], len(s.A) - 1, du), uv[:, 1:]
        a, c = b @ s.A, b @ s.B
        return c - a if dv else a * (1 - w) + c * w

    def _all(s, uv, ways):
        return [s.at(uv, *w) for w in ways]

    def geom(s):
        from OCP.Geom import Geom_BSplineSurface
        from OCP.gp import gp_Pnt
        from OCP.TColgp import TColgp_Array2OfPnt
        from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal

        n = len(s.A)
        P = TColgp_Array2OfPnt(1, n, 1, 2)
        for i in range(n):
            P.SetValue(i + 1, 1, gp_Pnt(*map(float, s.A[i])))
            P.SetValue(i + 1, 2, gp_Pnt(*map(float, s.B[i])))
        ends = []
        for k in (n, 2):
            K, M = TColStd_Array1OfReal(1, 2), TColStd_Array1OfInteger(1, 2)
            for i in (1, 2):
                K.SetValue(i, i - 1.0)
                M.SetValue(i, k)
            ends.append((K, M))
        return Geom_BSplineSurface(P, ends[0][0], ends[1][0], ends[0][1], ends[1][1], n - 1, 1, False, False)


def _grown(m, got, T, may, goal, left):
    """All triangles around T on the same surface, and the surface through all their corners."""
    F, V = m.F, m.V
    A, B, u, v, spare = got
    while left():
        inside = np.zeros(len(F), bool)
        inside[T] = True
        ids = np.unique(F[T])
        known = dict(zip(ids.tolist(), zip(u, v)))
        while True:
            edge = [t for t in np.unique(m.nb[inside]).tolist() if may[t] and not inside[t]]
            if not edge:
                break
            new = sorted({c for t in edge for c in F[t].tolist()} - known.keys())
            if new:
                start = []
                for c in new:  # from a corner next to it that is known already
                    near = [z for t in edge if c in F[t] for z in F[t].tolist() if z in known and z != c]
                    start.append(known[min(near, key=lambda z: np.linalg.norm(V[z] - V[c]))] if near else (0.5, 0.5))
                a, b, _, off = _foot(A, B, V[new], *np.array(start).T, 20)
                on = np.abs(off) < 40 * goal  # further from the seed, the first answer is less exact
                known.update({c: (x, y) for c, x, y, ok in zip(new, a, b, on) if ok})
            add = []
            for t in edge:
                if all(c in known for c in F[t].tolist()):
                    q = np.array([known[c] for c in F[t].tolist()]).mean(0)
                    if abs(_foot(A, B, m.C[t][None], q[:1], q[1:], 20)[2][0] @ m.N[t]) > 0.6:
                        add.append(t)
            if not add:
                break
            inside[add] = True
        T2 = np.where(inside)[0]
        if len(T2) == len(T):
            return got, T
        ids = np.unique(F[T2])
        u, v = np.array([known[c] for c in ids.tolist()]).T
        for n in range(len(A) - 1, TOP + 1):
            if n > len(A) - 1:
                A, B = _raise(A), _raise(B)
            A, B, u, v, N, r = _solve(A, B, V[ids], u, v, 150, goal)
            if np.abs(r).max() < goal:
                break
        else:
            return got, T  # it grew over an edge: keep what fitted
        got, T = (A, B, u, v, spare + len(ids) - len(np.unique(F[T]))), T2
    return got, T


def _seed(m, t, may, corners):
    """Triangles around t with that many corners, each time taking the neighbour across the gentlest fold."""
    T, ids, heap = [], set(), [(0.0, int(t))]
    seen = {int(t)}
    while heap and len(ids) < corners:
        _, t = heapq.heappop(heap)
        T.append(t)
        ids.update(m.F[t].tolist())
        for q in m.nb[t].tolist():
            if may[q] and q not in seen:
                seen.add(q)
                heapq.heappush(heap, (1 - float(m.N[t] @ m.N[q]), q))
    return np.array(sorted(T)), len(ids)


def _flat(m, T):
    """A flat face with a few triangles of its neighbours, which a lofted surface can also follow."""
    n = m.N[T[np.argmax(m.A[T])]]
    return m.A[T[m.N[T] @ n > 1 - 1e-7]].sum() > 0.6 * m.A[T].sum()


def _again(m, T, goal, left):
    """A surface through the corners of T, from scratch."""
    ids, ix = np.unique(m.F[T], return_inverse=True)
    flat = _flatten(m.V[ids], ix.reshape(-1, 3))
    return _fit(m.V[ids], flat, goal, left) if flat is not None else None


def _whole(m, got, T, may, goal, left):
    """Grow, then start again from all of it: more corners allow a simpler and surer surface, which reaches further."""
    for _ in range(4):
        n = len(T)
        got, T = _grown(m, got, T, may, goal, left)
        new = _again(m, T, goal, left)
        if new is not None and len(new[0]) <= len(got[0]):
            got = new
        elif len(T) == n:
            break
        if len(T) == n and new is not None and len(new[0]) == len(got[0]):
            break
    return got, T


def _twins(m, got, T, may, goal, left):
    """The same face mirrored or turned over about the middle of the part: most parts are symmetric."""
    A, B, u, v, _ = got
    mid = (m.V.min(0) + m.V.max(0)) / 2
    X = m.V[np.unique(m.F[T])]
    out = []
    for flip in itertools.product((1, -1), repeat=3):
        if flip == (1, 1, 1):
            continue
        A2, B2, X2 = (mid + (z - mid) * flip for z in (A, B, X))
        far, near = cKDTree(X2).query(m.V[m.F[may]].reshape(-1, 3))
        ids = np.unique(m.F[may].ravel()[far < 0.3 * np.linalg.norm(np.ptp(X, axis=0))])
        if len(ids) < 20:
            continue
        near = cKDTree(X2).query(m.V[ids])[1]
        a, b, _, off = _foot(A2, B2, m.V[ids], u[near], v[near], 20)
        ok = (np.abs(off) < 2 * goal) & (np.abs(a - 0.5) < 0.6) & (np.abs(b - 0.5) < 0.6)
        on = np.full(len(m.V), -1)
        on[ids[ok]] = np.where(ok)[0]
        T2 = np.where(may & (on[m.F] >= 0).all(1))[0]
        if len(T2) < 10:
            continue
        q = on[m.F[T2]]
        n = _foot(A2, B2, m.C[T2], a[q].mean(1), b[q].mean(1), 20)[2]
        T2 = T2[np.abs((n * m.N[T2]).sum(1)) > 0.6]
        T2 = max(_pieces(T2, m.nb, lambda t, i: True), key=len, default=T2)
        if len(T2) < 10:
            continue
        q = on[np.unique(m.F[T2])]
        new, T2 = _whole(m, (A2, B2, a[q], b[q], got[4] + len(q) - len(X)), T2, may, goal, left)
        if new[4] >= 20:
            out.append((new, T2))
    return out


def find(m, may, goal, left):
    """[(triangles, surface, side)]: lofted faces among the triangles where may is True."""
    out, later, tried = [], [], set()
    may = may.copy()
    order = np.argsort(-m.A)

    def take(got, T):
        if _flat(m, T):
            return
        todo = [(got, T)]
        may[T] = False
        while todo:
            got, T = todo.pop()
            out.append([got, T])
            for new in _twins(m, got, T, may, goal, left):
                if may[new[1]].all():
                    todo.append(new)
                    may[new[1]] = False

    count, was, dry = np.zeros(len(m.F), int), 0, 0
    for corners, t in [(c, t) for c in (40, 30) for t in order]:
        if not left() or dry > 50:  # nothing of the kind here
            break
        if corners != was:  # a second go for what is left, from smaller areas
            count[:], was = 0, corners
        if not may[t] or count[t] > 2:
            continue
        T, n = _seed(m, t, may, corners)
        key = T.tobytes()
        if n < corners - 6 or key in tried:
            continue
        tried.add(key)
        count[T] += 1
        if _flat(m, T):
            continue
        got = _again(m, T, goal, left)
        dry = 0 if got else dry + 1
        if got is None:
            continue
        got, T = _whole(m, got, T, may, goal, left)
        if got[4] < 30:  # not much to go by yet: a clearer case may claim some of it
            later.append((got, T))
            count[T] = 9
            continue
        take(got, T)
    for got, T in sorted(later, key=lambda z: -z[0][4]):
        if got[4] >= 20 and len(got[0]) <= 6 and may[T].all():
            take(got, T)
    for i in range(len(out)):  # one face found in two parts
        for j in range(i + 1, len(out)):
            if out[i] is None or out[j] is None or not np.isin(m.nb[out[i][1]], out[j][1]).any():
                continue
            T = np.r_[out[i][1], out[j][1]]
            got = _again(m, T, goal, left)
            if got is not None:
                out[i], out[j] = [got, T], None
    done = []
    for got, T in filter(None, out):
        done.append((T, *_face(m, got, T)))
    return done


def _face(m, got, T):
    ix = np.unique(m.F[T], return_inverse=True)[1]
    s = Ruled(*got[:4], ix.reshape(-1, 3))
    return s, 1 if np.median((s.normal(m.C[T]) * m.N[T]).sum(1)) > 0 else -1


def _curve(P, goal, top=TOP, least_spare=4):
    """(control points, u of each point, points to spare) of a smooth curve through the 2D points P, in order."""
    step = np.linalg.norm(np.diff(P, axis=0), axis=1)
    size = np.linalg.norm(np.ptp(P, axis=0))
    px, py = P.T

    def foot(C, u):
        n = len(C) - 1
        k, K = np.arange(1.0, n + 1), (_powers(n) @ C).T
        K1 = K[:, 1:] * k
        K2 = K1[:, 1:] * k[:-1]
        W = np.ones((n + 1, len(u)))
        for _ in range(8):
            w = u - 0.5
            for j in range(1, n + 1):
                np.multiply(W[j - 1], w, W[j])
            (x, y), (dx, dy), (qx, qy) = K @ W, K1 @ W[:-1], K2 @ W[:-2]
            rx, ry, e = px - x, py - y, dx * dx + dy * dy
            du = (rx * dx + ry * dy) / np.maximum(e - (rx * qx + ry * qy), 0.3 * e + 1e-30)
            u = np.minimum(np.maximum(u + np.minimum(np.maximum(du, -0.1), 0.1), -0.2), 1.2)
            if max(du.max(), -du.min()) < 1e-9:
                break
        b, d = _bern(u, n), _bern(u, n, 1) @ C
        d /= np.maximum(np.linalg.norm(d, axis=1), 1e-30)[:, None]
        N = np.stack([-d[:, 1], d[:, 0]], 1)
        return u, N, ((P - b @ C) * N).sum(1), b

    for n in range(3, top + 1):
        if len(P) - 2 * n < least_spare:
            return None
        least = np.inf
        for share in (0.6, 0.3, 1.0, 0.0):  # corners lie closer together where it bends: how much is not known
            u = np.r_[0, np.cumsum(step**share)]
            u /= u[-1]
            C = np.linalg.lstsq(
                np.r_[_bern(u, n), 1e-5 * np.eye(n + 1)], np.r_[P, np.zeros((n + 1, 2))], rcond=None
            )[0]
            w, N, r, b = foot(C, u)
            lam, was = 1e-4, np.inf
            for turn in range(12 * (n - 1)):
                move = _stepper((b[:, :, None] * N[:, None, :]).reshape(len(P), -1), r)
                for _ in range(8):
                    new = C + move(lam).reshape(-1, 2)
                    got = foot(new, w)
                    if got[2] @ got[2] < r @ r:
                        break
                    lam = max(lam * 6, 1e-14)
                else:
                    break
                C, (w, N, r, b), lam = new, got, max(lam / 6, 1e-15)
                if np.abs(r).max() < goal / 4 or (turn % 6 == 5 and r @ r > 0.3 * was):
                    break
                was = r @ r if turn % 6 == 5 else was
            off = np.abs(r).max()
            if off < goal and (np.diff(w) > 0).all():
                return C, w, len(P) - 2 * n
            least = min(least, off)
        if least > {3: 5e-3, 4: 1e-3, 5: 2e-4}.get(n, 0) * size:
            break
    return None


def in_flats(m, d):
    """Whether each triangle is part of a real flat, not of a strip between two lines along d."""
    flat = np.unique(np.c_[m.N.round(5), (m.N * m.C).sum(1).round(2)] + 0.0, axis=0, return_inverse=True)[1].ravel()
    many = np.bincount(flat)[flat] >= 8
    for k in np.unique(flat[many & (np.abs(m.N @ d) < 0.1)]):
        T = np.where(flat == k)[0]
        side = np.sort(m.V[np.unique(m.F[T])] @ np.cross(m.N[T[0]], d))
        if (np.diff(side) > 5e-3).sum() < 3:
            many[T] = False
    return many


def across(d):
    """Two axes square to d, as columns."""
    x = np.cross(d, np.eye(3)[np.argmin(np.abs(d))])
    x /= np.linalg.norm(x)
    return np.stack([x, np.cross(d, x)], 1)


def walls(m, may, dirs, goal, left):
    """[(triangles, surface, side)]: a curve pushed straight along one of the directions `dirs`. Seen along it, only the
    curve is left to find, and few corners settle it."""
    out, may = [], may.copy()

    def curve(T, xy, top=TOP):
        """The curve through the corners of T seen along the direction: (control points, u of each corner)."""
        ids, ix = np.unique(m.F[T], return_inverse=True)
        X = xy[ids]
        pt = np.arange(len(ids))
        for a, b in sorted(map(tuple, cKDTree(X).query_pairs(3 * goal))):  # corners above each other are one point
            pt[pt == pt[b]] = pt[a]
        pt = np.unique(pt, return_inverse=True)[1]
        n = np.bincount(pt)
        P = np.stack([np.bincount(pt, X[:, k]) for k in (0, 1)], 1) / n[:, None]
        if len(P) < 10:
            return None
        e = pt[ix.reshape(-1, 3)[:, [0, 1, 1, 2, 2, 0]]].reshape(-1, 2)
        e = np.unique(np.sort(e[e[:, 0] != e[:, 1]], axis=1), axis=0)
        way = coo_matrix((np.linalg.norm(P[e[:, 0]] - P[e[:, 1]], axis=1), e.T), (len(P), len(P))).tocsr()
        end = np.argmax(dijkstra(way, directed=False, indices=0))
        far = dijkstra(way, directed=False, indices=end)  # their order along the curve
        if not np.isfinite(far).all():
            return None
        row = np.argsort(far)
        got = _curve(P[row], goal, top)
        if got is None:
            return None
        u = np.empty(len(P))
        u[row] = got[1]
        return got[0], ids, u[pt]

    lines = []
    for d in dirs:
        if not any(abs(d @ q) > 1 - 1e-7 for q in lines):
            lines.append(d)
    for d in lines:
        tilt = np.abs(m.N @ d)
        up = may & (tilt < 0.15) & ~in_flats(m, d)
        if up.sum() < 8:
            continue
        ax = across(d)
        xy = m.V @ ax
        count, dry, tough = np.zeros(len(m.F), int), 0, 8
        for t in np.where(up & (tilt < 1e-3))[0][np.argsort(-m.A[up & (tilt < 1e-3)])].tolist():
            if not left():
                return out
            if dry > 25:  # nothing of the kind along this direction
                break
            if not may[t] or count[t] > 1:
                continue
            for corners in (22, 14):
                T, n = _seed(m, t, up & may, corners)
                got = curve(T, xy) if n > 11 and np.ptp(m.N[T], axis=0).max() > 0.02 else None
                if got:
                    break
            if not got and n > 11 and tough:  # one or two triangles of a neighbour may be among them
                tough -= 1
                rim = [q for q in T if q != t and (~np.isin(m.nb[q], T)).sum() > 1]
                for q in rim:
                    got = curve(T[T != q], xy, 3)
                    if got:
                        T = T[T != q]
                        break
            count[T] += 1
            dry = 0 if got else dry + (n > 11)
            if got is None:
                continue
            for _ in range(20):  # everything around it on the same curve
                C, ids, u = got
                w, off = _near(C, xy)
                was = len(T)
                for reach in (2000, 200, 20):  # further from the seed, the first answer is less exact
                    on = (off < reach * goal) & (w > -0.5) & (w < 1.5)
                    ok = up & may & on[m.F].all(1)
                    T2 = next((q for q in _pieces(np.where(ok)[0], m.nb, lambda t, i: True) if t in q), T)
                    new = curve(T2, xy) if len(T2) > len(T) else None
                    if new:
                        got, T = new, T2
                        break
                if len(T) == was:
                    break
            C, ids, u = got
            if len(T) < 8 or np.ptp(m.N[T], axis=0).max() < 0.02:
                continue
            h = m.V[ids] @ d
            v = (h - h.min()) / np.ptp(h)
            ix = np.unique(m.F[T], return_inverse=True)[1].reshape(-1, 3)
            s = Ruled(C @ ax.T + h.min() * d, C @ ax.T + h.max() * d, u, v, ix)
            s.wall = C
            s.along = d
            out.append((T, s, 1 if np.median((s.normal(m.C[T]) * m.N[T]).sum(1)) > 0 else -1))
            may[T] = False
    return out


def _near(C, X):
    """(u, distance) of the closest points of a 2D curve, a little beyond its ends too."""
    n = len(C) - 1
    t = np.linspace(-0.5, 1.5, 201)
    u = t[cKDTree(_bern(t, n) @ C).query(X)[1]]
    for _ in range(12):
        r, d = X - _bern(u, n) @ C, _bern(u, n, 1) @ C
        u = np.clip(u + np.clip((r * d).sum(1) / np.maximum((d * d).sum(1), 1e-30), -0.05, 0.05), -0.5, 1.5)
    return u, np.linalg.norm(X - _bern(u, n) @ C, axis=1)


def _arc(P):
    """The control points of the arc (or line) on which P lies at even steps, or None."""
    n = len(P) - 1
    size = np.linalg.norm(np.ptp(P, axis=0))
    if np.abs(P - (P[0] + np.linspace(0, 1, n + 1)[:, None] * (P[-1] - P[0]))).max() < 2e-7 * size + 1e-5:
        return np.stack([P[0], P[-1]])
    q = P.mean(0)
    ax = np.linalg.svd(P - q)[2]
    xy = (P - q) @ ax[:2].T
    k = np.linalg.lstsq(np.c_[2 * xy, np.ones(n + 1)], (xy**2).sum(1), rcond=None)[0]
    z = (xy - k[:2]) @ np.array([1, 1j])
    r, a = np.abs(z).mean(), np.unwrap(np.angle(z))
    a0, step = a[0] + np.mean(a - a[0] - (a[-1] - a[0]) * np.linspace(0, 1, n + 1)), (a[-1] - a[0]) / n
    if abs(step * n) > 3.2 or r > 1e4 * size:
        return None

    def at(t):
        w = k[0] + 1j * k[1] + r * np.exp(1j * (a0 + step * n * t))
        return q + np.stack([w.real, w.imag], 1) @ ax[:2]

    if np.abs(at(np.linspace(0, 1, n + 1)) - P).max() > 3e-7 * size + 1e-5:
        return None
    t = (1 - np.cos(np.pi * (np.arange(10) + 0.5) / 10)) / 2
    return np.linalg.solve(_bern(t, 9), at(t))


def strip(m, T):
    """(surface, side) where T is one row of triangles between two arcs, or an arc and a line, with as many corners at
    even steps on one as on the other: straight lines from each to its partner, the way CAD programs draw a transition
    between two outlines. None for anything else."""
    if len(T) < 10:
        return None
    ring = {}
    for t, row in zip(T, np.isin(m.nb[T], T)):
        for i in np.where(~row)[0]:
            a, b = int(m.F[t, i]), int(m.F[t, (i + 1) % 3])
            if a in ring:
                return None
            ring[a] = b
    loop = [next(iter(ring))]
    while len(loop) <= len(ring) and ring.get(loop[-1], loop[0]) != loop[0]:
        loop.append(ring[loop[-1]])
    if len(loop) != len(ring) or len(loop) != len(np.unique(m.F[T])) or len(loop) != len(T) + 2 or len(loop) % 2:
        return None
    n = len(loop) // 2
    pairs = {frozenset(map(int, e)) for t in m.F[T] for e in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0]))}
    for k in range(n):
        ids = loop[k:] + loop[:k]
        one, two = ids[:n], ids[n:][::-1]
        if any(frozenset(e) not in pairs for e in zip(one, two)):
            continue
        A, B = _arc(m.V[one]), _arc(m.V[two])
        if A is None or B is None or len(A) + len(B) < 5:
            continue
        while len(A) < len(B):
            A = _raise(A)
        while len(B) < len(A):
            B = _raise(B)
        t, z = np.linspace(0, 1, n), np.zeros(n)
        at = {c: (x, y) for c, x, y in zip(one + two, np.r_[t, t], np.r_[z, z + 1])}
        u, v = np.array([at[c] for c in np.unique(m.F[T]).tolist()]).T
        return _face(m, (A, B, u, v), T)
    return None
