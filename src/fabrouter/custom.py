"""No-code custom parts: a base solid from a 2D profile (extruded) or a radius/height outline (revolved), bosses
added on its faces, then fillets/chamfers on named edge groups. For agents on the hosted server, which never runs
code: every input is an enumerated name or a number in mm, never a string of code, and nothing is evaluated.
Holes, slots and pockets are added afterwards with the same `features` the other tools take (features.py).

Placement: the finished base is centred on X and Y with its lowest point at Z=0, so the face convention in
features.py (top=+Z, front=-Y, ...) applies to it directly.

spec = {
  "base": {"type": "extrude", "plane": "XY" | "XZ" | "YZ", "profile": PROFILE, "height_mm": 10}
        | {"type": "revolve", "points": [[r, z], ...]}           # about the Z axis, r >= 0
  "add":   [{"face": "top", "x": 0, "y": 0, "profile": PROFILE, "height_mm": 5}, ...]   # bosses, ribs, tabs
  "edges": [{"type": "fillet" | "chamfer", "edges": "vertical" | "top" | "bottom" | "all", "size_mm": 1}, ...]
}
PROFILE = {"shape": "rect", "w_mm", "h_mm", "corner_radius_mm"?} | {"shape": "circle", "dia_mm"}
        | {"shape": "slot", "length_mm", "width_mm"} | {"shape": "polygon", "points": [[x, y], ...]}
"""

from __future__ import annotations

from typing import Any

import cadquery as cq

from fabrouter import features as F

MAX_ADD = 20
MAX_EDGE_OPS = 6
MAX_POINTS = 100
SHAPES = ("rect", "circle", "slot", "polygon")
EDGE_GROUPS = {"vertical": "|Z", "top": ">Z", "bottom": "<Z", "all": None}
PLANES = ("XY", "XZ", "YZ")
HEIGHTS = ("height", "distance_mm", "distance", "depth_mm", "depth", "thickness_mm", "thickness")
EXAMPLE = (
    '{"base": {"type": "extrude", "profile": {"shape": "rect", "w_mm": 80, "h_mm": 40}, "height_mm": 3}}'
)


def _profile(raw: Any) -> Any:
    """A profile given as its points, or without its shape's name, when what it has can only mean one shape."""
    if isinstance(raw, list):
        return {"shape": "polygon", "points": raw}
    if not isinstance(raw, dict) or "shape" in raw:
        return raw
    for shape, keys in (
        ("circle", {"dia_mm"}),
        ("rect", {"w_mm", "h_mm"}),
        ("slot", {"length_mm", "width_mm"}),
        ("polygon", {"points"}),
    ):
        if keys <= set(raw):
            return {"shape": shape, **raw}
    return raw


def _plainly(spec: dict) -> dict:
    """The spec with its base where build() looks for it. Agents also write {"profile": ..., "extrude": 3}: the same
    thing said another way is read, and anything that could mean two things is left to be refused."""
    spec = dict(spec)
    if "base" not in spec:
        kinds = [k for k in ("extrude", "revolve") if k in spec]
        if len(kinds) > 1:
            return spec
        base = {k: spec.pop(k) for k in ("type", "plane", "profile", "height_mm", "points") if k in spec}
        for kind in kinds:
            how = spec.pop(kind)
            if isinstance(how, dict):
                base.update(how)
            elif isinstance(how, list):
                base["points"] = how
            elif not isinstance(how, bool):
                base["height_mm"] = how
            base["type"] = kind
        if base:
            spec["base"] = base
    base = spec.get("base")
    if isinstance(base, dict):
        base = dict(base)
        if "type" not in base:
            if "profile" in base:
                base["type"] = "extrude"
            elif "points" in base and not any(k in base for k in ("height_mm", *HEIGHTS)):
                base["type"] = "revolve"
        if base.get("type") == "extrude":
            said = [k for k in HEIGHTS if k in base]
            if "height_mm" not in base and len(said) == 1:
                base["height_mm"] = base.pop(said[0])
            if "profile" not in base and "points" in base:
                base["profile"] = base.pop("points")
            if "profile" in base:
                base["profile"] = _profile(base["profile"])
        spec["base"] = base
    return spec


def _points(raw: Any, name: str, lo: tuple[float, float]) -> list[tuple[float, float]]:
    if not isinstance(raw, list) or not 3 <= len(raw) <= MAX_POINTS:
        raise ValueError(f"{name} must be a list of 3 to {MAX_POINTS} [a, b] pairs")
    pts = []
    for i, p in enumerate(raw):
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            raise ValueError(f"{name}[{i}] must be a pair [a, b]")
        pts.append(
            (
                F._num(p[0], lo[0], F.MAX_SIZE_MM, f"{name}[{i}][0]"),
                F._num(p[1], lo[1], F.MAX_SIZE_MM, f"{name}[{i}][1]"),
            )
        )
    if pts[0] == pts[-1]:
        pts = pts[:-1]
    if len(set(pts)) < 3:
        raise ValueError(f"{name} needs at least 3 distinct points")
    return pts


