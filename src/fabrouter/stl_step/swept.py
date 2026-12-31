"""Walls that follow a smooth outline, and what runs along them: roundings, chamfers, slopes.

CAD programs draw them by carrying one profile along the outline. Written as "how far from the wall" against "how high",
all corners of such a face lie on one curve, however the outline bends, so the outline and the profile settle it."""

from __future__ import annotations

import math

import numpy as np
from scipy.interpolate import CubicSpline
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components, dijkstra
from scipy.spatial import cKDTree

from fabrouter.stl_step.patches import DEG, Free, _basis, _pieces
from fabrouter.stl_step.ruled import _bern, _curve, across, in_flats


class Path:
    """An outline seen along d: f(u, derivative) in 2D, u from lo to hi; `knots`: where a spline surface along it needs
    its own."""

    def __init__(s, f, lo, hi, knots, d, closed=False):
        s.f, s.lo, s.hi, s.knots, s.d, s.closed, s.ax = f, lo, hi, knots, d, closed, across(d)
        s.t = np.linspace(lo, hi, 4001)
        s.tree = cKDTree(f(s.t, 0))
        s.size = float(np.linalg.norm(np.ptp(f(s.t, 0), axis=0)))
        s.edge = 0.0 if closed else 0.02 * (hi - lo)
        s.blank = np.zeros((0, 2))

    @staticmethod
    def bezier(C, d):
        n = len(C) - 1
        return Path(
            lambda u, k: _bern(u, n - k) @ (math.perm(n, k) * (np.diff(C, k, axis=0) if k else C)),
            0.0,
            1.0,
            np.linspace(0, 1, 41),
            d,
        )

    @staticmethod
    def through(P, d, closed):
        """Through the corners P. `blank`: its long steps, where the mesh does not say how it runs."""
        ends = P
        P = _eased(P, closed)
        if closed:
            P = np.r_[P, P[:1]]
        s = np.r_[0, np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))]
        c = CubicSpline(s, P, bc_type="periodic" if closed else "not-a-knot")
        path = Path(lambda u, k: c(u, k), 0.0, s[-1], s, d, closed)
        if len(P) > len(ends) + closed:
            at = s[cKDTree(P[: len(s) - closed]).query(ends)[1]]
            at = np.r_[at, s[-1]] if closed else at
            step = np.diff(at)
            long = step > 3 * np.median(step)
            path.blank = np.c_[at[:-1], at[1:]][long]
        return path

    def near(s, X):
        """(u, distance to the left of the outline, whether X lies beside it) for points X in 3D."""
        X = X @ s.ax
        u = s.t[s.tree.query(X)[1]]
        reach = (s.hi - s.lo) / 50
        for _ in range(12):
            r, a = X - s.f(u, 0), s.f(u, 1)
            e = (a * a).sum(1)
            du = np.clip((r * a).sum(1) / np.maximum(e - (r * s.f(u, 2)).sum(1), 0.05 * e), -reach, reach)
            u = u + du if s.closed else np.clip(u + du, s.lo - s.edge, s.hi + s.edge)
            if np.abs(du).max(initial=0) < 1e-11 * s.hi:
                break
        r, a = X - s.f(u, 0), s.f(u, 1)
        a /= np.maximum(np.linalg.norm(a, axis=1), 1e-30)[:, None]
        far = r[:, 1] * a[:, 0] - r[:, 0] * a[:, 1]
        if s.closed:
            u = (u - s.lo) % (s.hi - s.lo) + s.lo
        return u, far, np.abs((r * a).sum(1)) < 1e-5 * s.size

    def tangent(s, u):
        a = s.f(u, 1)
        return (a / np.linalg.norm(a, axis=1)[:, None]) @ s.ax.T


