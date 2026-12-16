"""FDM-printed flat lid for pcb_enclosure (lid=1): a plate the same outer size as the box, with 4 clearance
holes over the box's corner screw bosses.

To get a lid that matches a box, give pcb_enclosure_lid the SAME board_id (or, for a custom box, the same
pcb_length, pcb_width, clearance, wall and lid_inset) that pcb_enclosure was given; pcb_enclosure's other
parameters (standoff_height, pcb_thickness, component_height, boss_*, cutout_*) do not affect the lid's
size or hole positions, so they do not need to be repeated here. lid_clearance_dia is independent of
pcb_enclosure's lid_pilot_dia (the self-tap pilot in the box): size it to the screw you actually use, e.g.
3.4 mm clearance for an M3 self-tapping screw whose pilot is 2.5 mm. lid_inset has to be small enough to
keep pcb_enclosure's matching boss off the PCB (see its docstring), which is too close to the plate's own
edge for a bare hole there to leave 1.2 mm of wall around it; lid_boss_dia pads each hole with a boss of
material, the same way pcb_enclosure pads its own pilot holes, instead of relying on lid_inset for that.

Process rules encoded (FDM):
- lid_thickness >= 1.2 mm (3 perimeters at 0.4 mm nozzle)
- lid_boss_dia must be >= lid_clearance_dia + 2.4 mm
"""

from __future__ import annotations

import cadquery as cq

from fabrouter.parts.pcb_enclosure import board_overrides, box_envelope, lid_boss_points

DEFAULTS: dict[str, float] = dict(
    pcb_length=70.0,
    pcb_width=50.0,
    pcb_thickness=1.6,
    clearance=1.5,
    standoff_height=5.0,
    component_height=15.0,
    wall=2.0,
    floor=2.0,
    board_id=0.0,
    lid_inset=1.0,
    lid_thickness=2.0,
    lid_boss_dia=6.0,
    lid_clearance_dia=3.4,
)


def make(**overrides: float) -> cq.Workplane:
    board_defaults = board_overrides(overrides.get("board_id", DEFAULTS["board_id"]))
    p = {**DEFAULTS, **board_defaults, **overrides}
    t = p["lid_thickness"]
    if t < 1.2:
        raise ValueError("lid_thickness must be >= 1.2 mm for FDM")
    if p["lid_boss_dia"] < p["lid_clearance_dia"] + 2.4:
        raise ValueError("lid_boss_dia must be >= lid_clearance_dia + 2.4 mm")
    L, W, _, _, _, _ = box_envelope(p)
    if p["lid_inset"] >= L / 2 or p["lid_inset"] >= W / 2:
        raise ValueError("lid_inset too large for this box")
    # sharp corners, not the box's rounded ones: a corner fillet this close to lid_inset would clip the
    # pad boss below (cut a hole that close to a rounded corner and part of its wall falls outside the
    # already-removed fillet material, leaving a trimmed, non-cylindrical hole wall)
    plate = cq.Workplane("XY").box(L, W, t, centered=(True, True, False))
    pts = lid_boss_points(p, L, W)
    pads = cq.Workplane("XY").pushPoints(pts).circle(p["lid_boss_dia"] / 2).extrude(t)
    holes = (
        cq.Workplane("XY").pushPoints(pts).circle(p["lid_clearance_dia"] / 2).extrude(t)
    )
    return plate.union(pads).cut(holes)


META = dict(
    process="fdm",
    material="PETG",
    finish="as printed",
    qty=2,
    tolerance_mm=0.3,
    name="pcb_enclosure_lid",
    hollow=False,
)

LIMITATIONS: list[str] = [
    "Flat plate only: no snap fit, lip or gasket groove, screws down into pcb_enclosure's lid=1 corner "
    "bosses only",
    "Same outer footprint as the matching pcb_enclosure (give it the same board_id, or pcb_length/"
    "pcb_width/clearance/wall/lid_inset); its other parameters do not affect the lid",
    "4 clearance holes at the box's corner posts only; no cable glands, vents or labels",
    "Material is PETG (FDM) only",
]
