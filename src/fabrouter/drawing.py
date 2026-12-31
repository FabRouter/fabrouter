"""Shop drawing PDF: third-angle orthographic views, overall dimensions,
a coordinate hole table, notes and a title block.

Usage: python -m fabrouter.drawing part.step out.pdf --name l_bracket --material "Al 6061-T6" ...
"""

from __future__ import annotations

import argparse
import datetime
import math
from dataclasses import dataclass, field

import cadquery as cq
from fabrouter.circles import wire_circle
from fabrouter.clock import tick
from fabrouter.occ import items
from fabrouter.once import per_shape
from OCP.Bnd import Bnd_Box
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepGProp import BRepGProp_Face
from OCP.BRepLib import BRepLib
from OCP.GCPnts import GCPnts_QuasiUniformDeflection
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Vec
from OCP.HLRAlgo import HLRAlgo_Projector
from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape
from reportlab.lib.pagesizes import A3, landscape
from reportlab.pdfgen import canvas as rl_canvas

MM = 72 / 25.4  # points per mm
STANDARD_SCALES = [5.0, 2.0, 1.0, 0.5, 0.25, 0.2, 0.1]

# view name -> (projection direction towards viewer, horizontal axis)
VIEWS = {
    "front": ((0, -1, 0), (1, 0, 0)),
    "top": ((0, 0, 1), (1, 0, 0)),
    "right": ((1, 0, 0), (0, 1, 0)),
    "iso": ((1, -1, 1), (1, 1, 0)),
}

Polyline = list[tuple[float, float]]


@dataclass
class Projection:
    visible: list[Polyline]
    hidden: list[Polyline]
    xmin: float
    xmax: float
    ymin: float
    ymax: float

    @property
    def width(self) -> float:
        return self.xmax - self.xmin

    @property
    def height(self) -> float:
        return self.ymax - self.ymin


@dataclass
class DrawingInfo:
    name: str
    material: str = "-"
    finish: str = "-"
    quantity: int = 1
    tolerance_mm: float | None = None
    process: str = "-"
    notes: list[str] = field(default_factory=list)
    revision: str = "A"
    key_dims: dict[str, float] = field(default_factory=dict)
    callouts: list[dict] = field(default_factory=list)
    thickness_mm: float | None = None  # sheet parts (laser_cut_bend): stated in the title block and notes


def _polylines(shapes: list[cq.Shape]) -> list[Polyline]:
    out: list[Polyline] = []
    for s in shapes:
        for e in s.Edges():
            curve = e._geomAdaptor()
            pts = GCPnts_QuasiUniformDeflection(
                curve, 0.02, curve.FirstParameter(), curve.LastParameter()
            )
            if pts.IsDone():
                out.append(
                    [
                        (pts.Value(i + 1).X(), pts.Value(i + 1).Y())
                        for i in range(pts.NbPoints())
                    ]
                )
    return out


def project(shape: cq.Shape, view: str) -> Projection:
    """Hidden-line-removed orthographic projection, in model millimetres."""
    n, vx = VIEWS[view]
    hlr = HLRBRep_Algo()
    hlr.Add(shape.wrapped)
    hlr.Projector(HLRAlgo_Projector(gp_Ax2(gp_Pnt(), gp_Dir(*n), gp_Dir(*vx))))
    hlr.Update()
    hlr.Hide()
    h = HLRBRep_HLRToShape(hlr)
    vis = [
        c
        for c in (h.VCompound(), h.Rg1LineVCompound(), h.OutLineVCompound())
        if not c.IsNull()
    ]
    hid = [c for c in (h.HCompound(), h.OutLineHCompound()) if not c.IsNull()]
    for c in vis + hid:
        BRepLib.BuildCurves3d_s(c, 1e-6)
    visible = _polylines([cq.Shape.cast(c) for c in vis])
    hidden = _polylines([cq.Shape.cast(c) for c in hid])
    pts = [p for line in visible + hidden for p in line] or [(0.0, 0.0)]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return Projection(visible, hidden, min(xs), max(xs), min(ys), max(ys))


@dataclass
class Hole:
    diameter: float
    axis: str
    center: tuple[float, float, float]
    depth: float = 0.0
    thru: bool = True
    flat: float | None = None  # D-bore: distance across the flat (from the flat to the far wall)


def _callout_notes(callouts: list[dict]) -> list[str]:
    from fabrouter.callouts import drawing_notes

    return drawing_notes(callouts)


def _spec(diameter: float, callouts: list[dict]) -> str:
    from fabrouter.callouts import spec_for

    return spec_for(diameter, callouts)


