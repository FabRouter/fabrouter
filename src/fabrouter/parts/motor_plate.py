"""Laser-cut NEMA 17/23 stepper motor mounting plate. Parametric template.

Process rules encoded (laser cutting, flat sheet):
- hole diameter >= material thickness
- hole edge to plate edge >= 1 x thickness
- motor pattern must fit inside the plate with edge margin
Frame data: NEMA 17 pilot 22 mm, screws M3 on 31 mm square; NEMA 23 pilot 38.1 mm, M5 on 47.14 mm.
"""
from __future__ import annotations

import cadquery as cq

FRAMES: dict[int, dict[str, float]] = {
    17: dict(pilot=22.5, pitch=31.0, screw=3.4),
    23: dict(pilot=38.6, pitch=47.14, screw=5.3),
}

DEFAULTS: dict[str, float] = dict(
    frame=17, width=60.0, height=60.0, thickness=3.0,
    mount_hole_dia=4.5, mount_hole_inset=6.0, corner_radius=3.0,
)


def make(**overrides: float) -> cq.Workplane:
    p = {**DEFAULTS, **overrides}
    frame = int(p["frame"])
    if frame not in FRAMES:
        raise ValueError(f"frame must be one of {sorted(FRAMES)} (NEMA size)")
    f = FRAMES[frame]
    t, W, H = p["thickness"], p["width"], p["height"]
    if min(f["screw"], p["mount_hole_dia"]) < t:
        raise ValueError("hole diameters must be >= sheet thickness for laser cutting")
    reach = f["pitch"] / 2 + f["screw"] / 2 + t
    if W / 2 < reach or H / 2 < reach:
        raise ValueError(f"plate too small for NEMA {frame}: width and height must be >= {2 * reach:.1f} mm")
    inset = p["mount_hole_inset"]
    if inset - p["mount_hole_dia"] / 2 < t:
        raise ValueError("mount_hole_inset too small: keep hole edge >= thickness from plate edge")
    plate = cq.Workplane("XY").box(W, H, t, centered=(True, True, False))
    if p["corner_radius"] > 0:
        plate = plate.edges("|Z").fillet(p["corner_radius"])
    q = f["pitch"] / 2
    plate = (plate.faces(">Z").workplane().hole(f["pilot"])
             .faces(">Z").workplane().pushPoints([(x, y) for x in (-q, q) for y in (-q, q)]).hole(f["screw"]))
    corners = [(x, y) for x in (-(W / 2 - inset), W / 2 - inset) for y in (-(H / 2 - inset), H / 2 - inset)]
    return plate.faces(">Z").workplane().pushPoints(corners).hole(p["mount_hole_dia"])


META = dict(process="laser_cut_bend", material="Aluminium 5052 3 mm", finish="deburr",
            qty=4, tolerance_mm=0.2, name="motor_plate")

LIMITATIONS: list[str] = [
    'Flat plate only (no bends); NEMA 17 or NEMA 23 pattern only',
    '4 corner mounting holes of one size; no slots for belt tensioning',
    'Material is 3 mm aluminium 5052 by default',
]
