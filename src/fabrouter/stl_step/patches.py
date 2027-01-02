"""Smooth faces for what is no plane, cylinder, cone, sphere or torus.

A free-form area is unrolled flat (least-squares conformal map), and one smooth B-spline surface is fitted through its
vertices, which a CAD export puts on the true surface. The fit is measured; what does not fit is split or left alone."""

from __future__ import annotations

import collections
import functools
import heapq
import math

import numpy as np
from scipy.interpolate import BSpline
from scipy.linalg import LinAlgError, solveh_banded
from scipy.sparse import coo_matrix, csr_matrix, diags, eye, kron, vstack
from scipy.sparse.linalg import splu
from scipy.spatial import cKDTree

DEG = 3


def _basis(t, x, d=0):
    """Sparse matrix of the B-spline basis functions (or their derivative) on knots t at x."""
    x = np.clip(x, t[DEG], t[-DEG - 1])
    if d == 0:
        return BSpline.design_matrix(x, t, DEG).tocsr()
    n = len(t) - DEG - 1
    low = BSpline.design_matrix(x, t[1:-1], DEG - 1).tocsr()  # n - 1 functions of one degree less
    w = DEG / np.maximum(t[DEG + 1 : DEG + n] - t[1:n], 1e-15)
    D = coo_matrix(
        (np.r_[-w, w], (np.r_[np.arange(n - 1), np.arange(n - 1)], np.r_[np.arange(n - 1), np.arange(1, n)])),
        shape=(n - 1, n),
    )
    return (low @ D).tocsr()


def _four(t, x, d=0):
    """The four basis functions (or their derivatives) that are not zero at each x, and the number of the first."""
    x = np.clip(x, t[DEG], t[-DEG - 1])
    k = np.clip(np.searchsorted(t, x, "right") - 1, DEG, len(t) - DEG - 2)
    N = np.ones((1, len(x)))
    for p in range(1, DEG + 1):
        last = p == DEG and d
        out = np.zeros((p + 1, len(x)))
        for r in range(p):
            hi, lo = t[k + r + 1], t[k + r + 1 - p]
            q = N[r] / np.maximum(hi - lo, 1e-15)
            out[r] += -DEG * q if last else (hi - x) * q
            out[r + 1] += DEG * q if last else (x - lo) * q
        N = out
    return k - DEG, N.T


def _knots(a, b, spans):
    return np.r_[[a] * DEG, np.linspace(a, b, spans + 1), [b] * DEG]


@functools.lru_cache(256)
def _pieces_of(spans):
    """On evenly spaced knots: each span's four basis functions as cubics of the way through it, [span, function, power]."""
    x = np.array([0.1, 0.35, 0.65, 0.9])
    N = _four(_knots(0.0, float(spans), spans), (np.arange(spans)[:, None] + x).ravel())[1].reshape(spans, 4, 4)
    return np.swapaxes(np.linalg.solve(np.broadcast_to(np.vander(x, 4, increasing=True), (spans, 4, 4)), N), 1, 2)


def _even(t):
    step = np.diff(t[DEG:-DEG])
    return bool(np.ptp(step) < 1e-9 * step.max())


def _evenly(t, x, slope):
    """_four() on evenly spaced knots, several times faster: (first, functions, their derivatives or None)."""
    n = len(t) - 2 * DEG - 1
    h = (t[-1] - t[0]) / n
    z = np.minimum(np.maximum((x - t[0]) / h, 0.0), n)
    k = np.minimum(z.astype(int), n - 1)
    w, M = z - k, _pieces_of(n)[k]
    W = np.ones((len(x), 4, 1))
    W[:, 1, 0], W[:, 2, 0], W[:, 3, 0] = w, w * w, w * w * w
    if not slope:
        return k, (M @ W)[:, :, 0], None
    D = np.zeros((len(x), 4, 1))
    D[:, 1, 0], D[:, 2, 0], D[:, 3, 0] = 1 / h, 2 * w / h, 3 * W[:, 2, 0] / h
    return k, (M @ W)[:, :, 0], (M @ D)[:, :, 0]


