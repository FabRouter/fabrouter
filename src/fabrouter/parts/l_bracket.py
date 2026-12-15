"""CNC L-bracket. Parametric template.

Process rules encoded (CNC milling):
- inside corner radius >= 3 mm (6 mm end mill can reach)
- hole centre to edge >= 1.0 x hole diameter
- wall thickness >= 1.5 mm (aluminium) or >= 1.0 mm (steel/stainless: 2.5-3x the yield strength per unit
  thickness lets a thinner wall carry the same load; the CNC tool-rigidity floor, not the material, sets
  aluminium's 1.5 mm, and a stiffer material needs less of it)

material_id selects the material (and the wall-thickness floor above): 0 = Al 6061-T6 (default), 1 = mild
steel, 2 = stainless 304. material_id only changes the geometry rule applied here; it does not by itself
change the material text on the drawing or the price estimate — pass the matching `material` argument to
build_part/plan_project (design_part does not yet take a material override) to get those in step.
"""

import cadquery as cq

MATERIALS: dict[int, dict[str, float | str]] = {
    0: dict(name="Al 6061-T6", finish="Type II anodise, clear", min_thickness=1.5),
    1: dict(name="mild steel", finish="none (deburr)", min_thickness=1.0),
    2: dict(name="stainless steel 304", finish="as machined", min_thickness=1.0),
}

DEFAULTS = dict(
    base_length=100.0,
    width=50.0,
    thickness=6.0,
    upright_height=40.0,
    hole_dia=5.5,  # M5 clearance
    inner_radius=3.0,
    edge_chamfer=0.5,
    material_id=0,
)


def make(**overrides):
    p = {**DEFAULTS, **overrides}
    mat_id = int(p["material_id"])
    if mat_id not in MATERIALS:
        raise ValueError(
            f"material_id must be one of {sorted(MATERIALS)} ({{0: Al 6061-T6, 1: mild steel, "
            "2: stainless 304}})"
        )
    mat = MATERIALS[mat_id]
    L, W, T, H, d, r = (
        p["base_length"],
        p["width"],
        p["thickness"],
        p["upright_height"],
        p["hole_dia"],
        p["inner_radius"],
    )
    if T < mat["min_thickness"]:
        raise ValueError(
            f"thickness must be >= {mat['min_thickness']:g} mm for CNC {mat['name']}"
        )
    if r < 3.0:
        raise ValueError("inner_radius must be >= 3 mm (tool reach)")

    base = cq.Workplane("XY").box(L, W, T, centered=(False, True, False))
    upright = cq.Workplane("XY").box(T, W, H, centered=(False, True, False))
    body = base.union(upright)
    # inside corner fillet between base top face and upright inner face
    body = body.edges(cq.selectors.NearestToPointSelector((T, 0, T))).fillet(r)

    edge = max(d, 1.0 * d)  # hole centre to edge >= 1 x dia
    xs = (T + r + edge + 4, L - edge - 4)
    ys = (-(W / 2 - edge - 2), W / 2 - edge - 2)
    base_pts = [(x, y) for x in xs for y in ys]
    body = (
        body.faces("<Z")
        .workplane(centerOption="CenterOfBoundBox")
        .pushPoints([(x - L / 2, -y) for x, y in base_pts])
        .hole(d)
    )
    up_pts = [(y, T + r + (H - T - r) / 2) for y in (-(W / 4), W / 4)]
    body = (
        body.faces("<X")
        .workplane(centerOption="ProjectedOrigin", origin=(0, 0, 0))
        .pushPoints([(-y, z) for y, z in up_pts])
        .hole(d)
    )
    if p["edge_chamfer"] > 0:
        body = body.edges("|Y").edges(">X or <Z").chamfer(p["edge_chamfer"])
    return body


META = dict(
    process="cnc_milling",
    material="Al 6061-T6",
    finish="Type II anodise, clear",
    qty=5,
    tolerance_mm=0.1,
    name="l_bracket",
)

LIMITATIONS: list[str] = [
    "Fixed hole layout: 4 holes in the base, 2 in the upright, one hole size for all; no motor (NEMA) or custom patterns",
    "No slots, gussets, pockets or countersinks",
    "material_id picks the wall-thickness rule for Al 6061-T6 (default), mild steel or stainless 304, but "
    "the drawing/price still read Al 6061-T6 unless the matching material= is also passed to build_part "
    "or plan_project",
]

if __name__ == "__main__":
    part = make()
    print(part.val().isValid(), round(part.val().Volume(), 1))
