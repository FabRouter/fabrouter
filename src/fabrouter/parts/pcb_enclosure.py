"""FDM-printed open-top enclosure sized around a PCB, with screw bosses and a connector cutout.

Process rules encoded (FDM):
- wall >= 1.2 mm (3 perimeters at 0.4 mm nozzle)
- boss outer diameter >= screw pilot + 2.4 mm
- screw pilot 2.5 mm for M3 thread-forming screws
- connector cutout must stay inside the wall above the floor
"""
from __future__ import annotations

import cadquery as cq

DEFAULTS: dict[str, float] = dict(
    pcb_length=70.0, pcb_width=50.0, pcb_thickness=1.6, clearance=1.5,
    hole_inset=3.5, standoff_height=5.0, component_height=15.0,
    wall=2.0, floor=2.0, pilot_dia=2.5, boss_dia=6.0,
    cutout_width=12.0, cutout_height=7.0, cutout_offset=0.0,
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
    outer = cq.Workplane("XY").box(L, W, H, centered=(True, True, False)).edges("|Z").fillet(min(3.0, w + 1))
    cavity = (cq.Workplane("XY").box(in_L, in_W, in_H, centered=(True, True, False))
              .edges("|Z").fillet(1.0).translate((0, 0, fl)))
    body = outer.cut(cavity)
    hx, hy = p["pcb_length"] / 2 - p["hole_inset"], p["pcb_width"] / 2 - p["hole_inset"]
    pts = [(x, y) for x in (-hx, hx) for y in (-hy, hy)]
    bosses = (cq.Workplane("XY").workplane(offset=fl).pushPoints(pts)
              .circle(p["boss_dia"] / 2).extrude(p["standoff_height"]))
    pilots = (cq.Workplane("XY").workplane(offset=fl).pushPoints(pts)
              .circle(p["pilot_dia"] / 2).extrude(p["standoff_height"]))
    body = body.union(bosses).cut(pilots)
    cw, ch, off = p["cutout_width"], p["cutout_height"], p["cutout_offset"]
    if cw > 0 and ch > 0:
        z0 = fl + p["standoff_height"] + p["pcb_thickness"]
        if abs(off) + cw / 2 > in_W / 2 or z0 + ch > H:
            raise ValueError("connector cutout does not fit in the end wall")
        cut = (cq.Workplane("XY").box(w * 3, cw, ch, centered=(True, True, False))
               .translate((L / 2 - w / 2, off, z0)))
        body = body.cut(cut)
    return body


META = dict(process="fdm", material="PETG", finish="as printed",
            qty=2, tolerance_mm=0.3, name="pcb_enclosure", hollow=True)

LIMITATIONS: list[str] = [
    'Sized from the PCB (pcb_length/width + clearance), not from the outer box size',
    'Open-top: no lid; one rectangular connector cutout on one end',
    "4 screw bosses at the PCB's corner holes (hole_inset from each edge)",
    'Material is PETG (FDM) only',
]