def _sketch(profile: Any, where: str) -> tuple[cq.Sketch, float, dict]:
    """A 2D sketch for `profile`, its half-size (for fitting checks) and a summary for the report."""
    if not isinstance(profile, dict):
        raise ValueError(f"{where}.profile must be an object")
    shape = profile.get("shape")
    if shape == "rect":
        w = F._num(F._require(profile, "w_mm"), 0.1, F.MAX_SIZE_MM, "w_mm")
        h = F._num(F._require(profile, "h_mm"), 0.1, F.MAX_SIZE_MM, "h_mm")
        r = F._num(
            profile.get("corner_radius_mm", 0),
            0,
            min(w, h) / 2 - 1e-6,
            "corner_radius_mm",
        )
        s = cq.Sketch().rect(w, h)
        if r > 0:
            s = s.vertices().fillet(r)
        return s, max(w, h) / 2, dict(shape="rect", w_mm=w, h_mm=h, corner_radius_mm=r)
    if shape == "circle":
        d = F._num(F._require(profile, "dia_mm"), 0.1, F.MAX_SIZE_MM, "dia_mm")
        return cq.Sketch().circle(d / 2), d / 2, dict(shape="circle", dia_mm=d)
    if shape == "slot":
        length = F._num(
            F._require(profile, "length_mm"), 0.1, F.MAX_SIZE_MM, "length_mm"
        )
        width = F._num(F._require(profile, "width_mm"), 0.1, F.MAX_SIZE_MM, "width_mm")
        if width >= length:
            raise ValueError("width_mm must be smaller than length_mm")
        return (
            cq.Sketch().slot(length - width, width),
            length / 2,
            dict(shape="slot", length_mm=length, width_mm=width),
        )
    if shape == "polygon":
        pts = _points(
            profile.get("points"),
            f"{where}.profile.points",
            (-F.MAX_SIZE_MM, -F.MAX_SIZE_MM),
        )
        half = max(max(abs(x), abs(y)) for x, y in pts)
        return (
            cq.Sketch().polygon(pts + [pts[0]]),
            half,
            dict(shape="polygon", n_points=len(pts)),
        )
    raise ValueError(f"{where}.profile.shape must be one of {SHAPES}")


def _valid(shape: Any) -> bool:
    return isinstance(shape, cq.Shape) and shape.isValid() and shape.Volume() > 1e-9


def _base(base: Any) -> tuple[cq.Shape, dict]:
    if not isinstance(base, dict):
        raise ValueError(
            "spec.base is required: an object with type extrude or revolve"
        )
    kind = base.get("type")
    if kind == "extrude":
        plane = base.get("plane", "XY")
        if plane not in PLANES:
            raise ValueError(f"base.plane must be one of {PLANES}")
        sk, _, summ = _sketch(base.get("profile"), "base")
        height = F._num(
            F._require(base, "height_mm"), 0.1, F.MAX_SIZE_MM, "base.height_mm"
        )
        solid = cq.Workplane(plane).placeSketch(sk).extrude(height).val()
        info = dict(type="extrude", plane=plane, height_mm=height, profile=summ)
    elif kind == "revolve":
        pts = _points(base.get("points"), "base.points", (0.0, -F.MAX_SIZE_MM))
        if sum(1 for r, _ in pts if r > 0) < 2:
            raise ValueError("base.points needs at least 2 points off the axis (r > 0)")
        solid = (
            cq.Workplane("XZ")
            .polyline(pts)
            .close()
            .revolve(360, (0, 0, 0), (0, 1, 0))
            .val()
        )
        info = dict(type="revolve", n_points=len(pts))
    else:
        raise ValueError("base.type must be extrude or revolve")
    if not _valid(solid):
        raise ValueError(
            "the base profile does not make a valid solid (a polygon that crosses itself?)"
        )
    bb = solid.BoundingBox()
    solid = solid.translate(
        cq.Vector(-(bb.xmin + bb.xmax) / 2, -(bb.ymin + bb.ymax) / 2, -bb.zmin)
    )
    return solid, info


