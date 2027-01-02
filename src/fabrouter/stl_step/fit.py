"""How well a STEP solid fits the mesh it was made from. Every conversion has to pass this, whoever made it."""
from __future__ import annotations

import cadquery as cq
import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepTools import BRepTools
from OCP.GProp import GProp_GProps
from OCP.TopLoc import TopLoc_Location

SAMPLES = 600
DENSE = 20000  # triangles for one face: finer than any viewer draws it, and slow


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


def drawn(f: cq.Face, tol: float, diag: float) -> np.ndarray | None:
    """The face as triangles, or None when they do not cover it."""
    where = TopLoc_Location()
    t = BRep_Tool.Triangulation_s(f.wrapped, where)
    if t is None:  # once is enough: asking again would mesh it anew
        f.mesh(tol, 0.15)
        t = BRep_Tool.Triangulation_s(f.wrapped, where)
    if t is None or not t.NbTriangles():
        x = np.zeros((0, 3, 3))
    else:
        move = where.Transformation()
        v = np.array([t.Node(i).Transformed(move).Coord() for i in range(1, t.NbNodes() + 1)])
        x = v[np.array([t.Triangle(i).Get() for i in range(1, t.NbTriangles() + 1)], int) - 1]
    area = f.Area()
    rim = sum(e.Length() for e in f.Edges())  # measured with straight pieces, a border is up to tol off all along
    if abs(_areas(x).sum() - area) > 0.05 * area + 1e-5 * diag * diag + 2 * tol * rim:
        return None
    return x if _on_surface(f, x, tol) else None


def draws(f: cq.Face) -> bool:
    """Whether a round face can be drawn at every fineness a viewer may ask for. One whose seam is a millionth off can
    come out right at one and empty at the next."""
    if f.geomType() in ("PLANE", "BSPLINE"):
        return True
    f, area = cq.Shape.cast(f.copy().wrapped), f.Area()
    n, was = 0, 1.0
    for tol, angle in ((0.1, 0.3), (0.05, 0.2), (0.02, 0.1), (0.01, 0.12), (0.02, 0.04), (0.004, 0.04)):
        if n * max(1.0, was / angle) ** 2 > DENSE:
            continue
        BRepTools.Clean_s(f.wrapped)
        BRepMesh_IncrementalMesh(f.wrapped, tol, False, angle, False)
        t = BRep_Tool.Triangulation_s(f.wrapped, TopLoc_Location())
        if t is None or not t.NbTriangles():
            return False
        n, was = t.NbTriangles(), angle
        drawing = GProp_GProps()
        BRepGProp.SurfaceProperties_s(f.wrapped, drawing, False, True)  # the area of the triangles, not of the face
        if not 0.6 < drawing.Mass() / area < 1.4:
            return False
    return True


def _on_surface(f: cq.Face, x: np.ndarray, tol: float) -> bool:
    """Whether the largest triangles drawn for a round face lie along it. With a badly placed seam they cut across the
    inside instead, in every program that opens the file."""
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.gp import gp_Pnt

    if not len(x) or f.geomType() not in ("CYLINDER", "CONE", "SPHERE", "TORUS"):
        return True
    s = BRep_Tool.Surface_s(f.wrapped)
    room = 10 * tol + 0.02 * float(np.linalg.norm(np.ptp(x.reshape(-1, 3), axis=0)))
    for p in x[np.argsort(-_areas(x))[:6]].mean(1):
        q = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, p)), s)
        if q.NbPoints() and q.LowerDistance() > room:
            return False
    return True


def _nearest(shape: cq.Shape, points: np.ndarray, rough: np.ndarray) -> float:
    """The largest distance from the points to the solid. rough: the distances to its drawing, which is only close to
    the surface; whichever points look far off are measured again, on the surface itself."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt

    far = 0.0
    shells = shape.Shells()
    for i, k in enumerate(np.argsort(-rough)):
        if rough[k] <= max(far, 0.01):
            break
        if i == 200:
            return max(far, float(rough[k]))
        v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, points[k]))).Vertex()
        real = min(BRepExtrema_DistShapeShape(v, s.wrapped).Value() for s in shells)
        far = max(far, min(real, float(rough[k])))  # on a ball the CAD kernel is sometimes far too high
    return max(far, float(min(rough.max(), 0.01)))


def measure(shape: cq.Shape, tris: np.ndarray, sag: tuple = (0.0, 0.0)) -> tuple[dict, str | None]:
    """({corners_mm, surface_mm, volume_pct}, what is wrong or None). corners_mm: how far the mesh's corners lie from
    the solid at most; surface_mm: how far the solid's surface lies from the mesh at most (a coarse mesh cuts across
    curves, so this one is never quite zero). Both on the same sample every time.

    sag: (mm, mm3) by which a coarse mesh is known to cut across surfaces that its corners settle exactly."""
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
        x = drawn(f, tol, diag)
        if x is None:
            return fit, "a face of the result does not hold together"
        parts.append(x)
    skin = np.concatenate(parts)
    pick = np.random.default_rng(0)
    some = points[pick.choice(len(points), min(SAMPLES, len(points)), False)]
    fit["corners_mm"] = round(_nearest(shape, some, _to_triangles(some, skin)), 4)
    w = _areas(skin)
    on = pick.choice(len(skin), min(SAMPLES, int((w > 0).sum())), False, w / w.sum())
    fit["surface_mm"] = round(float(_to_triangles(skin[on].mean(1), tris).max()), 4)
    if fit["corners_mm"] > max(0.1, 5e-4 * diag):
        return fit, f"the result is up to {fit['corners_mm']:.2f} mm off the mesh"
    if fit["surface_mm"] > max(0.3, 3e-3 * diag) + 1.1 * sag[0]:
        return fit, f"the result is up to {fit['surface_mm']:.2f} mm off the mesh"
    if abs(shape.Volume() - mesh_volume - sag[1]) > 0.01 * mesh_volume + 0.2 * abs(sag[1]):
        return fit, f"the volume differs from the mesh by {fit['volume_pct']:+.1f}%"
    return fit, None
