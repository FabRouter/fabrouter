"""STL and 3MF meshes, read as solids so the 3D-printing checks and prices work on them.

Most printable parts only exist as meshes (Printables, Thingiverse, slicer exports, OpenSCAD). A mesh has no
exact geometry, so only fdm and sls_mjf are checked; machining and laser shops need STEP.

The triangles are kept beside the solid: the wall-thickness rays and the overhang check run on them directly
(numpy), which is much faster than re-meshing and ray-casting a solid made of thousands of triangle faces.
"""

from __future__ import annotations

import math
import pathlib
import struct
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import replace

import cadquery as cq
import numpy as np

PRINT_PROCESSES = ("fdm", "sls_mjf")
MAX_TRIANGLES = 300_000
_UNITS = {
    "micron": 0.001,
    "millimeter": 1.0,
    "centimeter": 10.0,
    "inch": 25.4,
    "foot": 304.8,
    "meter": 1000.0,
}
_3MF_NS = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"


class MeshError(ValueError):
    """The file is not a mesh this module can read, with a reason fit to show the user."""


def sniff(path: str) -> str:
    """'step', 'stl', '3mf' or 'unknown', from the file's bytes (not its name)."""
    with open(path, "rb") as f:
        head = f.read(512)
    if head.startswith(b"PK"):
        return "3mf"
    if b"ISO-10303-21" in head[:64]:
        return "step"
    size = pathlib.Path(path).stat().st_size
    if size >= 84:
        (n,) = struct.unpack("<I", head[80:84])
        if 84 + 50 * n == size:
            return "stl"
    if head.lstrip().lower().startswith(b"solid") and b"facet" in head.lower():
        return "stl"
    return "unknown"


def _read_stl(path: str) -> np.ndarray:
    data = pathlib.Path(path).read_bytes()
    if len(data) >= 84:
        (n,) = struct.unpack("<I", data[80:84])
        if 84 + 50 * n == len(data):
            if n > MAX_TRIANGLES:
                raise MeshError(f"mesh has {n} triangles; the limit is {MAX_TRIANGLES}")
            rec = np.frombuffer(
                data,
                dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]),
                count=n,
                offset=84,
            )
            return rec["v"].astype(np.float64)
    pts = [
        line.split()[1:4]
        for line in data.decode("ascii", "replace").splitlines()
        if line.strip().startswith("vertex")
    ]
    if not pts or len(pts) % 3:
        raise MeshError("not a readable STL file")
    if len(pts) // 3 > MAX_TRIANGLES:
        raise MeshError(
            f"mesh has {len(pts) // 3} triangles; the limit is {MAX_TRIANGLES}"
        )
    try:
        return np.array(pts, dtype=np.float64).reshape(-1, 3, 3)
    except ValueError:
        raise MeshError("not a readable STL file") from None


def _transform(attr: str | None) -> np.ndarray:
    m = np.eye(4)
    if attr:
        v = [float(x) for x in attr.split()]
        if (
            len(v) == 12
        ):  # 3MF: m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32, row vectors
            m[:3, :3] = np.array(v[:9]).reshape(3, 3)
            m[3, :3] = v[9:]
    return m


