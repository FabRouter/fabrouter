"""A shaded isometric preview of a part as a PNG, so an agent (and the person) can see what was built and catch
a wrong shape before pricing or ordering it. Pure numpy (a CadQuery dependency) plus zlib: no imaging library.

The part is tessellated face by face, viewed from the front-right-top (+X, -Y, +Z), z-buffered, flat-shaded,
and outlined wherever two CAD faces meet or the depth jumps.
"""

from __future__ import annotations

import struct
import zlib

import cadquery as cq
import numpy as np
from OCP.BRep import BRep_Tool
from OCP.TopAbs import TopAbs_REVERSED
from OCP.TopLoc import TopLoc_Location

from fabrouter import occ  # noqa: F401 - makes Faces() and Edges() quick

WIDTH, HEIGHT = 640, 480
MARGIN = 24
BG = np.array([247, 247, 245], dtype=np.float64)
BODY = np.array([120, 150, 185], dtype=np.float64)
EDGE = np.array([40, 48, 60], dtype=np.float64)
MAX_TRIANGLES = 60_000
CREASE = np.cos(np.radians(30))  # mesh triangles meeting at more than 30 degrees get an outline


CUT = np.array([194, 65, 12], dtype=np.float64)  # section faces, in the brand accent
ADDED = np.array([22, 140, 70], dtype=np.float64)  # compare_versions: new material
GONE = np.array([215, 40, 40], dtype=np.float64)  # compare_versions: removed material
# name: (direction toward the camera, screen-up hint). Engineering views look along an axis.
VIEWS: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {
    "iso": ((1.0, -1.0, 1.0), (0.0, 0.0, 1.0)),
    "iso_back": ((-1.0, 1.0, 1.0), (0.0, 0.0, 1.0)),
    "iso_below": ((1.0, -1.0, -1.0), (0.0, 0.0, 1.0)),
    "front": ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
    "back": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    "right": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "left": ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "top": ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0)),
    "bottom": ((0.0, 0.0, -1.0), (0.0, -1.0, 0.0)),
}


def _view_basis(view: str = "iso") -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    d, up_hint = VIEWS[view]
    toward_camera = np.array(d) / np.linalg.norm(d)
    right = np.cross(np.array(up_hint), toward_camera)
    right /= np.linalg.norm(right)
    up = np.cross(toward_camera, right)
    return right, up, toward_camera


