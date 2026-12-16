"""Laser-cut + press-brake bent plate (mild steel, 2 mm). Parametric template.

Process rules encoded (sheet metal):
- inside bend radius >= material thickness
- min hole diameter >= material thickness
- hole edge to bend >= 2.5 x thickness + bend radius
- flange length >= 4 x thickness (press brake die)
Flat pattern uses K-factor 0.44.
"""
import math
import cadquery as cq

DEFAULTS = dict(length=150.0, width=80.0, thickness=2.0, flange=20.0,
                bend_radius=2.0, hole_dia=4.5, k_factor=0.44)


def _check(p):
    t = p["thickness"]
    if p["bend_radius"] < t:
        raise ValueError("bend_radius must be >= thickness")
    if p["hole_dia"] < t:
        raise ValueError("hole_dia must be >= thickness")
    if p["flange"] < 4 * t:
        raise ValueError("flange must be >= 4 x thickness")
    if p["hole_dia"] / 2 + t > 10.0:
        raise ValueError("hole_dia too large: holes sit 10 mm from the side edges, so hole_dia must be <= 2 x (10 - thickness)")
    if p["width"] < 20.0 + p["hole_dia"] + t:
        raise ValueError("width too small for two rows of holes 10 mm from the side edges: width must be >= 20 + hole_dia + thickness")
    xs = [x for x, _ in hole_positions(p)]
    if xs[0] + p["hole_dia"] / 2 >= xs[-1] - p["hole_dia"] / 2:
        raise ValueError("length too short for the hole pattern at this bend radius, thickness and hole_dia")


def hole_positions(p):
    t, r = p["thickness"], p["bend_radius"]
    min_from_bend = 2.5 * t + r + p["hole_dia"] / 2
    x0 = t + r + min_from_bend          # measured from outside of flange
    xs = (x0, p["length"] - 12.0)
    ys = (-(p["width"] / 2 - 10.0), p["width"] / 2 - 10.0)
    return [(x, y) for x in xs for y in ys]


def make(**overrides):
    p = {**DEFAULTS, **overrides}
    _check(p)
    t, r, L, W, F = p["thickness"], p["bend_radius"], p["length"], p["width"], p["flange"]
    # base web (starts after the bend), the bend, and the flange
    web = cq.Workplane("XY").box(L - (r + t), W, t, centered=(False, True, False)).translate((r + t, 0, 0))
    flange = cq.Workplane("XY").box(t, W, F - (r + t), centered=(False, True, False)).translate((0, 0, r + t))
    # quarter-ring bend
    bend = (cq.Workplane("XZ").center(r + t, r + t)
            .circle(r + t).circle(r).extrude(-W / 2, both=True)
            .intersect(cq.Workplane("XY").box(r + t, W, r + t, centered=(False, True, False))))
    body = web.union(bend).union(flange)
    body = (body.faces("<Z").workplane(centerOption="CenterOfBoundBox")
            .pushPoints([(x - L / 2, -y) for x, y in hole_positions(p)]).hole(p["hole_dia"]))
    return body


def flat_pattern(**overrides):
    """2D flat blank (for DXF) using bend allowance."""
    p = {**DEFAULTS, **overrides}
    t, r, k = p["thickness"], p["bend_radius"], p["k_factor"]
    ba = math.pi / 2 * (r + k * t)
    leg_web = p["length"] - (r + t)
    leg_flange = p["flange"] - (r + t)
    flat_len = leg_web + leg_flange + ba
    blank = cq.Workplane("XY").rect(flat_len, p["width"], centered=(False, True)).extrude(t)
    shift = leg_flange + ba - (r + t)   # web hole x in flat coords
    pts = [(x + shift, y) for x, y in hole_positions(p)]
    blank = blank.faces(">Z").workplane(centerOption="CenterOfBoundBox").pushPoints(
        [(x - flat_len / 2, y) for x, y in pts]).hole(p["hole_dia"])
    return blank, dict(flat_length=round(flat_len, 2), bend_allowance=round(ba, 3))


META = dict(process="laser_cut_bend", material="Mild steel CRCA 2 mm", finish="none (deburr)",
            qty=10, tolerance_mm=0.2, name="sheet_flange_plate")

LIMITATIONS: list[str] = [
    'One bend only (a plate with a single flange): not a U-channel, box or 4-sided cover',
    'Fixed layout of 4 holes in the web, one size; no holes in the flange, no cutouts',
    'Material is 2 mm mild steel by default (thickness can change, the material cannot)',
]

if __name__ == "__main__":
    part = make()
    blank, info = flat_pattern()
    print(part.val().isValid(), round(part.val().Volume(), 1), info)
