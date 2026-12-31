"""Sheet-metal bend detection and flat-pattern unfolding for custom (non-template) bent sheet parts.

FabRouter's laser_cut_bend process only ever produced a flat DXF for its own parametric templates.
A user writing their own CadQuery code for an L bracket, U bracket, phone stand or enclosure got
nothing: no flat pattern, and no check for a sharp (zero-radius) bend, a too-short flange, or a hole
breaking out near a fold. This module adds that, for any solid made of flat flanges joined by straight
(cylindrical or sharp) bends:

- find_bends(shape, t): every bend, rounded or sharp.
- unfold(shape, t, k_factor): the flat pattern (a planar Face with holes preserved) + bend info.
- dxf_with_bend_lines(face, bends, path): the flat pattern as DXF with bend lines on a BEND layer.
- bend_issues(shape, t, bends): SHARP_BEND / SHORT_FLANGE / HOLE_NEAR_BEND / FEATURE_TOO_SMALL.

Convention (matches sheet_flange_plate.py / motor_plate.py): bend allowance BA = angle_rad * (r + k*t).
A sharp bend is modelled as r = 0 (still gets a small BA from the K-factor term, as real press-brake
air bends do). "angle_deg" is the standard sheet-metal bend angle: 0 deg = flat, 90 deg = a right-angle
bracket, 180 deg = folded flat back on itself. It equals the angle between the two flanges' outer-face
normals, which for a rounded bend is exactly the cylindrical arc's angular span.

Scope / limitations (documented, not silently assumed): supports a TREE of flat flanges (no closed
loops) joined by bends whose axes are all mutually PARALLEL, with a single, globally consistent "outer"
skin (the common case for brackets, channels, stands, box sides unfolded one at a time). Anything else
(non-parallel bend axes, closed loops/tubes, curved/conical/rolled surfaces, flanges that would overlap
once flattened, or a part where volume and flattened-area*t disagree by more than a few percent) returns
(None, {"reason": ...}) rather than guessing.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cadquery as cq
from fabrouter.circles import wire_circle
from fabrouter.occ import items
from fabrouter.once import per_shape
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.ChFi3d import ChFi3d
from OCP.ChFiDS import ChFiDS_TypeOfConcavity
from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

Vec = tuple[float, float, float]


@dataclass
class Bend:
    """One bend (rounded or sharp). `flange_faces` are the two flanges' outer faces it joins."""

    angle_deg: float
    inner_radius: float
    axis: Vec
    point: Vec
    length: float
    flange_faces: tuple[cq.Face, cq.Face]
    # Internal bookkeeping for unfold(): the tangent point (rounded) or shared-edge point (sharp) on
    # each side, in the SAME order as flange_faces. Not part of the documented contract.
    _tangent_points: tuple[Vec, Vec] = field(
        default=((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)), repr=False
    )
    # Sharp bends only: a point on the outer corner edge. The outer faces run past their tangent lines to
    # this corner; find_bends trims that strip off so unfold sees the true (inner) leg lengths.
    _corner: Vec | None = field(default=None, repr=False)


# ---------------------------------------------------------------------------------------------------
# small vector helpers (kept local so this module has no hidden dependency on dfm's internals)
# ---------------------------------------------------------------------------------------------------


def _sub(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a: Vec, b: Vec) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _scale(a: Vec, s: float) -> Vec:
    return (a[0] * s, a[1] * s, a[2] * s)


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec, b: Vec) -> Vec:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(a: Vec) -> float:
    return math.sqrt(max(_dot(a, a), 0.0))


def _unit(a: Vec) -> Vec:
    n = _norm(a)
    return (0.0, 0.0, 0.0) if n < 1e-12 else _scale(a, 1.0 / n)


def _reject(v: Vec, axis: Vec) -> Vec:
    """`v` with the component along unit vector `axis` removed."""
    d = _dot(v, axis)
    return _sub(v, _scale(axis, d))


def _rotate_point(p: Vec, axis_point: Vec, axis_dir: Vec, angle_deg: float) -> Vec:
    trsf = gp_Trsf()
    trsf.SetRotation(
        gp_Ax1(gp_Pnt(*axis_point), gp_Dir(*axis_dir)), math.radians(angle_deg)
    )
    out = gp_Pnt(*p).Transformed(trsf)
    return (out.X(), out.Y(), out.Z())


# Ops are ("rotate", axis_point, axis_dir, angle_deg) or ("translate", vector). They are always
# derived from the part's ORIGINAL (undeformed) geometry, then replayed on faces/points on demand -
# this is the standard "kinematic chain" trick: each flange's op list = [its own local unfold step]
# + [its parent's op list], so nothing needs to track the parent's CURRENT position while computing it.
Op = tuple


def _apply_ops_face(face: cq.Face, ops: list[Op]) -> cq.Face:
    out = face
    for op in ops:
        if op[0] == "rotate":
            _, p, d, ang = op
            out = out.rotate(cq.Vector(*p), cq.Vector(*_add(p, d)), ang)
        else:
            out = out.translate(cq.Vector(*op[1]))
    return out