def _eased(P, closed):
    """P with two points more in every long gap. A mesh leaves one where the outline runs nearly straight: what bend
    there is at its ends is over soon, and a spline that does not know swings out."""
    e = np.diff(np.r_[P, P[:1]] if closed else P, axis=0)
    n, h = len(e), np.linalg.norm(e, axis=1)
    a = np.arctan2(e[:, 1], e[:, 0])
    turn = (a - np.roll(a, 1) + np.pi) % (2 * np.pi) - np.pi  # at the start of each step
    if not closed:
        turn[0] = turn[1]
    after = np.roll(turn, -1)
    if not closed:
        after[-1] = turn[-1]
    sag = h * (np.abs(turn) + np.abs(after)) / 16
    long = h > 3 * np.median(h)
    if long.mean() > 0.3 or not long.any():
        return P
    usual = float(np.quantile(sag[~long], 0.9))
    out = []
    for k in range(n):
        out.append(P[k])
        if not long[k] or sag[k] < 1.5 * usual or (not closed and k in (0, n - 1)):
            continue
        b, c = (k - 1) % n, (k + 1) % n
        one = turn[k] - turn[b] * h[b] / (h[b] + h[(b - 1) % n])  # from the outline's own direction there to the gap's
        two = after[k] - after[c] * h[c] / (h[c] + h[(c + 1) % n])
        u = e[k] / h[k]
        side = np.array([-u[1], u[0]])
        for t, start, way in ((one, P[k], 1), (two, P[k] + e[k], -1)):
            if abs(t) > 1e-3:
                d = min(2 * usual / abs(t), h[k] / 3)
                out.append(start + way * d * u - t * d / 2 * side)
    if not closed:
        out.append(P[-1])
    return np.array(out)


def surface(path, prof, u, w, ix):
    """The profile prof(w) -> (far, high) carried along the path, over the corners at (u, w); None if it folds over."""
    lo, hi = np.array([u.min(), w.min()]), np.array([u.max(), w.max()])
    pad = 0.01 * (hi - lo)
    lo, hi = lo - pad, hi + pad
    k = path.knots
    if path.closed:
        k = np.concatenate([k[:-1] + i * path.hi for i in (-1, 0, 1)])
    k = k[(k > lo[0] + pad[0]) & (k < hi[0] - pad[0])]
    k = np.r_[lo[0], k[np.r_[True, np.diff(k) > 1e-3 * (hi[0] - lo[0])]] if len(k) else k, hi[0]]
    k = np.sort(np.r_[k, (k[1:] + k[:-1]) / 2])
    tu = np.r_[[k[0]] * DEG, k, [k[-1]] * DEG]
    tv = np.r_[[lo[1]] * DEG, np.linspace(lo[1], hi[1], 13), [hi[1]] * DEG]
    gu, gv = (np.convolve(t[1:-1], np.ones(DEG) / DEG, "valid") for t in (tu, tv))
    a, b = path.f(gu, 1), path.f(gu, 2)
    speed = np.linalg.norm(a, axis=1)
    bend = (a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]) / speed**3
    g = prof(gv)
    if (1 - bend[:, None] * g[:, 0] < 0.05).any():
        return None
    side = np.stack([-a[:, 1], a[:, 0]], 1) / speed[:, None]
    S = (path.f(gu, 0)[:, None] + side[:, None] * g[None, :, :1]) @ path.ax.T + g[None, :, 1:] * path.d
    try:
        A, B = (np.linalg.inv(_basis(t, x).toarray()) for t, x in ((tu, gu), (tv, gv)))
    except np.linalg.LinAlgError:
        return None
    s = Free(tu, tv, np.einsum("ia,jb,abk->ijk", A, B, S), np.c_[u, w], ix)
    s.exact = True
    return s


def _bends(P, ring):
    """Which corners of an outline are real ones: it turns there far more than anywhere near."""
    e = np.diff(np.r_[P, P[:1]] if ring else P, axis=0)
    a = np.arctan2(e[:, 1], e[:, 0])
    turn = np.abs((a - np.roll(a, 1) + np.pi) % (2 * np.pi) - np.pi)  # at the start of each step
    if not ring:
        turn = turn[1:]
    n, out = len(turn), []
    for i in np.where(turn > 0.12)[0]:
        j = i + np.array([-3, -2, -1, 1, 2, 3])
        j = j % n if ring else j[(j >= 0) & (j < n)]
        if turn[i] > 3 * np.max(np.sort(turn[j])[:-1], initial=0.0):
            out.append(i if ring else i + 1)
    return np.array(out, int)