@per_shape
def find_holes(shape: cq.Shape) -> list[Hole]:
    """Round, axis-aligned holes and bores, one entry per hole: centre at the lowest end along the axis, depth
    from the hole wall itself. Works from the cylindrical wall faces, not their rim circles, so a hole that
    starts on a curved surface (no circular entry edge) still gets its true depth, and a wall split into
    several faces (common in imported STEP) still counts as one hole."""
    groups: dict[tuple, dict] = {}
    for f in shape.Faces():
        tick()
        if f.geomType() != "CYLINDER" or not _is_concave(f):
            continue
        cyl = BRepAdaptor_Surface(f.wrapped).Cylinder()
        dv = cyl.Axis().Direction()
        comps = (abs(dv.X()), abs(dv.Y()), abs(dv.Z()))
        i = max(range(3), key=lambda k: comps[k])
        if comps[i] < 0.999:  # tilted hole: not representable in an axis-based hole table
            continue
        o = cyl.Axis().Location()
        oc = (o.X(), o.Y(), o.Z())
        line = tuple(round(oc[k], 2) for k in range(3) if k != i)
        bb = _exact_bounds(f)
        lo, hi = bb[i], bb[3 + i]
        u0, u1, _, _ = f._uvBounds()
        g = groups.setdefault((round(2 * cyl.Radius(), 3), "XYZ"[i], line),
                              dict(span=0.0, lo=lo, hi=hi, faces=[], axis_pt=oc))
        g["span"] += abs(u1 - u0)
        g["faces"].append(f)
        g["lo"], g["hi"] = min(g["lo"], lo), max(g["hi"], hi)
    holes = []
    edge_map = None
    for (d, axis, line), g in groups.items():
        flat = None
        if g["span"] < math.pi * 1.9:  # partial arc: fillet, slot end or bend, not a hole, unless it is a D-bore
            if g["span"] < math.pi * 0.9:
                continue
            if edge_map is None:
                from fabrouter.dfm import _edge_faces

                edge_map = _edge_faces(shape)
            flat = _d_flat(g["faces"], edge_map, "XYZ".index(axis), g["axis_pt"], d / 2)
            if flat is None:
                continue
        i = "XYZ".index(axis)
        it = iter(line)
        lo = tuple(round(g["lo"], 3) if k == i else next(it) for k in range(3))
        hi = tuple(round(g["hi"], 3) if k == i else v for k, v in enumerate(lo))
        step = [0.0, 0.0, 0.0]
        step[i] = 0.05
        thru = not (shape.isInside(cq.Vector(*lo) - cq.Vector(*step)) or shape.isInside(cq.Vector(*hi) + cq.Vector(*step)))
        holes.append(Hole(d, axis, lo, round(g["hi"] - g["lo"], 3), thru, flat))
    return sorted(holes, key=lambda h: (h.diameter, h.center))


@dataclass
class Slot:
    """A straight slot cut through a sheet: two round ends (half-cylinders) joined by two flat sides,
    e.g. CadQuery's slot2D. Not a round Hole, so find_holes never sees it."""

    width: float  # diameter of the rounded ends
    length: float  # tip-to-tip, along the slot's long axis
    axis: str  # X, Y or Z: the axis the slot is cut THROUGH (same convention as Hole.axis)
    center: tuple[float, float, float]
    thru: bool = True


@per_shape
def find_slots(shape: cq.Shape) -> list[Slot]:
    """Straight (stadium-shaped) slots: pair up the half-cylinder end caps find_holes discards (a span of
    ~180 degrees, not the ~360 degrees of a round hole) by matching radius, axis and depth, closest pair
    first, so looks-identical slots next to each other are not cross-paired."""
    ends: list[dict] = []
    for f in shape.Faces():
        if f.geomType() != "CYLINDER" or not _is_concave(f):
            continue
        cyl = BRepAdaptor_Surface(f.wrapped).Cylinder()
        u0, u1, _, _ = f._uvBounds()
        span = abs(u1 - u0)
        if not math.pi * 0.9 <= span <= math.pi * 1.1:
            continue  # not a half-round end cap
        dv = cyl.Axis().Direction()
        comps = (abs(dv.X()), abs(dv.Y()), abs(dv.Z()))
        i = max(range(3), key=lambda k: comps[k])
        if comps[i] < 0.999:
            continue  # tilted: not representable in an axis-based table
        o = cyl.Axis().Location()
        bb = _exact_bounds(f)
        ends.append(dict(r=cyl.Radius(), axis=i, o=(o.X(), o.Y(), o.Z()),
                         lo=round(bb[i], 2), hi=round(bb[3 + i], 2)))
    pairs = []
    for a in range(len(ends)):
        for b in range(a + 1, len(ends)):
            ea, eb = ends[a], ends[b]
            if ea["axis"] != eb["axis"] or abs(ea["r"] - eb["r"]) > 1e-3 \
                    or abs(ea["lo"] - eb["lo"]) > 0.02 or abs(ea["hi"] - eb["hi"]) > 0.02:
                continue
            i = ea["axis"]
            d = math.dist([ea["o"][k] for k in range(3) if k != i], [eb["o"][k] for k in range(3) if k != i])
            if d < 1e-3:
                continue  # coaxial ends are a round hole (find_holes' job), not a slot
            pairs.append((d, a, b))
    pairs.sort(key=lambda p: p[0])
    used: set[int] = set()
    slots = []
    for d, a, b in pairs:
        if a in used or b in used:
            continue
        used |= {a, b}
        ea, eb = ends[a], ends[b]
        i = ea["axis"]
        center = tuple((ea["o"][k] + eb["o"][k]) / 2 if k != i else (ea["lo"] + ea["hi"]) / 2 for k in range(3))
        lo_pt = tuple(ea["lo"] if k == i else center[k] for k in range(3))
        hi_pt = tuple(ea["hi"] if k == i else center[k] for k in range(3))
        step = [0.0, 0.0, 0.0]
        step[i] = 0.05
        thru = not (shape.isInside(cq.Vector(*lo_pt) - cq.Vector(*step))
                    or shape.isInside(cq.Vector(*hi_pt) + cq.Vector(*step)))
        slots.append(Slot(round(2 * ea["r"], 3), round(d + 2 * ea["r"], 3), "XYZ"[i],
                          tuple(round(x, 3) for x in center), thru))
    return sorted(slots, key=lambda s: (s.width, s.length, s.center))