def _apply_ops_point(p: Vec, ops: list[Op]) -> Vec:
    out = p
    for op in ops:
        if op[0] == "rotate":
            _, ap, ad, ang = op
            out = _rotate_point(out, ap, ad, ang)
        else:
            out = _add(out, op[1])
    return out


# ---------------------------------------------------------------------------------------------------
# face classification
# ---------------------------------------------------------------------------------------------------


def _is_broad(f: cq.Face, t: float) -> bool:
    """A planar face big enough to be a flange surface (not a thin laser-cut edge strip of width ~t)."""
    if f.geomType() != "PLANE":
        return False
    peri = sum(e.Length() for e in f.Edges()) or 1.0
    return (2 * f.Area() / peri) > 1.5 * t


def _face_index(faces: list[cq.Face], face: cq.Face) -> int | None:
    for i, f in enumerate(faces):
        if f.wrapped.IsSame(face.wrapped):
            return i
    return None


def _emap_entries(shape: cq.Shape) -> list[tuple[cq.Edge, list[cq.Face]]]:
    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape.wrapped, TopAbs_EDGE, TopAbs_FACE, m)
    out = []
    for i in range(1, m.Extent() + 1):
        e = cq.Edge(TopoDS.Edge_s(m.FindKey(i)))
        fcs = [cq.Face(TopoDS.Face_s(x)) for x in items(m.FindFromIndex(i))]
        out.append((e, fcs))
    return out


def _edge_neighbors(entries, face: cq.Face, edge: cq.Edge) -> list[cq.Face]:
    for e, fcs in entries:
        if e.wrapped.IsSame(edge.wrapped):
            return [f for f in fcs if not f.wrapped.IsSame(face.wrapped)]
    return []


def _pair_flanges(
    faces: list[cq.Face], broad: list[tuple[int, cq.Face]], t: float
) -> dict[int, int]:
    """Pair each broad planar face with its thickness partner (same flange, other side): antiparallel
    normal, planes offset by ~t."""
    items = [(i, f, f.normalAt().toTuple(), f.Center().toTuple()) for i, f in broad]
    partner: dict[int, int] = {}
    for ii in range(len(items)):
        i, fi, ni, ci = items[ii]
        if i in partner:
            continue
        best = None
        for jj in range(len(items)):
            if ii == jj:
                continue
            j, fj, nj, cj = items[jj]
            if j in partner or _dot(ni, nj) > -0.999:
                continue
            d = abs(_dot(_sub(cj, ci), ni))
            if abs(d - t) > 0.1 * t + 0.05:
                continue
            score = min(fi.Area(), fj.Area()) / max(fi.Area(), fj.Area())
            if best is None or score > best[0]:
                best = (score, j)
        if best:
            partner[i] = best[1]
            partner[best[1]] = i
    return partner


# ---------------------------------------------------------------------------------------------------
# find_bends
# ---------------------------------------------------------------------------------------------------


def _rounded_bends(faces: list[cq.Face], entries) -> list[tuple[Bend, float]]:
    """Returns (Bend, t_observed) pairs, t_observed = outer_r - inner_r, so the caller can sanity
    check it against the sheet thickness."""
    cyls = []
    for i, f in enumerate(faces):
        if f.geomType() != "CYLINDER":
            continue
        u0, u1, v0, v1 = f._uvBounds()
        if abs(u1 - u0) >= math.pi * 1.9:
            continue  # a full hole/boss, not a bend
        c = BRepAdaptor_Surface(f.wrapped).Cylinder()
        ax = c.Axis()
        d = _unit((ax.Direction().X(), ax.Direction().Y(), ax.Direction().Z()))
        o = (ax.Location().X(), ax.Location().Y(), ax.Location().Z())
        cyls.append(dict(i=i, f=f, d=d, o=o, r=c.Radius(), u0=u0, u1=u1, v0=v0, v1=v1))
    used: set[int] = set()
    out: list[tuple[Bend, float]] = []
    for a in range(len(cyls)):
        ca = cyls[a]
        if ca["i"] in used:
            continue
        for b in range(len(cyls)):
            if a == b:
                continue
            cb = cyls[b]
            if cb["i"] in used:
                continue
            if abs(abs(_dot(ca["d"], cb["d"])) - 1) > 1e-4:
                continue
            v = _sub(cb["o"], ca["o"])
            along = _dot(v, ca["d"])
            off = math.sqrt(max(_dot(v, v) - along * along, 0.0))
            if off > 1e-3 or abs(ca["r"] - cb["r"]) < 1e-6:
                continue
            outer, inner = (ca, cb) if ca["r"] > cb["r"] else (cb, ca)
            bend = _bend_from_outer_cyl(entries, outer, inner)
            if bend:
                out.append((bend, outer["r"] - inner["r"]))
            used |= {ca["i"], cb["i"]}
            break
    return out