def _read_3mf(path: str) -> np.ndarray:
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise MeshError("not a readable 3MF file") from None
    models = [n for n in z.namelist() if n.lower().endswith(".model")]
    if not models:
        raise MeshError("the 3MF file has no 3D model")
    main = next((n for n in models if n.lower() == "3d/3dmodel.model"), models[0])
    root = ET.fromstring(z.read(main))
    scale = _UNITS.get(root.get("unit", "millimeter"), 1.0)
    objects: dict[str, ET.Element] = {
        o.get("id"): o for o in root.iter(f"{_3MF_NS}object")
    }

    def tris_of(oid: str, m: np.ndarray, depth: int = 0) -> list[np.ndarray]:
        o = objects.get(oid)
        if o is None or depth > 16:
            return []
        out = []
        mesh = o.find(f"{_3MF_NS}mesh")
        if mesh is not None:
            v = np.array(
                [
                    [float(x.get(k)) for k in "xyz"]
                    for x in mesh.iter(f"{_3MF_NS}vertex")
                ]
            )
            t = np.array(
                [
                    [int(x.get(k)) for k in ("v1", "v2", "v3")]
                    for x in mesh.iter(f"{_3MF_NS}triangle")
                ]
            )
            if len(v) and len(t):
                vh = np.c_[v, np.ones(len(v))] @ m
                out.append(vh[:, :3][t])
        for c in o.iter(f"{_3MF_NS}component"):
            out += tris_of(
                c.get("objectid"), _transform(c.get("transform")) @ m, depth + 1
            )
        return out

    parts: list[np.ndarray] = []
    build = root.find(f"{_3MF_NS}build")
    items = build.findall(f"{_3MF_NS}item") if build is not None else []
    for it in items:
        parts += tris_of(it.get("objectid"), _transform(it.get("transform")))
    if not parts:
        raise MeshError("the 3MF file has no triangles")
    tris = np.concatenate(parts) * scale
    if len(tris) > MAX_TRIANGLES:
        raise MeshError(f"mesh has {len(tris)} triangles; the limit is {MAX_TRIANGLES}")
    return tris


def read_triangles(path: str) -> tuple[np.ndarray, str]:
    """(n, 3, 3) triangle corners in mm, and the format."""
    kind = sniff(path)
    if kind == "stl":
        return _read_stl(path), kind
    if kind == "3mf":
        return _read_3mf(path), kind
    raise MeshError("not an STL or 3MF file")


def _write_stl(tris: np.ndarray, path: str) -> None:
    n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    rec = np.zeros(
        len(tris), dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    )
    rec["n"], rec["v"] = n, tris
    with open(path, "wb") as f:
        f.write(b"\0" * 80 + struct.pack("<I", len(tris)) + rec.tobytes())


