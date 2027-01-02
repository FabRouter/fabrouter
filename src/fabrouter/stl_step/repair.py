"""Small faults of meshes as CAD programs export them, put right before converting: a face that was left out, and pairs
of triangles lying back to back. An exporter that fails does so on one face at a time, so the borders are explained by as
few lost faces as possible: two round borders facing each other are the ends of one cone or cylinder (a lost countersink
must not become a plug), any other flat border is that of a flat face, unless the mesh goes on in that plane: then
something was cut there. What is neither, or could be both, stays open, and the mesh refused."""
from __future__ import annotations

import collections

import numpy as np

FLAT = 2e-3  # mm a border may leave its plane


def _weld(tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Shared corners and the triangles between them; those with two corners in one place are left out."""
    V, ix = np.unique(np.round(tris.reshape(-1, 3), 5), axis=0, return_inverse=True)
    F = ix.reshape(-1, 3)
    return V, F[(F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 2] != F[:, 0])]


def _flaps(F: np.ndarray) -> np.ndarray:
    """Without the pairs of triangles on the same three corners that face opposite ways: they enclose nothing."""
    low = np.argmin(F, axis=1)
    turned = np.stack([F[np.arange(len(F)), (low + i) % 3] for i in range(3)], 1)
    at: dict = collections.defaultdict(list)
    gone = np.zeros(len(F), bool)
    for t, (a, b, c) in enumerate(turned.tolist()):
        other = at.get((a, c, b))
        if other:
            gone[[t, other.pop()]] = True
        else:
            at[a, b, c].append(t)
    return F[~gone]


def _loops(F: np.ndarray) -> list[list[int]] | None:
    """The borders of the holes, each running the way a face that closes it has to; None where they meet or cross."""
    half = collections.Counter((a, b) for f in F.tolist() for a, b in zip(f, f[1:] + f[:1]))
    if max(half.values(), default=0) > 1:
        return None
    follow: dict = {}
    for a, b in half:
        if (b, a) not in half:
            if b in follow:
                return None
            follow[b] = a
    loops = []
    while follow:
        first, at = follow.popitem()
        loop = [first]
        while at != first:
            loop.append(at)
            if at not in follow:
                return None
            at = follow.pop(at)
        loops.append(loop)
    return loops


def _cap(V: np.ndarray, rings: list[list[int]]) -> np.ndarray | None:
    """Triangles of the flat face with the border rings[0] and the holes rings[1:], on those corners only."""
    import cadquery as cq

    wires = [cq.Wire.makePolygon([cq.Vector(*V[i]) for i in r], close=True) for r in rings]
    face = cq.Face.makeFromWires(wires[0], wires[1:])
    x, tris = face.tessellate(1.0, 1.0)
    ids = np.array([i for r in rings for i in r])
    gap = np.linalg.norm(np.array([p.toTuple() for p in x])[:, None] - V[ids][None], axis=2)
    if gap.min(1).max() > 1e-4:
        return None
    T = ids[gap.argmin(1)][np.array(tris)]
    want = {(r[i - 1], r[i]) for r in rings for i in range(len(r))}
    for turn in (T, T[:, ::-1]):
        half = {(a, b) for f in turn.tolist() for a, b in zip(f, f[1:] + f[:1])}
        if {e for e in half if e[::-1] not in half} == want and len(half) == 3 * len(turn):
            return turn
    return None


def _faces(V: np.ndarray, loops: list[list[int]]) -> list[list[list[int]]] | None:
    """The flat faces the borders belong to, each as its outer border and the ones inside it; None if any is not flat."""
    flat = []
    for r in loops:
        x = V[r]
        n = np.cross(x - x[0], np.roll(x, -1, 0) - x[0]).sum(0)  # twice its area, along the way it turns
        size = float(np.linalg.norm(n))
        if len(r) < 3 or size < 1e-9:
            return None
        n = n / size
        if np.abs((x - x.mean(0)) @ n).max() > FLAT:
            return None
        flat.append((size, r, n, x.mean(0)))
    flat.sort(key=lambda z: -z[0])
    faces: list = []
    for _, r, n, c in flat:
        for outer, n0, c0 in faces:  # inside a larger one in the same plane, and turning the other way: its hole
            if n @ n0 < -0.9999 and abs((c - c0) @ n0) < FLAT and _inside(V[r[0]], V[outer[0]], n0):
                outer.append(r)
                break
        else:
            faces.append(([r], n, c))
    return [f[0] for f in faces]


def _round(V: np.ndarray, ring: list[int]) -> tuple[np.ndarray, np.ndarray, float] | None:
    """(centre, the way it turns, radius) of a border that is a circle, or as good as one."""
    x = V[ring]
    n = np.cross(x - x[0], np.roll(x, -1, 0) - x[0]).sum(0)
    if len(ring) < 8 or np.linalg.norm(n) < 1e-9:
        return None
    n = n / np.linalg.norm(n)
    c = x.mean(0)
    u = x[0] - c - ((x[0] - c) @ n) * n
    u = u / np.linalg.norm(u)
    v = np.cross(n, u)
    q = np.c_[(x - c) @ u, (x - c) @ v]  # the corners may be spaced unevenly: their mean is not the centre
    w = np.linalg.lstsq(np.c_[2 * q, np.ones(len(q))], (q * q).sum(1), rcond=None)[0]
    c = c + w[0] * u + w[1] * v
    r = np.linalg.norm(x - c, axis=1)
    if np.ptp(r) > 0.02 * r.mean() or np.abs((x - c) @ n).max() > max(FLAT, 0.02 * r.mean()):
        return None
    return c, n, float(r.mean())


def _opens(V: np.ndarray, F: np.ndarray, loops: list[list[int]]) -> list[bool]:
    """Of each border, whether the mesh goes on in its plane: it is an opening in a flat face, not the edge of one."""
    beside = {(a, b): t for t, f in enumerate(F.tolist()) for a, b in zip(f, f[1:] + f[:1])}
    out = []
    for r in loops:
        x = V[r]
        n = np.cross(x - x[0], np.roll(x, -1, 0) - x[0]).sum(0)
        n = n / max(float(np.linalg.norm(n)), 1e-12)
        T = V[F[[beside[r[i], r[i - 1]] for i in range(len(r))]]]
        m = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
        size = np.linalg.norm(m, axis=1)
        out.append(bool((m @ n > 0.9999 * size)[size > 1e-9].any()))
    return out


def _bands(
    V: np.ndarray, F: np.ndarray, loops: list[list[int]], opens: list[bool]
) -> tuple[list[np.ndarray], list[int]] | None:
    """The cones and cylinders lost between two round borders each, as triangles, and which borders are left over. None
    if two borders could be a lost cone as well as two lost ends."""
    from scipy.spatial import cKDTree

    known = [_round(V, r) for r in loops]
    pairs = []
    for i, a in enumerate(known):
        for j, b in enumerate(known[:i]):
            if a is None or b is None or a[1] @ b[1] > -0.999:
                continue
            far = (b[0] - a[0]) @ a[1]
            aside = np.linalg.norm(b[0] - a[0] - far * a[1])
            big = max(a[2], b[2])
            if 1e-3 < abs(far) and aside < 0.1 * big:
                pairs.append((abs(far) + abs(a[2] - b[2]), i, j))
    bands, used = [], set()
    near = cKDTree(V[F].mean(1))
    for _, i, j in sorted(pairs):
        if i in used or j in used:
            continue
        band = _stitch(V, loops[i], loops[j], known[i])
        if band is None:
            continue
        x = V[band].mean(1)
        size = np.linalg.norm(V[band] - x[:, None], axis=2).max()
        close = [F[k] for k in near.query_ball_point(x[0], size) if abs(_off(V[F[k]], x[0])) < FLAT]
        if any(_covers(V[f], x[0]) for f in close):
            continue  # that wall is there: what is missing are its two ends
        if not opens[i] and not opens[j] and _shells(F, [loops[i], loops[j]]) == 1:
            return None
        bands.append(band)
        used |= {i, j}
    return bands, [k for k in range(len(loops)) if k not in used]


def _off(tri: np.ndarray, p: np.ndarray) -> float:
    n = np.cross(tri[1] - tri[0], tri[2] - tri[0])
    size = float(np.linalg.norm(n))
    return float((p - tri[0]) @ n) / size if size > 1e-12 else np.inf


def _covers(tri: np.ndarray, p: np.ndarray) -> bool:
    n = np.cross(tri[1] - tri[0], tri[2] - tri[0])
    return all(np.cross(tri[(i + 1) % 3] - tri[i], p - tri[i]) @ n >= -1e-9 for i in range(3))


def _stitch(V: np.ndarray, one: list[int], two: list[int], ring: tuple) -> np.ndarray | None:
    """Triangles from one border to the other, each corner joined to those at the same angle round the axis."""
    c, n, _ = ring
    u = V[one[0]] - c
    u = u - (u @ n) * n
    u = u / np.linalg.norm(u)
    v = np.cross(n, u)

    def turned(r: list[int]) -> tuple[list[int], np.ndarray]:
        q = V[r] - c
        t = np.arctan2(q @ v, q @ u) % (2 * np.pi)
        t[t > 2 * np.pi - 1e-6] = 0
        k = int(np.argmin(t))
        return r[k:] + r[:k], np.r_[t[k:], t[:k]]

    a, ta = turned(one)
    b, tb = turned(two[::-1])
    if (np.diff(ta) <= 0).any() or (np.diff(tb) <= 0).any():
        return None
    ta, tb = np.r_[ta, ta[0] + 2 * np.pi], np.r_[tb, tb[0] + 2 * np.pi]
    i = j = 0
    out = []
    while i < len(a) or j < len(b):
        if j == len(b) or i < len(a) and ta[i] + ta[i + 1] <= tb[j] + tb[j + 1]:
            out.append((a[i], a[(i + 1) % len(a)], b[j % len(b)]))
            i += 1
        else:
            out.append((a[i % len(a)], b[(j + 1) % len(b)], b[j]))
            j += 1
    return np.array(out)


def _shells(F: np.ndarray, loops: list[list[int]]) -> int:
    """How many separate pieces of surface the borders lie on."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    n = int(F.max()) + 1
    e = np.concatenate([F[:, [0, 1]], F[:, [1, 2]]])
    _, part = connected_components(coo_matrix((np.ones(len(e)), (e[:, 0], e[:, 1])), (n, n)), directed=False)
    return len({int(part[r[0]]) for r in loops})


def _inside(p: np.ndarray, ring: np.ndarray, n: np.ndarray) -> bool:
    a = ring - p
    b = np.roll(a, -1, 0)
    return abs(np.arctan2(np.cross(a, b) @ n, (a * b).sum(1)).sum()) > np.pi


def repair(tris: np.ndarray) -> tuple[np.ndarray, list[dict]]:
    """(triangles, the faces put back, each with its kind and where it is). The mesh comes back unchanged if it is closed
    already, or if anything about its holes is not plain."""
    V, F = _weld(tris)
    kept = _flaps(F)
    loops = _loops(kept) if len(kept) else None
    if loops is None:
        return tris, []
    try:
        opens = _opens(V, kept, loops)
        found = _bands(V, kept, loops, opens)
        if found is None or any(opens[k] for k in found[1]):
            return tris, []
        bands, rest = found[0], [loops[k] for k in found[1]]
        whole = np.concatenate([kept, *bands])
        faces = _faces(V, rest)
        # flats that close two separate pieces of surface would make two bodies, or a hollow, of one
        if faces is None or rest and _shells(whole, rest) > 1:
            return tris, []
        caps = [_cap(V, f) for f in faces]
    except Exception:  # noqa: BLE001 - a border no face can be made from stays open
        return tris, []
    if any(c is None for c in caps) or not bands and not caps and len(kept) == len(F):
        return tris, []
    whole = np.concatenate([whole, *caps])
    if _loops(whole) != []:
        return tris, []
    put = [{"kind": kind, "location_mm": [round(float(z), 2) for z in V[np.unique(T)].mean(0)]}
           for kind, Ts in (("round", bands), ("flat", caps)) for T in Ts]
    return V[whole], put
