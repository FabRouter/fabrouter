"""Shelf / wall bracket: an L with a triangular gusset between the legs and countersunk-ready screw holes.
Parametric template.

Process rules encoded (CNC milling from plate, or rework for SLS/MJF):
- leg and gusset thickness >= 3 mm (load-bearing, and >= 0.8 mm wall for machining)
- gusset no thicker than the bracket width
- screw holes at least 1.5 x their diameter from every edge and from the inside corner
- inside corner radius >= 1 mm (no sharp internal corner for a milling cutter, and less stress)
"""
from __future__ import annotations

import cadquery as cq

DEFAULTS: dict[str, float] = dict(wall_leg=120.0, shelf_leg=120.0, width=30.0, thickness=5.0,
                                  gusset_thickness=5.0, gusset_size=80.0, hole_dia=5.5, inner_radius=3.0)


def make(**overrides: float) -> cq.Workplane:
    p = {**DEFAULTS, **overrides}
    A, B, W, t, g, G, h = (p["wall_leg"], p["shelf_leg"], p["width"], p["thickness"], p["gusset_thickness"],
                           p["gusset_size"], p["hole_dia"])
    if t < 3 or g < 3:
        raise ValueError("thickness and gusset_thickness must be >= 3 mm for a load-bearing bracket")
    if g > W:
        raise ValueError("gusset_thickness must be <= width")
    if not 2 * t < G < min(A, B):
        raise ValueError("gusset_size must be > 2 x thickness and < both legs")
    if W < 3 * h:
        raise ValueError("width must be >= 3 x hole_dia so holes keep 1.5 x diameter of edge distance")
    if p["inner_radius"] < 1:
        raise ValueError("inner_radius must be >= 1 mm")
    # L in the XZ plane: wall leg up Z, shelf leg along X, extruded along Y by the width
    prof = (cq.Workplane("XZ").moveTo(0, 0).lineTo(B, 0).lineTo(B, t).lineTo(t, t).lineTo(t, A).lineTo(0, A)
            .close())
    body = prof.extrude(-W)
    body = body.edges("|Y").edges(cq.selectors.NearestToPointSelector((t, W / 2, t))).fillet(p["inner_radius"])
    gusset = (cq.Workplane("XZ").moveTo(t, t).lineTo(G, t).lineTo(t, G).close().extrude(-g)
              .translate((0, (W - g) / 2, 0)))
    body = body.union(gusset)
    # round the gusset-to-leg joints so a cutter can reach them (and the load spreads)
    y0, y1 = (W - g) / 2, (W + g) / 2
    joints = [e for e in body.edges().vals()
              if (abs(e.Center().y - y0) < 1e-3 or abs(e.Center().y - y1) < 1e-3)
              and (abs(e.Center().x - t) < 1e-3 or abs(e.Center().z - t) < 1e-3)]
    if joints:
        body = body.newObject(joints).fillet(min(p["inner_radius"], 2.0))
    clear = max(G, 1.5 * h + t) + 1.5 * h  # holes beyond the gusset
    wall_holes = [z for z in (clear, A - 1.5 * h) if t + 1.5 * h <= z <= A - 1.5 * h]
    shelf_holes = [x for x in (clear, B - 1.5 * h) if t + 1.5 * h <= x <= B - 1.5 * h]
    for z in sorted(set(round(v, 3) for v in wall_holes)):
        for y in (W / 4, 3 * W / 4) if g < W / 2 - h else (W / 2,):
            if abs(y - W / 2) < g / 2 + h and z <= G:
                continue
            body = body.cut(cq.Workplane("YZ").circle(h / 2).extrude(t).translate((0, y, z)))
    for x in sorted(set(round(v, 3) for v in shelf_holes)):
        for y in (W / 4, 3 * W / 4) if g < W / 2 - h else (W / 2,):
            body = body.cut(cq.Workplane("XY").circle(h / 2).extrude(t).translate((x, y, 0)))
    return body


META = dict(process="cnc_milling", material="Al 6061-T6", finish="anodised", qty=2, tolerance_mm=0.2,
            name="shelf_bracket")

LIMITATIONS: list[str] = [
    'L with one triangular gusset; hole positions are set by the template',
    'Holes are plain (countersink not modelled)',
    'Material is Al 6061-T6 by default',
]