class Mesh:
    """Triangles kept beside the solid built from them; dfm uses these instead of re-meshing the solid."""

    def __init__(self, tris: np.ndarray, kind: str, open_edges: int):
        self.v = tris
        self.kind = kind
        self.open_edges = open_edges
        e1, e2 = tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]
        cr = np.cross(e1, e2)
        ln = np.linalg.norm(cr, axis=1)
        keep = ln > 1e-12
        self.v, cr, ln = self.v[keep], cr[keep], ln[keep]
        self.n = cr / ln[:, None]
        self.area = ln / 2
        self._tris = None
        self._walls: dict = {}

    def write_stl(self, path: str) -> None:
        _write_stl(self.v, path)

    def tris(self):
        from fabrouter.dfm import Tri

        if self._tris is None:
            c = self.v.mean(axis=1)
            self._tris = [
                Tri(
                    c=tuple(c[i]),
                    n=tuple(self.n[i]),
                    area=float(self.area[i]),
                    face=i,
                    v=(tuple(self.v[i, 0]), tuple(self.v[i, 1]), tuple(self.v[i, 2])),
                )
                for i in range(len(self.v))
            ]
        return self._tris

    def wall_samples(self, tris, n: int = 1200):
        """Like dfm.wall_samples: distance along the inward normal to the first opposing wall, from rays
        tested against every triangle at once."""
        from fabrouter.dfm import sample_points

        if not tris:
            return []
        key = (n, len(tris), tris is self._tris)
        if key[2] and key in self._walls:  # every printing process asks for the same rays
            return self._walls[key]
        picks = sample_points(tris, n, seed=0)
        v0, e1, e2 = self.v[:, 0], self.v[:, 1] - self.v[:, 0], self.v[:, 2] - self.v[:, 0]
        # Moller-Trumbore with the ray direction d factored out: every cross product with d becomes a sum of
        # precomputed per-triangle vectors weighted by d's components, so each ray is a few matrix-vector products.
        axes = np.eye(3)
        a = np.stack([np.cross(axes[k], e2) for k in range(3)], axis=1)  # (M, 3, 3): e_k x e2
        b = np.stack([np.cross(axes[k], e1) for k in range(3)], axis=1)  # (M, 3, 3): e_k x e1
        det_k = np.einsum("mj,mkj->mk", e1, a)
        a0, b0 = np.einsum("mj,mkj->mk", v0, a), np.einsum("mj,mkj->mk", v0, b)
        a9, b9 = a.reshape(-1, 9), b.reshape(-1, 9)
        nrm = np.cross(e1, e2)
        n0 = np.einsum("mj,mj->m", v0, nrm)
        eps = 1e-3
        out = []
        for k in range(0, len(picks), 64):  # a block of rays at a time: one matrix product instead of 64
            block = picks[k : k + 64]
            d = -np.array([t.n for t in block]).T  # (3, R)
            o = np.array([t.c for t in block]).T + d * eps
            do = np.einsum("kr,jr->kjr", d, o).reshape(9, -1)
            det = det_k @ d
            ok = np.abs(det) > 1e-12
            inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
            u = (a9 @ do - a0 @ d) * inv
            w = -(b9 @ do - b0 @ d) * inv
            dist = (nrm @ o - n0[:, None]) * inv
            cos = self.n @ -d
            hit = ok & (u >= 0) & (w >= 0) & (u + w <= 1) & (dist > 1e-4) & (cos < -0.5)
            near = np.where(hit, dist, np.inf)
            for r, i in enumerate(near.argmin(axis=0)):
                if hit[i, r]:
                    out.append((float(dist[i, r]) + eps, replace(block[r], facing=float(cos[i, r]))))
        if key[2]:
            self._walls[key] = out
        return out