@dataclass
class Cutout:
    """A rectangular (or other straight-sided) through-cutout in a flat wall: a connector window, a cable
    port, a vent. Found as an inner wire of a planar face that is not a round hole (find_holes' job) or a
    slot (find_slots' job); the two skin faces either side of the wall are merged into one entry."""

    width: float
    height: float
    axis: str  # X, Y or Z: the axis the cutout passes through (the wall's normal direction)
    center: tuple[float, float, float]


@per_shape
def find_cutouts(shape: cq.Shape) -> list[Cutout]:
    """Rectangular/polygon through-cutouts in flat walls (connector windows, cable ports), one entry per
    cutout even though it shows up as an inner wire on both skin faces of the wall."""
    raw: list[tuple[int, tuple[float, float, float], float, float]] = []
    for f in shape.Faces():
        if f.geomType() != "PLANE":
            continue
        n = f.normalAt()
        comps = (abs(n.x), abs(n.y), abs(n.z))
        i = max(range(3), key=lambda k: comps[k])
        if comps[i] < 0.999:
            continue  # tilted wall: not representable in an axis-based table
        obb = f.outerWire().BoundingBox()
        outer_area = math.prod(d for k, d in enumerate((obb.xlen, obb.ylen, obb.zlen)) if k != i) or 1.0
        for w in f.innerWires():
            edges = w.Edges()
            if any(e.geomType() not in ("LINE", "CIRCLE") for e in edges):
                continue  # not a simple straight/round-ended boundary
            if wire_circle(w):
                continue  # a round hole: find_holes' job
            arcs = sum(1 for e in edges if e.geomType() == "CIRCLE")
            lines = sum(1 for e in edges if e.geomType() == "LINE")
            if arcs == 2 and lines == 2:
                continue  # a stadium-shaped slot: find_slots' job
            bb = w.BoundingBox()
            dims = (bb.xlen, bb.ylen, bb.zlen)
            width, height = sorted(d for k, d in enumerate(dims) if k != i)
            if width < 1e-3 or width * height > 0.5 * outer_area:
                continue  # fills most of the face: the open side of a hollow part, not a window cut into it
            c = w.Center()
            raw.append((i, (c.x, c.y, c.z), round(width, 3), round(height, 3)))
    used = [False] * len(raw)
    cutouts = []
    for a in range(len(raw)):
        if used[a]:
            continue
        ia, ca, wa, ha = raw[a]
        used[a] = True
        pair = None
        for b in range(a + 1, len(raw)):
            if used[b]:
                continue
            ib, cb, wb, hb = raw[b]
            if ib != ia or abs(wa - wb) > 0.05 or abs(ha - hb) > 0.05:
                continue
            if any(abs(ca[k] - cb[k]) > 0.1 for k in range(3) if k != ia):
                continue
            pair = b
            break
        if pair is None:
            continue  # no matching opening on the far side of the wall: a blind feature, not a through-cutout
        _, cb, _, _ = raw[pair]
        used[pair] = True
        center = tuple((ca[k] + cb[k]) / 2 if k == ia else ca[k] for k in range(3))
        cutouts.append(Cutout(wa, ha, "XYZ"[ia], tuple(round(x, 3) for x in center)))
    return sorted(cutouts, key=lambda ct: (ct.width, ct.height, ct.center))


def _exact_bounds(s: cq.Shape) -> tuple[float, ...]:
    """Exact (xmin, ymin, zmin, xmax, ymax, zmax) from the geometry. Shape.BoundingBox() uses the mesh once
    the part has been triangulated (any STL export does that) and pads it, so a hole that starts on the
    part's base read as starting at Z -0.01."""
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(s.wrapped, box, False, False)
    return box.Get()


