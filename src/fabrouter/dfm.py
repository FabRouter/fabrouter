"""Geometric design-for-manufacturing analysis that works on any solid, not just FabRouter templates.

Every finding carries a location (mm, model coordinates) so an agent can find and fix it:
- wall thickness by ray casting to the opposite wall (thin walls; sheet parts of uneven thickness)
- sharp internal vertical corners that an end mill cannot cut (CNC milling, tool along +Z)
- small internal fillet radii that need tiny, slow tools (CNC milling)
- deep drilled holes (CNC)
- FDM overhangs that need support, and the print orientation that needs the least
- 3-axis tool access: undercuts no side can reach, and the number of setups (part flips)
- the web of material between each hole and the nearest wall
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, replace

import cadquery as cq
from fabrouter.circles import round_walls, wire_circle
from fabrouter.clock import tick
from fabrouter.occ import items
from fabrouter.once import per_shape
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
    "injection_moulding": dict(warn=0.8, error=0.5),
}
# Injection moulding (common DFM guidance, Protolabs/Xometry/Fictiv): walls about 1-4 mm, kept even; at least
# 1 deg of draft on faces along the pull; undercuts need side actions or lifters (extra tooling).
MOULD_MAX_WALL = 4.0  # thicker sections sink, void and cool slowly
MOULD_WALL_RATIO = 2.0  # thickest / thinnest typical wall before warping and sink become likely
MOULD_DRAFT_DEG = 0.5  # faces within this of the pull direction count as having no draft
MAX_SHEET = 25.0  # thickest plate laser/plasma services commonly cut
MIN_MILL_RADIUS = 1.0  # internal radius below this needs a <= 2 mm end mill
# Depth / narrowest in-plane width beyond which a milled pocket needs a long, slender end mill that
# deflects and chatters (common CNC DFM guidance: stay within ~4x the tool diameter of reach).
MAX_POCKET_DEPTH_RATIO = 4.0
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
    v: tuple[Vec, Vec, Vec] = ((0.0, 0.0, 0.0),) * 3  # corners
    facing: float = -1.0  # wall samples: cosine between this normal and the opposing one (-1 = parallel faces)


def sample_points(tris: list[Tri], k: int, seed: int) -> list[Tri]:
    """k points spread uniformly over the surface (area-weighted triangle, then a uniform point inside it).
    Each comes back as a Tri whose `c` is the sampled point. Probing only triangle centres would miss most of a
    large flat face, which meshes into a couple of huge triangles."""
    rng = random.Random(seed)
    out = []
    for t in rng.choices(tris, weights=[t.area for t in tris], k=k):
        a, b = rng.random(), rng.random()
        if a + b > 1:
            a, b = 1 - a, 1 - b
        p0, p1, p2 = t.v
        pt = tuple(p0[i] + a * (p1[i] - p0[i]) + b * (p2[i] - p0[i]) for i in range(3))
        out.append(replace(t, c=pt))
    return out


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


@per_shape
def triangles(shape: cq.Shape) -> list[Tri]:
    """Mesh the shape and return triangles with outward normals."""
    mesh = getattr(shape, "_fr_mesh", None)
    if mesh is not None:  # built from an STL/3MF: use its own triangles
        return mesh.tris()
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
                    v=(p1, p2, p3),
                )
            )
    return out


def wall_samples(
    shape: cq.Shape, tris: list[Tri], n: int = 1200
) -> list[tuple[float, Tri]]:
    """Thickness at sampled surface points: distance along the inward normal to the first opposing wall."""
    if not tris:
        return []
    mesh = getattr(shape, "_fr_mesh", None)
    if mesh is not None:  # rays against the mesh's own triangles, much faster than through the solid
        return mesh.wall_samples(tris, n)
    picks = sample_points(tris, n, seed=0)
    inter = IntCurvesFace_ShapeIntersector()
    inter.Load(shape.wrapped, 1e-6)
    eps = 1e-3
    out: list[tuple[float, Tri]] = []
    for t in picks:
        tick()
        o = gp_Pnt(t.c[0] - t.n[0] * eps, t.c[1] - t.n[1] * eps, t.c[2] - t.n[2] * eps)
        inter.Perform(gp_Lin(o, gp_Dir(-t.n[0], -t.n[1], -t.n[2])), 0.0, 1e6)
        if not inter.IsDone():
            continue
        best, facing = None, -1.0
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
            cos = nv.X() * t.n[0] + nv.Y() * t.n[1] + nv.Z() * t.n[2]
            if cos < -0.5 and (best is None or w < best):
                best, facing = w, cos
        if best is not None:
            out.append((best + eps, replace(t, facing=facing)))
    return out


@per_shape
def samples_of(shape: cq.Shape) -> list[tuple[float, Tri]]:
    """wall_samples of the shape's own mesh, the same for every process."""
    return wall_samples(shape, triangles(shape))


PARALLEL = -0.966  # cos 165 deg: faces within 15 deg of parallel bound a wall; steeper ones meet in an edge
SPOT_MM2, SPOT_SHARE, SPOT_SAMPLES = 50.0, 0.02, 3  # a thin patch smaller than this can't fail the part by itself


def walls(samples: list[tuple[float, Tri]]) -> list[tuple[float, Tri]]:
    """The samples taken through a wall. Towards any sharp edge (a dovetail, a chamfer, a gear tooth) the distance
    between the two faces falls to zero, which says nothing about wall thickness."""
    return [s for s in samples if s[1].facing <= PARALLEL]


