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

WIDTH, HEIGHT = 640, 480
MARGIN = 24
BG = np.array([247, 247, 245], dtype=np.float64)
BODY = np.array([120, 150, 185], dtype=np.float64)
EDGE = np.array([40, 48, 60], dtype=np.float64)
MAX_TRIANGLES = 60_000


def _view_basis() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    toward_camera = np.array([1.0, -1.0, 1.0]) / np.sqrt(3.0)
    right = np.cross(np.array([0.0, 0.0, 1.0]), toward_camera)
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
        vs, ts = face.tessellate(tol, 0.3)
        if not ts:
            continue
        v = np.array([(p.x, p.y, p.z) for p in vs], dtype=np.float64)
        t = np.array(ts, dtype=np.int64) + offset
        verts.append(v)
        tris.append(t)
        face_ids.append(np.full(len(t), i + 1, dtype=np.int32))
        offset += len(v)
    if not tris:
        raise ValueError("the part has no surfaces to draw")
    return np.vstack(verts), np.vstack(tris), np.concatenate(face_ids)


def render(shape: cq.Shape, width: int = WIDTH, height: int = HEIGHT) -> np.ndarray:
    """An (height, width, 3) uint8 image of `shape`."""
    verts, tris, fids = _mesh(shape)
    if (
        len(tris) > MAX_TRIANGLES
    ):  # keep hosted calls fast: draw the largest triangles first
        keep = np.argsort(-_areas(verts, tris))[:MAX_TRIANGLES]
        tris, fids = tris[keep], fids[keep]
    right, up, toward = _view_basis()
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
    light = np.array([0.35, -0.55, 0.76])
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
    # outline: where the CAD face changes between neighbouring pixels, or the part meets the background
    edge = np.zeros_like(filled)
    for dy, dx in ((0, 1), (1, 0)):
        f1, f2 = fbuf[: height - dy, : width - dx], fbuf[dy:, dx:]
        diff = (f1 != f2) & ((f1 > 0) | (f2 > 0))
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


def write_png(shape: cq.Shape, path: str) -> str:
    with open(path, "wb") as fh:
        fh.write(png_bytes(render(shape)))
    return path