def _d_flat(walls: list[cq.Face], edge_map, i: int, axis_pt: tuple, r: float) -> float | None:
    """Across-flat size when the partial bore wall is closed by ONE flat face parallel to its axis that cuts the
    circle (a D-bore); None for slot ends, fillets and anything else."""
    from OCP.TopoDS import TopoDS

    planes: dict[int, tuple[cq.Face, int]] = {}
    for w in walls:
        for e in w.Edges():
            if e.geomType() != "LINE":
                continue
            idx = edge_map.FindIndex(e.wrapped)
            if not idx:
                continue
            for nb in items(edge_map.FindFromIndex(idx)):
                f = cq.Face(TopoDS.Face_s(nb))
                if f.geomType() != "PLANE" or any(f.wrapped.IsSame(x.wrapped) for x in walls):
                    continue
                key = next((k for k, (o, _) in planes.items() if o.wrapped.IsSame(f.wrapped)), len(planes))
                planes[key] = (f, planes.get(key, (f, 0))[1] + 1)
    both_ends = [f for f, n in planes.values() if n >= 2]
    if len(planes) != 1 or len(both_ends) != 1:
        return None
    f = both_ends[0]
    n = f.normalAt()
    if abs((n.x, n.y, n.z)[i]) > 1e-6:  # the flat must run along the bore
        return None
    c = f.Center()
    dist = abs((c.x - axis_pt[0]) * n.x + (c.y - axis_pt[1]) * n.y + (c.z - axis_pt[2]) * n.z)
    if dist >= r - 0.01:
        return None
    return round(r + dist, 3)


def _is_concave(f: cq.Face) -> bool:
    """True when the cylinder's material is outside it (a hole), false for a boss or shaft."""
    cyl = BRepAdaptor_Surface(f.wrapped).Cylinder()
    u0, u1, v0, v1 = f._uvBounds()
    pnt, vec = gp_Pnt(), gp_Vec()  # read at the middle of the face: projecting a point back on can fail
    BRepGProp_Face(f.wrapped).Normal((u0 + u1) / 2, (v0 + v1) / 2, pnt, vec)
    p, nrm = cq.Vector(pnt), cq.Vector(vec)
    ax = cyl.Axis()
    o, dvec = ax.Location(), ax.Direction()
    dv = cq.Vector(dvec.X(), dvec.Y(), dvec.Z())
    v = cq.Vector(p.x - o.X(), p.y - o.Y(), p.z - o.Z())
    radial = v - dv * v.dot(dv)
    return radial.Length > 0 and nrm.dot(radial) < 0


def _pick_scale(projs: dict[str, Projection], cell_w: float, cell_h: float) -> float:
    need_w = max(projs["front"].width + projs["right"].width, 1e-6)
    need_h = max(projs["front"].height + projs["top"].height, 1e-6)
    for s in STANDARD_SCALES:
        if need_w * s * MM <= cell_w and need_h * s * MM <= cell_h:
            return s
    return min(cell_w / (need_w * MM), cell_h / (need_h * MM))


def _scale_label(s: float) -> str:
    return f"{s:g}:1" if s >= 1 else f"1:{1 / s:g}"


def _draw_proj(
    c: rl_canvas.Canvas, p: Projection, x0: float, y0: float, s: float, lw: float = 0.6
) -> None:
    def tx(pt: tuple[float, float]) -> tuple[float, float]:
        return x0 + (pt[0] - p.xmin) * s * MM, y0 + (pt[1] - p.ymin) * s * MM

    c.setDash(2, 2)
    c.setLineWidth(lw * 0.5)
    c.setStrokeGray(0.45)
    for line in p.hidden:
        _poly(c, [tx(q) for q in line])
    c.setDash()
    c.setLineWidth(lw)
    c.setStrokeGray(0)
    for line in p.visible:
        _poly(c, [tx(q) for q in line])


def _poly(c: rl_canvas.Canvas, pts: list[tuple[float, float]]) -> None:
    if len(pts) < 2:
        return
    path = c.beginPath()
    path.moveTo(*pts[0])
    for q in pts[1:]:
        path.lineTo(*q)
    c.drawPath(path, stroke=1, fill=0)


def _arrow(c: rl_canvas.Canvas, x: float, y: float, ang: float) -> None:
    L, w = 6.0, 0.35
    p = c.beginPath()
    p.moveTo(x, y)
    p.lineTo(x - L * math.cos(ang - w), y - L * math.sin(ang - w))
    p.lineTo(x - L * math.cos(ang + w), y - L * math.sin(ang + w))
    p.close()
    c.drawPath(p, stroke=0, fill=1)


