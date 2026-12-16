"""No-code part edits: holes, slots and rectangular pockets/cutouts, placed on one of the part's six
bounding-box faces, with optional linear/grid/bolt-circle patterns for holes, and `mount`: the screw holes and
central opening of a standard part (stepper motor, fan, bearing seat, extrusion, Raspberry Pi, ...; stdparts.py). For agents that cannot run
code (the hosted server) or don't want to: everything here is enumerated names and plain numbers (mm,
degrees) -- never a string of code, never evaluated. Geometry is built directly with OCCT primitives
(cylinder, cone, an oriented 2D sketch) and boolean-cut from the part; nothing here edits the part's own
geometry kernel state outside a fresh cut.

Face and position convention (see also llms.txt): each of the six faces is named for the part's bounding
box, matching CadQuery's own selectors -- top=">Z", bottom="<Z", front="<Y", back=">Y", left="<X",
right=">X". A feature's position (x, y) is measured in mm from the CENTRE of that face, in the face's own
local axes, defined so that local_x cross local_y = the face's OUTWARD normal (a fixed, right-handed
convention, independent of part size):

    face      local_x   local_y   (outward normal)
    top       +X        +Y        (+Z)
    bottom    +X        -Y        (-Z)
    front     +X        +Z        (-Y)
    back      +X        -Z        (+Y)
    left      +Y        -Z        (-X)
    right     +Y        +Z        (+X)

Worked example: a 100 x 60 x 3 mm plate (X=100, Y=60, Z=3) centred on X and Y with its base at Z=0. Its
"top" face centre is (0, 0, 3); x=+20 on that face is the point (20, 0, 3); y=+10 is (0, 10, 3).
"""

from __future__ import annotations

import math
from typing import Any

import cadquery as cq

from fabrouter.callouts import THREAD_RE

MAX_FEATURES = 50
MAX_PATTERN_INSTANCES = 24
MAX_SIZE_MM = 1000.0
START_MARGIN_MM = (
    1.0  # how far the cutting tool starts proud of the face, for a clean boolean cut
)

FEATURE_TYPES = ("hole", "slot", "pocket", "mount")
FACE_NAMES = ("top", "bottom", "front", "back", "left", "right")

# face -> (bbox axis index, outward sign, local-x axis index, local-x sign, local-y axis index, local-y sign)
_FACES: dict[str, tuple[int, int, int, int, int, int]] = {
    "top": (2, 1, 0, 1, 1, 1),
    "bottom": (2, -1, 0, 1, 1, -1),
    "front": (1, -1, 0, 1, 2, 1),
    "back": (1, 1, 0, 1, 2, -1),
    "left": (0, -1, 1, 1, 2, -1),
    "right": (0, 1, 1, 1, 2, 1),
}

# ISO 273 "medium" series clearance-hole diameter for a metric screw, mm (the shank passes through).
CLEARANCE_DRILL = {
    "M1.6": 1.8,
    "M2": 2.4,
    "M2.5": 2.9,
    "M3": 3.4,
    "M4": 4.5,
    "M5": 5.5,
    "M6": 6.6,
    "M8": 9.0,
    "M10": 11.0,
    "M12": 13.5,
    "M14": 15.5,
    "M16": 17.5,
    "M20": 22.0,
    "M24": 26.0,
}


def _axis_vec(i: int, sign: int) -> cq.Vector:
    v = [0.0, 0.0, 0.0]
    v[i] = float(sign)
    return cq.Vector(*v)


