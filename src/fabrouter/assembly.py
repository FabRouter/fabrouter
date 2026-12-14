"""Do the parts fit together? Collisions, gaps that are too tight to assemble, and parts that touch nothing.
Parts are given in assembled position (or with a placement), as a real assembly would be modelled."""

from __future__ import annotations

import itertools
import math

import cadquery as cq
from OCP.BRepExtrema import BRepExtrema_DistShapeShape


def place(shape: cq.Shape, placement: dict | None) -> cq.Shape:
    """placement: {"rotate_deg": [rx, ry, rz] about the origin (applied X, then Y, then Z), "translate": [x, y, z]}"""
    if not placement:
        return shape
    rx, ry, rz = placement.get("rotate_deg") or (0, 0, 0)
    for ang, ax in ((rx, (1, 0, 0)), (ry, (0, 1, 0)), (rz, (0, 0, 1))):
        if ang:
            shape = shape.rotate(cq.Vector(0, 0, 0), cq.Vector(*ax), ang)
    t = placement.get("translate")
    return shape.translate(cq.Vector(*t)) if t else shape


def _gap(a: cq.Shape, b: cq.Shape) -> tuple[float, list[float]]:
    d = BRepExtrema_DistShapeShape(a.wrapped, b.wrapped)
    d.Perform()
    if not d.IsDone() or d.NbSolution() == 0:
        return math.inf, [0, 0, 0]
    p1, p2 = d.PointOnShape1(1), d.PointOnShape2(1)
    mid = [
        round((p1.X() + p2.X()) / 2, 2),
        round((p1.Y() + p2.Y()) / 2, 2),
        round((p1.Z() + p2.Z()) / 2, 2),
    ]
    return d.Value(), mid


def _bb_gap(a: cq.Shape, b: cq.Shape) -> float:
    A, B = a.BoundingBox(), b.BoundingBox()
    dx = max(A.xmin - B.xmax, B.xmin - A.xmax, 0)
    dy = max(A.ymin - B.ymax, B.ymin - A.ymax, 0)
    dz = max(A.zmin - B.zmax, B.zmin - A.zmax, 0)
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def check(
    parts: dict[str, cq.Shape],
    min_clearance_mm: float = 0.1,
    near_mm: float = 2.0,
    allow_press: list[tuple[str, str]] | None = None,
) -> dict:
    """Pairwise: collisions (overlapping material), gaps under min_clearance_mm (too tight to assemble by hand,
    or a press fit), and parts more than near_mm from every other part (floating: how is it held?)."""
    press = {frozenset(p) for p in (allow_press or [])}
    issues: list[dict] = []
    pairs: list[dict] = []
    nearest: dict[str, float] = {n: math.inf for n in parts}
    for (na, a), (nb, b) in itertools.combinations(parts.items(), 2):
        if _bb_gap(a, b) > near_mm:
            continue
        vol, where = 0.0, None
        try:
            common = a.intersect(b)
            vol = common.Volume()
            if vol > 1e-3:
                c = common.Center()
                where = [round(c.x, 2), round(c.y, 2), round(c.z, 2)]
        except Exception:
            pass
        if vol > 1e-3:
            nearest[na] = nearest[nb] = 0.0
            pairs.append(dict(a=na, b=nb, overlap_mm3=round(vol, 3), location_mm=where))
            if frozenset((na, nb)) in press:
                continue
            issues.append(
                dict(
                    code="COLLISION",
                    severity="error",
                    parts=[na, nb],
                    location_mm=where,
                    value_mm3=round(vol, 3),
                    message=f"{na} and {nb} overlap by {vol:.2f} mm3: they cannot both be there.",
                    fix="Move or resize one of them, or add clearance (e.g. 0.2 mm per side for a "
                    "slip fit). If it is a deliberate press fit, list the pair in allow_press.",
                )
            )
            continue
        gap, where = _gap(a, b)
        nearest[na], nearest[nb] = min(nearest[na], gap), min(nearest[nb], gap)
        if gap > near_mm:
            continue
        pairs.append(dict(a=na, b=nb, gap_mm=round(gap, 3), location_mm=where))
        if gap <= 1e-3:
            issues.append(dict(code="ZERO_CLEARANCE", severity="info", parts=[na, nb], location_mm=where,
                               value_mm=0.0,
                               message=f"{na} and {nb} touch with zero clearance.",
                               fix="Fine where faces rest, bolt or glue together. For a pin, shaft, slot or lid "
                                   "that must slide in, give clearance (e.g. 0.1-0.2 mm per side), or list the "
                                   "pair in allow_press if it is meant to be a press fit."))
        elif gap < min_clearance_mm:
            issues.append(
                dict(
                    code="TIGHT_CLEARANCE",
                    severity="warning",
                    parts=[na, nb],
                    location_mm=where,
                    value_mm=round(gap, 3),
                    message=f"Only {gap:.3f} mm between {na} and {nb}: tighter than {min_clearance_mm} mm; "
                    "part tolerances can make it collide.",
                    fix="Open the gap to the process tolerance (CNC ±0.1, printing ±0.2 per side).",
                )
            )
    if len(parts) > 1:
        for n, d in nearest.items():
            if d > near_mm:
                issues.append(
                    dict(
                        code="FLOATING_PART",
                        severity="warning",
                        parts=[n],
                        location_mm=None,
                        value_mm=None if math.isinf(d) else round(d, 2),
                        message=f"{n} is more than {near_mm} mm from every other part: nothing holds it.",
                        fix="Check its position, or add the fastener or bracket that holds it.",
                    )
                )
    comp = cq.Compound.makeCompound(list(parts.values()))
    from fabrouter.checker import precise_bbox

    bb = precise_bbox(comp)
    return dict(
        ok=not any(i["severity"] == "error" for i in issues),
        issues=issues,
        pairs=pairs,
        overall_mm=[round(bb.xlen, 2), round(bb.ylen, 2), round(bb.zlen, 2)],
        compound=comp,
    )