class Free:
    k = "free"
    a = None
    exact = False  # whether it is the surface itself, not one close to it

    def __init__(s, tu, tv, C, uv, F):
        s.tu, s.tv, s.C = tu, tv, C  # C[i, j] = control point
        s.even = _even(tu) and _even(tv)
        s._seed(uv, F)

    def _seed(s, uv, F):
        k = int(np.clip(math.sqrt(4000 / len(F)), 2, 12))  # points all over the area: where to start a search from
        w = np.array([(i, j, k - i - j) for i in range(k + 1) for j in range(k + 1 - i)]) / k
        s.uv = np.concatenate([uv, np.einsum("wk,tkd->twd", w, uv[F]).reshape(-1, 2)])
        x = s.at(s.uv)
        s.tree = cKDTree(x)
        s.p = x.mean(0)

    def _all(s, uv, ways):
        dA = dB = None
        if s.even:
            i, A, dA = _evenly(s.tu, uv[:, 0], any(du for du, _ in ways))
            j, B, dB = _evenly(s.tv, uv[:, 1], any(dv for _, dv in ways))
        else:
            i, A = _four(s.tu, uv[:, 0])
            j, B = _four(s.tv, uv[:, 1])
        nv = s.C.shape[1]
        near = np.add.outer(np.arange(DEG + 1) * nv, np.arange(DEG + 1)).ravel()
        P = np.take(s.C.reshape(-1, 3), (i * nv + j)[:, None] + near, axis=0)  # the 16 control points of each
        out = []
        for du, dv in ways:
            a = (dA if s.even else _four(s.tu, uv[:, 0], 1)[1]) if du else A
            b = (dB if s.even else _four(s.tv, uv[:, 1], 1)[1]) if dv else B
            out.append((((a[:, :, None] * b[:, None, :]).reshape(-1, 1, len(near))) @ P)[:, 0])
        return out

    def at(s, uv, du=0, dv=0):
        return s._all(uv, [(du, dv)])[0]

    def where(s, x):
        """(u, v) of the surface points closest to x, starting from the nearest mesh vertex."""
        uv = s.uv[s.tree.query(x)[1]].copy()
        lo, hi = np.array([s.tu[0], s.tv[0]]), np.array([s.tu[-1], s.tv[-1]])
        go = np.arange(len(x))
        for _ in range(8):
            q, a, b = s._all(uv[go], [(0, 0), (1, 0), (0, 1)])
            r = x[go] - q
            aa, bb, ab = (a * a).sum(1), (b * b).sum(1), (a * b).sum(1)
            ra, rb = (r * a).sum(1), (r * b).sum(1)
            det = np.maximum(aa * bb - ab * ab, 1e-30)
            st = np.stack([(bb * ra - ab * rb) / det, (aa * rb - ab * ra) / det], 1)
            uv[go] = np.clip(uv[go] + st, lo, hi)
            go = go[np.abs(st).max(1) >= 1e-9 * (hi - lo).max()]
            if not len(go):
                break
        return uv

    def dist(s, x):
        return np.linalg.norm(x - s.at(s.where(x)), axis=1)

    def normal(s, x):
        uv = s.where(x)
        n = np.cross(s.at(uv, 1, 0), s.at(uv, 0, 1))
        return n / np.maximum(np.linalg.norm(n, axis=1), 1e-15)[:, None]

    def geom(s):
        from OCP.Geom import Geom_BSplineSurface
        from OCP.gp import gp_Pnt
        from OCP.TColgp import TColgp_Array2OfPnt
        from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal

        nu, nv = s.C.shape[:2]
        P = TColgp_Array2OfPnt(1, nu, 1, nv)
        for i in range(nu):
            for j in range(nv):
                P.SetValue(i + 1, j + 1, gp_Pnt(*map(float, s.C[i, j])))
        kn = []
        for t in (s.tu, s.tv):
            q = t[DEG:-DEG]
            K, M = TColStd_Array1OfReal(1, len(q)), TColStd_Array1OfInteger(1, len(q))
            for i, x in enumerate(q):
                K.SetValue(i + 1, float(x))
                M.SetValue(i + 1, DEG + 1 if i in (0, len(q) - 1) else 1)
            kn.append((K, M))
        return Geom_BSplineSurface(P, kn[0][0], kn[1][0], kn[0][1], kn[1][1], DEG, DEG, False, False)