def load(path: str) -> tuple[cq.Shape | None, dict | None]:
    """A solid built from an STL or 3MF file, with its Mesh attached as `_fr_mesh`, or (None, {error, fix})."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
    from OCP.StlAPI import StlAPI_Reader
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Shape

    try:
        tris, kind = read_triangles(path)
    except MeshError as e:
        return None, {
            "error": str(e),
            "fix": "export the part as a binary STL or 3MF (or as STEP)",
        }
    if not len(tris):
        return None, {
            "error": "the mesh has no triangles",
            "fix": "export the part again",
        }
    lo, hi = tris.reshape(-1, 3).min(axis=0), tris.reshape(-1, 3).max(axis=0)
    diag = float(np.linalg.norm(hi - lo)) or 1.0
    with tempfile.TemporaryDirectory(prefix="fabrouter_mesh_") as td:
        stl = str(pathlib.Path(td) / "m.stl")
        _write_stl(tris, stl)
        raw = TopoDS_Shape()
        if not StlAPI_Reader().Read(raw, stl):
            return None, {
                "error": "could not read the mesh",
                "fix": "export the part again as binary STL or 3MF",
            }
    sew = BRepBuilderAPI_Sewing(max(diag * 1e-6, 1e-5))
    sew.Add(raw)
    sew.Perform()
    open_edges = sew.NbFreeEdges()
    shells = []
    ex = TopExp_Explorer(sew.SewedShape(), TopAbs_SHELL)
    while ex.More():
        shells.append(TopoDS.Shell_s(ex.Current()))
        ex.Next()
    if not shells:
        return None, {
            "error": "the mesh has no closed surface",
            "fix": "repair the mesh (close holes) and export again",
        }
    solid = _solid_from_shells(shells)
    m = Mesh(tris, kind, open_edges)
    if _signed_volume(m.v) < 0:  # inward-facing triangles: flip so normals point out
        m = Mesh(m.v[:, ::-1], kind, open_edges)
    solid._fr_mesh = m
    _remember(solid, "Volume", "Area", "Center")
    return solid, None


def _remember(shape: cq.Shape, *names: str) -> None:
    """Keep the first answer of these measurements: each walks every triangle, and a check asks many times."""
    for name in names:
        measure, kept = getattr(shape, name), {}

        def once(*args, _measure=measure, _kept=kept, **kwargs):
            key = (args, tuple(sorted(kwargs.items())))
            if key not in _kept:
                _kept[key] = _measure(*args, **kwargs)
            return _kept[key]

        setattr(shape, name, once)


def _solid_from_shells(shells: list) -> cq.Shape:
    """One solid per outer shell, with the shells nested inside it as voids. Orients each shell by its own
    volume (outer shells face out, voids face in) instead of a general shape repair, which takes minutes on a
    large mesh."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_IN, TopAbs_VERTEX
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.BRep import BRep_Tool

    def vol(shell) -> float:
        g = GProp_GProps()
        BRepGProp.VolumeProperties_s(BRepBuilderAPI_MakeSolid(shell).Solid(), g)
        return g.Mass()

    items = []
    for sh in shells:
        v = vol(sh)
        if v < 0:
            sh = TopoDS.Shell_s(sh.Reversed())
        items.append((abs(v), sh, BRepBuilderAPI_MakeSolid(sh).Solid()))
    items.sort(key=lambda x: -x[0])

    def inside(sh, solid) -> bool:
        p = BRep_Tool.Pnt_s(TopoDS.Vertex_s(TopExp_Explorer(sh, TopAbs_VERTEX).Current()))
        c = BRepClass3d_SolidClassifier(solid, p, 1e-6)
        return c.State() == TopAbs_IN

    owner: list[int | None] = []
    for i, (_, sh, _) in enumerate(items):
        holders = [j for j in range(i) if inside(sh, items[j][2])]
        # nested an odd number of times = a void; its owner is the innermost body around it
        owner.append(holders[-1] if len(holders) % 2 else None)
    solids = []
    for i, (_, sh, _) in enumerate(items):
        if owner[i] is not None:
            continue
        mk = BRepBuilderAPI_MakeSolid(sh)
        for j, o in enumerate(owner):
            if o == i:
                mk.Add(TopoDS.Shell_s(items[j][1].Reversed()))
        solids.append(cq.Solid(mk.Solid()))
    return solids[0] if len(solids) == 1 else cq.Compound.makeCompound(solids)


def _signed_volume(v: np.ndarray) -> float:
    return float(np.einsum("ij,ij->i", v[:, 0], np.cross(v[:, 1], v[:, 2])).sum() / 6)


def issues(shape: cq.Shape, process: str) -> tuple[list[dict], dict, bool]:
    """Mesh-only findings and facts; the bool says whether the rest of the check should run."""
    m = getattr(shape, "_fr_mesh", None)
    if m is None:
        return [], {}, True
    facts = dict(
        mesh=dict(format=m.kind, triangles=int(len(m.v)), open_edges=int(m.open_edges))
    )
    out = []
    if process not in PRINT_PROCESSES:
        out.append(
            dict(
                code="MESH_NEEDS_STEP",
                severity="error",
                message=f"This is a {m.kind.upper()} mesh: {process} shops need exact geometry (STEP), and these "
                "checks can't be run on triangles.",
                fix="Export the part as STEP from its CAD source, or choose fdm or sls_mjf for this mesh.",
            )
        )
        return out, facts, False
    if m.open_edges:
        out.append(
            dict(
                code="MESH_NOT_CLOSED",
                severity="error",
                value=int(m.open_edges),
                message=f"The mesh is not closed: {m.open_edges} edge(s) border only one triangle, so it has "
                "holes and no well-defined inside. Volume, walls and price can be wrong.",
                fix="Repair the mesh (close holes, remove loose triangles) in your CAD tool or slicer and export again.",
            )
        )
    return out, facts, True
