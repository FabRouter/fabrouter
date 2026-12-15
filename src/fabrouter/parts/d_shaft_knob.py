"""Printed knob with a D-shaped bore for a D-cut shaft (potentiometers, encoders, small motors). Parametric template.

Process rules encoded (FDM, printed bore-side down so the D bore needs no support):
- bore printed oversize by `clearance` on the diameter and the flat (printed holes come out small)
- wall around the bore >= 1.6 mm (4 perimeters of a 0.4 mm nozzle)
- floor above the blind bore >= 1.2 mm
- flat between 60 % and 95 % of the shaft diameter (a real D-cut, not a sliver)
"""
from __future__ import annotations

import math

import cadquery as cq

DEFAULTS: dict[str, float] = dict(knob_dia=30.0, height=18.0, shaft_dia=6.0, flat=4.5, bore_depth=12.0,
                                  clearance=0.2, ribs=18, rib_depth=0.8, top_fillet=2.0)


def make(**overrides: float) -> cq.Workplane:
    p = {**DEFAULTS, **overrides}
    D, H, d, flat, depth, c = (p["knob_dia"], p["height"], p["shaft_dia"], p["flat"], p["bore_depth"],
                               p["clearance"])
    if not 0.6 * d <= flat <= 0.95 * d:
        raise ValueError("flat must be 60-95 % of shaft_dia (the distance from the flat to the far side)")
    if (D - d - c) / 2 < 1.6 + p["rib_depth"]:
        raise ValueError("knob_dia too small for the shaft: wall around the bore must be >= 1.6 mm")
    if depth > H - 1.2:
        raise ValueError("bore_depth must leave >= 1.2 mm of floor: bore_depth <= height - 1.2")
    if not 0 <= p["top_fillet"] <= min(H / 3, D / 6):
        raise ValueError("top_fillet must be 0 to height/3")
    n = int(p["ribs"])
    if n and not 6 <= n <= 60:
        raise ValueError("ribs must be 0 or 6 to 60")
    body = cq.Workplane("XY").circle(D / 2).extrude(H)
    if p["top_fillet"] > 0:
        body = body.faces(">Z").edges().fillet(p["top_fillet"])
    if n and p["rib_depth"] > 0:
        r = p["rib_depth"]
        groove = cq.Workplane("XY").circle(r).extrude(H - p["top_fillet"] - 0.5)
        for i in range(n):
            a = 2 * math.pi * i / n
            body = body.cut(groove.translate((D / 2 * math.cos(a), D / 2 * math.sin(a), 0)))
    R = (d + c) / 2
    f = flat + c - R  # distance from the axis to the flat
    half = math.sqrt(max(R * R - f * f, 0))
    bore = (cq.Workplane("XY").moveTo(f, -half).lineTo(f, half)
            .threePointArc((-R, 0), (f, -half)).close().extrude(depth))
    return body.cut(bore)


META = dict(process="fdm", material="PETG", finish="as printed", qty=4, tolerance_mm=0.2, name="d_shaft_knob")

LIMITATIONS: list[str] = [
    'Round ribbed knob with a D-bore only: no set screw, pointer or skirt',
    'Material is PETG (FDM) only',
]