def _bend_from_outer_cyl(entries, outer, inner) -> Bend | None:
    f = outer["f"]
    line_edges = [e for e in f.Edges() if e.geomType() == "LINE"]
    if len(line_edges) != 2:
        return None
    sides, tps = [], []
    for e in line_edges:
        nb = [x for x in _edge_neighbors(entries, f, e) if x.geomType() == "PLANE"]
        if not nb:
            return None
        sides.append(nb[0])
        tps.append(e.Center().toTuple())
    axis_dir = outer["d"]
    v0, v1 = outer["v0"], outer["v1"]
    point = _add(outer["o"], _scale(axis_dir, (v0 + v1) / 2))
    angle = math.degrees(abs(outer["u1"] - outer["u0"]))
    return Bend(
        angle_deg=round(angle, 3),
        inner_radius=round(inner["r"], 4),
        axis=axis_dir,
        point=tuple(round(x, 4) for x in point),
        length=round(abs(v1 - v0), 4),
        flange_faces=(sides[0], sides[1]),
        _tangent_points=(tps[0], tps[1]),
    )


FACET_MAX_TURN = 30.0  # degrees between neighbouring facets of one faceted bend


def _faceted_bends(
    faces: list[cq.Face], broad: list[tuple[int, cq.Face]], entries, t: float
) -> list[Bend]:
    """Bends written as a run of narrow flat facets instead of a cylinder, as IronStream (CADbuildr) and other
    faceted STEP exporters write them. A run of narrow planar faces, joined along parallel straight edges and
    turning a little at each, that links two broad flanges and turns as much as they do, is one arc; its outer
    and inner arcs about the same axis, about t apart in radius, are one bend. The arc's facet corners lie on the
    true arc, so the radius comes from the chord between its two ends: r = chord / (2 sin(angle / 2))."""
    broad_idx = {i for i, _ in broad}
    by_hash: dict[int, list[int]] = {}
    for i, f in enumerate(faces):
        by_hash.setdefault(f.wrapped.__hash__(), []).append(i)

    def index(f: cq.Face) -> int | None:
        return next(
            (
                i
                for i in by_hash.get(f.wrapped.__hash__(), [])
                if faces[i].wrapped.IsSame(f.wrapped)
            ),
            None,
        )

    links: dict[int, list[tuple[int, cq.Edge, float]]] = {}
    for e, fcs in entries:
        if (
            e.geomType() != "LINE"
            or len(fcs) != 2
            or any(f.geomType() != "PLANE" for f in fcs)
        ):
            continue
        i0, i1 = index(fcs[0]), index(fcs[1])
        if i0 is None or i1 is None or (i0 in broad_idx and i1 in broad_idx):
            continue
        n0, n1 = faces[i0].normalAt().toTuple(), faces[i1].normalAt().toTuple()
        turn = math.degrees(math.acos(max(-1.0, min(1.0, _dot(n0, n1)))))
        if 0.1 < turn <= FACET_MAX_TURN:
            links.setdefault(i0, []).append((i1, e, turn))
            links.setdefault(i1, []).append((i0, e, turn))

    arcs, seen = [], set()
    for start in links:
        if start in broad_idx or start in seen:
            continue
        run, stack = set(), [start]
        while stack:
            i = stack.pop()
            if i in run:
                continue
            run.add(i)
            stack += [j for j, _, _ in links[i] if j not in broad_idx]
        seen |= run
        ends = [(j, e) for i in run for j, e, _ in links[i] if j in broad_idx]
        if len(ends) != 2 or ends[0][0] == ends[1][0]:
            continue
        axis = _unit(ends[0][1].tangentAt(0.5).toTuple())
        edges = [e for i in run for _, e, _ in links[i]]
        if any(
            abs(abs(_dot(_unit(e.tangentAt(0.5).toTuple()), axis)) - 1) > 1e-3
            for e in edges
        ):
            continue
        (ia, ea), (ib, eb) = ends
        na, nb = faces[ia].normalAt().toTuple(), faces[ib].normalAt().toTuple()
        angle = math.degrees(math.acos(max(-1.0, min(1.0, _dot(na, nb)))))
        turned = (
            sum(turn for i in run for _, _, turn in links[i]) / 2
            + sum(turn for i in run for j, _, turn in links[i] if j in broad_idx) / 2
        )
        if angle < 1.0 or abs(turned - angle) > 1.0:
            continue  # not one arc turning steadily from one flange to the other
        pa, pb = ea.Center().toTuple(), eb.Center().toTuple()
        r = _norm(_reject(_sub(pb, pa), axis)) / (2 * math.sin(math.radians(angle) / 2))
        center = min(
            (_sub(pa, _scale(na, s * r)) for s in (1, -1)),
            key=lambda c: abs(_norm(_reject(_sub(pb, c), axis)) - r),
        )
        arcs.append(
            dict(
                r=r,
                center=center,
                axis=axis,
                angle=angle,
                faces=(faces[ia], faces[ib]),
                tps=(pa, pb),
                length=ea.Length(),
            )
        )

    out, used = [], set()
    for a, outer in enumerate(arcs):
        for b, inner in enumerate(arcs):
            if a == b or a in used or b in used or outer["r"] <= inner["r"]:
                continue
            if abs(abs(_dot(outer["axis"], inner["axis"])) - 1) > 1e-3:
                continue
            if (
                _norm(_reject(_sub(outer["center"], inner["center"]), outer["axis"]))
                > 0.05 * t + 1e-3
            ):
                continue
            if abs(outer["r"] - inner["r"] - t) > 0.15 * t + 0.05:
                continue
            used |= {a, b}
            out.append(
                Bend(
                    angle_deg=round(outer["angle"], 3),
                    inner_radius=round(inner["r"], 4),
                    axis=outer["axis"],
                    point=tuple(round(x, 4) for x in outer["center"]),
                    length=round(outer["length"], 4),
                    flange_faces=outer["faces"],
                    _tangent_points=outer["tps"],
                )
            )
    return out