def _boss(shape: cq.Shape, frame: F._Frame, a: dict) -> tuple[cq.Shape, dict]:
    x = F._num(F._require(a, "x"), -F.MAX_SIZE_MM, F.MAX_SIZE_MM, "x")
    y = F._num(F._require(a, "y"), -F.MAX_SIZE_MM, F.MAX_SIZE_MM, "y")
    sk, half, summ = _sketch(a.get("profile"), "add")
    height = F._num(F._require(a, "height_mm"), 0.1, F.MAX_SIZE_MM, "height_mm")
    frame.check_bounds(x, y, half if summ["shape"] != "polygon" else 0)
    overlap = 0.01  # start just inside the face so the union fuses into one solid
    plane = cq.Plane(
        origin=frame.point(x, y) - frame.outward * overlap,
        xDir=frame.lx,
        normal=frame.outward,
    )
    tool = cq.Workplane(plane).placeSketch(sk).extrude(height + overlap).val()
    new = shape.fuse(tool).clean()
    if not _valid(new):
        raise ValueError("this boss produces invalid geometry")
    return new, dict(face=a["face"], x=x, y=y, height_mm=height, profile=summ)


def _edge_op(shape: cq.Shape, e: dict) -> tuple[cq.Shape, dict]:
    kind = e.get("type")
    if kind not in ("fillet", "chamfer"):
        raise ValueError("edges[].type must be fillet or chamfer")
    group = e.get("edges", "vertical")
    if group not in EDGE_GROUPS:
        raise ValueError(f"edges[].edges must be one of {tuple(EDGE_GROUPS)}")
    size = F._num(F._require(e, "size_mm"), 0.05, 100, "size_mm")
    wp = cq.Workplane().add(shape)
    sel = wp.edges(EDGE_GROUPS[group]) if EDGE_GROUPS[group] else wp.edges()
    if not sel.vals():
        raise ValueError(f"the part has no {group} edges")
    new = (sel.fillet(size) if kind == "fillet" else sel.chamfer(size)).val()
    if not _valid(new):
        raise ValueError(
            f"this {kind} produces invalid geometry; try a smaller size_mm"
        )
    return new, dict(type=kind, edges=group, size_mm=size, count=len(sel.vals()))


def build(spec: Any) -> tuple[cq.Shape | None, dict, list[dict], str | None]:
    """Build a part from `spec`. Returns (shape, report, errors, fatal_error). A bad or unbuildable base is
    fatal (no part); a boss or edge operation that fails is skipped and reported in errors ({"where", "reason"})
    and the rest is still applied."""
    errors: list[dict] = []
    if not isinstance(spec, dict):
        return (
            None,
            {},
            errors,
            "spec must be an object with base (and optionally add, edges)",
        )
    spec = _plainly(spec)
    unknown = set(spec) - {"base", "add", "edges"}
    if unknown:
        return (
            None,
            {},
            errors,
            f"unknown spec keys {sorted(unknown)}; use base, add and edges, e.g. {EXAMPLE}",
        )
    try:
        shape, base_info = _base(spec.get("base"))
    except ValueError as e:
        return None, {}, errors, str(e)
    except Exception:  # OpenCascade refuses some profiles
        return (
            None,
            {},
            errors,
            "this base cannot be built; check the profile and sizes",
        )
    report: dict = dict(base=base_info, added=[], edges=[])
    adds = spec.get("add") or []
    if not isinstance(adds, list) or len(adds) > MAX_ADD:
        return None, {}, errors, f"add must be a list of at most {MAX_ADD} items"
    bbox = shape.BoundingBox()
    frames: dict[str, F._Frame] = {}
    for i, a in enumerate(adds):
        try:
            if not isinstance(a, dict) or a.get("face") not in F.FACE_NAMES:
                raise ValueError(f"add[{i}].face must be one of {F.FACE_NAMES}")
            frame = frames.setdefault(a["face"], F._Frame(bbox, a["face"]))
            shape, info = _boss(shape, frame, a)
            report["added"].append(dict(index=i, **info))
        except ValueError as e:
            errors.append(dict(where=f"add[{i}]", reason=str(e)))
        except Exception:
            errors.append(dict(where=f"add[{i}]", reason="this boss cannot be built"))
    ops = spec.get("edges") or []
    if not isinstance(ops, list) or len(ops) > MAX_EDGE_OPS:
        return None, {}, errors, f"edges must be a list of at most {MAX_EDGE_OPS} items"
    for i, e in enumerate(ops):
        try:
            if not isinstance(e, dict):
                raise ValueError("each edges item must be an object")
            shape, info = _edge_op(shape, e)
            report["edges"].append(dict(index=i, **info))
        except ValueError as ex:
            errors.append(dict(where=f"edges[{i}]", reason=str(ex)))
        except Exception:
            errors.append(
                dict(
                    where=f"edges[{i}]",
                    reason="OpenCascade could not apply this; try a smaller "
                    "size_mm or another edge group",
                )
            )
    bb = shape.BoundingBox()
    report["bbox_mm"] = [round(bb.xlen, 3), round(bb.ylen, 3), round(bb.zlen, 3)]
    return shape, report, errors, None