def _plain(P, ring, tol):
    """The share of an outline that arcs and straight lines explain: five corners in a row on one of them."""
    n = len(P)
    i = np.arange(n if ring else n - 4)[:, None] + np.arange(5)
    Q = P[i % n]
    Q = Q - Q.mean(1, keepdims=True)
    size = np.linalg.norm(Q, axis=2).max(1)[:, None]
    q = Q / size[:, :, None]
    A = np.concatenate([(q * q).sum(2, keepdims=True), q, np.ones((*q.shape[:2], 1))], 2)
    v = np.linalg.svd(A, full_matrices=True)[2][:, 3]  # a (x2 + y2) + b x + c y + d = 0
    off = np.abs(np.einsum("ijk,ik->ij", A, v)).max(1)
    slope = np.linalg.norm(v[:, 1:3], axis=1)  # at the middle, near enough
    return float((off * size[:, 0] < tol * np.maximum(slope, 1e-9)).mean())


def _filled(m, may, path, P, tol):
    """The path through P, with what other rows of corners say where it has a long step: a row at one height keeps one
    distance from the wall all along, on the wall itself, at a chamfer's far edge or up a rounding."""
    if not len(path.blank):
        return path
    all_ = np.unique(m.F[may])
    z = (m.V[all_] @ path.d).round(3)
    for _ in range(6):
        at = path.near(P @ path.ax.T)[0]
        at[0] = path.lo
        if not path.closed:
            at[-1] = path.hi
        u, far, ok = path.near(m.V[all_])
        ok &= np.abs(far) < 0.1 * path.size
        blank = np.zeros(len(all_), bool)
        for lo, hi in _long(path, at):
            blank |= (u > lo + 5 * tol) & (u < hi - 5 * tol)
        more = []
        for h in np.unique(z[ok & blank]):
            row, gap = ok & (z == h) & ~blank, ok & (z == h) & blank
            if row.sum() < 8:
                continue
            f0 = float(np.median(far[row]))
            if (np.abs(far[row] - f0) < tol).mean() < 0.8 or len(np.unique(far[row].round(2))) > 3:
                continue
            gap &= np.abs(far - f0) < 0.01 * path.size
            a = path.f(u[gap], 1)
            side = np.stack([-a[:, 1], a[:, 0]], 1) / np.linalg.norm(a, axis=1)[:, None]
            more.append(np.c_[u[gap], m.V[all_[gap]] @ path.ax - f0 * side])
        if not more or not len(more := np.concatenate(more)):
            break
        Q = np.r_[np.c_[at, P], more]
        Q = Q[np.argsort(Q[:, 0], kind="stable")]
        k = np.cumsum(np.r_[0, np.diff(Q[:, 0]) > 0.2 * np.median(np.diff(np.sort(at)))])
        n = np.maximum(np.bincount(k), 1)
        new = np.stack([np.bincount(k, Q[:, j]) for j in (1, 2)], 1) / n[:, None]
        known = np.where(np.isin(Q[:, 0], at))[0]
        new[k[known]] = Q[known, 1:]  # the outline's own corners stay as they are
        path = Path.through(new, path.d, path.closed)
    return path


def _long(path, at):
    at = np.sort(np.r_[at, path.hi] if path.closed else at)
    step = np.diff(at)
    return np.c_[at[:-1], at[1:]][step > 3 * np.median(step)]