def _flatten(V, F):
    """Unroll a piece of surface: (u, v) of every vertex, angles kept as well as possible; None if it folds over."""
    e1 = V[F[:, 1]] - V[F[:, 0]]
    e2 = V[F[:, 2]] - V[F[:, 0]]
    l1 = np.linalg.norm(e1, axis=1)
    x2 = (e1 * e2).sum(1) / l1
    y2 = np.linalg.norm(np.cross(e1, e2), axis=1) / l1
    if l1.min() < 1e-9 or y2.min() < 1e-9:
        return None
    n, m = len(V), len(F)
    w = 1 / np.sqrt(l1 * y2)
    # per triangle: sum of (opposite edge as a complex number) * (u + iv) = 0
    re = np.stack([x2 - l1, -x2, l1], 1) * w[:, None]
    im = np.stack([y2, -y2, np.zeros(m)], 1) * w[:, None]
    I = np.repeat(np.arange(m), 3)
    J = F.ravel()
    R, S = csr_matrix((re.ravel(), (I, J)), (m, n)), csr_matrix((im.ravel(), (I, J)), (m, n))
    A = vstack([csr_matrix(np.zeros((0, 2 * n)))] + [vstack([_h(R, -S), _h(S, R)])]).tocsc()
    a = int(np.argmax(np.linalg.norm(V - V.mean(0), axis=1)))
    b = int(np.argmax(np.linalg.norm(V - V[a], axis=1)))
    pin = np.array([a, b, n + a, n + b])
    val = np.array([0.0, np.linalg.norm(V[a] - V[b]), 0.0, 0.0])
    keep = np.setdiff1d(np.arange(2 * n), pin)
    M = A[:, keep]
    rhs = -A[:, pin] @ val
    try:
        sol = _splu((M.T @ M + 1e-14 * eye(len(keep))).tocsc(), M.T @ rhs)
    except RuntimeError:
        return None
    z = np.zeros(2 * n)
    z[pin], z[keep] = val, sol
    uv = np.stack([z[:n], z[n:]], 1)
    p = uv[F]
    area = (p[:, 1, 0] - p[:, 0, 0]) * (p[:, 2, 1] - p[:, 0, 1]) - (p[:, 1, 1] - p[:, 0, 1]) * (p[:, 2, 0] - p[:, 0, 0])
    if not (area > 0).all() and not (area < 0).all():
        return None
    true = l1 * y2
    ratio = np.abs(area) / true
    if ratio.max() > 400 * ratio.min():
        return None
    uv = uv / math.sqrt(np.abs(area).sum() / true.sum())
    q = uv - uv.mean(0)
    _, ax = np.linalg.eigh(q.T @ q)
    return q @ ax[:, ::-1]


def _h(a, b):
    from scipy.sparse import hstack

    return hstack([a, b])


def _splu(S, y):
    """x with S x = y, for S sparse, symmetric and positive."""
    return splu(S, permc_spec="MMD_AT_PLUS_A", diag_pivot_thresh=0.0, options={"SymmetricMode": True}).solve(y)


def _solve(S, y, ku, kv):
    """The same for a grid of ku x kv unknowns, each tied to the nearest three either way: a band along the diagonal."""
    S = S.tocoo()
    i, j = S.row, S.col
    order = np.arange(ku * kv)
    if kv > ku:
        order = order.reshape(ku, kv).T.ravel()
        place = np.empty_like(order)
        place[order] = np.arange(ku * kv)
        i, j = place[i], place[j]
    w = DEG * min(ku, kv) + DEG
    up = j >= i
    band = np.zeros((w + 1, ku * kv))
    band[w + i[up] - j[up], j[up]] = S.data[up]
    try:
        x = solveh_banded(band, y[order], overwrite_ab=True, check_finite=False)
    except LinAlgError:  # flat to within rounding
        return _splu(S.tocsc(), y)
    out = np.empty_like(x)
    out[order] = x
    return out


def _bend(n, h):
    """Second differences of n control points spaced h apart."""
    return diags([1.0, -2.0, 1.0], [0, 1, 2], shape=(n - 2, n)) / (h * h)


