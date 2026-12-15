"""CNC L-bracket (6061-T6). Parametric template.

Process rules encoded (CNC milling):
- inside corner radius >= 3 mm (6 mm end mill can reach)
- hole centre to edge >= 1.0 x hole diameter
- wall thickness >= 1.5 mm for aluminium
"""
import cadquery as cq

DEFAULTS = dict(
    base_length=100.0, width=50.0, thickness=6.0,
    upright_height=40.0, hole_dia=5.5,   # M5 clearance
    inner_radius=3.0, edge_chamfer=0.5,
)


def make(**overrides):
    p = {**DEFAULTS, **overrides}
    L, W, T, H, d, r = (p["base_length"], p["width"], p["thickness"],
                        p["upright_height"], p["hole_dia"], p["inner_radius"])
    if T < 1.5:
        raise ValueError("thickness must be >= 1.5 mm for CNC aluminium")
    if r < 3.0:
        raise ValueError("inner_radius must be >= 3 mm (tool reach)")

    base = cq.Workplane("XY").box(L, W, T, centered=(False, True, False))
    upright = (cq.Workplane("XY").box(T, W, H, centered=(False, True, False)))
    body = base.union(upright)
    # inside corner fillet between base top face and upright inner face
    body = body.edges(cq.selectors.NearestToPointSelector((T, 0, T))).fillet(r)

    edge = max(d, 1.0 * d)  # hole centre to edge >= 1 x dia
    xs = (T + r + edge + 4, L - edge - 4)
    ys = (-(W / 2 - edge - 2), W / 2 - edge - 2)
    base_pts = [(x, y) for x in xs for y in ys]
    body = (body.faces("<Z").workplane(centerOption="CenterOfBoundBox")
            .pushPoints([(x - L / 2, -y) for x, y in base_pts]).hole(d))
    up_pts = [(y, T + r + (H - T - r) / 2) for y in (-(W / 4), W / 4)]
    body = (body.faces("<X").workplane(centerOption="ProjectedOrigin", origin=(0, 0, 0))
            .pushPoints([(-y, z) for y, z in up_pts]).hole(d))
    if p["edge_chamfer"] > 0:
        body = body.edges("|Y").edges(">X or <Z").chamfer(p["edge_chamfer"])
    return body


META = dict(process="cnc_milling", material="Al 6061-T6", finish="Type II anodise, clear",
            qty=5, tolerance_mm=0.1, name="l_bracket")

LIMITATIONS: list[str] = [
    'Fixed hole layout: 4 holes in the base, 2 in the upright, one hole size for all; no motor (NEMA) or custom patterns',
    'No slots, gussets, pockets or countersinks',
    'Material is Al 6061-T6 only',
]

if __name__ == "__main__":
    part = make()
    print(part.val().isValid(), round(part.val().Volume(), 1))
