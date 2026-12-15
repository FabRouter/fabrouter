"""Turned round standoff / spacer with a through hole. Parametric template.

Process rules encoded (CNC turning):
- wall (outer - inner)/2 >= 0.8 mm
- length <= 8 x outer diameter (slender parts chatter)
- edge chamfer <= wall / 2
"""
from __future__ import annotations

import cadquery as cq

DEFAULTS: dict[str, float] = dict(outer_dia=8.0, inner_dia=3.4, length=12.0, chamfer=0.4)


def make(**overrides: float) -> cq.Workplane:
    p = {**DEFAULTS, **overrides}
    od, idia, L = p["outer_dia"], p["inner_dia"], p["length"]
    wall = (od - idia) / 2
    if wall < 0.8:
        raise ValueError("wall too thin: (outer_dia - inner_dia) / 2 must be >= 0.8 mm")
    if L > 8 * od:
        raise ValueError("length must be <= 8 x outer_dia for turning")
    if p["chamfer"] > wall / 2:
        raise ValueError("chamfer must be <= wall / 2")
    body = cq.Workplane("XY").circle(od / 2).extrude(L)
    if p["chamfer"] > 0:
        body = body.faces(">Z or <Z").edges().chamfer(p["chamfer"])
    return body.faces(">Z").workplane().hole(idia)


META = dict(process="cnc_turning", material="Al 6061-T6", finish="as machined",
            qty=20, tolerance_mm=0.1, name="standoff")

LIMITATIONS: list[str] = [
    'Always has a through hole (inner_dia > 0): not a solid shaft or pin',
    'Plain round tube: no threads modelled, no hex, no shoulders or grooves (put threads in callouts)',
    'Material is Al 6061-T6 only',
]