def _sharp_bends(faces, broad, entries, partner) -> list[Bend]:
    broad_idx = {i for i, _ in broad}
    out, seen = [], set()
    for e, fcs in entries:
        if e.geomType() != "LINE" or len(fcs) != 2:
            continue
        f0, f1 = fcs
        if f0.geomType() != "PLANE" or f1.geomType() != "PLANE":
            continue
        i0, i1 = _face_index(faces, f0), _face_index(faces, f1)
        if i0 is None or i1 is None or i0 not in broad_idx or i1 not in broad_idx:
            continue
        key = frozenset((i0, i1))
        if key in seen:
            continue
        n0, n1 = f0.normalAt().toTuple(), f1.normalAt().toTuple()
        ang = math.degrees(math.acos(max(-1.0, min(1.0, _dot(n0, n1)))))
        if ang < 1.0 or ang > 179.0:
            continue  # flat continuation, or a degenerate fold-back
        kind = ChFi3d.DefineConnectType_s(e.wrapped, f0.wrapped, f1.wrapped, 1e-4, True)
        if kind != ChFiDS_TypeOfConcavity.ChFiDS_Convex:
            continue  # the inner (concave) corner of the same fold; use the outer one
        j0, j1 = partner.get(i0), partner.get(i1)
        if j0 is None or j1 is None or not _shares_edge(entries, faces[j0], faces[j1]):
            continue  # no matching inner corner -> not a genuine through-thickness bend
        seen.add(key)
        seen.add(frozenset((j0, j1)))
        axis_dir = _unit(e.tangentAt(0.5).toTuple())
        # A sharp bend is a zero-radius rounded bend: it turns about the INNER corner line, and each flange's
        # tangent line is the foot of that line on the flange's outer face (t*tan(angle/2) in from the outer
        # corner). Unfolding about the outer corner would count the outer legs and come out too long.
        inner = _shared_edge(entries, faces[j0], faces[j1])
        if inner is None:
            continue
        pt = _sub(
            inner.Center().toTuple(),
            _scale(
                axis_dir,
                _dot(_sub(inner.Center().toTuple(), e.Center().toTuple()), axis_dir),
            ),
        )
        tps = []
        for f in (f0, f1):
            n = _flange_normal(f)
            o = f.Center().toTuple()
            tps.append(_sub(pt, _scale(n, _dot(_sub(pt, o), n))))
        out.append(
            Bend(
                angle_deg=round(ang, 3),
                inner_radius=0.0,
                axis=axis_dir,
                point=pt,
                length=round(e.Length(), 4),
                flange_faces=(f0, f1),
                _tangent_points=(tps[0], tps[1]),
                _corner=_sub(
                    e.Center().toTuple(),
                    _scale(axis_dir, _dot(_sub(e.Center().toTuple(), pt), axis_dir)),
                ),
            )
        )
    return out


def _shared_edge(entries, fa: cq.Face, fb: cq.Face) -> cq.Edge | None:
    for e, fcs in entries:
        if (
            len(fcs) == 2
            and any(x.wrapped.IsSame(fa.wrapped) for x in fcs)
            and any(x.wrapped.IsSame(fb.wrapped) for x in fcs)
        ):
            return e
    return None


def _shares_edge(entries, fa: cq.Face, fb: cq.Face) -> bool:
    for e, fcs in entries:
        if (
            len(fcs) == 2
            and any(x.wrapped.IsSame(fa.wrapped) for x in fcs)
            and any(x.wrapped.IsSame(fb.wrapped) for x in fcs)
        ):
            return True
    return False


@per_shape
def find_bends(shape: cq.Shape, t: float) -> list[Bend]:
    """Every bend in `shape`: rounded (a coaxial inner/outer cylindrical face pair, offset ~t in
    radius), faceted (the same pair written as runs of flat facets, as IronStream writes it) and sharp (two broad planar faces meeting directly at an edge, with a matching inner
    corner confirming it is a genuine through-thickness fold, not a coincidental edge)."""
    faces = shape.Faces()
    broad = [(i, f) for i, f in enumerate(faces) if _is_broad(f, t)]
    entries = _emap_entries(shape)
    bends = [b for b, _ in _rounded_bends(faces, entries)]
    bends += _faceted_bends(faces, broad, entries, t)
    partner = _pair_flanges(faces, broad, t)
    bends += _sharp_bends(faces, broad, entries, partner)
    return _trim_sharp_corners(bends, t)