def outlines(m, may, dirs, tol, plain=None):
    """[(triangles, Path)]: upright walls along a smooth outline that is no single simple curve. With `plain`, only what
    arcs and lines do not explain to within that."""
    out, lines = [], []
    for d in dirs:
        if any(abs(d @ q) > 1 - 1e-7 for q in lines):
            continue
        lines.append(d)
        lean = may & (np.abs(m.N @ d) < 0.5) & ~in_flats(m, d)
        up = lean & (np.abs(m.N @ d) < 0.2)
        z = m.V @ d
        todo = [(T, 0) for T in _pieces(np.where(up)[0], m.nb, lambda t, i: m.N[t] @ m.N[m.nb[t, i]] > 0.8)]
        while todo:
            T, cut = todo.pop()
            if len(T) < 20:
                continue
            c = np.zeros(len(m.V), bool)
            c[m.F[T]] = True  # a long triangle across a bend leans over, with all its corners on the wall
            T = np.union1d(T, np.where(lean & ~up & c[m.F].all(1))[0]) if not cut else T
            on = np.zeros(len(m.F), bool)
            on[T] = True
            nxt = {}  # its level edges: each a row of corners along the outline
            for t, i in np.argwhere(~on[m.nb[T]]):
                a, b = int(m.F[T[t], i]), int(m.F[T[t], (i + 1) % 3])
                if abs(z[a] - z[b]) < tol / 10:
                    nxt[a] = b
            best, ring, longest, flat = [], False, 0.0, m.V @ across(d)
            starts = [a for a in nxt if a not in set(nxt.values())]
            left = set(nxt)
            for a in starts + list(nxt):
                if a not in left:
                    continue
                row = [a]
                while row[-1] in left:
                    left.discard(row[-1])
                    row.append(nxt[row[-1]])
                closed = row[0] == row[-1]
                size = np.linalg.norm(np.diff(flat[row], axis=0), axis=1).sum()
                if (closed, size) > (ring, longest):  # one that goes all the way round, if there is one
                    ring, longest, best = closed, size, row[:-1] if closed else row
            if len(best) < 12:
                continue
            P = m.V[best] @ across(d)
            bends = _bends(P, ring)
            if len(bends):  # a real corner, where another wall begins
                if cut < 4:
                    q = cKDTree(P[bends])
                    at = np.zeros(len(m.V), bool)
                    c = np.unique(m.F[T])
                    at[c] = q.query(m.V[c] @ across(d))[0] < tol
                    more = _pieces(T, m.nb, lambda t, i: not (at[m.F[t, i]] and at[m.F[t, (i + 1) % 3]]))
                    todo += [(p, cut + 1) for p in more] if len(more) > 1 else []
                continue
            if plain is not None and _plain(P, ring, plain) > 0.2:
                continue
            step = np.diff(np.r_[P, P[:1]] if ring else P, axis=0)
            size = np.linalg.norm(step, axis=1)
            if size.min() < 5 * tol:
                continue
            way = step / size[:, None]
            if ((way * np.roll(way, 1, axis=0)).sum(1)[0 if ring else 1 :] < 0.85).any():
                continue
            # what the row says without every other corner, there: four times or more what it leaves open in between
            half = Path.through(P[::2] if not ring or len(P) % 2 == 0 else P[:-1:2], d, ring)
            path = Path.through(P, d, ring)
            if np.abs(half.near(m.V[best])[1]).max() > 0.02 * path.size:
                continue
            ids = np.unique(m.F[T])
            path = _filled(m, may, path, P, tol)
            _, far, ok = path.near(m.V[ids])
            fits = np.zeros(len(m.V), bool)
            far = np.abs(far)
            usual = np.quantile(far[ok], 0.6) if ok.any() else 0.0  # a rounding above it starts almost upright
            fits[ids[ok & (far < np.clip(8 * usual, tol / 50, tol))]] = True
            T2 = T[fits[m.F[T]].all(1)]
            loose = np.zeros(len(m.V), bool)
            loose[ids[ok & (far < tol)]] = True  # where the row has a long step, the path is not as sure
            most = m.A[T[loose[m.F[T]].all(1)]].sum() > 0.6 * m.A[T].sum()
            if most and m.A[T2].sum() > 0.3 * m.A[T].sum() and len(T2) >= 20:
                out.append((T2, path))
    return sorted(out, key=lambda z: (not z[1].closed, -len(z[1].knots)))


