"""Open-top electronics enclosure for SLS/MJF nylon (PA12). Parametric template.

Process rules encoded (powder-bed nylon):
- wall >= 1.0 mm (use 2.0 for stiffness)
- hole dia >= 1.5 mm
- boss outer dia >= 2 x hole dia
- no support needed; escape holes not needed for open-top parts
"""
import cadquery as cq

DEFAULTS = dict(length=80.0, width=60.0, height=30.0, wall=2.0, corner_radius=4.0,
                boss_dia=6.0, boss_hole=2.5, boss_inset=6.0, cable_hole=8.0)


def make(**overrides):
    p = {**DEFAULTS, **overrides}
    L, W, H, w = p["length"], p["width"], p["height"], p["wall"]
    if w < 1.0:
        raise ValueError("wall must be >= 1.0 mm for SLS/MJF")
    if p["boss_dia"] < 2 * p["boss_hole"]:
        raise ValueError("boss_dia must be >= 2 x boss_hole")
    outer = (cq.Workplane("XY").box(L, W, H, centered=(True, True, False))
             .edges("|Z").fillet(p["corner_radius"]))
    inner = (cq.Workplane("XY").box(L - 2 * w, W - 2 * w, H, centered=(True, True, False))
             .edges("|Z").fillet(max(p["corner_radius"] - w, 0.5)).translate((0, 0, w)))
    body = outer.cut(inner)   # explicit cut, not shell(): avoids the silent shell() failure
    i = p["boss_inset"]
    pts = [(x, y) for x in (-(L / 2 - w - i), L / 2 - w - i) for y in (-(W / 2 - w - i), W / 2 - w - i)]
    bosses = (cq.Workplane("XY").workplane(offset=w).pushPoints(pts)
              .circle(p["boss_dia"] / 2).circle(p["boss_hole"] / 2).extrude(H - w - 2))
    body = body.union(bosses)
    body = (body.faces("<X").workplane(centerOption="CenterOfBoundBox")
            .hole(p["cable_hole"], depth=w * 2))
    return body


META = dict(process="sls_mjf", material="PA12 nylon", finish="as printed (bead blast)",
            qty=3, tolerance_mm=0.3, name="enclosure", hollow=True)

LIMITATIONS: list[str] = [
    'Open-top box only: no lid, snap fits or vents',
    'One round cable hole on one end; no other cutouts',
    '4 internal screw bosses at a fixed inset',
    'Material is PA12 nylon (SLS/MJF) only',
]

if __name__ == "__main__":
    part = make()
    print(part.val().isValid(), round(part.val().Volume(), 1))
