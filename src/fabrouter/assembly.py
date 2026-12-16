"""Do the parts fit together? Collisions, gaps that are too tight to assemble, and parts that touch nothing.
Parts are given in assembled position (or with a placement), as a real assembly would be modelled."""

from __future__ import annotations

import itertools
import math

import cadquery as cq
from OCP.BRepExtrema import BRepExtrema_DistShapeShape

FASTENER_HOLE_MM = (
    1.5,
    25.0,
)  # round holes outside this range are not candidate fastener holes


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


def _axis_index(axis: str) -> int:
    return "XYZ".index(axis)


def _hole_alignment(
    na: str, a: cq.Shape, nb: str, b: cq.Shape
) -> tuple[list[dict], list[tuple]]:
    """Coaxial fastener holes across a contact face: for every round, axis-aligned, fastener-sized hole in `a`,
    find the nearest same-axis hole in `b` within a search radius, and flag it if the two bore axes do not line
    up within a small tolerance. `check_assembly` only ever tested whether solids touch or overlap; two parts
    can report 'fit together' while their screw holes are millimetres apart, which was the actual question an
    assembler was asking ('do the screws line up'). Returns (issues, matched_pairs) where matched_pairs is
    [(hole_a, hole_b, axis)] for aligned pairs, for the fastener-access check below."""
    from fabrouter.drawing import find_holes

    lo, hi = FASTENER_HOLE_MM
    ha = [h for h in find_holes(a) if h.axis in "XYZ" and lo <= h.diameter <= hi]
    hb = [h for h in find_holes(b) if h.axis in "XYZ" and lo <= h.diameter <= hi]
    if not ha or not hb:
        return [], []
    issues: list[dict] = []
    matched: list[tuple] = []
    seen_b: set[int] = set()
    for h in ha:
        i_ax = _axis_index(h.axis)
        cands = [(j, h2) for j, h2 in enumerate(hb) if h2.axis == h.axis]
        if not cands:
            continue

        def perp(h2):
            return math.dist(
                [h.center[k] for k in range(3) if k != i_ax],
                [h2.center[k] for k in range(3) if k != i_ax],
            )

        # Only a hole on `b` whose footprint actually overlaps `h`'s at the interface (their circles overlap
        # in the plane across the axis, i.e. the centre-to-centre offset is less than the sum of the two
        # radii) is the same fastener hole on the other part. A centre bore next to an unrelated bolt
        # pattern, or any other hole with no real overlap, is not a pair -- pairing by "nearest hole,
        # whatever its size or distance" flagged a correct assembly (a hole far from everything nearby)
        # as badly misaligned.
        overlapping = [
            (j, h2) for j, h2 in cands if perp(h2) < (h.diameter + h2.diameter) / 2
        ]
        if not overlapping:
            continue
        j, best = min(overlapping, key=lambda ih: perp(ih[1]))
        d = perp(best)
        tol = max(0.2, 0.3 * min(h.diameter, best.diameter))
        if d <= tol:
            seen_b.add(j)
            matched.append((h, best, h.axis))
            continue
        where = [
            h.center[k] if k != i_ax else (h.center[k] + best.center[k]) / 2
            for k in range(3)
        ]
        issues.append(
            dict(
                code="MISALIGNED_HOLES",
                severity="error",
                parts=[na, nb],
                location_mm=[round(x, 2) for x in where],
                value_mm=round(d, 2),
                message=f"A Ø{h.diameter:g} hole in {na} and the nearest Ø{best.diameter:g} hole in "
                f"{nb} are {d:.2f} mm off from coaxial: a fastener through both would bind, not thread "
                "or clamp square.",
                fix="Move the hole pattern in one part to match the other (shared coordinates or a shared "
                "pattern function), or open one side into a slot for adjustment.",
            )
        )
    return issues, matched


def _blocked_access(
    parts: dict[str, cq.Shape], na: str, nb: str, matched: list[tuple]
) -> list[dict]:
    """For each aligned fastener hole pair between `na` and `nb`, a bolt needs a straight run along the bore
    axis from outside one part, through both holes, to outside the other. If a third part's material sits in
    that corridor, no screwdriver or bolt can reach the joint, even though the two holes line up perfectly."""
    issues: list[dict] = []
    others = [(n, s) for n, s in parts.items() if n not in (na, nb)]
    if not others:
        return issues
    for ha, hb, axis in matched:
        i_ax = _axis_index(axis)
        r = max(ha.diameter, hb.diameter) / 2
        lo = min(
            ha.center[i_ax],
            hb.center[i_ax],
            ha.center[i_ax] - ha.depth,
            hb.center[i_ax] - hb.depth,
        )
        hi = max(
            ha.center[i_ax],
            hb.center[i_ax],
            ha.center[i_ax] + ha.depth,
            hb.center[i_ax] + hb.depth,
        )
        length = hi - lo
        if length <= 1e-6:
            continue
        center = list(ha.center)
        center[i_ax] = (lo + hi) / 2
        normal = [cq.Vector(1, 0, 0), cq.Vector(0, 1, 0), cq.Vector(0, 0, 1)][i_ax]
        try:
            probe = (
                cq.Workplane(
                    cq.Plane(
                        origin=tuple(center), normal=(normal.x, normal.y, normal.z)
                    )
                )
                .circle(r)
                .extrude(length / 2, both=True)
                .val()
            )
        except Exception:
            continue
        for nc, c in others:
            try:
                vol = probe.intersect(c).Volume()
            except Exception:
                continue
            if vol > 1e-3:
                where = list(center)
                issues.append(
                    dict(
                        code="BLOCKED_FASTENER_ACCESS",
                        severity="warning",
                        parts=[na, nb, nc],
                        location_mm=[round(x, 2) for x in where],
                        value_mm3=round(vol, 3),
                        message=f"{nc} sits in the straight path a fastener would take through the aligned "
                        f"Ø{ha.diameter:g}/Ø{hb.diameter:g} holes between {na} and {nb}: a bolt or "
                        "driver cannot reach this joint with the parts assembled.",
                        fix="Add clearance/access through the blocking part, assemble this joint before adding "
                        "it, or move the fastener.",
                    )
                )
    return issues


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
        try:
            align_issues, matched = _hole_alignment(na, a, nb, b)
            issues += align_issues
            if matched:
                issues += _blocked_access(parts, na, nb, matched)
        except Exception:
            pass  # hole/fastener alignment is advisory on top of the fit check; never let it break that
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
            issues.append(
                dict(
                    code="ZERO_CLEARANCE",
                    severity="info",
                    parts=[na, nb],
                    location_mm=where,
                    value_mm=0.0,
                    message=f"{na} and {nb} touch with zero clearance.",
                    fix="Fine where faces rest, bolt or glue together. For a pin, shaft, slot or lid "
                    "that must slide in, give clearance (e.g. 0.1-0.2 mm per side), or list the "
                    "pair in allow_press if it is meant to be a press fit.",
                )
            )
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