def rims(m, may, T, path, tol, strips):
    """[(triangles, surface, side)]: the roundings where a wall T meets a flat end: their corners all on one circle that
    touches the wall. `strips`: what was taken for cylinders. The triangles between two cross-sections pass for one,
    wherever they are."""
    d = path.d
    inside = np.zeros(len(m.F), bool)
    inside[T] = True
    z = m.V @ d
    starts = {}
    for t in T:
        for i, q in enumerate(m.nb[t]):
            a, b = m.F[t, i], m.F[t, (i + 1) % 3]
            if not inside[q] and abs(z[a] - z[b]) < tol:
                starts.setdefault(round(float(z[a] + z[b]) / 2 / (4 * tol)), []).append(int(q))
    if not starts:
        return []
    ids = np.unique(np.concatenate([m.F[may].ravel(), *(m.F[q].ravel() for q in strips)]))
    u, far, near = np.zeros(len(m.V)), np.zeros(len(m.V)), np.zeros(len(m.V), bool)
    u[ids], far[ids], near[ids] = path.near(m.V[ids])
    out = []
    for first in starts.values():
        c = np.unique(m.F[first])
        edge = np.abs(far[c]) < tol
        h = np.median(z[c[edge]]) if edge.any() else 0.0
        c = c[~edge & near[c]]
        if not len(c):
            continue
        r = float(np.median((far[c] ** 2 + (z[c] - h) ** 2) / (2 * far[c])))
        for _ in range(3):  # from more and more of its corners
            c = np.where(near & (np.abs(far) > 0.2 * abs(r)) & (np.abs(np.hypot(far - r, z - h) - abs(r)) < 4 * tol))[0]
            if len(c):
                r = float(np.median((far[c] ** 2 + (z[c] - h) ** 2) / (2 * far[c])))
        r = round(r, 2) if abs(r - round(r, 2)) < 2 * tol else r
        if not 5 * tol < abs(r) < path.size:
            continue
        off = np.abs(np.hypot(far - r, z - h) - abs(r))
        sure = (near & (off < tol))[m.F].all(1)
        ok = (near & (off < 4 * tol))[m.F].all(1)  # where the outline itself is not that well known
        may2 = may.copy()
        for q in strips:
            may2[q] |= ok[q].all()
        T2 = np.where(may2 & ~inside & ok)[0]
        parts = _pieces(T2, m.nb, lambda t, i: m.N[t] @ m.N[m.nb[t, i]] > 0.5)
        T2 = np.array([t for p in parts if set(p) & set(first) and sure[p].mean() > 0.7 for t in p], int)
        if len(T2) < 8:
            continue
        ids = np.unique(m.F[T2])
        turn = np.zeros(len(m.V))
        turn[ids] = np.arctan2(z[ids] - h, (far[ids] - r) * -np.sign(r))  # 0 where it touches the wall
        has = np.unique(turn[ids])
        if not 0.1 < np.ptp(has) < 3 or np.diff(has).max() > 0.6 * np.ptp(has):  # nothing in between: a chamfer as well
            continue
        T2 = T2[~_ends(m, T2, d, turn)]
        whole = path.hi - path.lo
        x = np.sort(u[np.unique(m.F[T2])])
        ring = path.closed and np.diff(np.r_[x, x[0] + whole]).max() < 0.25 * whole
        out += _cover(m, T2, path, lambda w: np.stack([r - r * np.cos(w), h + abs(r) * np.sin(w)], 1), u, turn, ring)
    return out


def _ends(m, T, d, w):
    """Which of the triangles T belong to the flat where the profile ends: level, all corners at its first or last point."""
    x = w[m.F[T]]
    end = np.minimum(np.abs(x - x.min()), np.abs(x - x.max())).max(1) < 0.02 * np.ptp(x)
    return end & (np.abs(m.N[T] @ d) > 1 - 1e-9)


def _cuts(m, T, u, whole):
    """The two places along a closed outline where the triangles T can be parted most cleanly."""
    E = u[np.concatenate([m.F[T][:, i] for i in ([0, 1], [1, 2], [2, 0])])]
    c, many = np.unique(u[np.unique(m.F[T])].round(6), return_counts=True)
    # where most of its corners are in one line, and some all the way round
    c = c[np.union1d(np.argsort(-many, kind="stable")[:100], np.linspace(0, len(c) - 1, 100).astype(int))]
    cost = np.empty(len(c))
    for i, a in enumerate(c):
        x = (E - a + whole / 2) % whole - whole / 2
        over = (x[:, 0] * x[:, 1] < -1e-9) & (np.abs(x).max(1) < whole / 4)
        cost[i] = np.abs(x[over]).max(1).sum()  # what crosses, and how far it reaches over
    one = int(np.argmin(cost))
    away = np.where(np.abs((c - c[one] + whole / 2) % whole - whole / 2) > 0.3 * whole)[0]
    return (c[one], c[away[np.argmin(cost[away])]]) if len(away) else ()