def _strip_solid(
    corner: Vec, tp: Vec, axis: Vec, half_len: float, normal: Vec, t: float
) -> cq.Solid:
    """A slab over the strip of a flange face between a sharp bend's outer corner and its tangent line."""
    away = _sub(tp, corner)
    pts = [
        _add(corner, _scale(axis, -half_len)),
        _add(corner, _scale(axis, half_len)),
        _add(_add(corner, away), _scale(axis, half_len)),
        _add(_add(corner, away), _scale(axis, -half_len)),
    ]
    pts = [_sub(q, _scale(normal, t)) for q in pts]
    base = cq.Face.makeFromWires(
        cq.Wire.makePolygon([cq.Vector(*q) for q in pts], close=True)
    )
    return cq.Solid.extrudeLinear(base, cq.Vector(*_scale(normal, 2 * t)))


def _trim_sharp_corners(bends: list[Bend], t: float) -> list[Bend]:
    """Cut the corner strip off every outer flange face that meets a sharp bend, once per face, and point every
    bend at the same trimmed face object (unfold matches flanges by identity)."""
    strips: dict[int, list[cq.Solid]] = {}
    originals: dict[int, cq.Face] = {}
    for b in bends:
        if b._corner is None:
            continue
        for f, tp in zip(b.flange_faces, b._tangent_points):
            if _norm(_sub(tp, b._corner)) < 1e-6:
                continue
            k = f.wrapped.__hash__()
            k = next(
                (key for key, o in originals.items() if o.wrapped.IsSame(f.wrapped)), k
            )
            originals[k] = f
            strips.setdefault(k, []).append(
                _strip_solid(
                    b._corner,
                    tp,
                    b.axis,
                    b.length / 2 + 2 * t + 1.0,
                    _flange_normal(f),
                    t,
                )
            )
    if not strips:
        return bends
    trimmed: dict[int, cq.Face] = {}
    for k, f in originals.items():
        try:
            cut = f.cut(*strips[k])
            pieces = cut.Faces()
            trimmed[k] = max(pieces, key=lambda x: x.Area()) if pieces else f
        except Exception:
            trimmed[k] = f

    def swap(f: cq.Face) -> cq.Face:
        for k, o in originals.items():
            if o.wrapped.IsSame(f.wrapped):
                return trimmed[k]
        return f

    for b in bends:
        b.flange_faces = (swap(b.flange_faces[0]), swap(b.flange_faces[1]))
    return bends


# ---------------------------------------------------------------------------------------------------
# unfold
# ---------------------------------------------------------------------------------------------------


def _flange_normal(f: cq.Face) -> Vec:
    return f.normalAt().toTuple()


def _away_dir(face: cq.Face, tangent_point: Vec, axis_dir: Vec) -> Vec:
    c = face.Center().toTuple()
    return _unit(_reject(_sub(c, tangent_point), axis_dir))


def flange_length(b: "Bend") -> float:
    """The SHORTER of this bend's two flange legs, measured from the fold line (the tangent point, not
    including the bend radius itself) to that flange's far edge. A bend joins a short, deliberately-bent
    flange to a longer run of the part (the next flange, or the main body); the short leg is the one a
    press brake die needs clearance for, and the one a drawing/RFQ note should call out."""
    lengths = []
    for f, tp in zip(b.flange_faces, b._tangent_points):
        away = _away_dir(f, tp, b.axis)
        lengths.append(_flange_extent(f, tp, away))
    return round(min(lengths), 3) if lengths else 0.0


def _flange_extent(face: cq.Face, tangent_point: Vec, away: Vec) -> float:
    best = 0.0
    try:
        verts = [v.toTuple() for v in face.outerWire().Vertices()]
    except Exception:
        verts = [v.toTuple() for v in face.Vertices()]
    for v in verts:
        d = _dot(_sub(v, tangent_point), away)
        best = max(best, d)
    return best


def _place_child(
    parent_face: cq.Face,
    tp_parent: Vec,
    child_face: cq.Face,
    tp_child: Vec,
    axis_point: Vec,
    axis_dir: Vec,
    bend_allowance: float,
) -> tuple[list[Op], Vec]:
    """Local unfold step for one bend, computed entirely from the part's ORIGINAL geometry (see the
    Op/_apply_ops_* comment above for why that is safe to do regardless of the parent's own history)."""
    nX, nY = _flange_normal(parent_face), _flange_normal(child_face)
    phi = math.degrees(math.atan2(_dot(axis_dir, _cross(nY, nX)), _dot(nY, nX)))
    rotated = child_face.rotate(
        cq.Vector(*axis_point), cq.Vector(*_add(axis_point, axis_dir)), phi
    )
    tp_rot = _rotate_point(tp_child, axis_point, axis_dir, phi)
    away = _unit(_reject(_sub(rotated.Center().toTuple(), tp_rot), axis_dir))
    ops: list[Op] = [
        ("rotate", axis_point, axis_dir, phi),
        ("translate", _scale(away, bend_allowance)),
    ]
    return ops, away