def _mesh(shape: cq.Shape) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Vertices (n, 3), triangles (m, 3) and the CAD face index of each triangle."""
    bb = shape.BoundingBox()
    tol = max(bb.DiagonalLength / 400.0, 0.01)
    verts: list[np.ndarray] = []
    tris: list[np.ndarray] = []
    face_ids: list[np.ndarray] = []
    offset = 0
    for i, face in enumerate(shape.Faces()):
        face.mesh(tol, 0.3)
        where = TopLoc_Location()
        drawn = BRep_Tool.Triangulation_s(face.wrapped, where)
        if drawn is None or not drawn.NbTriangles():
            continue
        move = where.Transformation()
        v = np.array([drawn.Node(k).Transformed(move).Coord() for k in range(1, drawn.NbNodes() + 1)])
        t = np.array([drawn.Triangle(k).Get() for k in range(1, drawn.NbTriangles() + 1)], dtype=np.int64) - 1 + offset
        if face.wrapped.Orientation() == TopAbs_REVERSED:
            t = t[:, [0, 2, 1]]
        verts.append(v)
        tris.append(t)
        face_ids.append(np.full(len(t), i + 1, dtype=np.int32))
        offset += len(v)
    if not tris:
        raise ValueError("the part has no surfaces to draw")
    return np.vstack(verts), np.vstack(tris), np.concatenate(face_ids)


def render(shape: cq.Shape, width: int = WIDTH, height: int = HEIGHT, view: str = "iso",
           highlight: set[int] | None = None, colors: dict[int, np.ndarray] | None = None,
           ghost: set[int] | None = None) -> np.ndarray:
    """An (height, width, 3) uint8 image of `shape` seen from `view` (a key of VIEWS). Faces whose 1-based index
    is in `highlight` are drawn in the section colour, those in `colors` in their own, those in `ghost` in red."""
    right, up, toward = _view_basis(view)
    stl = getattr(shape, "_fr_mesh", None)
    if stl is None:
        verts, tris, fids = _mesh(shape)
    else:  # an STL/3MF part: its own triangles, only those facing the camera when the surface is closed
        seen = stl.v if stl.open_edges else stl.v[stl.n @ toward > 0]
        verts, tris = seen.reshape(-1, 3), np.arange(3 * len(seen)).reshape(-1, 3)
        fids = np.arange(1, len(seen) + 1, dtype=np.int32)
    if len(tris) > MAX_TRIANGLES:  # keep hosted calls fast: draw the largest triangles first
        keep = np.argsort(-_areas(verts, tris))[:MAX_TRIANGLES]
        tris, fids = tris[keep], fids[keep]
    sx, sy, depth = verts @ right, verts @ up, verts @ toward
    span = max(sx.max() - sx.min(), sy.max() - sy.min(), 1e-9)
    scale = (
        min(
            (width - 2 * MARGIN) / max(sx.max() - sx.min(), 1e-9),
            (height - 2 * MARGIN) / max(sy.max() - sy.min(), 1e-9),
            1e9,
        )
        if span
        else 1.0
    )
    px = (sx - (sx.max() + sx.min()) / 2) * scale + width / 2
    py = height / 2 - (sy - (sy.max() + sy.min()) / 2) * scale

    a, b, c = verts[tris[:, 0]], verts[tris[:, 1]], verts[tris[:, 2]]
    normals = np.cross(b - a, c - a)
    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)
    if stl is not None:
        seen_n = np.zeros((int(fids.max(initial=0)) + 1, 3))
        seen_n[fids] = normals
    light = 0.55 * toward + 0.45 * np.array([0.35, -0.55, 0.76]) / np.linalg.norm([0.35, -0.55, 0.76])
    light /= np.linalg.norm(light)
    shade = 0.38 + 0.62 * np.abs(normals @ light)

    zbuf = np.full((height, width), -np.inf)
    fbuf = np.zeros((height, width), dtype=np.int32)
    cbuf = np.zeros((height, width), dtype=np.float64)
    for k in range(len(tris)):
        i0, i1, i2 = tris[k]
        x0, x1, x2 = px[i0], px[i1], px[i2]
        y0, y1, y2 = py[i0], py[i1], py[i2]
        xmin, xmax = (
            int(max(np.floor(min(x0, x1, x2)), 0)),
            int(min(np.ceil(max(x0, x1, x2)), width - 1)),
        )
        ymin, ymax = (
            int(max(np.floor(min(y0, y1, y2)), 0)),
            int(min(np.ceil(max(y0, y1, y2)), height - 1)),
        )
        if xmin > xmax or ymin > ymax:
            continue
        det = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(det) < 1e-12:
            continue
        gx, gy = np.meshgrid(
            np.arange(xmin, xmax + 1) + 0.5, np.arange(ymin, ymax + 1) + 0.5
        )
        w0 = ((y1 - y2) * (gx - x2) + (x2 - x1) * (gy - y2)) / det
        w1 = ((y2 - y0) * (gx - x2) + (x0 - x2) * (gy - y2)) / det
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-6) & (w1 >= -1e-6) & (w2 >= -1e-6)
        if not inside.any():
            continue
        z = w0 * depth[i0] + w1 * depth[i1] + w2 * depth[i2]
        region = zbuf[ymin : ymax + 1, xmin : xmax + 1]
        win = inside & (z > region)
        region[win] = z[win]
        fbuf[ymin : ymax + 1, xmin : xmax + 1][win] = fids[k]
        cbuf[ymin : ymax + 1, xmin : xmax + 1][win] = shade[k]

    img = np.empty((height, width, 3), dtype=np.float64)
    img[:] = BG
    filled = fbuf > 0
    img[filled] = BODY * cbuf[filled][:, None] + (255 - BODY) * 0.12
    if highlight:
        cut = np.isin(fbuf, np.array(sorted(highlight), dtype=np.int32))
        img[cut] = CUT * (0.55 + 0.45 * cbuf[cut][:, None])
    for fid, col in (colors or {}).items():
        m = fbuf == fid
        img[m] = col * (0.55 + 0.45 * cbuf[m][:, None])
    if ghost:
        g = np.isin(fbuf, np.array(sorted(ghost), dtype=np.int32))
        img[g] = 0.45 * img[g] + 0.55 * GONE
    # outline: where the CAD face changes between neighbouring pixels, or the part meets the background
    edge = np.zeros_like(filled)
    for dy, dx in ((0, 1), (1, 0)):
        f1, f2 = fbuf[: height - dy, : width - dx], fbuf[dy:, dx:]
        diff = (f1 != f2) & ((f1 > 0) | (f2 > 0))
        if stl is not None:  # neighbouring triangles are one smooth surface unless they meet at an angle
            both = diff & (f1 > 0) & (f2 > 0)
            diff[both] = np.einsum("ij,ij->i", seen_n[f1[both]], seen_n[f2[both]]) < CREASE
        edge[: height - dy, : width - dx] |= diff
    img[edge] = EDGE
    return np.clip(img, 0, 255).astype(np.uint8)


def _areas(verts: np.ndarray, tris: np.ndarray) -> np.ndarray:
    a, b, c = verts[tris[:, 0]], verts[tris[:, 1]], verts[tris[:, 2]]
    return np.linalg.norm(np.cross(b - a, c - a), axis=1)


def png_bytes(img: np.ndarray) -> bytes:
    h, w, _ = img.shape
    raw = b"".join(b"\x00" + img[y].tobytes() for y in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


def section(shape: cq.Shape, axis: str = "y", at: float = 0.5) -> tuple[cq.Shape, set[int], float]:
    """Cut `shape` by the plane normal to `axis` at fraction `at` of its extent, keeping the half on the camera's
    far side for the matching view. Returns (cut shape, 1-based indices of the faces on the cut plane, plane
    coordinate in mm)."""
    bb = shape.BoundingBox()
    lo, hi = {"x": (bb.xmin, bb.xmax), "y": (bb.ymin, bb.ymax), "z": (bb.zmin, bb.zmax)}[axis]
    c = lo + (hi - lo) * at
    big = 4 * max(bb.xlen, bb.ylen, bb.zlen, 1.0)
    centre = [(bb.xmin + bb.xmax) / 2, (bb.ymin + bb.ymax) / 2, (bb.zmin + bb.zmax) / 2]
    i = "xyz".index(axis)
    # Remove the half nearer the camera of SECTION_VIEW[axis]: left and front look from -x / -y, top from +z.
    centre[i] = c + big / 2 if axis == "z" else c - big / 2
    box = cq.Solid.makeBox(big, big, big, cq.Vector(centre[0] - big / 2, centre[1] - big / 2, centre[2] - big / 2))
    cut = shape.cut(box)
    tol = max(1e-4 * big, 1e-3)
    faces = set()
    for k, f in enumerate(cut.Faces(), start=1):
        fb = f.BoundingBox()
        span = {"x": fb.xlen, "y": fb.ylen, "z": fb.zlen}[axis]
        mid = {"x": (fb.xmin + fb.xmax) / 2, "y": (fb.ymin + fb.ymax) / 2, "z": (fb.zmin + fb.zmax) / 2}[axis]
        if span < tol and abs(mid - c) < tol:
            faces.add(k)
    return cut, faces, c


# The view that looks straight at each section's cut face.
SECTION_VIEW = {"x": "left", "y": "front", "z": "top"}
SHEET = (("iso", "front", "top"), ("right", "iso_back", "section"))


def views_sheet(shape: cq.Shape, cell: int = 320, section_axis: str = "y", at: float = 0.5) -> tuple[np.ndarray, dict]:
    """A 3 x 2 sheet of views (layout in SHEET) with a 1 px rule between cells. Returns (image, info)."""
    rows, cols = len(SHEET), len(SHEET[0])
    img = np.empty((rows * cell + rows - 1, cols * cell + cols - 1, 3), dtype=np.uint8)
    img[:] = np.array([217, 213, 202], dtype=np.uint8)
    info: dict = {"layout": [list(r) for r in SHEET], "section_axis": section_axis}
    for r, row in enumerate(SHEET):
        for c, name in enumerate(row):
            if name == "section":
                try:
                    cut, faces, at_mm = section(shape, section_axis, at)
                    tile = render(cut, cell, cell, SECTION_VIEW[section_axis], faces)
                    info["section_at_mm"] = round(at_mm, 2)
                    info["section_faces"] = len(faces)
                except Exception as e:  # noqa: BLE001 - a failed cut must not lose the other views
                    tile = render(shape, cell, cell, "bottom")
                    info["section_error"] = f"{type(e).__name__}; showing the bottom view instead"
                    info["layout"][r][c] = "bottom"
            else:
                tile = render(shape, cell, cell, name)
            img[r * (cell + 1): r * (cell + 1) + cell, c * (cell + 1): c * (cell + 1) + cell] = tile
    return img, info


def write_views(shape: cq.Shape, path: str, section_axis: str = "y", at: float = 0.5) -> dict:
    img, info = views_sheet(shape, section_axis=section_axis, at=at)
    with open(path, "wb") as fh:
        fh.write(png_bytes(img))
    return info


def write_png(shape: cq.Shape, path: str) -> str:
    with open(path, "wb") as fh:
        fh.write(png_bytes(render(shape)))
    return path