def _cover(m, T, path, prof, u, w, cut=False):
    """[(triangles, surface, side)] for T with its corners at (u, w): in one piece, or cut across at two places where it
    goes all the way round."""
    parts, whole = [T], path.hi - path.lo
    cuts = _cuts(m, T, u, whole) if cut else ()
    if cuts:
        a = (path.near(m.C[T])[0] - cuts[0]) % whole
        half = a < (cuts[1] - cuts[0]) % whole
        for h in (True, False):  # scraps that the cut leaves by themselves go with the other half
            bits = [np.array(p) for p in _pieces(T[half == h], m.nb, lambda t, i: True)]
            for p in bits:
                if m.A[p].sum() < 0.05 * max(m.A[q].sum() for q in bits):
                    half[np.isin(T, p)] = not h
        parts = [np.array(p) for h in (half, ~half) for p in _pieces(T[h], m.nb, lambda t, i: True)]
    out = []
    for p in parts:
        ids, ix = np.unique(m.F[p], return_inverse=True)
        v = u[ids]
        if path.closed:  # without the jump where the outline closes
            c = np.sort((v - v[0]) % whole)
            gap = int(np.argmax(np.diff(np.r_[c, whole])))
            if np.diff(np.r_[c, whole])[gap] < 0.05 * whole:
                continue
            last = v[0] + c[gap] - whole  # the corner before the gap, one round earlier: all others follow it
            v = (v - last - 1e-9 * whole) % whole + last + 1e-9 * whole
        s = surface(path, prof, v, w[ids], ix.reshape(-1, 3))
        if s is None:
            continue
        turned = (s.normal(m.C[p]) * m.N[p]).sum(1)
        if np.median(np.abs(turned)) > 0.8:
            out.append((p, s, 1 if np.median(turned) > 0 else -1))
    return out


def _line(P, tol):
    e = P[-1] - P[0]
    e = e / max(np.linalg.norm(e), 1e-30)
    w = (P - P[0]) @ e
    if np.abs((P - P[0]) @ np.array([-e[1], e[0]])).max() < tol and (np.diff(w) > 0).all():
        a = P[0].copy()
        return (lambda t: a + t[:, None] * e), w
    return None


def _circle(P, tol):
    o = P.mean(0)
    q = P - o
    k = np.linalg.lstsq(np.c_[2 * q, np.ones(len(q))], (q * q).sum(1), rcond=None)[0]
    r = math.sqrt(max(k[2] + k[0] ** 2 + k[1] ** 2, 0))
    c = o + k[:2]
    a = np.unwrap(np.arctan2(*(P - c).T[::-1]))
    b = np.abs(np.diff(a))
    if b.max() > 0.5 * b.sum():  # a few close together and one far off settle no circle
        return None
    if np.abs(np.linalg.norm(P - c, axis=1) - r).max() < tol and abs(a[-1] - a[0]) < 3.2:
        if (np.diff(a) > 0).all():
            return (lambda t: c + r * np.stack([np.cos(t), np.sin(t)], 1)), a
        if (np.diff(a) < 0).all():
            return (lambda t: c + r * np.stack([np.cos(t), -np.sin(t)], 1)), -a
    return None


def _bez(P, tol):
    a = np.diff(P, axis=0)
    a = np.unwrap(np.arctan2(a[:, 1], a[:, 0]))
    fold = np.abs(np.diff(a))
    if fold.max() > 0.7:
        return None
    got = _curve(P, tol, least_spare=1)
    if got is None:
        return None
    C, w, _ = got
    # between two corners it may turn about as much as the corners do there, not swing out
    room = np.r_[fold[0], fold] + np.r_[fold, fold[-1]]
    t = w[:-1, None] + np.linspace(0, 1, 9) * np.diff(w)[:, None]
    b = _bern(t.ravel(), len(C) - 1, 1) @ C
    b = np.unwrap(np.arctan2(b[:, 1], b[:, 0]).reshape(t.shape), axis=1)
    if (np.abs(np.diff(b, axis=1)).sum(1) > 1.5 * room + 0.03).any():
        return None
    return (lambda t: _bern(t, len(C) - 1) @ C), w