def _final_align_ops(base_normal: Vec, base_point: Vec) -> list[Op]:
    target = (0.0, 0.0, 1.0)
    d = max(-1.0, min(1.0, _dot(base_normal, target)))
    ops: list[Op] = []
    if d < 0.999999:
        if d > -0.999999:
            ax = _unit(_cross(base_normal, target))
        else:
            ax = _unit(_cross(base_normal, (1.0, 0.0, 0.0))) or (0.0, 1.0, 0.0)
        ops.append(("rotate", base_point, ax, math.degrees(math.acos(d))))
    ops.append(("translate", _scale(base_point, -1.0)))
    return ops


def _rect_face(
    p0: Vec, axis_dir: Vec, away: Vec, half_len: float, gap: float, match_normal: Vec
) -> cq.Face:
    """A flat filler rectangle spanning the bend-allowance gap, oriented so its outward normal matches
    `match_normal` (the parent flange's own original normal) - otherwise fuse()+clean() will not merge
    it with the flange faces even though they are exactly coplanar and edge-adjacent."""
    corners = [
        _add(p0, _scale(axis_dir, -half_len)),
        _add(p0, _scale(axis_dir, half_len)),
        _add(_add(p0, _scale(away, gap)), _scale(axis_dir, half_len)),
        _add(_add(p0, _scale(away, gap)), _scale(axis_dir, -half_len)),
    ]
    wire = cq.Wire.makePolygon([cq.Vector(*c) for c in corners], close=True)
    face = cq.Face.makeFromWires(wire)
    if _dot(face.normalAt().toTuple(), match_normal) < 0:
        face = face.reverse()
    return face