def _dim(
    c: rl_canvas.Canvas,
    a: tuple[float, float],
    b: tuple[float, float],
    offset: float,
    text: str,
    horizontal: bool,
) -> None:
    """Linear dimension between a and b, offset from the feature. Short dimensions get
    arrows outside the extension lines and the text beside the line, never across it."""
    c.setLineWidth(0.35)
    c.setStrokeGray(0)
    c.setFillGray(0)
    c.setFont("Helvetica", 8)
    tw = c.stringWidth(text, "Helvetica", 8)
    sgn = 1 if offset > 0 else -1
    if horizontal:
        y = a[1] + offset
        for px, py in (a, b):
            c.line(px, py + 2 * sgn, px, y + 3 * sgn)
        length = abs(b[0] - a[0])
        if length >= 16:
            c.line(a[0], y, b[0], y)
            _arrow(c, a[0], y, math.pi)
            _arrow(c, b[0], y, 0)
        else:
            c.line(a[0] - 10, y, b[0] + 10, y)
            _arrow(c, a[0], y, 0)
            _arrow(c, b[0], y, math.pi)
        if length >= tw + 4:
            c.drawCentredString((a[0] + b[0]) / 2, y + 2.5, text)
        else:
            c.drawString(b[0] + 12, y - 3, text)
    else:
        x = a[0] + offset
        for px, py in (a, b):
            c.line(px + 2 * sgn, py, x + 3 * sgn, py)
        length = abs(b[1] - a[1])
        if length >= 16:
            c.line(x, a[1], x, b[1])
            _arrow(c, x, a[1], -math.pi / 2)
            _arrow(c, x, b[1], math.pi / 2)
        else:
            c.line(x, a[1] - 10, x, b[1] + 10)
            _arrow(c, x, a[1], math.pi / 2)
            _arrow(c, x, b[1], -math.pi / 2)
        if length >= tw + 4:
            c.saveState()
            c.translate(x - 2.5, (a[1] + b[1]) / 2)
            c.rotate(90)
            c.drawCentredString(0, 0, text)
            c.restoreState()
        else:
            c.drawRightString(x - 3, (a[1] + b[1]) / 2 - 3, text)


def _fmt(v: float) -> str:
    out = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if out in ("-0", "") else out


SNAP_MM = 0.05  # hole-table positions this close to the datum are the datum (modelling noise, not geometry)


def _coord(v: float) -> str:
    """A hole-table position: 2 decimals, and anything within SNAP_MM of zero is printed as 0."""
    return _fmt(0.0 if abs(v) < SNAP_MM else v)


def sheet_summary(shape: cq.Shape, t: float | None) -> dict | None:
    """Thickness and bends of a sheet part, for the drawing and the RFQ sheet: {thickness_mm, bends: [{angle_deg,
    inner_radius_mm, flange_length_mm, count}]}, grouped by angle, radius and flange length. None without a
    thickness. Bends that sheet.py cannot find (unsupported shape) are simply left out; the thickness is still
    stated."""
    if not t:
        return None
    groups: dict[tuple[float, float, float], int] = {}
    try:
        from fabrouter import sheet

        for b in sheet.find_bends(shape, t):
            fl = sheet.flange_length(b)
            k = (round(b.angle_deg, 1), round(b.inner_radius, 2), round(fl, 1))
            groups[k] = groups.get(k, 0) + 1
    except Exception:
        groups = {}
    bends = [dict(angle_deg=a, inner_radius_mm=r, flange_length_mm=fl, count=n)
             for (a, r, fl), n in sorted(groups.items())]
    return dict(thickness_mm=round(float(t), 3), bends=bends)


def _bend_text(b: dict) -> str:
    r = "SHARP (R0)" if b["inner_radius_mm"] < 0.01 else f"INSIDE R{_fmt(b['inner_radius_mm'])}"
    fl = f", FLANGE {_fmt(b['flange_length_mm'])}" if b.get("flange_length_mm") else ""
    return f"{b['count']} x {_fmt(b['angle_deg'])}° {r}{fl}"


@dataclass
class BBox:
    xmin: float
    ymin: float
    zmin: float
    xmax: float
    ymax: float
    zmax: float

    @property
    def xlen(self) -> float:
        return self.xmax - self.xmin

    @property
    def ylen(self) -> float:
        return self.ymax - self.ymin

    @property
    def zlen(self) -> float:
        return self.zmax - self.zmin


def tight_bbox(shape: cq.Shape) -> BBox:
    """Exact bounding box (OCC's default adds a tolerance gap, which shows as 8.01 for an 8 mm part)."""
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape.wrapped, box, False, False)
    x0, y0, z0, x1, y1, z1 = box.Get()
    return BBox(x0, y0, z0, x1, y1, z1)


Box = tuple[float, float, float, float]  # x0, y0, x1, y1 in points