def _guides(V, F):
    """Edges shared by two triangles, as vertex pairs."""
    e = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    e, k = np.unique(e, axis=0, return_counts=True)
    return e[k == 2], np.unique(e[k == 1])


def fit(V, F, N, good, most, cap=np.inf):
    """A smooth surface through the vertices: nearly all within `good` mm and every one within `most`, or None."""
    uv = _flatten(V, F)
    if uv is None:
        return None
    n0 = len(V)
    X, UV, W = V, uv, np.ones(n0)
    inner, border = _guides(V, F)
    if len(border) > 0.8 * n0 and len(inner):  # strips and fans: the edges across them lie on the surface too, or nearly
        w = np.arange(1, 8)[:, None, None] / 8
        X = np.concatenate([V, (V[inner[:, 0]] * w + V[inner[:, 1]] * (1 - w)).reshape(-1, 3)])
        UV = np.concatenate([uv, (uv[inner[:, 0]] * w + uv[inner[:, 1]] * (1 - w)).reshape(-1, 2)])
        W = np.r_[W, np.full(len(X) - n0, 0.02)]
    lo, hi = uv.min(0), uv.max(0)
    pad = 0.02 * (hi - lo).max()
    lo, hi = lo - pad, hi + pad
    size = hi - lo
    cuv = uv[F].mean(1)
    # how far a smooth surface may stand off each triangle: a chord of length L that turns by t has a sag of about L*t/8
    edge = np.linalg.norm(V[F] - np.roll(V[F], 1, 1), axis=2).max(1)
    turn = np.zeros(len(F))
    pairs, at = [], {}
    for t, tri in enumerate(F.tolist()):
        for i in range(3):
            e = (min(tri[i], tri[i - 1]), max(tri[i], tri[i - 1]))
            if e in at:
                pairs.append((at[e], t))
            at[e] = t
    if pairs:
        p, q = np.array(pairs).T
        w = np.arccos(np.clip((N[p] * N[q]).sum(1), -1, 1))
        for _ in range(2):  # and what the neighbours turn: the two halves of a flat strip do not bend at their diagonal
            np.maximum.at(turn, p, w)
            np.maximum.at(turn, q, w)
            w = np.maximum(turn[p], turn[q])
    room = np.minimum(0.4 * edge * turn, cap) + good
    inside = np.array([[1, 1, 1], [2, 2, 0], [0, 2, 2], [2, 0, 2], [4, 1, 1], [1, 4, 1], [1, 1, 4]], float)
    inside /= inside.sum(1, keepdims=True)
    puv = np.einsum("wk,tkd->wtd", inside, uv[F])
    pxyz = np.einsum("wk,tkd->wtd", inside, V[F])
    step = size.max() / 4
    while True:
        nu, nv = (int(max(1, min(80, round(x / step)))) for x in size)
        tu, tv = _knots(lo[0], hi[0], nu), _knots(lo[1], hi[1], nv)
        A, B = _basis(tu, UV[:, 0]), _basis(tv, UV[:, 1])
        ku, kv = nu + DEG, nv + DEG
        i = np.repeat(np.arange(len(UV)), (DEG + 1) ** 2)
        a, b = A.tocoo(), B.tocoo()
        ai, av = a.col.reshape(-1, DEG + 1), a.data.reshape(-1, DEG + 1)
        bi, bv = b.col.reshape(-1, DEG + 1), b.data.reshape(-1, DEG + 1)
        M = csr_matrix(
            ((av[:, :, None] * bv[:, None, :]).ravel(), (i, (ai[:, :, None] * kv + bi[:, None, :]).ravel())),
            (len(UV), ku * kv),
        )
        hu, hv = size[0] / nu, size[1] / nv
        Du, Dv = _bend(ku, hu), _bend(kv, hv)
        Gu = diags([-1.0, 1.0], [0, 1], shape=(ku - 1, ku)) / hu
        Gv = diags([-1.0, 1.0], [0, 1], shape=(kv - 1, kv)) / hv
        P = kron(Du.T @ Du, eye(kv)) + kron(eye(ku), Dv.T @ Dv) + 2 * kron(Gu.T @ Gu, Gv.T @ Gv)
        MW = diags(W * W) @ M
        G, y = M.T @ MW + 1e-13 * eye(ku * kv), MW.T @ X
        for stiff in (1e-7, 1e-5, 1e-3):
            lam = stiff * len(uv) / (ku * kv) * min(hu, hv) ** 4
            C = _solve(G + lam * P, y, ku, kv)
            off = np.linalg.norm((M @ C)[:n0] - V, axis=1)
            if not (off.max() < most and np.quantile(off, 0.95) < good):
                break
            s = Free(tu, tv, C.reshape(ku, kv, 3), uv, F)
            n = np.cross(s.at(cuv, 1, 0), s.at(cuv, 0, 1))
            ln = np.linalg.norm(n, axis=1)
            side = (n * N).sum(1) / np.maximum(ln, 1e-15)
            sg = 1 if np.median(side) > 0 else -1
            bulge = np.linalg.norm(s.at(puv.reshape(-1, 2)).reshape(pxyz.shape) - pxyz, axis=2).max(0)
            if (side * sg > 0.85).mean() > 0.97 and (bulge < room).all():
                return s, sg
        if max(nu, nv) >= 80 or nu * nv > 2500 or step < size.max() / 70:
            return None
        step /= 1.7


