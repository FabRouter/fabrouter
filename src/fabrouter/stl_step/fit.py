"""How well a STEP solid fits the mesh it was made from. Every conversion has to pass this, whoever made it."""
from __future__ import annotations

import cadquery as cq
import numpy as np

SAMPLES = 600


def _to_triangles(points: np.ndarray, tris: np.ndarray) -> np.ndarray:
    """Distance from each point to the nearest triangle."""
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    lo, hi, mid = tris.min(1), tris.max(1), tris.mean(1)
    out = np.empty(len(points))
    for i, p in enumerate(points):
        near = ((mid - p) ** 2).sum(1).min()  # no farther than the nearest centre
        box = (np.maximum(np.maximum(lo - p, p - hi), 0) ** 2).sum(1)
        k = np.where(box <= near + 1e-12)[0]
        A, B, C = a[k], b[k], c[k]
        ab, ac, ap = B - A, C - A, p - A
        n = np.cross(ab, ac)
        nn = (n * n).sum(1)
        flat = nn > 1e-24
        nn = np.where(flat, nn, 1)
        v, w = (np.cross(ap, ac) * n).sum(1) / nn, (np.cross(ab, ap) * n).sum(1) / nn
        d = np.where(flat & (v >= 0) & (w >= 0) & (v + w <= 1), (ap * n).sum(1) ** 2 / nn, np.inf)
        for x, y in ((A, B), (B, C), (C, A)):
            e = y - x
            t = np.clip(((p - x) * e).sum(1) / np.maximum((e * e).sum(1), 1e-24), 0, 1)
            d = np.minimum(d, ((x + t[:, None] * e - p) ** 2).sum(1))
        out[i] = d.min()
    return np.sqrt(out)


def _areas(tris: np.ndarray) -> np.ndarray:
    return np.linalg.norm(np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]), axis=1) / 2


def _volume(tris: np.ndarray) -> float:
    return float(np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum() / 6)


def measure(shape: cq.Shape, tris: np.ndarray) -> tuple[dict, str | None]:
    """({corners_mm, surface_mm, volume_pct}, what is wrong or None). corners_mm: how far the mesh's corners lie from
    the solid at most; surface_mm: how far the solid's surface lies from the mesh at most (a coarse mesh cuts across
    curves, so this one is never quite zero). Both on the same sample every time."""
    points = np.unique(tris.reshape(-1, 3), axis=0)
    diag = float(np.linalg.norm(points.max(0) - points.min(0)))
    fit: dict = {}
    if not shape.Solids() or not shape.isValid():
        return fit, "the result is not a valid solid"
    mesh_volume = abs(_volume(tris))
    fit["volume_pct"] = round(100 * (shape.Volume() / mesh_volume - 1), 3) if mesh_volume else 0.0
    tol, parts = max(0.003, 2e-5 * diag), []
    shape.mesh(tol, 0.15)
    for f in shape.Faces():
        v, t = f.tessellate(tol, 0.15)
        x = np.array([p.toTuple() for p in v])[np.array(t, int)] if t else np.zeros((0, 3, 3))
        area = f.Area()
        if abs(_areas(x).sum() - area) > 0.05 * area + 1e-3 * diag * diag * 0.01:
            return fit, "a face of the result does not hold together"
        parts.append(x)
    skin = np.concatenate(parts)
    pick = np.random.default_rng(0)
    some = points[pick.choice(len(points), min(SAMPLES, len(points)), False)]
    fit["corners_mm"] = round(float(_to_triangles(some, skin).max()), 4)
    w = _areas(skin)
    on = pick.choice(len(skin), min(SAMPLES, int((w > 0).sum())), False, w / w.sum())
    fit["surface_mm"] = round(float(_to_triangles(skin[on].mean(1), tris).max()), 4)
    if fit["corners_mm"] > max(0.1, 5e-4 * diag):
        return fit, f"the result is up to {fit['corners_mm']:.2f} mm off the mesh"
    if fit["surface_mm"] > max(0.3, 3e-3 * diag):
        return fit, f"the result is up to {fit['surface_mm']:.2f} mm off the mesh"
    if abs(fit["volume_pct"]) > 1.0:
        return fit, f"the volume differs from the mesh by {fit['volume_pct']:+.1f}%"
    return fit, None