@per_shape
def unfold(
    shape: cq.Shape, t: float, k_factor: float = 0.44
) -> tuple[cq.Face | None, dict]:
    """Flat pattern for a solid made of flat flanges joined by straight bends. See module docstring
    for the supported family; anything outside it returns (None, {"reason": ...}), never raises."""
    bends = find_bends(shape, t)
    faces = shape.Faces()

    if not bends:
        broad = [f for i, f in enumerate(faces) if _is_broad(f, t)]
        if len(broad) != 2 and len(broad) != 1:
            return None, dict(
                reason="no flat flanges found; this looks like a curved, conical or "
                "rolled surface, not a flat sheet with bends"
            )
        flat = broad[0]
        vol, area = shape.Volume(), flat.Area()
        if vol and abs(area * t - vol) / vol > 0.08:
            return None, dict(
                reason="unfolded area does not match the part's volume; unsupported geometry"
            )
        bb = flat.BoundingBox()
        return flat, dict(
            flat_size_mm=[round(bb.xlen, 3), round(bb.ylen, 3)],
            bends=[],
            k_factor=k_factor,
            method="single flat flange, no bends",
        )

    axis0 = bends[0].axis
    if any(abs(abs(_dot(b.axis, axis0)) - 1) > 1e-3 for b in bends):
        return None, dict(
            reason="this part's bends are not all parallel; only a single bend-axis "
            "direction is supported"
        )

    flange_faces_all: list[cq.Face] = []

    def find_or_add(face: cq.Face) -> int:
        idx = _face_index(flange_faces_all, face)
        if idx is not None:
            return idx
        flange_faces_all.append(face)
        return len(flange_faces_all) - 1

    edges = []  # (ia, ib, bend, tp_a, tp_b)
    for b in bends:
        fa, fb = b.flange_faces
        tpa, tpb = b._tangent_points
        edges.append((find_or_add(fa), find_or_add(fb), b, tpa, tpb))

    n = len(flange_faces_all)
    if len(edges) >= n:
        return None, dict(
            reason="the bends form a closed loop (a tube/box); flattening a closed loop "
            "is not supported"
        )

    adj: dict[int, list[tuple[int, int, Vec, Vec]]] = {i: [] for i in range(n)}
    for eidx, (ia, ib, b, tpa, tpb) in enumerate(edges):
        adj[ia].append((eidx, ib, tpa, tpb))
        adj[ib].append((eidx, ia, tpb, tpa))

    base_idx = max(range(n), key=lambda i: flange_faces_all[i].Area())
    ops_of: dict[int, list[Op]] = {base_idx: []}
    edge_meta: dict[int, dict] = {}  # eidx -> dict(parent=i, away=Vec, tp_parent=Vec)
    order = [base_idx]
    queue = [base_idx]
    visited = {base_idx}
    while queue:
        cur = queue.pop(0)
        for eidx, nxt, tp_cur, tp_nxt in adj[cur]:
            if nxt in visited:
                continue
            b = edges[eidx][2]
            ba = math.radians(b.angle_deg) * (b.inner_radius + k_factor * t)
            local_ops, away = _place_child(
                flange_faces_all[cur],
                tp_cur,
                flange_faces_all[nxt],
                tp_nxt,
                b.point,
                b.axis,
                ba,
            )
            ops_of[nxt] = local_ops + ops_of[cur]
            edge_meta[eidx] = dict(
                parent=cur,
                away=away,
                tp_parent=tp_cur,
                length=b.length,
                axis=b.axis,
                angle_deg=b.angle_deg,
                inner_radius=b.inner_radius,
                ba=ba,
            )
            visited.add(nxt)
            queue.append(nxt)
            order.append(nxt)

    if len(visited) != n:
        return None, dict(
            reason="could not connect every flange into one bend tree "
            "(disconnected or ambiguous outer/inner skin)"
        )

    base_face = flange_faces_all[base_idx]
    final_ops = _final_align_ops(
        _flange_normal(base_face), base_face.Center().toTuple()
    )
    full_ops = {i: ops_of[i] + final_ops for i in range(n)}

    transformed = [_apply_ops_face(flange_faces_all[i], full_ops[i]) for i in range(n)]
    fillers = []
    for eidx, meta in edge_meta.items():
        p0 = meta["tp_parent"]
        parent_normal = _flange_normal(flange_faces_all[meta["parent"]])
        rect = _rect_face(
            p0,
            meta["axis"],
            meta["away"],
            meta["length"] / 2,
            meta["ba"],
            parent_normal,
        )
        fillers.append(_apply_ops_face(rect, full_ops[meta["parent"]]))

    # Every piece is meant to land flat in the world Z=0 plane with normal (0,0,1) (that is what
    # _final_align_ops targets) - but a long rotate+translate kinematic chain (one extra rotate+translate
    # per bend on the way from each flange's own original position) accumulates floating-point error that
    # grows with the part's size, so a piece can end up tilted/offset from that plane by a few 1e-5 to
    # 1e-4 mm. That is far below any real fabrication tolerance, but it is a genuine (if tiny) failure of
    # coplanarity, not just a coordinate mismatch - fuse()+clean()'s face-unification cannot absorb it
    # with any boolean tolerance, because the pieces are not actually in the same plane to merge across.
    # Snap every piece's plane back onto the exact target before fusing: rotate its (already ~correct)
    # normal the rest of the way onto (0,0,1), then translate it so it sits at exactly Z=0.
    target_normal = (0.0, 0.0, 1.0)

    def _snap_to_target_plane(f: cq.Face) -> cq.Face:
        n = _unit(f.normalAt().toTuple())
        d = max(-1.0, min(1.0, _dot(n, target_normal)))
        out = f
        if d < 1.0 - 1e-12:
            pt = f.Center().toTuple()
            if d > -1.0 + 1e-12:
                ax = _unit(_cross(n, target_normal))
            else:
                ax = _unit(_cross(n, (1.0, 0.0, 0.0))) or (0.0, 1.0, 0.0)
            out = out.rotate(
                cq.Vector(*pt), cq.Vector(*_add(pt, ax)), math.degrees(math.acos(d))
            )
        return out.translate(cq.Vector(0.0, 0.0, -out.Center().toTuple()[2]))

    pieces = [_snap_to_target_plane(p) for p in transformed + fillers]
    pieces = [
        p if _dot(p.normalAt().toTuple(), target_normal) >= 0 else p.reverse()
        for p in pieces
    ]
    total_area = sum(p.Area() for p in pieces)
    # The in-plane (x,y) position can still carry the same small drift the z-snap above does not touch;
    # give fuse()'s own boolean tolerance a little room too, well under 1mm (and under the flat-area/
    # volume self-check below, which still catches anything that got this far by accident).
    tol = max(1e-3, 1e-6 * total_area**0.5)
    merged = pieces[0]
    for p in pieces[1:]:
        merged = merged.fuse(p, tol=tol)
    merged = merged.clean()
    out_faces = [f for f in merged.Faces() if f.Area() > 1e-6]
    if len(out_faces) != 1:
        return None, dict(
            reason="could not merge the unfolded flanges into one outline "
            "(a gap or a branch in the fold pattern)"
        )
    flat_face = out_faces[0]
    if flat_face.Area() < total_area * 0.98:
        return None, dict(
            reason="flanges overlap once unfolded flat; this fold sequence cannot be "
            "laid out without the pieces colliding"
        )

    vol = shape.Volume()
    if vol:
        err = abs(flat_face.Area() * t - vol) / vol
        if err > 0.08:
            return None, dict(
                reason=f"unfolded flat area*thickness is off from the part's volume by "
                f"{err:.0%}; geometry may not be a simple bent sheet"
            )

    bb = flat_face.BoundingBox()
    bends_info = []
    for eidx, meta in edge_meta.items():
        center = _add(meta["tp_parent"], _scale(meta["away"], meta["ba"] / 2))
        half = meta["length"] / 2
        p1 = _apply_ops_point(
            _add(center, _scale(meta["axis"], -half)), full_ops[meta["parent"]]
        )
        p2 = _apply_ops_point(
            _add(center, _scale(meta["axis"], half)), full_ops[meta["parent"]]
        )
        bends_info.append(
            dict(
                angle_deg=meta["angle_deg"],
                inner_radius=meta["inner_radius"],
                line=[
                    [round(p1[0], 3), round(p1[1], 3)],
                    [round(p2[0], 3), round(p2[1], 3)],
                ],
            )
        )

    info = dict(
        flat_size_mm=[round(bb.xlen, 3), round(bb.ylen, 3)],
        bends=bends_info,
        k_factor=k_factor,
        method="face-graph unfold: flat flanges rotated flat about each bend line and spaced by "
        "the K-factor bend allowance BA = angle*(r + k*t)",
    )
    return flat_face, info