def _profile(P, tol):
    """The points P, in order, as few simple curves: [(first, last, prof, w of each point)]."""
    out, i, n = [], 0, len(P)
    e = np.diff(P, axis=0)
    e = e / np.maximum(np.linalg.norm(e, axis=1), 1e-30)[:, None]
    sharp = np.where((e[1:] * e[:-1]).sum(1) < math.cos(0.7))[0] + 1  # no single curve goes round these

    def far(i, kind, least, most):
        """(the furthest end of a curve of that kind from point i on, the curve), or None."""
        lo, hi, got = i + least, most, None
        while lo <= hi:
            mid = hi if got is None and hi == most and lo == i + least else (lo + hi) // 2
            new = kind(P[i:mid], tol / 3)
            if new:
                got, lo = (mid, new), mid + 1
            else:
                hi = mid - 1
        return got

    while i < n - 1:
        best = None
        for j in range(min(n - 1, i + 40), i + 4, -1):  # a straight one, past a few corners of something else
            e = P[j] - P[i]
            e = e / max(np.linalg.norm(e), 1e-30)
            q = P[i : j + 1] - P[i]
            w = q @ e
            on = np.abs(q @ np.array([-e[1], e[0]])) < tol / 1.5
            if on.sum() >= max(5, 0.7 * (j + 1 - i)) and (np.diff(w[on]) > 0).all():
                best = j + 1, (_line(P[[i, j]], tol)[0], np.where(on, w, np.nan))
                break
        turn = sharp[sharp > i]
        for kind, least in ((_line, 3), (_circle, 5), (_bez, 7)):
            got = far(i, kind, least, min(n, i + 60, turn[0] + 1 if len(turn) else n) if kind is _bez else n)
            if got and (best is None or got[0] - i > 2 * (best[0] - i)):  # the simplest, unless another goes much further
                if kind is _bez and best is not None:  # nor where a line and a circle do together
                    more = [far(best[0] - 1, *q, n) for q in ((_line, 3), (_circle, 5))]
                    if max((q[0] for q in more if q), default=0) >= got[0]:
                        continue
                best = got
        if best is None:
            best = i + 2, _line(P[i : i + 2], tol)
        out.append((i, best[0] - 1, *best[1]))
        i = best[0] - 1
    return out