def thin_walls(
    samples: list[tuple[float, Tri]], process: str, limits: dict | None = None, needs: str | None = None,
    area: float | None = None,
) -> list[dict]:
    """Thinnest sampled wall against the process limits, or against ``limits`` (``warn``/``error``) from a
    specific printer, in which case ``needs`` names what sets them (e.g. "a 0.4 mm nozzle"). ``area`` is the part's
    surface in mm2: a speck of thin material is a warning, a wall is an error."""
    lim = limits or WALL_LIMITS.get(process)
    total = len(samples)
    samples = walls(samples)
    if not lim or not samples:
        return []
    th, t = min(samples, key=lambda s: s[0])
    if th >= lim["warn"]:
        return []
    share = sum(1 for s, _ in samples if s < lim["warn"]) / total
    under = sum(1 for s, _ in samples if s < lim["error"])
    thin_area = under / total * area if area else None
    spot = under > 0 and under / total < SPOT_SHARE and (
        under < SPOT_SAMPLES or (thin_area is not None and thin_area < SPOT_MM2))
    sev = "error" if under and not spot else "warning"
    return [
        dict(
            code="THIN_WALL",
            severity=sev,
            value_mm=round(th, 2),
            location_mm=_r(t.c),
            message=f"Wall is {th:.2f} mm thick here ({f'~{share:.0%}' if share >= 0.01 else 'under 1%'} of sampled surface is under "
            f"{lim['warn']:g} mm); {needs or process} needs >= {lim['warn']:g} mm"
            + (" (two extrusion lines; under one line width the slicer drops the wall)." if needs else ".")
            + (" It is a small spot, so the part can still be made; that detail may not come out." if spot else ""),
            fix=f"Thicken this wall to >= {lim['warn']:g} mm, or "
            + ("use a smaller nozzle." if needs else "choose a process that allows thinner walls."),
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
    round_skin: list[
        tuple[float, Tri]
    ] = []  # (area, where): wide surfaces sheet cannot have
    for fi, ss in by_face.items():
        f = faces[fi]
        perimeter = sum(e.Length() for e in f.Edges()) or 1.0
        strip = (
            2 * f.Area() / perimeter <= 1.5 * t_ref
        )  # a cut edge or hole wall, about one thickness wide
        if not strip and not _sheet_skin(f):
            round_skin.append((f.Area(), ss[0][1]))
        med = sorted(x for x, _ in ss)[len(ss) // 2]
        if abs(med - t_ref) <= tol or strip:
            continue
        bad.append((f.Area(), med, ss[0][1]))
    on = sum(1 for s in ths if abs(s - t_ref) <= tol) / len(ths)
    facts = dict(
        sheet_thickness_mm=round(t_ref, 3), share_at_sheet_thickness=round(on, 3)
    )
    bb = shape.BoundingBox()
    middle = sorted((bb.xlen, bb.ylen, bb.zlen))[1]
    if t_ref > MAX_SHEET or t_ref > 0.25 * middle:
        c = bb.center
        return [
            dict(
                code="NOT_SHEET",
                severity="error",
                value_mm=round(t_ref, 2),
                location_mm=_r((c.x, c.y, c.z)),
                count=1,
                message=f"The part is {t_ref:.1f} mm thick across a {middle:.0f} mm width: too thick to be "
                f"cut and bent from sheet (sheet is thin, at most {MAX_SHEET:.0f} mm).",
                fix="Machine or print it, or redesign it as a thin plate.",
            )
        ], facts
    skin_area = sum(a for a, _ in round_skin)
    if skin_area > 0.05 * (shape.Area() or 1.0):
        _, t = max(round_skin, key=lambda b: b[0])
        return [
            dict(
                code="NOT_SHEET",
                severity="error",
                value_mm=round(t_ref, 2),
                location_mm=_r(t.c),
                count=len(round_skin),
                message=f"{skin_area / (shape.Area() or 1):.0%} of the surface is round or curved all the way "
                "around (like a tube or shaft). Sheet metal is flat plates joined by bends.",
                fix="Turn, mill or print it instead.",
            )
        ], facts
    if not bad:
        return [], facts
    _, th, t = max(bad, key=lambda b: b[0])
    return [
        dict(
            code="NOT_SHEET",
            severity="error",
            value_mm=round(th, 2),
            location_mm=_r(t.c),
            count=len(bad),
            message=f"{len(bad)} face(s) are not {t_ref:.2f} mm sheet: here the material is {th:.2f} mm. "
            "A laser-cut-and-bent part must be one sheet of constant thickness.",
            fix="Remove pockets, bosses and thickness changes, or machine/print it instead.",
        )
    ], facts


def _sheet_skin(f: cq.Face) -> bool:
    """A face that can be the skin of a cut-and-bent part: flat, or a partial cylinder (a bend)."""
    t = f.geomType()
    if t == "PLANE":
        return True
    if t == "CYLINDER":
        u0, u1, _, _ = f._uvBounds()
        return abs(u1 - u0) < math.pi * 1.9
    return False


@per_shape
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
        faces = items(m.FindFromIndex(i))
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
    drilled = {f.hashCode() for wall in round_walls(shape) for f in wall}
    for f in shape.Faces():
        if f.geomType() != "CYLINDER":
            continue
        cyl = BRepAdaptor_Surface(f.wrapped).Cylinder()
        ax = cyl.Axis().Direction()
        if abs(ax.Z()) < 0.99:
            continue
        r = cyl.Radius()
        if f.hashCode() in drilled or r >= MIN_MILL_RADIUS:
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


def deep_narrow_pockets(shape: cq.Shape) -> list[dict]:
    """Milled pockets whose depth is more than ~4x their narrowest in-plane width: the end mill long enough
    to reach the floor is slender for its length, so it deflects and chatters. Round blind holes/counterbores
    are covered by deep_holes; this is for pockets with a polygon (or other non-round) floor."""
    edge_faces = _edge_faces(shape)
    found: list[tuple[float, float, Vec]] = []  # (depth, width, where)
    for f in shape.Faces():
        if f.geomType() != "PLANE":
            continue
        if f.normalAt().z < 0.99:
            continue  # a pocket floor faces straight up: material below it, open air above
        outer = f.outerWire()
        if wire_circle(outer):
            continue  # round floor: a blind hole/counterbore, handled by deep_holes
        rim = None
        for e in outer.Edges():
            idx = edge_faces.FindIndex(e.wrapped)
            if not idx:
                continue
            for nb in items(edge_faces.FindFromIndex(idx)):
                wf = cq.Face(TopoDS.Face_s(nb))
                if wf.wrapped.IsSame(f.wrapped) or wf.geomType() != "PLANE":
                    continue
                wn = wf.normalAt()
                if abs(wn.z) > 0.05:
                    continue  # not a vertical wall
                top = wf.BoundingBox().zmax
                rim = top if rim is None else max(rim, top)
        if rim is None:
            continue
        c = f.Center()
        depth = rim - c.z
        bb = f.BoundingBox()
        width = min(bb.xlen, bb.ylen)
        if depth <= 0.5 or width <= 0:
            continue
        found.append((depth, width, (c.x, c.y, c.z)))
    issues = []
    for depth, width, where in sorted(found, key=lambda x: -(x[0] / x[1])):
        ratio = depth / width
        if ratio <= MAX_POCKET_DEPTH_RATIO:
            continue
        if any(math.dist(where, o["location_mm"]) < max(width, 1.0) for o in issues):
            continue  # the same pocket seen from a neighbouring floor fragment
        issues.append(
            dict(
                code="DEEP_POCKET",
                severity="warning",
                value_mm=round(depth, 2),
                location_mm=_r(where),
                message=f"Pocket here is {depth:.1f} mm deep but only {width:.1f} mm wide ({ratio:.1f}x): "
                "an end mill that long for its diameter deflects and chatters.",
                fix="Widen the pocket, step the depth (rough deeper, finish with a shorter tool), or ask "
                "for a long-reach/stepped end mill (adds cost).",
            )
        )
    return issues[:5]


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


def _beyond_turned_diameter(shape: cq.Shape, d0, p0) -> dict | None:
    """A lathe only makes material inside the largest diameter it turns. Corners of a plate or a box that stick
    out past every coaxial round surface mean the part is not a lathe part at all."""
    dv = (d0.X(), d0.Y(), d0.Z())
    o = (p0.X(), p0.Y(), p0.Z())

    def radial(x: float, y: float, z: float) -> float:
        v = (x - o[0], y - o[1], z - o[2])
        a = _dot(v, dv)
        return math.sqrt(max(_dot(v, v) - a * a, 0.0))

    r_turn = 0.0
    for f in shape.Faces():
        t = f.geomType()
        if t not in ("CYLINDER", "CONE", "TORUS", "SPHERE"):
            continue
        ad = BRepAdaptor_Surface(f.wrapped)
        if t == "SPHERE":
            c = ad.Sphere().Location()
            if radial(c.X(), c.Y(), c.Z()) < 1e-3:
                r_turn = max(r_turn, ad.Sphere().Radius())
            continue
        ax = {"CYLINDER": ad.Cylinder, "CONE": ad.Cone, "TORUS": ad.Torus}[t]().Axis()
        d, loc = ax.Direction(), ax.Location()
        if (
            abs(d.X() * dv[0] + d.Y() * dv[1] + d.Z() * dv[2]) < 0.999
            or radial(loc.X(), loc.Y(), loc.Z()) > 1e-3
        ):
            continue
        for v in f.Vertices():
            r_turn = max(r_turn, radial(v.X, v.Y, v.Z))
        bb = f.BoundingBox()
        if t == "CYLINDER":
            r_turn = max(r_turn, ad.Cylinder().Radius())
        elif t == "TORUS":
            r_turn = max(r_turn, ad.Torus().MajorRadius() + ad.Torus().MinorRadius())
    worst, where = 0.0, None
    for v in shape.Vertices():
        r = radial(v.X, v.Y, v.Z)
        if r > worst:
            worst, where = r, (v.X, v.Y, v.Z)
    if where is None or worst <= r_turn * 1.02 + 0.05:
        return None
    return dict(
        code="NOT_TURNABLE",
        severity="error",
        value_mm=round(worst - r_turn, 2),
        location_mm=_r(where),
        message=f"Material reaches {worst:.1f} mm from the turning axis but the largest round surface on "
        f"it is {r_turn:.1f} mm: a lathe cannot make the corners or flats out there.",
        fix="Mill, cut or print it instead (try compare_processes).",
    )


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
        return [
            dict(
                code="NOT_TURNABLE",
                severity="error",
                location_mm=None,
                message="No round surfaces: this is not a lathe part.",
                fix="Mill, print or cut it instead (try compare_processes).",
            )
        ]
    main = max(axes, key=lambda a: a[0])[1]
    d0, p0 = main.Direction(), main.Location()
    beyond = _beyond_turned_diameter(shape, d0, p0)
    if beyond:
        return [beyond]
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
                ax = {"CYLINDER": ad.Cylinder, "CONE": ad.Cone, "TORUS": ad.Torus}[
                    t
                ]().Axis()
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
    return [
        dict(
            code="NOT_TURNABLE" if sev == "error" else "OFF_AXIS_FEATURES",
            severity=sev,
            count=len(off),
            location_mm=max(off)[1],
            message=f"{len(off)} face(s) ({share:.0%} of the surface) are not round about the main axis."
            + (
                " This is not a lathe part."
                if sev == "error"
                else " A lathe cannot cut them; they need a mill-turn machine or a second milling setup."
            ),
            fix="Mill it instead, or remove off-axis holes and flats."
            if sev == "error"
            else "Accept the extra operation (adds cost) or move these features onto the axis.",
        )
    ]


def _hits(
    inter: IntCurvesFace_ShapeIntersector, o: Vec, d: Vec
) -> list[tuple[float, Vec]]:
    """All intersections of the ray o + w*d (w > 0) with the shape: (distance, outward normal there)."""
    tick()
    inter.Perform(gp_Lin(gp_Pnt(*o), gp_Dir(*d)), 0.0, 1e6)
    out = []
    if not inter.IsDone():
        return out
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
        out.append((w, (nv.X(), nv.Y(), nv.Z())))
    return out


def tool_access(
    shape: cq.Shape, tris: list[Tri], n: int = 900
) -> tuple[list[dict], dict]:
    """Which of the six axis directions a 3-axis mill could reach each surface point from, the fewest setups
    (part flips) that reach everything, and the surfaces no direction reaches (undercuts)."""
    if not tris:
        return [], {}
    picks = sample_points(tris, n, seed=1)
    inter = IntCurvesFace_ShapeIntersector()
    inter.Load(shape.wrapped, 1e-6)
    eps = 1e-3
    reach: list[set[str]] = []
    for t in picks:
        o = (t.c[0] + t.n[0] * eps, t.c[1] + t.n[1] * eps, t.c[2] + t.n[2] * eps)
        seen = set()
        for k, d in ORIENTATIONS.items():
            if _dot(t.n, d) < -1e-3:  # the surface faces away from a tool coming from d
                continue
            # blocked only if the ray ENTERS material; an exit hit means the sample sat a hair inside a curved
            # surface (a flat mesh triangle cuts the chord of a round), not that something is in the way
            if not any(_dot(hn, d) < -0.05 for _, hn in _hits(inter, o, d)):
                seen.add(k)
        reach.append(seen)
    # samples are already spread by area, so each one stands for an equal share of the surface
    unreached = [t for t, s in zip(picks, reach) if not s]
    left = [(t, s) for t, s in zip(picks, reach) if s]
    setups: list[str] = []

    def gain(
        k: str,
    ) -> (
        float
    ):  # surfaces the tool faces count fully, ones it only grazes with its flank half
        d = ORIENTATIONS[k]
        return sum(1.0 if _dot(t.n, d) > 0.3 else 0.5 for t, s in left if k in s)

    # Each sample stands for an equal share of the surface (total_area / n), so convert the leftover
    # sample COUNT into an actual mm^2 figure before deciding whether it is a real feature or just
    # triangulation/silhouette noise at a curved edge. A fixed sample-count fraction (the old 0.5% of n)
    # scales with mesh density, not with the part: a small but real feature (e.g. a connector cutout in
    # an end wall, reachable only from the side) can fall under that fraction on a coarse-ish mesh and
    # silently vanish from setups_needed with no UNDERCUT or other issue raised either, since the points
    # are reachable, just not from a direction already selected. An absolute floor does not have that
    # failure mode: real end-wall/side features are several mm^2 even when small; edge noise is not.
    area_per_sample = (sum(t.area for t in tris) / len(picks)) if picks else 0.0
    min_feature_mm2 = 2.0
    while left:  # greedy set cover
        best = max(
            ORIENTATIONS, key=lambda k: (round(gain(k), 3), k == "+Z", k == "-Z")
        )
        if setups and gain(best) * area_per_sample < min_feature_mm2:
            break  # what is left is sub-mm^2 noise, not a feature worth its own setup
        setups.append(best)
        left = [(t, s) for t, s in left if best not in s]
    if len(setups) == 2:
        axes = {k[1] for k in setups}
        if len(axes) == 1:
            ax = axes.pop()
            bb = shape.BoundingBox()
            dims = {"X": bb.xlen, "Y": bb.ylen, "Z": bb.zlen}
            other = min(v for a, v in dims.items() if a != ax)
            # Both signs of the same axis were picked only because the far face is geometrically
            # unreached, not because anything is actually cut there: for a thin plate, that face is the
            # raw stock skin the part sits flat on, and every hole (through or tapped) is already cut
            # from the opposite, featured face in one pass. Reporting it as a second setup/flip is wrong
            # for this case, so collapse to the one setup that actually has the work.
            if dims[ax] <= 0.3 * other:
                setups = setups[:1]
    share = len(unreached) / len(picks)
    facts = dict(
        setups_needed=len(setups),
        setup_directions=setups,
        unreachable_share=round(share, 4),
    )
    issues = []
    if share > 0.002:
        worst = max(unreached, key=lambda t: t.area)
        issues.append(
            dict(
                code="UNDERCUT",
                severity="error" if share > 0.02 else "warning",
                location_mm=_r(worst.c),
                value_mm2=round(share * sum(t.area for t in tris), 1),
                message=f"About {share:.1%} of the surface cannot be reached by a 3-axis mill from any side "
                "(an undercut or an enclosed pocket).",
                fix="Open the feature to one side, split the part, or ask for 5-axis milling / a T-slot cutter "
                "(adds cost).",
            )
        )
    if len(setups) > 2:
        issues.append(
            dict(
                code="MANY_SETUPS",
                severity="info",
                count=len(setups),
                location_mm=None,
                message=f"Needs {len(setups)} setups (tool from {', '.join(setups)}); each extra setup adds cost.",
                fix="Move features onto the top and bottom faces where you can.",
            )
        )
    return issues, facts


def hole_webs(
    shape: cq.Shape, limit: float, rays: int = 16, error_limit: float | None = None
) -> list[dict]:
    """Material left between each round hole and the nearest other wall (edge, neighbouring hole, pocket),
    measured directly with radial rays, so thin webs next to small holes are never missed by sampling.
    Below `limit` is advice (warning); below `error_limit` (if given) the web is thin enough that it will
    likely fail in the cut or in handling, so it is treated as a blocking error instead."""
    inter = IntCurvesFace_ShapeIntersector()
    inter.Load(shape.wrapped, 1e-6)
    found: list[tuple[float, Vec, float]] = []  # (web, where, hole diameter)
    for wall in round_walls(shape):  # a hole's wall may be one face or several
        cyl = BRepAdaptor_Surface(wall[0].wrapped).Cylinder()
        ax = cyl.Axis()
        a = (ax.Direction().X(), ax.Direction().Y(), ax.Direction().Z())
        loc = (ax.Location().X(), ax.Location().Y(), ax.Location().Z())
        best = None
        spots = []
        for f in wall:
            u0, u1, v0, v1 = f._uvBounds()
            n = max(1, math.ceil(rays * (u1 - u0) / (2 * math.pi) - 1e-6))
            spots += [(f, u0 + (u1 - u0) * i / n, (v0 + v1) / 2) for i in range(n)]
        for f, u, vm in spots:
            gp, gv = gp_Pnt(), gp_Vec()
            BRepGProp_Face(f.wrapped).Normal(u, vm, gp, gv)
            if gv.Magnitude() < 1e-12:
                continue
            gv.Normalize()
            pt, nn = (gp.X(), gp.Y(), gp.Z()), (gv.X(), gv.Y(), gv.Z())
            radial = _sub(pt, loc)
            radial = _sub(radial, tuple(a_ * _dot(radial, a) for a_ in a))
            if (
                _dot(nn, radial) >= 0
            ):  # normal points away from the axis: a boss, not a hole
                best = None
                break
            d = tuple(-x for x in nn)  # into the material
            o = (pt[0] + d[0] * 1e-3, pt[1] + d[1] * 1e-3, pt[2] + d[2] * 1e-3)
            exits = [w for w, hn in _hits(inter, o, d) if _dot(hn, d) > 0.2]
            if exits:
                w = min(exits) + 1e-3
                if best is None or w < best[0]:
                    best = (w, tuple(pt[j] + d[j] * w / 2 for j in range(3)))
        if best:
            found.append((best[0], best[1], 2 * cyl.Radius()))
    issues = []
    for web, where, dia in sorted(found)[:5]:
        if web < limit:
            sev = (
                "error" if error_limit is not None and web < error_limit else "warning"
            )
            extra = (
                " This is too thin to survive cutting or handling, not just tight."
                if sev == "error"
                else ""
            )
            issues.append(
                dict(
                    code="HOLE_NEAR_EDGE",
                    severity=sev,
                    value_mm=round(web, 2),
                    location_mm=_r(where),
                    message=f"Only {web:.2f} mm of material between the Ø{dia:.1f} mm hole and the next wall; "
                    f"the minimum here is {limit:.2f} mm.{extra}",
                    fix="Move the hole away from the edge or neighbouring feature, or make it smaller.",
                )
            )
    return issues


DENSITY_G_CM3 = {  # matched against the material name, first match wins
    "stainless": 8.0,
    "steel": 7.85,
    "alumin": 2.70,
    "brass": 8.5,
    "copper": 8.96,
    "titanium": 4.43,
    "pa12": 1.01,
    "nylon": 1.01,
    "petg": 1.27,
    "pla": 1.24,
    "abs": 1.04,
    "asa": 1.07,
    "pom": 1.41,
    "delrin": 1.41,
    "peek": 1.30,
    "polycarbonate": 1.20,
    "resin": 1.15,
}


def mass_grams(volume_mm3: float, material: str | None) -> tuple[float, str] | None:
    m = (material or "").lower()
    for key, rho in DENSITY_G_CM3.items():
        if key in m:
            return round(volume_mm3 / 1000 * rho, 1), key
    return None


def internal_voids(shape: cq.Shape, process: str) -> list[dict]:
    """A solid with more than one shell has a sealed cavity inside."""
    voids = []
    for sol in shape.Solids():
        shells = sol.Shells()
        if len(shells) > 1:
            outer = max(shells, key=lambda sh: sh.BoundingBox().DiagonalLength)
            voids += [sh for sh in shells if not sh.isSame(outer)]
    if not voids:
        return []
    sev, why = {
        "fdm": ("info", "it prints as a sealed void, which is fine if intended"),
        "sls_mjf": ("warning", "unsintered powder stays trapped inside it"),
    }.get(process, ("error", f"{process} cannot reach a sealed cavity"))
    c = voids[0].Center()
    return [
        dict(
            code="INTERNAL_VOID",
            severity=sev,
            count=len(voids),
            location_mm=_r((c.x, c.y, c.z)),
            message=f"{len(voids)} sealed cavit{'y' if len(voids) == 1 else 'ies'} inside the part; {why}.",
            fix="Open the cavity to the outside (add escape holes for SLS/MJF) or make the part solid.",
        )
    ]


def sheet_form(shape: cq.Shape, t: float | None) -> list[dict]:
    """Laser cut and bend needs a part that unfolds flat from one sheet a laser can cut. A tube or closed box
    (a cut across its length is a closed ring) cannot be unfolded; very thick plate is beyond most shops' lasers."""
    out: list[dict] = []
    bb = shape.BoundingBox()
    dims = [(bb.xlen, 0), (bb.ylen, 1), (bb.zlen, 2)]
    _, ax = max(dims)
    c = bb.center
    normal = [cq.Vector(1, 0, 0), cq.Vector(0, 1, 0), cq.Vector(0, 0, 1)][ax]
    for frac in (0.3, 0.5, 0.7):
        origin = cq.Vector(c.x, c.y, c.z)
        lo = [bb.xmin, bb.ymin, bb.zmin][ax]
        span = [bb.xlen, bb.ylen, bb.zlen][ax]
        if ax == 0:
            origin.x = lo + frac * span
        elif ax == 1:
            origin.y = lo + frac * span
        else:
            origin.z = lo + frac * span
        try:
            sec = shape.intersect(_slab(origin, normal))
            faces = [f for f in sec.Faces() if abs(f.normalAt().dot(normal)) > 0.99]
        except Exception:
            continue
        if any(f.innerWires() for f in faces):
            out.append(
                dict(
                    code="CLOSED_SECTION",
                    severity="error",
                    location_mm=_r((origin.x, origin.y, origin.z)),
                    message="This is a tube or closed box: a cut across it is a closed ring, so it cannot "
                    "be cut flat from one sheet and bent.",
                    fix="Buy tube or box-section stock and cut it to length (tube laser or saw), leave an "
                    "open seam to weld, or split it into flat parts.",
                )
            )
            break
    if t:
        t = round(t, 3)  # an 8 mm plate can measure 8.0000001
        if t > 20:
            out.append(
                dict(
                    code="SHEET_TOO_THICK",
                    severity="error",
                    value_mm=round(t, 2),
                    location_mm=None,
                    message=f"{t:g} mm is beyond what laser shops cut and bend.",
                    fix="Mill it from plate, or waterjet or flame-cut it (and drop the bends).",
                )
            )
        elif t > 8:
            out.append(
                dict(
                    code="SHEET_THICK",
                    severity="warning",
                    value_mm=round(t, 2),
                    location_mm=None,
                    message=f"{t:g} mm plate: lasers cut mild steel this thick, but most shops stop at "
                    "6-8 mm for aluminium and stainless, and bending it needs a large press brake.",
                    fix="Check the maker's thickness limit for your material, or mill it from plate.",
                )
            )
    return out


def _opened_area(wire: cq.Wire, r: float) -> tuple[float, list[cq.Face]]:
    """Area of the region a laser of kerf-free width 2r can actually reach: shrink by r, grow back by r.
    Anything narrower than 2r disappears."""
    try:
        inner = wire.offset2D(-r, "arc")
    except Exception:
        return 0.0, []
    faces, unseen = [], 0.0
    for w in inner:
        for again in (_redrawn, lambda x: x):
            try:
                faces += [cq.Face.makeFromWires(w2) for w2 in again(w).offset2D(r, "arc")]
                break
            except Exception:
                continue
        else:  # the kernel could not grow it back: the area it would have had, so nothing counts as lost
            unseen += cq.Face.makeFromWires(w).Area() + r * w.Length() + math.pi * r * r
    return unseen + sum(f.Area() for f in faces), faces


def _redrawn(wire: cq.Wire) -> cq.Wire:
    """The same outline with its lines and arcs drawn afresh. The kernel often fails to offset an outline that is
    itself an offset, when the first one's coordinates are a hair off round numbers."""
    edges = []
    for e in wire.Edges():
        a, b = e.startPoint(), e.endPoint()
        if e.geomType() == "LINE":
            e = cq.Edge.makeLine(a, b)
        elif e.geomType() == "CIRCLE" and (a - b).Length > 1e-6:
            e = cq.Edge.makeThreePointArc(a, e.positionAt(0.5), b)
        edges.append(e)
    return cq.Wire.assembleEdges(edges)


def narrow_features(shape: cq.Shape, t: float | None) -> list[dict]:
    """Slots, cut-outs and tabs narrower than the sheet thickness: lasers cannot cut a slot narrower than about
    one thickness cleanly, and a tab that thin burns away or bends. Round holes are left to HOLE_TOO_SMALL."""
    if not t:
        return []
    found: list[tuple[str, float, Vec]] = []  # (kind, lost area, where)
    for f in shape.Faces():
        if f.geomType() != "PLANE" or f.Area() <= 0:
            continue
        perimeter = sum(e.Length() for e in f.Edges()) or 1.0
        if 2 * f.Area() / perimeter <= 1.5 * t:  # a cut edge, not a sheet skin
            continue
        wires = [
            ("cut-out", w)
            for w in f.innerWires()
            if not wire_circle(w)
        ]
        wires.append(("tab", f.outerWire()))
        for kind, w in wires:
            region = cq.Face.makeFromWires(w)
            area = region.Area()
            kept, faces = _opened_area(w, t / 2)
            lost = area - kept
            if lost <= t * t:  # only sharp corners rounded off
                continue
            where = region.Center()
            try:
                rest = region.cut(*faces) if faces else region
                if rest.Area() > 0:
                    where = max(rest.Faces(), key=lambda x: x.Area()).Center()
            except Exception:
                pass
            found.append((kind, lost, (where.x, where.y, where.z)))
    out: list[dict] = []
    for kind, lost, where in sorted(found, key=lambda x: -x[1]):
        if any(math.dist(where, o["location_mm"]) < 1.5 * t + 0.01 for o in out):
            continue  # the same feature seen from the other side of the sheet
        what = (
            "A slot or cut-out"
            if kind == "cut-out"
            else "A tab or finger of the outline"
        )
        out.append(
            dict(
                code="FEATURE_TOO_NARROW",
                severity="warning",
                value_mm=round(lost, 1),
                location_mm=_r(where),
                message=f"{what} here is narrower than the {t:g} mm sheet ({lost:.1f} mm2 of it): "
                "lasers cut slots at least about one thickness wide, and thinner tabs burn or bend.",
                fix=f"Make it at least {t:g} mm wide, or have it machined or waterjet cut.",
            )
        )
    return out[:5]


def feature_webs(shape: cq.Shape, t: float | None) -> list[dict]:
    """Material left between two non-circular cut-outs on the same sheet face, or between a cut-out and the
    outline, measured as the direct gap between their boundary wires. narrow_features only catches a feature
    that is narrow ON ITS OWN (a thin slot, a thin tab); it never looks at the material BETWEEN two separately
    fine-sized openings (e.g. three 48.5 mm lightening windows spaced 50 mm apart in 4 mm sheet leave only
    1.5 mm webs between them), so that case was passing silently. Round holes are left to HOLE_NEAR_EDGE,
    which already measures hole-to-wall webs directly by ray casting."""
    if not t:
        return []
    found: list[tuple[float, Vec]] = []  # (web, where)
    for f in shape.Faces():
        if f.geomType() != "PLANE" or f.Area() <= 0:
            continue
        perimeter = sum(e.Length() for e in f.Edges()) or 1.0
        if 2 * f.Area() / perimeter <= 1.5 * t:  # a cut edge, not a sheet skin
            continue
        cutouts = [
            w
            for w in f.innerWires()
            if not wire_circle(w)
        ]
        if not cutouts:
            continue
        outer = f.outerWire()
        for i, w1 in enumerate(cutouts):
            for w2 in cutouts[i + 1 :] + [outer]:
                try:
                    d = w1.distance(w2)
                except Exception:
                    continue
                if d < 1e-6 or d > 3 * t:
                    continue
                c1, c2 = w1.Center(), w2.Center()
                where = ((c1.x + c2.x) / 2, (c1.y + c2.y) / 2, (c1.z + c2.z) / 2)
                found.append((d, where))
    out: list[dict] = []
    for web, where in sorted(found):
        if any(math.dist(where, o["location_mm"]) < 1.5 * t + 0.01 for o in out):
            continue  # the same web seen again from the other side of the sheet (top and bottom face)
        if web < t:
            sev = "error" if web < 0.5 * t else "warning"
            extra = (
                " This is too thin to survive cutting or handling, not just tight."
                if sev == "error"
                else ""
            )
            out.append(
                dict(
                    code="THIN_WEB",
                    severity=sev,
                    value_mm=round(web, 2),
                    location_mm=_r(where),
                    message=f"Only {web:.2f} mm of material between two cut features here; the minimum for "
                    f"{t:g} mm sheet is about {t:g} mm (one thickness).{extra}",
                    fix="Move the features apart to at least one sheet thickness, or combine them into one "
                    "cut-out.",
                )
            )
    return out[:5]


def _slab(origin: cq.Vector, normal: cq.Vector) -> cq.Solid:
    """A thin, very large slab through origin, perpendicular to normal (a cutting plane with volume)."""
    big, th = 1e4, 1e-3
    box = cq.Solid.makeBox(big, big, th, pnt=cq.Vector(-big / 2, -big / 2, -th / 2))
    if abs(normal.x) > 0.5:
        box = box.rotate(cq.Vector(), cq.Vector(0, 1, 0), 90)
    elif abs(normal.y) > 0.5:
        box = box.rotate(cq.Vector(), cq.Vector(1, 0, 0), 90)
    return box.translate(origin)


def _reach_along(inter: IntCurvesFace_ShapeIntersector, t: Tri, d: Vec, eps: float = 1e-3) -> bool:
    """Whether a mould half moving along d can release the surface at t: t faces d (or is parallel to it) and
    no material lies between t and the outside along d."""
    if _dot(t.n, d) < -1e-3:
        return False
    o = (t.c[0] + t.n[0] * eps, t.c[1] + t.n[1] * eps, t.c[2] + t.n[2] * eps)
    return not any(_dot(hn, d) < -0.05 for _, hn in _hits(inter, o, d))


def _draft_free_faces(shape: cq.Shape, axis: Vec) -> list[tuple[float, Vec]]:
    """Faces with no draft along the pull axis: planes parallel to it, cylinders whose axis is along it.
    (area mm2, a point on the face)."""
    tol = math.sin(math.radians(MOULD_DRAFT_DEG))
    out = []
    for f in shape.Faces():
        kind = f.geomType()
        if kind == "PLANE":
            n = f.normalAt()
            if abs(n.x * axis[0] + n.y * axis[1] + n.z * axis[2]) < tol:
                out.append((f.Area(), tuple(f.Center())))
        elif kind == "CYLINDER":
            ad = BRepAdaptor_Surface(f.wrapped).Cylinder().Axis().Direction()
            if abs(ad.X() * axis[0] + ad.Y() * axis[1] + ad.Z() * axis[2]) > math.cos(tol):
                out.append((f.Area(), tuple(f.Center())))
    return out


def _section(inter: IntCurvesFace_ShapeIntersector, t: Tri, th: float) -> float:
    """The local section at a wall sample: through the midpoint of its normal ray, the shortest chord along X, Y
    or Z (or the normal ray itself). A ray from a rim or edge runs along the wall's length; this measures across."""
    m = (t.c[0] - t.n[0] * th / 2, t.c[1] - t.n[1] * th / 2, t.c[2] - t.n[2] * th / 2)
    best = th
    for d in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)):
        fwd = [w for w, _ in _hits(inter, m, d)]
        back = [w for w, _ in _hits(inter, m, (-d[0], -d[1], -d[2]))]
        if fwd and back:
            best = min(best, min(fwd) + min(back))
    return best


def moulding(shape: cq.Shape, tris: list[Tri], samples: list[tuple[float, Tri]],
             n: int = 600) -> tuple[list[dict], dict]:
    """Injection moulding: the pull direction that leaves the least undercut, how many side actions the
    remaining undercuts need, faces without draft, and thick or uneven walls."""
    if not tris:
        return [], {}
    picks = sample_points(tris, n, seed=2)
    inter = IntCurvesFace_ShapeIntersector()
    inter.Load(shape.wrapped, 1e-6)
    area_per = sum(t.area for t in tris) / len(picks)
    axes = {"Z": (0.0, 0.0, 1.0), "Y": (0.0, 1.0, 0.0), "X": (1.0, 0.0, 0.0)}
    best = None
    for name, ax in axes.items():  # Z first: ties keep the usual "open along Z"
        neg = (-ax[0], -ax[1], -ax[2])
        trapped = [t for t in picks if not _reach_along(inter, t, ax) and not _reach_along(inter, t, neg)]
        if best is None or len(trapped) < len(best[2]):
            best = (name, ax, trapped)
        if not trapped:
            break
    pull, ax, trapped = best
    # side actions: lateral directions (perpendicular to the pull) that release what the two halves cannot
    lateral = {k: d for k, d in ORIENTATIONS.items() if abs(_dot(d, ax)) < 0.5}
    left, sides = list(trapped), []
    while left:
        k = max(lateral, key=lambda k: sum(_reach_along(inter, t, lateral[k]) for t in left))
        freed = [t for t in left if _reach_along(inter, t, lateral[k])]
        if len(freed) * area_per < 2.0:  # under 2 mm2: edge noise, not a feature
            break
        sides.append(k)
        left = [t for t in left if t not in freed]
    undercut_mm2 = len(trapped) * area_per
    issues: list[dict] = []
    facts: dict = dict(pull_direction=pull, side_actions=len(sides), undercut_area_mm2=round(undercut_mm2, 1))
    if sides:
        worst = max(trapped, key=lambda t: t.area)
        issues.append(dict(
            code="UNDERCUT", severity="warning", count=len(sides), location_mm=_r(worst.c),
            value_mm2=round(undercut_mm2, 1),
            message=f"Undercut: about {undercut_mm2:.0f} mm2 can't be released by a mould opening along "
                    f"{pull}. It needs {len(sides)} side action(s) or lifter(s) (from {', '.join(sides)}), "
                    "which add to the mould cost.",
            fix="Open the feature towards the pull direction, turn a side hole into a slot through the part, or "
                "accept the side action cost.",
        ))
    if len(left) * area_per >= 2.0:
        t = max(left, key=lambda t: t.area)
        issues.append(dict(
            code="NOT_MOULDABLE", severity="error", location_mm=_r(t.c),
            value_mm2=round(len(left) * area_per, 1),
            message="Part of the surface can't be released by the mould halves or any side action (an "
                    "enclosed cavity, a hole that turns a corner, or walls that lean the wrong way).",
            fix="Split the part into pieces that each open to one side, or mould it in halves and join them.",
        ))
    free = _draft_free_faces(shape, ax)
    if free:
        total = sum(a for a, _ in free)
        facts["no_draft_area_mm2"] = round(total, 1)
        biggest = max(free)
        issues.append(dict(
            code="NO_DRAFT", severity="warning", count=len(free), location_mm=_r(biggest[1]),
            value_mm2=round(total, 1),
            message=f"{len(free)} face(s) ({total:.0f} mm2) run straight along the pull direction ({pull}) with "
                    "no draft, so the part drags or sticks when it is ejected.",
            fix="Add at least 1 deg of draft to faces along the pull (1.5-2 deg is safer; add about 1 deg per "
                "0.025 mm of texture depth).",
        ))
    if samples:
        samples = [(_section(inter, t, s) if s > MOULD_MAX_WALL else s, t) for s, t in samples]
        th = sorted(s for s, _ in samples)
        p10, p90 = th[len(th) // 10], th[(len(th) * 9) // 10]
        facts.update(typical_wall_mm=round(th[len(th) // 2], 2), thickest_wall_mm=round(p90, 2))
        if p90 > MOULD_MAX_WALL:
            t = max(samples, key=lambda s: s[0])[1]
            issues.append(dict(
                code="THICK_SECTION", severity="warning", value_mm=round(p90, 2), location_mm=_r(t.c),
                message=f"Sections about {p90:.1f} mm thick: over {MOULD_MAX_WALL:g} mm, moulded plastic sinks, "
                        "traps voids and cools slowly, which lengthens every cycle.",
                fix="Core out thick areas to an even wall (1.5-3 mm for most resins) and add ribs (about 60% of "
                    "the wall) for stiffness.",
            ))
        elif p10 > 0 and p90 / p10 > MOULD_WALL_RATIO:
            issues.append(dict(
                code="UNEVEN_WALLS", severity="warning", value_mm=round(p90, 2), location_mm=None,
                message=f"Walls range from about {p10:.1f} to {p90:.1f} mm; uneven walls cool unevenly, which "
                        "warps the part and leaves sink marks.",
                fix="Keep walls within about 2x of each other, with gradual transitions between thick and thin.",
            ))
    return issues, facts