def _num(v: Any, lo: float, hi: float, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError(f"{name} must be a number")
    v = float(v)
    if not lo <= v <= hi:
        raise ValueError(f"{name} must be between {lo:g} and {hi:g} (got {v:g})")
    return v


def _int(v: Any, lo: int, hi: int, name: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ValueError(f"{name} must be a whole number from {lo} to {hi}")
    return v


class _Frame:
    """The face's position in space, fixed for the whole edit (computed once from the part as given, so a
    feature's face/position never shifts because an earlier feature in the same call removed material)."""

    def __init__(self, bbox: cq.BoundBox, face: str) -> None:
        axis, sign, lxi, lxs, lyi, lys = _FACES[face]
        lo = [bbox.xmin, bbox.ymin, bbox.zmin]
        hi = [bbox.xmax, bbox.ymax, bbox.zmax]
        self.axis_extent = hi[axis] - lo[axis]
        origin = [(lo[k] + hi[k]) / 2 for k in range(3)]
        origin[axis] = hi[axis] if sign > 0 else lo[axis]
        self.origin = cq.Vector(*origin)
        self.outward = _axis_vec(axis, sign)
        self.inward = self.outward * -1
        self.lx = _axis_vec(lxi, lxs)
        self.ly = _axis_vec(lyi, lys)
        self.half_x = (hi[lxi] - lo[lxi]) / 2
        self.half_y = (hi[lyi] - lo[lyi]) / 2

    def point(self, x: float, y: float) -> cq.Vector:
        return self.origin + self.lx * x + self.ly * y

    def check_bounds(self, x: float, y: float, margin: float) -> None:
        if abs(x) + margin > self.half_x + 1e-6 or abs(y) + margin > self.half_y + 1e-6:
            raise ValueError(
                f"position ({x:g}, {y:g}) with size {margin * 2:g} mm does not fit on this face "
                f"(+-{self.half_x:g} x +-{self.half_y:g} mm from its centre)"
            )

    def depth(self, f: dict) -> float:
        if f.get("through"):
            return self.axis_extent + 2 * START_MARGIN_MM
        return _num(f.get("depth_mm"), 0.01, MAX_SIZE_MM, "depth_mm")


def _require(f: dict, key: str) -> Any:
    if key not in f or f[key] is None:
        raise ValueError(f"{key} is required")
    return f[key]


def _common(f: dict) -> tuple[str, float, float]:
    face = f.get("face")
    if face not in FACE_NAMES:
        raise ValueError(f"face must be one of {FACE_NAMES}")
    x = _num(_require(f, "x"), -MAX_SIZE_MM, MAX_SIZE_MM, "x")
    y = _num(_require(f, "y"), -MAX_SIZE_MM, MAX_SIZE_MM, "y")
    if f.get("through") is not None and not isinstance(f["through"], bool):
        raise ValueError("through must be true or false")
    if not f.get("through") and f.get("depth_mm") is None:
        raise ValueError("give depth_mm, or through: true")
    if f.get("through") and f.get("depth_mm") is not None:
        raise ValueError("give depth_mm or through: true, not both")
    return face, x, y


def _cylinder(
    center: cq.Vector, inward: cq.Vector, outward: cq.Vector, dia: float, depth: float
) -> cq.Shape:
    start = center + outward * START_MARGIN_MM
    return cq.Solid.makeCylinder(dia / 2, depth + START_MARGIN_MM, start, inward)


def _hole_dia(f: dict) -> tuple[float, dict | None]:
    kind = f.get("kind", "clearance")
    if kind not in ("clearance", "tapped"):
        raise ValueError("kind must be 'clearance' or 'tapped'")
    callout, dia = f.get("callout"), f.get("dia_mm")
    callout_entry = None
    if callout is not None:
        if not isinstance(callout, str):
            raise ValueError("callout must be text like 'M4'")
        m = THREAD_RE.match(callout.strip().upper().replace("×", "X"))
        if not m:
            raise ValueError("callout must look like 'M4' or 'M4x0.7' (ISO metric)")
        size = m.group(1)
        from fabrouter.callouts import TAP_DRILL

        table = TAP_DRILL if kind == "tapped" else CLEARANCE_DRILL
        default_dia = table.get(size)
        if default_dia is None:
            raise ValueError(
                f"no standard {'tap-drill' if kind == 'tapped' else 'clearance'} size known for {size}"
            )
        dia = _num(dia, 0.3, MAX_SIZE_MM, "dia_mm") if dia is not None else default_dia
        if kind == "tapped":
            from fabrouter.callouts import normalize as normalize_callouts

            raw = {"hole_dia": dia, "thread": size}
            if not f.get("through") and f.get("depth_mm") is not None:
                raw["depth_mm"] = f["depth_mm"]
            norm, err = normalize_callouts([raw])
            if err:
                raise ValueError(err)
            callout_entry = norm[0]
    else:
        dia = _num(dia, 0.3, MAX_SIZE_MM, "dia_mm")
    return dia, callout_entry


def _pattern_points(pattern: Any, x: float, y: float) -> list[tuple[float, float]]:
    if not isinstance(pattern, dict):
        raise ValueError("pattern must be an object")
    kind = pattern.get("kind")
    if kind == "linear":
        count = _int(pattern.get("count"), 2, MAX_PATTERN_INSTANCES, "pattern.count")
        pitch = _num(pattern.get("pitch_mm"), 0.1, MAX_SIZE_MM, "pattern.pitch_mm")
        angle = math.radians(
            _num(pattern.get("angle_deg", 0), -3600, 3600, "pattern.angle_deg")
        )
        dx, dy = math.cos(angle), math.sin(angle)
        return [
            (
                x + (i - (count - 1) / 2) * pitch * dx,
                y + (i - (count - 1) / 2) * pitch * dy,
            )
            for i in range(count)
        ]
    if kind == "grid":
        cx = _int(pattern.get("count_x"), 1, MAX_PATTERN_INSTANCES, "pattern.count_x")
        cy = _int(pattern.get("count_y"), 1, MAX_PATTERN_INSTANCES, "pattern.count_y")
        if cx * cy < 2 or cx * cy > MAX_PATTERN_INSTANCES:
            raise ValueError(
                f"pattern.count_x x count_y must be from 2 to {MAX_PATTERN_INSTANCES}"
            )
        px = _num(pattern.get("pitch_x_mm"), 0.1, MAX_SIZE_MM, "pattern.pitch_x_mm")
        py = _num(pattern.get("pitch_y_mm"), 0.1, MAX_SIZE_MM, "pattern.pitch_y_mm")
        return [
            (x + (i - (cx - 1) / 2) * px, y + (j - (cy - 1) / 2) * py)
            for i in range(cx)
            for j in range(cy)
        ]
    if kind == "bolt_circle":
        count = _int(pattern.get("count"), 2, MAX_PATTERN_INSTANCES, "pattern.count")
        radius = _num(pattern.get("radius_mm"), 0.1, MAX_SIZE_MM, "pattern.radius_mm")
        start = math.radians(
            _num(
                pattern.get("start_angle_deg", 0),
                -3600,
                3600,
                "pattern.start_angle_deg",
            )
        )
        return [
            (
                x + radius * math.cos(start + 2 * math.pi * i / count),
                y + radius * math.sin(start + 2 * math.pi * i / count),
            )
            for i in range(count)
        ]
    raise ValueError("pattern.kind must be 'linear', 'grid' or 'bolt_circle'")


def _hole_tools(
    frame: _Frame, f: dict, x: float, y: float, dia: float, depth: float
) -> list[cq.Shape]:
    """One hole's cutting tool(s): the plain hole, plus a counterbore and/or countersink if given."""
    center = frame.point(x, y)
    tools = [_cylinder(center, frame.inward, frame.outward, dia, depth)]
    cbore = f.get("counterbore")
    if cbore is not None:
        if not isinstance(cbore, dict):
            raise ValueError("counterbore must be an object {dia_mm, depth_mm}")
        cdia = _num(_require(cbore, "dia_mm"), 0.3, MAX_SIZE_MM, "counterbore.dia_mm")
        cdepth = _num(
            _require(cbore, "depth_mm"), 0.01, MAX_SIZE_MM, "counterbore.depth_mm"
        )
        if cdia <= dia:
            raise ValueError(
                "counterbore.dia_mm must be larger than the hole's own diameter"
            )
        if cdepth >= depth:
            raise ValueError(
                "counterbore.depth_mm must be less than the hole's own depth"
            )
        tools.append(_cylinder(center, frame.inward, frame.outward, cdia, cdepth))
    csk = f.get("countersink")
    if csk is not None:
        if cbore is not None:
            raise ValueError("give counterbore or countersink, not both")
        if not isinstance(csk, dict):
            raise ValueError("countersink must be an object {dia_mm, angle_deg?}")
        sdia = _num(_require(csk, "dia_mm"), 0.3, MAX_SIZE_MM, "countersink.dia_mm")
        angle = _num(csk.get("angle_deg", 90), 60, 120, "countersink.angle_deg")
        if sdia <= dia:
            raise ValueError(
                "countersink.dia_mm must be larger than the hole's own diameter"
            )
        sdepth = (sdia / 2 - dia / 2) / math.tan(math.radians(angle / 2))
        if sdepth >= depth:
            raise ValueError(
                "countersink would go deeper than the hole itself; use a wider angle or smaller dia_mm"
            )
        bottom = center + frame.inward * sdepth
        tools.append(
            cq.Solid.makeCone(dia / 2, sdia / 2, sdepth, bottom, frame.outward)
        )
    return tools


def _build(
    frame: _Frame, f: dict, x: float, y: float
) -> tuple[list[cq.Shape], dict, dict | None]:
    """One feature instance's cutting tool(s) at (x, y) on `frame`'s face, its drawing/report summary bit,
    and an extra callout to add (tapped holes), if any."""
    ftype = f["type"]
    depth = frame.depth(f)
    if ftype == "hole":
        dia, callout = _hole_dia(f)
        margin = max(
            dia / 2,
            (f.get("counterbore") or {}).get("dia_mm", 0) / 2,
            (f.get("countersink") or {}).get("dia_mm", 0) / 2,
        )
        frame.check_bounds(x, y, margin)
        return _hole_tools(frame, f, x, y, dia, depth), dict(dia_mm=dia), callout
    if ftype == "slot":
        length = _num(_require(f, "length_mm"), 0.1, MAX_SIZE_MM, "length_mm")
        width = _num(_require(f, "width_mm"), 0.1, MAX_SIZE_MM, "width_mm")
        if width >= length:
            raise ValueError("width_mm must be smaller than length_mm")
        angle = _num(f.get("angle_deg", 0), -3600, 3600, "angle_deg")
        frame.check_bounds(x, y, length / 2)
        plane = cq.Plane(
            origin=frame.point(x, y) + frame.outward * START_MARGIN_MM,
            xDir=frame.lx,
            normal=frame.outward,
        )
        tool = (
            cq.Workplane(plane)
            .slot2D(length, width, angle)
            .extrude(-(depth + START_MARGIN_MM))
            .val()
        )
        return [tool], dict(length_mm=length, width_mm=width, angle_deg=angle), None
    if ftype == "pocket":
        w = _num(_require(f, "w_mm"), 0.1, MAX_SIZE_MM, "w_mm")
        h = _num(_require(f, "h_mm"), 0.1, MAX_SIZE_MM, "h_mm")
        r = _num(f.get("corner_radius_mm", 0), 0, min(w, h) / 2, "corner_radius_mm")
        frame.check_bounds(x, y, max(w, h) / 2)
        sketch = cq.Sketch().rect(w, h)
        if r > 0:
            sketch = sketch.vertices().fillet(r)
        plane = cq.Plane(
            origin=frame.point(x, y) + frame.outward * START_MARGIN_MM,
            xDir=frame.lx,
            normal=frame.outward,
        )
        tool = (
            cq.Workplane(plane)
            .placeSketch(sketch)
            .extrude(-(depth + START_MARGIN_MM))
            .val()
        )
        return [tool], dict(w_mm=w, h_mm=h, corner_radius_mm=r), None
    raise ValueError(f"type must be one of {FEATURE_TYPES}")


def _expand_mount(f: dict) -> tuple[list[dict], dict, dict | None]:
    """A `mount` feature as plain hole features: clearance holes for a standard part's screws plus its central
    opening, rotated by angle_deg about the pattern centre (x, y). Returns (holes, summary, fit callout)."""
    from fabrouter import stdparts

    part = stdparts.get(f.get("part"))
    name = f["part"].strip().lower()
    x = _num(_require(f, "x"), -MAX_SIZE_MM, MAX_SIZE_MM, "x")
    y = _num(_require(f, "y"), -MAX_SIZE_MM, MAX_SIZE_MM, "y")
    angle = math.radians(_num(f.get("angle_deg", 0), -3600, 3600, "angle_deg"))
    center = f.get("center_hole", True)
    if not isinstance(center, bool):
        raise ValueError("center_hole must be true or false")
    depth = {"through": True} if f.get("through") else {"depth_mm": f.get("depth_mm")}
    c, s = math.cos(angle), math.sin(angle)
    holes = []
    for hx, hy in part["holes"]:
        holes.append(dict(type="hole", face=f.get("face"), x=x + hx * c - hy * s, y=y + hx * s + hy * c,
                          callout=part["screws"], kind="clearance", **depth))
    fit = None
    if center and part.get("center_dia_mm"):
        holes.append(dict(type="hole", face=f.get("face"), x=x, y=y, dia_mm=part["center_dia_mm"], **depth))
        if part.get("center_fit"):
            from fabrouter.callouts import normalize as normalize_callouts

            norm, err = normalize_callouts([dict(hole_dia=part["center_dia_mm"], fit=part["center_fit"])])
            fit = None if err else norm[0]
    if not holes:
        raise ValueError(f"{name} has no holes to place")
    summary = dict(part=name, screws=part.get("screws"), holes=len(holes),
                   center_dia_mm=part.get("center_dia_mm") if center else None)
    return holes, summary, fit


def edit(
    shape: cq.Shape, features: list[dict] | None
) -> tuple[cq.Shape, list[dict], list[dict], list[dict]]:
    """Apply `features` (already checked to be a list of at most MAX_FEATURES objects) to `shape`.
    Never raises: a feature that fails validation or that OCCT rejects is skipped and reported in `errors`
    ({"index", "reason"}); every other feature is still attempted. Returns (new_shape, applied, errors,
    extra_callouts) -- extra_callouts are tapped-hole callouts to merge into the part's own callouts list."""
    from fabrouter.checker import precise_bbox

    applied: list[dict] = []
    errors: list[dict] = []
    extra_callouts: list[dict] = []
    if not features:
        return shape, applied, errors, extra_callouts
    bbox = precise_bbox(shape)
    frames: dict[str, _Frame] = {}
    for i, f in enumerate(features):
        try:
            if not isinstance(f, dict):
                raise ValueError("each feature must be an object")
            if f.get("type") not in FEATURE_TYPES:
                raise ValueError(f"type must be one of {FEATURE_TYPES}")
            face, x, y = _common(f)
            frame = frames.setdefault(face, _Frame(bbox, face))
            tools: list[cq.Shape] = []
            summary: dict = {}
            callout = None
            if f["type"] == "mount":
                if f.get("pattern") is not None:
                    raise ValueError("a mount has its own hole pattern; place several mounts instead")
                subs, summary, callout = _expand_mount(f)
                points = [(h["x"], h["y"]) for h in subs]
                for h in subs:
                    tools.extend(_build(frame, h, h["x"], h["y"])[0])
            else:
                pattern = f.get("pattern")
                points = _pattern_points(pattern, x, y) if pattern is not None else [(x, y)]
                for px, py in points:
                    pt_tools, summary, callout = _build(frame, f, px, py)
                    tools.extend(pt_tools)
            tool = tools[0]
            for t in tools[1:]:
                tool = tool.fuse(t)
            new_shape = shape.cut(tool)
            if (
                not isinstance(new_shape, cq.Shape)
                or not new_shape.isValid()
                or new_shape.Volume() <= 1e-9
            ):
                raise ValueError(
                    "this feature produces invalid geometry (check position, size and depth)"
                )
        except ValueError as e:
            errors.append(dict(index=i, reason=str(e)))
            continue
        except Exception:  # OpenCascade refuses some combinations; never crash the whole edit for one feature
            errors.append(
                dict(index=i, reason="this combination of parameters cannot be built")
            )
            continue
        shape = new_shape
        if callout:
            extra_callouts.append(callout)
        applied.append(
            dict(
                index=i,
                type=f["type"],
                face=face,
                x=x,
                y=y,
                count=len(points),
                **summary,
            )
        )
    return shape, applied, errors, extra_callouts