def along(m, may, T, path, tol, first=False):
    """[(triangles, surface, side)]: the wall T itself and all that runs along it, whatever its profile. `first`: before
    anything else is known, so without rows of corners that go only a little way."""
    d = path.d
    may = may & ~in_flats(m, d)
    may[T] = True
    z = m.V @ d
    ids = np.unique(m.F[may])
    u, far, near = np.zeros(len(m.V)), np.zeros(len(m.V)), np.zeros(len(m.V), bool)
    u[ids], far[ids], near[ids] = path.near(m.V[ids])
    ok = may & near[m.F].all(1)
    t = np.where(ok)[0]
    ok[t] = np.abs((m.N[t] * path.tangent(path.near(m.C[t])[0])).sum(1)) < 0.25
    ok[T] = True
    band = [p for p in _pieces(np.where(ok)[0], m.nb, lambda t, i: True)]
    band = np.array(sorted(max(band, key=lambda p: np.isin(T, p).sum())))
    ids, ix = np.unique(m.F[band], return_inverse=True)
    X = np.c_[np.where(np.abs(far[ids]) < tol, 0.0, far[ids]), z[ids]]
    for link in (tol, tol / 2, tol / 4, tol / 8):  # on a fine mesh the rows are close together: no chains of them
        e = cKDTree(X).query_pairs(link, output_type="ndarray")
        node = connected_components(coo_matrix((np.ones(len(e)), e.T), (len(ids), len(ids))), directed=False)[1]
        P = np.stack([np.bincount(node, X[:, k]) for k in (0, 1)], 1) / np.bincount(node)[:, None]
        if (np.abs(P[node] - X).max(1) > tol).mean() < 5e-3:
            break
    loose = np.zeros(len(ids), bool)
    for lo, hi in path.blank:
        loose |= (u[ids] > lo + 5 * tol) & (u[ids] < hi - 5 * tol)
    if loose.any() and not loose.all():  # corners there go with the nearest of the others
        q = np.where(~loose)[0]
        gap, to = cKDTree(X[q]).query(X)
        new = loose & (gap < 20 * tol)
        node[new], X[new] = node[q[to[new]]], X[q[to[new]]]
    for _ in range(2):
        node = np.unique(node, return_inverse=True)[1]
        n = np.bincount(node)
        P = np.stack([np.bincount(node, X[:, k]) for k in (0, 1)], 1) / n[:, None]
        big = np.where(n >= 10)[0]
        if not len(big):
            break
        gap, to = cKDTree(P[big]).query(P)  # single corners a little off, where another face cuts in
        to = np.where((gap < 8 * tol) & (n * 4 <= n[big][to]), big[to], np.arange(len(P)))
        for k in np.where(to != np.arange(len(P)))[0]:
            X[node == k] = P[to[k]]
        node = to[node]
    off = np.abs(P[node] - X).max(1)
    if off.max() > 8 * tol or (off > tol).mean() > 0.03 or len(P) > max(200, len(ids) // 40):
        only = np.zeros(len(may), bool)
        only[T] = True
        return [] if len(band) == len(T) else along(m, only, T, path, tol, first)  # the wall by itself
    whole, short = np.where(may & near[m.F].all(1))[0], np.zeros(0, int)
    if first:
        lo, hi = np.full(len(P), np.inf), np.full(len(P), -np.inf)
        np.minimum.at(lo, node, u[ids])
        np.maximum.at(hi, node, u[ids])
        ok = (np.bincount(node, minlength=len(P)) >= 6) & (hi - lo > 0.25 * (path.hi - path.lo))
        ok[node[np.isin(ids, m.F[T])]] = True
        if ok.sum() < 2:
            return []
        t = ok[node[ix.reshape(-1, 3)]].all(1)
        band, ids, ix = band[t], ids, ix.reshape(-1, 3)[t]
        new = np.cumsum(ok) - 1
        used = np.where(ok[node])[0]
        short = ids[~ok[node]]
        back = np.zeros(len(ids), int)
        back[used] = np.arange(len(used))
        ids, ix, node, P = ids[used], back[ix], new[node[used]], P[ok]
    ix = node[ix.reshape(-1, 3)]
    e = ix[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
    e = np.unique(np.sort(e[e[:, 0] != e[:, 1]], axis=1), axis=0)
    way = coo_matrix((np.linalg.norm(P[e[:, 0]] - P[e[:, 1]], axis=1), e.T), (len(P), len(P))).tocsr()
    far0 = dijkstra(way, directed=False, indices=0)
    far1 = dijkstra(way, directed=False, indices=int(np.argmax(far0)))
    row = np.argsort(far1, kind="stable")
    step = np.linalg.norm(np.diff(P[row], axis=0), axis=1)
    same = np.empty(len(P), int)  # rows next to each other that are one and the same
    same[row] = np.r_[0, np.cumsum(step > min(tol, 0.25 * np.median(step)))]
    if same.max() < len(P) - 1:
        n = np.bincount(node, minlength=len(P)).astype(float)
        P = np.stack([np.bincount(same, n * P[:, k]) for k in (0, 1)], 1) / np.bincount(same, n)[:, None]
        node, ix, row = same[node], same[ix], np.arange(len(P))
    at = np.empty(len(P), int)
    at[row] = np.arange(len(P))
    out, w = [], np.zeros(len(m.V))
    k = at[ix]
    parts = _profile(P[row], tol)
    two = [b - a == 1 for a, b, _, _ in parts]  # several steps on end that nothing goes through: no answer
    vague = [any(all(two[max(j, 0) : j + 3]) and 0 <= j <= len(two) - 3 for j in (i - 2, i - 1, i)) for i in range(len(two))]
    for (a, b, prof, ws), skip in zip(parts, vague):
        if skip:
            continue
        T2 = band[((k >= a) & (k <= b) & np.isfinite(np.r_[ws, 0][np.clip(k - a, -1, len(ws))])).all(1)]
        if len(T2) < 8:
            continue
        i2 = np.unique(m.F[T2])
        w[i2] = ws[at[node[np.searchsorted(ids, i2)]] - a]
        if len(short):  # corners in no long row, yet on the same curve
            has = ws[np.isfinite(ws)]
            t = np.linspace(has.min(), has.max(), 2001)
            C, X = prof(t), np.c_[far[short], z[short]]
            j = np.clip(cKDTree(C).query(X)[1], 1, len(t) - 2)
            e = C[j + 1] - C[j - 1]
            step = ((X - C[j]) * e).sum(1) / np.maximum((e * e).sum(1), 1e-30)
            t = np.clip(t[j] + step * (t[2] - t[0]), t[0], t[-1])
            on = np.linalg.norm(prof(t) - X, axis=1) < tol
            here = np.zeros(len(m.V), bool)
            here[i2] = here[short[on]] = True
            w[short[on]] = t[on]
            more = whole[here[m.F[whole]].all(1)]
            own = np.zeros(len(m.F), bool)
            own[T2] = True
            more = more[own[more] | ~_ends(m, more, d, w)]
            T2 = np.array(sorted(t for p in _pieces(more, m.nb, lambda t, i: True) if own[p].any() for t in p))
        out += _cover(m, T2, path, prof, u, w, path.closed)
    return out