def boxes_overlap(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _title_block(c: rl_canvas.Canvas, x0: float, y0: float, w: float, h: float, fields: list[tuple[str, str]]) -> None:
    c.setLineWidth(0.8)
    c.setStrokeGray(0)
    c.rect(x0, y0, w, h)
    rh = h / math.ceil(len(fields) / 2)
    for i, (k, v) in enumerate(fields):
        col, row = i % 2, i // 2
        cx, cy = x0 + col * w / 2, y0 + h - (row + 1) * rh
        c.rect(cx, cy, w / 2, rh)
        c.setFont("Helvetica", 6)
        c.drawString(cx + 2 * MM, cy + rh - 3 * MM, k)
        c.setFont("Helvetica-Bold", 9)
        c.drawString(cx + 2 * MM, cy + 2.5 * MM, v[:44])


def make_pdf(
    shape: cq.Shape,
    out_path: str,
    info: DrawingInfo,
    extra_notes: list[str] | None = None,
) -> dict:
    """Write an A3 shop drawing (one sheet, plus a continuation sheet for long hole tables).
    Returns a summary including the layout boxes, which tests use to check nothing overlaps."""
    projs = {v: project(shape, v) for v in VIEWS}
    holes = find_holes(shape)
    slot_feats = find_slots(shape)  # named apart from the unrelated `slots` (continuation-page columns) below
    cutout_feats = find_cutouts(shape)
    bb = tight_bbox(shape)
    sheet_info = sheet_summary(shape, info.thickness_mm) if info.process == "laser_cut_bend" else None
    sheet_notes: list[str] = []
    if sheet_info:
        th = _fmt(sheet_info["thickness_mm"])
        sheet_notes.append(f"SHEET THICKNESS {th} MM.")
        if sheet_info["bends"]:
            sheet_notes.append("BENDS: " + "; ".join(_bend_text(b) for b in sheet_info["bends"])
                               + " (ANGLE MEASURED FROM FLAT).")
    W, H = landscape(A3)
    margin = 12 * MM
    tb_w, tb_h = 180 * MM, 62 * MM
    col_x = W - margin - tb_w
    line_h = 4.3 * MM
    boxes: dict[str, Box] = {}

    # ---- right column content, measured first so the isometric gets what is left
    notes = [
        "UNITS: MM. THIRD-ANGLE PROJECTION.",
        f"GENERAL TOLERANCE: ±{_fmt(info.tolerance_mm)} UNLESS STATED."
        if info.tolerance_mm
        else "GENERAL TOLERANCE: ISO 2768-m UNLESS STATED.",
        "BREAK ALL SHARP EDGES 0.2-0.5. DEBURR.",
        "3D STEP MODEL IS THE MASTER GEOMETRY; THIS SHEET IS FOR REFERENCE AND INSPECTION.",
        *sheet_notes,
        *(extra_notes or []),
        *info.notes,
        *_callout_notes(info.callouts),
        "DESIGN RESPONSIBILITY: CUSTOMER. GENERATED WITH FABROUTER (github.com/FabRouter/fabrouter).",
    ]
    key_items = list(info.key_dims.items())
    key_rows = math.ceil(len(key_items) / 3)
    hole_rows = [("ID", "DIA", "X", "Y", "Z", "AXIS", "DEPTH", "SPEC")] + [
        (
            f"H{i + 1}",
            "Ø" + _fmt(h.diameter),
            _coord(h.center[0] - bb.xmin),
            _coord(h.center[1] - bb.ymin),
            _coord(h.center[2] - bb.zmin),
            h.axis,
            "THRU" if h.thru else _fmt(h.depth),
            " ".join(x for x in (f"D-FLAT {_fmt(h.flat)}" if h.flat else "", _spec(h.diameter, info.callouts)) if x),
        )
        for i, h in enumerate(holes)
    ]
    slot_rows = [("ID", "SIZE (W x L)", "X", "Y", "Z", "AXIS", "THRU")] + [
        (
            f"S{i + 1}",
            f"{_fmt(sl.width)} x {_fmt(sl.length)}",
            _coord(sl.center[0] - bb.xmin),
            _coord(sl.center[1] - bb.ymin),
            _coord(sl.center[2] - bb.zmin),
            sl.axis,
            "THRU" if sl.thru else "BLIND",
        )
        for i, sl in enumerate(slot_feats)
    ]
    cutout_rows = [("ID", "SIZE (W x H)", "X", "Y", "Z", "AXIS")] + [
        (
            f"C{i + 1}",
            f"{_fmt(ct.width)} x {_fmt(ct.height)}",
            _coord(ct.center[0] - bb.xmin),
            _coord(ct.center[1] - bb.ymin),
            _coord(ct.center[2] - bb.zmin),
            ct.axis,
        )
        for i, ct in enumerate(cutout_feats)
    ]
    text_lines = ((1 + len(notes)) + (1.5 + key_rows if key_items else 0) + 1.5 + (len(hole_rows) if holes else 0)
                  + (1.5 + len(slot_rows) if slot_feats else 0)
                  + (1.5 + len(cutout_rows) if cutout_feats else 0))
    floor = margin + tb_h + 6 * MM
    col_top = H - margin - 8 * MM
    iso_label = 6 * MM
    avail_iso = col_top - floor - text_lines * line_h - iso_label - 8 * MM
    iso_h = max(40 * MM, min(95 * MM, avail_iso))
    rows_fit = len(hole_rows)
    if avail_iso < 40 * MM and holes:  # move the overflow of the hole table to sheet 2
        spare = (avail_iso - 40 * MM) / line_h
        rows_fit = max(2, len(hole_rows) + math.floor(spare) - 1)
    # continuation sheets: hole table flows into columns across the sheet, clear of the title block
    cont_top = H - margin - 15 * MM
    slot_w = 150 * MM
    slots: list[tuple[float, float]] = []  # (x, lowest baseline)
    x = margin + 10 * MM
    while x + slot_w <= W - margin - 5 * MM:
        clashes_tb = x + slot_w > col_x
        slots.append((x, (margin + tb_h + 8 * MM) if clashes_tb else (margin + 10 * MM)))
        x += slot_w + 8 * MM
    remaining = hole_rows[rows_fit:]
    cont_pages: list[list[tuple[float, list[tuple[str, ...]]]]] = []
    while remaining:
        page: list[tuple[float, list[tuple[str, ...]]]] = []
        for sx, bottom in slots:
            cap = int((cont_top - line_h - bottom) / line_h)  # rows below the heading, incl. column header
            if cap < 2 or not remaining:
                continue
            take, remaining = remaining[: cap - 1], remaining[cap - 1 :]
            page.append((sx, [hole_rows[0]] + take))
        cont_pages.append(page)
    sheets = 1 + len(cont_pages)

    c = rl_canvas.Canvas(out_path, pagesize=(W, H))
    c.setTitle(f"{info.name} rev {info.revision}")
    c.setLineWidth(1)
    c.rect(margin, margin, W - 2 * margin, H - 2 * margin)
    boxes["border"] = (margin, margin, W - margin, H - margin)

    # ---- orthographic views, left of the right column
    area_x, area_y = margin + 25 * MM, margin + 22 * MM
    area_w = col_x - 12 * MM - area_x
    area_h = H - margin - 14 * MM - area_y
    gap = 22 * MM
    s = _pick_scale(projs, area_w - gap, area_h - gap)
    f, t, r = projs["front"], projs["top"], projs["right"]
    group_w = (f.width + r.width) * s * MM + gap
    group_h = (f.height + t.height) * s * MM + gap
    fx = area_x + max(0.0, (area_w - group_w) / 2)
    fy = area_y + max(0.0, (area_h - group_h) / 2)
    _draw_proj(c, f, fx, fy, s)
    tx_, ty_ = fx, fy + f.height * s * MM + gap
    _draw_proj(c, t, tx_, ty_, s)
    rx, ry = fx + f.width * s * MM + gap, fy
    _draw_proj(c, r, rx, ry, s)
    fw, fh = f.width * s * MM, f.height * s * MM
    _dim(c, (fx, fy), (fx + fw, fy), -12, _fmt(bb.xlen), horizontal=True)
    _dim(c, (fx, fy), (fx, fy + fh), -12, _fmt(bb.zlen), horizontal=False)
    _dim(c, (rx, ry), (rx + r.width * s * MM, ry), -12, _fmt(bb.ylen), horizontal=True)
    c.setFont("Helvetica-Bold", 8)
    for label, (x, y_) in (
        ("FRONT", (fx, fy + fh + 4)),
        ("TOP", (tx_, ty_ + t.height * s * MM + 4)),
        ("RIGHT", (rx, ry + r.height * s * MM + 4)),
    ):
        c.drawString(x, y_, label)
    boxes["views"] = (fx - 45, fy - 30, fx + group_w + 40, fy + group_h + 14)

    # ---- isometric, top of the right column
    iso = projs["iso"]
    iso_w = tb_w - 10 * MM
    iso_s = min(iso_w / max(iso.width * MM, 1e-6), iso_h / max(iso.height * MM, 1e-6))
    iw, ih = iso.width * iso_s * MM, iso.height * iso_s * MM
    ix = col_x + (tb_w - iw) / 2
    iy = col_top - iso_label - ih
    _draw_proj(c, iso, ix, iy, iso_s, lw=0.5)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(col_x, col_top - 3 * MM, "ISOMETRIC (NOT TO SCALE)")
    boxes["iso"] = (col_x, iy, col_x + tb_w, col_top)

    # ---- notes, key parameters, hole table
    y = iy - 8 * MM
    col_start = y + line_h

    def heading(text: str) -> None:
        nonlocal y
        c.setFont("Helvetica-Bold", 9)
        c.drawString(col_x, y, text)
        y -= line_h

    heading("NOTES")
    c.setFont("Helvetica", 8)
    for i, n in enumerate(notes):
        c.drawString(col_x, y, f"{i + 1}. {n}"[:110])
        y -= line_h
    if key_items:
        y -= line_h / 2
        heading("KEY PARAMETERS (MM UNLESS NOTED)")
        c.setFont("Helvetica", 8)
        for i, (k, v) in enumerate(key_items):
            col = i % 3
            c.drawString(col_x + col * 60 * MM, y, f"{k.replace('_', ' ').upper()}: {_fmt(float(v))}")
            if col == 2 or i == len(key_items) - 1:
                y -= line_h
    y -= line_h / 2
    cols = [0, 12, 30, 50, 70, 90, 104, 124]

    def table(rows: list[tuple[str, ...]]) -> None:
        nonlocal y
        for i, row in enumerate(rows):
            c.setFont("Helvetica-Bold" if i == 0 else "Helvetica", 8)
            for colw, val in zip(cols, row):
                c.drawString(col_x + colw * MM, y, val)
            y -= line_h

    if holes:
        cont = " (CONTINUED ON NEXT SHEET)" if sheets > 1 else ""
        heading("HOLE TABLE (origin = min X, min Y, min Z corner)" + cont)
        table(hole_rows[:rows_fit])
    else:
        heading("NO ROUND HOLES")
    if slot_feats:
        y -= line_h / 2
        heading("SLOT TABLE (origin = min X, min Y, min Z corner)")
        table(slot_rows)
    if cutout_feats:
        y -= line_h / 2
        heading("CUTOUT TABLE (origin = min X, min Y, min Z corner)")
        table(cutout_rows)
    boxes["column"] = (col_x, y + line_h - 2, col_x + tb_w, col_start)

    def fields(sheet: int) -> list[tuple[str, str]]:
        return [
            ("PART", info.name),
            ("MATERIAL", info.material),
            ("FINISH", info.finish),
            ("PROCESS", info.process),
            ("QTY", str(info.quantity)),
            ("OVERALL", f"{_fmt(bb.xlen)} x {_fmt(bb.ylen)} x {_fmt(bb.zlen)} mm"),
            ("SCALE", _scale_label(s)),
            ("REV", info.revision),
            ("DATE", datetime.date.today().isoformat()),
            ("SHEET", f"{sheet} / {sheets}"),
        ] + ([("THICKNESS", f"{_fmt(sheet_info['thickness_mm'])} mm"),
              ("BENDS", "; ".join(_bend_text(b) for b in sheet_info["bends"]) or "NONE (FLAT)")]
             if sheet_info else [])

    _title_block(c, col_x, margin, tb_w, tb_h, fields(1))
    boxes["title"] = (col_x, margin, col_x + tb_w, margin + tb_h)
    c.showPage()

    for n, page in enumerate(cont_pages, start=2):
        c.setLineWidth(1)
        c.setStrokeGray(0)
        c.rect(margin, margin, W - 2 * margin, H - 2 * margin)
        for sx, rows in page:
            c.setFont("Helvetica-Bold", 9)
            c.drawString(sx, cont_top, "HOLE TABLE (CONTINUED)")
            for i, row in enumerate(rows):
                c.setFont("Helvetica-Bold" if i == 0 else "Helvetica", 8)
                ry_ = cont_top - (i + 1) * line_h
                for colw, val in zip(cols, row):
                    c.drawString(sx + colw * MM, ry_, val)
            boxes[f"sheet{n}_col{int(sx)}"] = (sx, cont_top - len(rows) * line_h - 2, sx + slot_w, cont_top + 10)
        _title_block(c, col_x, margin, tb_w, tb_h, fields(n))
        boxes[f"sheet{n}_title"] = (col_x, margin, col_x + tb_w, margin + tb_h)
        c.showPage()
    c.save()
    return dict(
        pdf=out_path,
        scale=_scale_label(s),
        holes=len(holes),
        slots=len(slot_feats),
        cutouts=len(cutout_feats),
        sheets=sheets,
        overall_mm=[round(bb.xlen, 3), round(bb.ylen, 3), round(bb.zlen, 3)],
        sheet=sheet_info,
        layout=boxes,
    )


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Make a shop drawing PDF from a STEP file")
    ap.add_argument("step")
    ap.add_argument("pdf")
    ap.add_argument("--name", default="part")
    ap.add_argument("--material", default="-")
    ap.add_argument("--finish", default="-")
    ap.add_argument("--process", default="-")
    ap.add_argument("--qty", type=int, default=1)
    ap.add_argument("--tolerance", type=float)
    ap.add_argument("--thickness", type=float, help="sheet thickness in mm (laser_cut_bend)")
    a = ap.parse_args(argv)
    shape = cq.importers.importStep(a.step).val()
    info = DrawingInfo(a.name, a.material, a.finish, a.qty, a.tolerance, a.process, thickness_mm=a.thickness)
    print(make_pdf(shape, a.pdf, info))


if __name__ == "__main__":
    main()
