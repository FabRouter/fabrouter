"""Geometric design-for-manufacturing analysis that works on any solid, not just FabRouter templates.

Every finding carries a location (mm, model coordinates) so an agent can find and fix it:
- wall thickness by ray casting to the opposite wall (thin walls; sheet parts of uneven thickness)
- sharp internal vertical corners that an end mill cannot cut (CNC milling, tool along +Z)
- small internal fillet radii that need tiny, slow tools (CNC milling)
- deep drilled holes (CNC)
- FDM overhangs that need support, and the print orientation that needs the least
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

import cadquery as cq
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepGProp import BRepGProp_Face
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.ChFi3d import ChFi3d
from OCP.ChFiDS import ChFiDS_TypeOfConcavity
from OCP.gp import gp_Dir, gp_Lin, gp_Pnt, gp_Vec
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

Vec = tuple[float, float, float]

# Wall-thickness limits (mm): below `warn` is a warning, below `error` the part is likely to fail or be rejected.
WALL_LIMITS = {
    "cnc_milling": dict(warn=0.8, error=0.5),
    "cnc_turning": dict(warn=0.8, error=0.5),
    "sls_mjf": dict(warn=1.0, error=0.6),
    "fdm": dict(warn=1.2, error=0.8),
}
MAX_SHEET = 25.0  # thickest plate laser/plasma services commonly cut
MIN_MILL_RADIUS = 1.0  # internal radius below this needs a <= 2 mm end mill
OVERHANG_COS = math.cos(
    math.radians(45)
)  # surfaces facing down steeper than 45 deg from vertical need support
ORIENTATIONS: dict[str, Vec] = {
    "-Z": (0, 0, -1),
    "+Z": (0, 0, 1),
    "-X": (-1, 0, 0),
    "+X": (1, 0, 0),
    "-Y": (0, -1, 0),
    "+Y": (0, 1, 0),
}


@dataclass
class Tri:
    c: Vec  # centroid
    n: Vec  # outward unit normal
    area: float
    face: int  # index into shape.Faces()


def _sub(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec, b: Vec) -> Vec:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _r(v: Vec, nd: int = 2) -> list[float]:
    return [round(x, nd) + 0.0 for x in v]


def triangles(shape: cq.Shape) -> list[Tri]:
    """Mesh the shape and return triangles with outward normals."""
    bb = shape.BoundingBox()
    diag = math.sqrt(bb.xlen**2 + bb.ylen**2 + bb.zlen**2)
    BRepMesh_IncrementalMesh(shape.wrapped, max(diag * 0.002, 0.02), False, 0.3, True)
    out: list[Tri] = []
    for fi, f in enumerate(shape.Faces()):
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(f.wrapped, loc)
        if tri is None:
            continue
        trsf = loc.Transformation()
        rev = f.wrapped.Orientation() == TopAbs_REVERSED
        nodes = []
        for i in range(1, tri.NbNodes() + 1):
            p = tri.Node(i).Transformed(trsf)
            nodes.append((p.X(), p.Y(), p.Z()))
        for i in range(1, tri.NbTriangles() + 1):
            a, b, c = tri.Triangle(i).Get()
            if rev:
                b, c = c, b
            p1, p2, p3 = nodes[a - 1], nodes[b - 1], nodes[c - 1]
            n = _cross(_sub(p2, p1), _sub(p3, p1))
            ln = math.sqrt(_dot(n, n))
            if ln < 1e-12:
                continue
            out.append(
                Tri(
                    c=(
                        (p1[0] + p2[0] + p3[0]) / 3,
                        (p1[1] + p2[1] + p3[1]) / 3,
                        (p1[2] + p2[2] + p3[2]) / 3,
                    ),
                    n=(n[0] / ln, n[1] / ln, n[2] / ln),
                    area=ln / 2,
                    face=fi,
                )
            )
    return out


def wall_samples(
    shape: cq.Shape, tris: list[Tri], n: int = 1200
) -> list[tuple[float, Tri]]:
    """Thickness at sampled surface points: distance along the inward normal to the first opposing wall."""
    if not tris:
        return []
    rng = random.Random(0)
    picks = rng.choices(
        tris, weights=[t.area for t in tris], k=min(n, max(len(tris), 200))
    )
    inter = IntCurvesFace_ShapeIntersector()
    inter.Load(shape.wrapped, 1e-6)
    eps = 1e-3
    out: list[tuple[float, Tri]] = []
    for t in picks:
        o = gp_Pnt(t.c[0] - t.n[0] * eps, t.c[1] - t.n[1] * eps, t.c[2] - t.n[2] * eps)
        inter.Perform(gp_Lin(o, gp_Dir(-t.n[0], -t.n[1], -t.n[2])), 0.0, 1e6)
        if not inter.IsDone():
            continue
        best = None
        for k in range(1, inter.NbPnt() + 1):
            w = inter.WParameter(k)
            if w < 1e-4:
                continue
            p, nv = gp_Pnt(), gp_Vec()
            BRepGProp_Face(inter.Face(k)).Normal(
                inter.UParameter(k), inter.VParameter(k), p, nv
            )
            if nv.Magnitude() < 1e-12:
                continue
            nv.Normalize()
            if nv.X() * t.n[0] + nv.Y() * t.n[1] + nv.Z() * t.n[2] < -0.5 and (
                best is None or w < best
            ):
                best = w
        if best is not None:
            out.append((best + eps, t))
    return out


def thin_walls(samples: list[tuple[float, Tri]], process: str) -> list[dict]:
    lim = WALL_LIMITS.get(process)
    if not lim or not samples:
        return []
    th, t = min(samples, key=lambda s: s[0])
    if th >= lim["warn"]:
        return []
    share = sum(1 for s, _ in samples if s < lim["warn"]) / len(samples)
    sev = "error" if th < lim["error"] else "warning"
    return [
        dict(
            code="THIN_WALL",
            severity=sev,
            value_mm=round(th, 2),
            location_mm=_r(t.c),
            message=f"Wall is {th:.2f} mm thick here (~{share:.0%} of sampled surface is under "
            f"{lim['warn']} mm); {process} needs >= {lim['warn']} mm.",
            fix=f"Thicken this wall to >= {lim['warn']} mm, or choose a process that allows thinner walls.",
        )
    ]


def sheet_uniformity(
    shape: cq.Shape, samples: list[tuple[float, Tri]], thickness: float | None
) -> tuple[list[dict], dict]:
    """A part cut and bent from sheet must be one constant thickness. Every face must either measure the
    sheet thickness through the material, or be a narrow cut edge about one thickness wide."""
    if not samples:
        return [], {}
    ths = sorted(s for s, _ in samples)
    t_ref = thickness or ths[len(ths) // 2]
    tol = 0.1 * t_ref + 0.05
    faces = shape.Faces()
    by_face: dict[int, list[tuple[float, Tri]]] = {}
    for s in samples:
        by_face.setdefault(s[1].face, []).append(s)
    bad: list[tuple[float, float, Tri]] = []  # (area, thickness, where)
    for fi, ss in by_face.items():
        f = faces[fi]
        med = sorted(x for x, _ in ss)[len(ss) // 2]
        if abs(med - t_ref) <= tol:
            continue
        perimeter = sum(e.Length() for e in f.Edges()) or 1.0
        if 2 * f.Area() / perimeter <= 1.5 * t_ref:  # a cut edge strip
            continue
        bad.append((f.Area(), med, ss[0][1]))
    on = sum(1 for s in ths if abs(s - t_ref) <= tol) / len(ths)
    facts = dict(sheet_thickness_mm=round(t_ref, 3), share_at_sheet_thickness=round(on, 3))
    bb = shape.BoundingBox()
    middle = sorted((bb.xlen, bb.ylen, bb.zlen))[1]
    if t_ref > MAX_SHEET or t_ref > 0.25 * middle:
        c = bb.center
        return [dict(code="NOT_SHEET", severity="error", value_mm=round(t_ref, 2), location_mm=_r((c.x, c.y, c.z)),
                     count=1,
                     message=f"The part is {t_ref:.1f} mm thick across a {middle:.0f} mm width: too thick to be "
                             f"cut and bent from sheet (sheet is thin, at most {MAX_SHEET:.0f} mm).",
                     fix="Machine or print it, or redesign it as a thin plate.")], facts
    if not bad:
        return [], facts
    _, th, t = max(bad, key=lambda b: b[0])
    return [dict(code="NOT_SHEET", severity="error", value_mm=round(th, 2), location_mm=_r(t.c), count=len(bad),
                 message=f"{len(bad)} face(s) are not {t_ref:.2f} mm sheet: here the material is {th:.2f} mm. "
                         "A laser-cut-and-bent part must be one sheet of constant thickness.",
                 fix="Remove pockets, bosses and thickness changes, or machine/print it instead.")], facts


def _edge_faces(shape: cq.Shape) -> TopTools_IndexedDataMapOfShapeListOfShape:
    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape.wrapped, TopAbs_EDGE, TopAbs_FACE, m)
    return m


def cnc_corners(shape: cq.Shape) -> list[dict]:
    """Sharp internal vertical corners and tiny internal radii (3-axis milling, tool along Z)."""
    issues: list[dict] = []
    m = _edge_faces(shape)
    sharp: list[list[float]] = []
    for i in range(1, m.Extent() + 1):
        e = cq.Edge(TopoDS.Edge_s(m.FindKey(i)))
        faces = list(m.FindFromIndex(i))
        if e.geomType() != "LINE" or len(faces) != 2:
            continue
        f1, f2 = cq.Face(TopoDS.Face_s(faces[0])), cq.Face(TopoDS.Face_s(faces[1]))
        if f1.geomType() != "PLANE" or f2.geomType() != "PLANE":
            continue
        d = e.tangentAt(0.5)
        if abs(d.z) < 0.99 or e.Length() < 0.2:
            continue
        kind = ChFi3d.DefineConnectType_s(e.wrapped, f1.wrapped, f2.wrapped, 1e-4, True)
        if kind == ChFiDS_TypeOfConcavity.ChFiDS_Concave:
            c = e.Center()
            sharp.append(_r((c.x, c.y, c.z)))
    if sharp:
        issues.append(
            dict(
                code="SHARP_INTERNAL_CORNER",
                severity="warning",
                count=len(sharp),
                location_mm=sharp[0],
                locations_mm=sharp[:20],
                message=f"{len(sharp)} sharp internal vertical corner(s). A rotating end mill always leaves "
                "a radius there, so the part will not match the model.",
                fix="Add a vertical fillet of >= 1/3 of the pocket depth (>= 1 mm minimum), "
                "or relieve the corner with a dog-bone cut if a square part must fit in it.",
            )
        )
    small: list[tuple[float, list[float]]] = []
    for f in shape.Faces():
        if f.geomType() != "CYLINDER":
            continue
        cyl = f._geomAdaptor().Cylinder()
        ax = cyl.Axis().Direction()
        if abs(ax.Z()) < 0.99:
            continue
        r = cyl.Radius()
        umin, umax, _, _ = f._uvBounds()
        if umax - umin > 1.9 * math.pi or r >= MIN_MILL_RADIUS:
            continue  # full holes are drilled; generous radii are fine
        c = f.Center()
        loc = cyl.Axis().Location()
        on_axis = cq.Vector(loc.X(), loc.Y(), c.z)
        if not shape.isInside(
            on_axis, 1e-4
        ):  # centre of curvature in air -> internal (concave) fillet
            small.append((r, _r((c.x, c.y, c.z))))
    if small:
        r, where = min(small)
        issues.append(
            dict(
                code="SMALL_INTERNAL_RADIUS",
                severity="warning",
                value_mm=round(r, 2),
                location_mm=where,
                message=f"Internal corner radius {r:.2f} mm needs an end mill of <= {2 * r:.1f} mm: "
                "slow, fragile and more expensive.",
                fix=f"Use internal radii >= {MIN_MILL_RADIUS} mm (larger is cheaper).",
            )
        )
    return issues


def deep_holes(holes: list, process: str) -> list[dict]:
    issues = []
    for h in holes:
        ratio = h.depth / h.diameter if h.diameter else 0
        limit = 10 if h.thru else 6
        if ratio > limit:
            issues.append(
                dict(
                    code="DEEP_HOLE",
                    severity="warning",
                    value_mm=round(h.depth, 2),
                    location_mm=_r(h.center),
                    message=f"Hole Ø{h.diameter:.2f} mm is {h.depth:.1f} mm deep ({ratio:.0f}x diameter); "
                    f"{process} drills reliably to about {limit}x.",
                    fix="Enlarge the hole, shorten it, or counterbore from the other side.",
                )
            )
    return issues


def support_area(tris: list[Tri], down: Vec) -> float:
    if not tris:
        return 0.0
    plate = max(_dot(t.c, down) for t in tris)
    return sum(
        t.area
        for t in tris
        if _dot(t.n, down) > OVERHANG_COS and _dot(t.c, down) < plate - 0.2
    )


def fdm_orientation(tris: list[Tri]) -> tuple[list[dict], dict]:
    total = sum(t.area for t in tris) or 1.0
    areas = {k: support_area(tris, d) for k, d in ORIENTATIONS.items()}
    best = min(areas, key=lambda k: (round(areas[k], 1), k != "-Z"))
    facts = dict(
        support_area_mm2={k: round(v, 1) for k, v in areas.items()},
        best_print_face_down=best,
    )
    issues = []
    if areas["-Z"] > 0.02 * total:
        msg = f"As modelled (Z up), {areas['-Z']:.0f} mm² faces down more than 45° and needs support."
        if areas[best] < 0.8 * areas["-Z"]:
            msg += f" Printing with the {best} face down needs {areas[best]:.0f} mm²."
        worst = max(
            (t for t in tris if _dot(t.n, (0, 0, -1)) > OVERHANG_COS),
            key=lambda t: t.area,
            default=None,
        )
        issues.append(
            dict(
                code="SUPPORT_NEEDED",
                severity="info",
                value_mm2=round(areas["-Z"], 1),
                location_mm=_r(worst.c) if worst else None,
                message=msg,
                fix=f"Print with the {best} face down, or chamfer overhangs to <= 45°.",
            )
        )
    return issues, facts


def turnability(shape: cq.Shape) -> list[dict]:
    """A lathe part is a body of revolution: every face is a plane across the axis or a surface coaxial with it.
    Off-axis holes and flats are allowed but need a mill-turn or a second operation."""
    axes = []
    for f in shape.Faces():
        t = f.geomType()
        if t in ("CYLINDER", "CONE"):
            ad = BRepAdaptor_Surface(f.wrapped)
            ax = (ad.Cylinder() if t == "CYLINDER" else ad.Cone()).Axis()
            axes.append((f.Area(), ax))
    if not axes:
        return [dict(code="NOT_TURNABLE", severity="error", location_mm=None,
                     message="No round surfaces: this is not a lathe part.",
                     fix="Mill, print or cut it instead (try compare_processes).")]
    main = max(axes, key=lambda a: a[0])[1]
    d0, p0 = main.Direction(), main.Location()
    off: list[tuple[float, list[float]]] = []
    for f in shape.Faces():
        t = f.geomType()
        c = f.Center()
        if t == "PLANE":
            n = f.normalAt()
            if abs(n.x * d0.X() + n.y * d0.Y() + n.z * d0.Z()) > 0.999:
                continue
        elif t in ("CYLINDER", "CONE", "TORUS", "SPHERE"):
            ad = BRepAdaptor_Surface(f.wrapped)
            if t == "SPHERE":
                loc, d = ad.Sphere().Location(), d0
            else:
                ax = {"CYLINDER": ad.Cylinder, "CONE": ad.Cone, "TORUS": ad.Torus}[t]().Axis()
                loc, d = ax.Location(), ax.Direction()
            par = abs(d.X() * d0.X() + d.Y() * d0.Y() + d.Z() * d0.Z()) > 0.999
            v = (loc.X() - p0.X(), loc.Y() - p0.Y(), loc.Z() - p0.Z())
            along = v[0] * d0.X() + v[1] * d0.Y() + v[2] * d0.Z()
            dist = math.sqrt(max(_dot(v, v) - along * along, 0.0))
            if par and dist < 1e-3:
                continue
        off.append((f.Area(), _r((c.x, c.y, c.z))))
    if not off:
        return []
    total = sum(f.Area() for f in shape.Faces()) or 1.0
    share = sum(a for a, _ in off) / total
    sev = "error" if share > 0.3 else "warning"
    return [dict(code="NOT_TURNABLE" if sev == "error" else "OFF_AXIS_FEATURES", severity=sev, count=len(off),
                 location_mm=max(off)[1],
                 message=f"{len(off)} face(s) ({share:.0%} of the surface) are not round about the main axis."
                 + (" This is not a lathe part." if sev == "error"
                    else " A lathe cannot cut them; they need a mill-turn machine or a second milling setup."),
                 fix="Mill it instead, or remove off-axis holes and flats." if sev == "error"
                 else "Accept the extra operation (adds cost) or move these features onto the axis.")]