def _cap(m):
    """How far a patch may stand off the mesh at most: half of what the check of the finished part allows."""
    return max(0.15, 1.5e-3 * m.diag)


def _pieces(T, nb, ok):
    """Connected pieces of the triangles T; ok(t, i) says whether t's i-th edge may be crossed."""
    left = set(T.tolist())
    out = []
    while left:
        st = [left.pop()]
        c = [st[0]]
        while st:
            t = st.pop()
            for i, q in enumerate(nb[t].tolist()):
                if q in left and ok(t, i):
                    left.discard(q)
                    c.append(q)
                    st.append(q)
        out.append(np.array(sorted(c)))
    return out


def _outline(T, F, nb, V):
    """Border loops of the triangles T as vertex lists, and whether each vertex touches the border once."""
    inside = set(T.tolist())
    nx = collections.defaultdict(list)
    for t in T.tolist():
        for i in range(3):
            if int(nb[t, i]) not in inside:
                nx[int(F[t, i])].append(int(F[t, (i + 1) % 3]))
    clean = all(len(v) == 1 for v in nx.values())
    loops = []
    while nx:
        a = next(iter(nx))
        lp = []
        while nx.get(a):
            lp.append(a)
            b = nx[a].pop()
            if not nx[a]:
                del nx[a]
            a = b
        loops.append(lp)
    return loops, clean


def _cut(T, F, nb, V, avoid=()):
    """Edges of the shortest way through T from one border to another (or across), away from `avoid`."""
    loops, _ = _outline(T, F, nb, V)
    if not loops:
        return None
    L = [np.linalg.norm(np.diff(V[lp + lp[:1]], axis=0), axis=1).sum() for lp in loops]
    outer = loops[int(np.argmax(L))]
    adj = collections.defaultdict(set)
    for t in T.tolist():
        for i in range(3):
            a, b = int(F[t, i]), int(F[t, (i + 1) % 3])
            adj[a].add(b)
            adj[b].add(a)
    if len(loops) > 1:
        src, dst = set(outer), {v for lp in loops if lp is not outer for v in lp}
    else:  # one border: from its middle to the point opposite
        d = np.r_[0, np.cumsum(np.linalg.norm(np.diff(V[outer], axis=0), axis=1))]
        k = len(outer)
        q = [int(np.searchsorted(d, d[-1] * f)) % k for f in (0, 0.25, 0.5, 0.75)]
        best = min(((q[0], q[2]), (q[1], q[3])), key=lambda z: np.linalg.norm(V[outer[z[0]]] - V[outer[z[1]]]))
        src, dst = {outer[best[0]]}, {outer[best[1]]}
    far = V[list(avoid)].mean(0) if len(avoid) else None
    if far is not None and len(loops) > 1:
        r = np.linalg.norm(V[outer] - far, axis=1)
        src = {outer[int(np.argmax(r))]}
    dist = dict.fromkeys(src, 0.0)
    back = {}
    heap = [(0.0, v) for v in src]
    heapq.heapify(heap)
    while heap:
        d, v = heapq.heappop(heap)
        if d > dist[v]:
            continue
        if v in dst:
            way = [v]
            while v in back:
                v = back[v]
                way.append(v)
            return way
        for w in adj[v]:
            z = d + float(np.linalg.norm(V[v] - V[w]))
            if z < dist.get(w, 1e99):
                dist[w], back[w] = z, v
                heapq.heappush(heap, (z, w))
    return None