# ---------------------------------------------------------------------------------------------------
# DXF export
# ---------------------------------------------------------------------------------------------------


def _wire_to_dxf(msp, wire: cq.Wire, layer: str) -> None:
    circle = wire_circle(wire)
    if circle:  # a round hole, whether written as one edge or split into arcs
        (x, y, _), r = circle
        msp.add_circle((x, y), r, dxfattribs={"layer": layer})
        return
    for e in wire.Edges():
        gt = e.geomType()
        if gt == "LINE":
            p0, p1 = e.startPoint(), e.endPoint()
            msp.add_line((p0.x, p0.y), (p1.x, p1.y), dxfattribs={"layer": layer})
        elif gt == "CIRCLE" and e.IsClosed():
            c = e._geomAdaptor().Circle()
            loc = c.Location()
            msp.add_circle((loc.X(), loc.Y()), c.Radius(), dxfattribs={"layer": layer})
        else:
            pts = e.positions([i / 20 for i in range(21)])
            msp.add_lwpolyline([(p.x, p.y) for p in pts], dxfattribs={"layer": layer})


def dxf_with_bend_lines(face: cq.Face, bends: list, path: str) -> None:
    """Write the flat outline (from unfold()) plus bend lines, for the laser/brake shop. `bends` is
    the `bends` list from unfold()'s info dict (each with a "line": [[x1,y1],[x2,y2]])."""
    import ezdxf

    doc = ezdxf.new("R2010", setup=True)
    doc.units = ezdxf.units.MM
    if "OUTLINE" not in doc.layers:
        doc.layers.add("OUTLINE", color=7)
    if "BEND" not in doc.layers:
        doc.layers.add(
            "BEND",
            color=1,
            dxfattribs={"linetype": "DASHED"} if "DASHED" in doc.linetypes else {},
        )
    msp = doc.modelspace()
    _wire_to_dxf(msp, face.outerWire(), "OUTLINE")
    for w in face.innerWires():
        _wire_to_dxf(msp, w, "OUTLINE")
    for b in bends:
        line = b["line"] if isinstance(b, dict) else b
        (x1, y1), (x2, y2) = line
        msp.add_line((x1, y1), (x2, y2), dxfattribs={"layer": "BEND"})
    doc.saveas(path)


# ---------------------------------------------------------------------------------------------------
# bend_issues
# ---------------------------------------------------------------------------------------------------


def _hole_centers(face: cq.Face) -> list[tuple[Vec, float]]:
    out = []
    for w in face.innerWires():
        circle = wire_circle(w)
        if circle:
            out.append(circle)
    return out


def bend_issues(shape: cq.Shape, t: float, bends: list[Bend]) -> list[dict]:
    """SHARP_BEND, SHORT_FLANGE, HOLE_NEAR_BEND (from the bend geometry) and FEATURE_TOO_SMALL (reusing
    dfm.hole_webs, which already measures material between a hole and the nearest wall)."""
    issues: list[dict] = []
    for b in bends:
        if b.inner_radius < 0.5 * t - 1e-9:
            issues.append(
                dict(
                    code="SHARP_BEND",
                    severity="warning",
                    value_mm=round(b.inner_radius, 2),
                    location_mm=[round(x, 2) for x in b.point],
                    message=f"Inside bend radius is {b.inner_radius:.2f} mm (sharp); a press "
                    f"brake naturally leaves about {t:.1f} mm here, not a knife edge.",
                    fix=f"Add an inside radius of about {t:.1f} mm (1x thickness).",
                )
            )
        for face, tp in zip(b.flange_faces, b._tangent_points):
            away = _away_dir(face, tp, b.axis)
            length = _flange_extent(face, tp, away)
            min_len = 3 * t + b.inner_radius
            if length < min_len - 1e-9:
                issues.append(
                    dict(
                        code="SHORT_FLANGE",
                        severity="error",
                        value_mm=round(length, 2),
                        location_mm=[round(x, 2) for x in tp],
                        message=f"This flange is only {length:.2f} mm from the bend; it needs "
                        f">= {min_len:.2f} mm (3x thickness + radius) to sit on the "
                        f"brake die without falling through.",
                        fix=f"Lengthen the flange to >= {min_len:.2f} mm, or remove the bend.",
                    )
                )
            limit = 2 * t + b.inner_radius
            for hc, hr in _hole_centers(face):
                clearance = _dot(_sub(hc, tp), away) - hr
                if clearance < limit - 1e-9:
                    issues.append(
                        dict(
                            code="HOLE_NEAR_BEND",
                            severity="warning",
                            value_mm=round(clearance, 2),
                            location_mm=[round(x, 2) for x in hc],
                            message=f"A hole is {clearance:.2f} mm from the bend line; it will "
                            f"distort unless it is >= {limit:.2f} mm away "
                            f"(2x thickness + radius).",
                            fix="Move the hole further from the bend, or move the bend.",
                        )
                    )
    try:
        from fabrouter import dfm

        for w in dfm.hole_webs(shape, max(t, 1.0)):
            issues.append({**w, "code": "FEATURE_TOO_SMALL"})
    except Exception:
        pass
    return issues
