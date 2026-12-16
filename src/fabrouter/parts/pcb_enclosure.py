"""FDM-printed open-top enclosure sized around a PCB, with screw bosses and a connector cutout.

Process rules encoded (FDM):
- wall >= 1.2 mm (3 perimeters at 0.4 mm nozzle)
- boss outer diameter >= screw pilot + 2.4 mm
- screw pilot 2.5 mm for M3 thread-forming screws
- connector cutout must stay inside the wall above the floor

boss_spacing_x/boss_spacing_y: set these to the board's actual mounting-hole pitch (e.g. 58.0 and 49.0
for the Raspberry Pi 4/5 hole pattern) instead of deriving hole position from pcb_length/width -
hole_inset, for a board whose holes are not a simple symmetric inset from its outline. Leave at 0 (the
default) to keep the old hole_inset-derived behaviour.

boss_offset_x/boss_offset_y: shift the whole boss_spacing_x x boss_spacing_y pattern by this much (mm)
from the board/cavity centre, for a board whose hole pattern is not centred on its outline. Default 0
(centred, unchanged). A Raspberry Pi 4/5 (85 x 56 mm board, 58 x 49 mm hole pattern, M2.5, holes 3.5 mm
from one short edge and centred across the other axis) needs pcb_length=85, pcb_width=56,
boss_spacing_x=58, boss_spacing_y=49, boss_offset_x=-10, boss_offset_y=0, pilot_dia=2.1 (centring the
58 mm pattern on an 85 mm board would land it 3.5 mm shy of each end, not 3.5/23.5 mm as the real board
is drilled).

cutout_wall picks which wall the one connector cutout is on: 0 = +X (default, unchanged), 1 = -X,
2 = +Y, 3 = -Y. cutout_offset is measured along the wall (Y for the X walls, X for the Y walls), same
convention as before.
"""

from __future__ import annotations

import cadquery as cq

DEFAULTS: dict[str, float] = dict(
    pcb_length=70.0,
    pcb_width=50.0,
    pcb_thickness=1.6,
    clearance=1.5,
    hole_inset=3.5,
    standoff_height=5.0,
    component_height=15.0,
    wall=2.0,
    floor=2.0,
    pilot_dia=2.5,
    boss_dia=6.0,
    cutout_width=12.0,
    cutout_height=7.0,
    cutout_offset=0.0,
    cutout_wall=0,
    boss_spacing_x=0.0,
    boss_spacing_y=0.0,
    boss_offset_x=0.0,
    boss_offset_y=0.0,
)


def make(**overrides: float) -> cq.Workplane:
    p = {**DEFAULTS, **overrides}
    w, fl = p["wall"], p["floor"]
    if w < 1.2 or fl < 1.2:
        raise ValueError("wall and floor must be >= 1.2 mm for FDM")
    if p["boss_dia"] < p["pilot_dia"] + 2.4:
        raise ValueError("boss_dia must be >= pilot_dia + 2.4 mm")
    in_L = p["pcb_length"] + 2 * p["clearance"]
    in_W = p["pcb_width"] + 2 * p["clearance"]
    in_H = p["standoff_height"] + p["pcb_thickness"] + p["component_height"]
    L, W, H = in_L + 2 * w, in_W + 2 * w, in_H + fl
    outer = (
        cq.Workplane("XY")
        .box(L, W, H, centered=(True, True, False))
        .edges("|Z")
        .fillet(min(3.0, w + 1))
    )
    cavity = (
        cq.Workplane("XY")
        .box(in_L, in_W, in_H, centered=(True, True, False))
        .edges("|Z")
        .fillet(1.0)
        .translate((0, 0, fl))
    )
    body = outer.cut(cavity)
    hx = (
        p["boss_spacing_x"] / 2
        if p["boss_spacing_x"] > 0
        else p["pcb_length"] / 2 - p["hole_inset"]
    )
    hy = (
        p["boss_spacing_y"] / 2
        if p["boss_spacing_y"] > 0
        else p["pcb_width"] / 2 - p["hole_inset"]
    )
    if not (0 < hx < p["pcb_length"] / 2) or not (0 < hy < p["pcb_width"] / 2):
        raise ValueError(
            "boss_spacing_x/boss_spacing_y must be > 0 and less than pcb_length/pcb_width"
        )
    ox, oy = p["boss_offset_x"], p["boss_offset_y"]
    pts = [(ox + x, oy + y) for x in (-hx, hx) for y in (-hy, hy)]
    if (
        ox or oy
    ):  # only this new knob is validated against the cavity; centred calls keep their old behaviour
        margin = p["boss_dia"] / 2
        if any(
            abs(x) + margin > in_L / 2 or abs(y) + margin > in_W / 2 for x, y in pts
        ):
            raise ValueError(
                "boss_offset_x/boss_offset_y puts the boss pattern outside the enclosure cavity"
            )
    bosses = (
        cq.Workplane("XY")
        .workplane(offset=fl)
        .pushPoints(pts)
        .circle(p["boss_dia"] / 2)
        .extrude(p["standoff_height"])
    )
    pilots = (
        cq.Workplane("XY")
        .workplane(offset=fl)
        .pushPoints(pts)
        .circle(p["pilot_dia"] / 2)
        .extrude(p["standoff_height"])
    )
    body = body.union(bosses).cut(pilots)
    cw, ch, off = p["cutout_width"], p["cutout_height"], p["cutout_offset"]
    wall_id = int(p["cutout_wall"])
    if wall_id not in (0, 1, 2, 3):
        raise ValueError("cutout_wall must be 0 (+X), 1 (-X), 2 (+Y) or 3 (-Y)")
    if cw > 0 and ch > 0:
        z0 = fl + p["standoff_height"] + p["pcb_thickness"]
        on_x_wall = wall_id in (0, 1)
        span = in_W if on_x_wall else in_L
        if abs(off) + cw / 2 > span / 2 or z0 + ch > H:
            raise ValueError(
                f"connector cutout does not fit in the {'end' if on_x_wall else 'side'} wall"
            )
        if on_x_wall:
            x0 = L / 2 - w / 2 if wall_id == 0 else -(L / 2 - w / 2)
            cut = (
                cq.Workplane("XY")
                .box(w * 3, cw, ch, centered=(True, True, False))
                .translate((x0, off, z0))
            )
        else:
            y0 = W / 2 - w / 2 if wall_id == 2 else -(W / 2 - w / 2)
            cut = (
                cq.Workplane("XY")
                .box(cw, w * 3, ch, centered=(True, True, False))
                .translate((off, y0, z0))
            )
        body = body.cut(cut)
    return body


META = dict(
    process="fdm",
    material="PETG",
    finish="as printed",
    qty=2,
    tolerance_mm=0.3,
    name="pcb_enclosure",
    hollow=True,
)

LIMITATIONS: list[str] = [
    "Sized from the PCB (pcb_length/width + clearance), not from the outer box size",
    "Open-top: no lid; one rectangular connector cutout, on any one of the four walls (cutout_wall)",
    "4 screw bosses: at the PCB's corner holes (hole_inset from each edge) by default, or at an explicit "
    "boss_spacing_x x boss_spacing_y pitch (e.g. 58 x 49 for a Raspberry Pi 4/5), optionally shifted off "
    "centre with boss_offset_x/boss_offset_y (Pi 4/5 holes sit 3.5 mm from one short edge, not centred)",
    "Material is PETG (FDM) only",
]