def cover(m, T, good, most, left, depth=0):
    """[(triangles, surface, side)] for the free-form triangles T; parts that fit nothing are left out."""
    if len(T) < 4 or not left():
        return []
    F, nb, V = m.F, m.nb, m.V
    loops, clean = _outline(T, F, nb, V)
    if clean and len(loops) == 1:
        ids, ix = np.unique(F[T], return_inverse=True)
        r = fit(V[ids], ix.reshape(-1, 3), m.N[T], good, most, _cap(m))
        if r:
            return [(T, *r)]
    if depth >= 6:
        return []
    q = nb[T]
    inside = np.isin(q, T)
    turn = np.arccos(np.clip(np.einsum("ij,ikj->ik", m.N[T], m.N[q]), -1, 1))
    real = turn[inside & (turn > 1e-3)]
    if len(real):
        usual, top = np.median(real), real.max()
        row = {int(t): k for k, t in enumerate(T)}
        ways = []
        if top > 1.8 * usual and top > math.radians(1):  # first along its sharpest creases, if some stand out
            ways += [lambda t, i: turn[row[int(t)], i] < (top + usual) / 2, lambda t, i: turn[row[int(t)], i] < 1.5 * usual]
        # then where it runs into a flat or a flatter part: the fold there is about half the usual one
        ways.append(lambda t, i: not 1e-3 < turn[row[int(t)], i] < 0.65 * usual)
        for ok in ways:
            ps = _pieces(T, nb, ok)
            if len(ps) > 1 and max(len(p) for p in ps) >= 4:
                return [z for p in ps for z in cover(m, p, good, most, left, depth + 1)]
    walls = set()
    first = _cut(T, F, nb, V)
    ways = [first] if first else []
    if first and len(loops) > 1:  # a ring takes two cuts
        w = _cut(T, F, nb, V, first)
        ways += [w] if w else []
    for w in ways:
        walls |= {frozenset(z) for z in zip(w, w[1:])}
    if not walls:
        return []
    ps = _pieces(T, nb, lambda t, i: frozenset((int(F[t, i]), int(F[t, (i + 1) % 3]))) not in walls)
    if len(ps) < 2 and len(loops) < 2:
        return []
    return [z for p in ps for z in cover(m, p, good, most, left, depth + 1)]


def joined(m, T, good, most, left):
    """cover(), with neighbouring parts that also fit as one surface put together again."""
    parts = [list(p) for p in cover(m, T, good, most, left)]
    home = np.full(len(m.F), -1)
    for k, p in enumerate(parts):
        home[p[0]] = k
    failed = set()
    while len(parts) > 1 and left():
        fold = collections.defaultdict(list)  # how sharply two parts meet
        for k, p in enumerate(parts):
            if p is None:
                continue
            q = m.nb[p[0]]
            j = home[q]
            w = np.arccos(np.clip(np.einsum("ij,ikj->ik", m.N[p[0]], m.N[q]), -1, 1))
            for z in np.unique(j[(j > k)]):
                fold[k, int(z)] = float(w[j == z].max())
        todo = sorted((w, k) for k, w in fold.items() if k not in failed)
        if not todo:
            break
        done = set()
        for _, (a, b) in todo:
            if a in done or b in done or not left():
                continue
            U = np.concatenate([parts[a][0], parts[b][0]])
            loops, clean = _outline(U, m.F, m.nb, m.V)
            r = None
            if clean and len(loops) == 1:
                ids, ix = np.unique(m.F[U], return_inverse=True)
                r = fit(m.V[ids], ix.reshape(-1, 3), m.N[U], good, most, _cap(m))
            if r is None:
                failed.add((a, b))
                continue
            done |= {a, b}
            parts[a], parts[b] = [U, *r], None
            home[U] = a
            failed = {z for z in failed if a not in z and b not in z}
        if not done and all(k in failed for k in fold):
            break
    return [tuple(p) for p in parts if p is not None]
