"""Advisory manufacturability checker. Never edits geometry.

Usage: python checker.py part.step --process cnc_milling [--tolerance 0.1] [--expects-hollow]
Returns JSON: {"ok": bool, "issues": [{"code", "severity", "message", "fix"}], "facts": {...}}
"""

import argparse, json, sys
import cadquery as cq
from fabrouter import clock
from fabrouter.circles import full_circles
from fabrouter.once import per_shape, valid, volume

CHECKS_SHARE = 0.6  # of a limited time (clock.py): the rest is for the price, the drawing and the picture
CHECK_NAMES = {  # what a check that did not finish would have looked at
    "voids": "sealed cavities", "sheet": "constant sheet thickness", "sheet_form": "sheet shape", "bends": "bends",
    "narrow": "narrow features", "feature_webs": "material between features", "flat_pattern": "flat pattern",
    "walls": "wall thickness", "corners": "inside corners", "access": "tool access", "pockets": "deep pockets",
    "turning": "turning", "holes": "hole depth", "d_bores": "D-bores", "support": "print supports",
    "moulding": "draft and undercuts", "webs": "material around holes", "callouts": "threads and fits",
}

PROCESS_RULES = {
    "cnc_milling": dict(min_hole=1.0, min_tol=0.025, envelope=(1000, 500, 300)),
    "laser_cut_bend": dict(
        min_hole=None, min_tol=0.1, envelope=(3000, 1500, 300)
    ),  # min_hole = thickness * ratio
    "cnc_turning": dict(min_hole=1.0, min_tol=0.025, envelope=(500, 300, 300)),
    "sls_mjf": dict(min_hole=1.5, min_tol=0.2, envelope=(380, 284, 380)),
    "fdm": dict(min_hole=2.0, min_tol=0.2, envelope=(256, 256, 256)),
    # rapid-tooling services (Protolabs and similar) mould parts up to about 750 x 480 x 200 mm
    "injection_moulding": dict(min_hole=1.0, min_tol=0.1, envelope=(750, 480, 200)),
}

# For laser_cut_bend, min round-feature size scales off the sheet thickness, but by how much depends on the
# material: conservative design guides (Xometry/SendCutSend/Fictiv laser DFM notes) say "hole >= 1x thickness",
# but that is written for the worst case (stainless/mild steel, where an angled kerf wall, taper and dross at the
# small end matter most). Soft, high-thermal-conductivity metals cut cleanly well below that: shops commonly cut
# aluminium and brass/copper holes down to about half the sheet thickness. Matched against the material name,
# first match wins; anything else (including "unspecified") keeps the conservative 1x default.
HOLE_THICKNESS_RATIO = {"alumin": 0.5, "brass": 0.5, "copper": 0.5}


def _min_hole_ratio(material: str | None) -> float:
    m = (material or "").lower()
    for key, ratio in HOLE_THICKNESS_RATIO.items():
        if key in m:
            return ratio
    return 1.0


def issue(code, severity, message, fix):
    return dict(code=code, severity=severity, message=message, fix=fix)


def _d_bore_checks(shape: cq.Shape, facts: dict) -> list[dict]:
    """A D-bore's internal flat cannot be cut by a drill, lathe or end mill: it needs broaching or wire EDM."""
    from fabrouter.drawing import find_holes

    d = [h for h in find_holes(shape) if h.flat]
    if not d:
        return []
    facts["d_bores"] = len(d)
    h = d[0]
    return [
        dict(
            code="INTERNAL_FLAT",
            severity="warning",
            value_mm=h.flat,
            location_mm=list(h.center),
            count=len(d),
            message=f"{len(d)} D-bore(s) (Ø{h.diameter:g} with a {h.flat:g} mm flat): a drill, lathe or end mill "
            "leaves a round hole; the flat needs broaching or wire EDM, an extra operation.",
            fix="Print or SLS it (the flat comes free), use a round bore with a set screw, or keep it and "
            "expect the extra cost.",
        )
    ]


def _bend_checks(shape: cq.Shape, t: float) -> list[dict]:
    """Bend rules for a bent sheet part: sharp bends, flanges too short to grip, holes too close to a bend."""
    from fabrouter import sheet

    bends = sheet.find_bends(shape, t)
    if not bends:
        return []
    keep = (
        "SHARP_BEND",
        "SHORT_FLANGE",
        "HOLE_NEAR_BEND",
    )  # hole-to-edge distance is already checked by webs
    return [i for i in sheet.bend_issues(shape, t, bends) if i["code"] in keep]


def _flat_pattern_check(shape: cq.Shape, t: float) -> list[dict]:
    """A laser_cut_bend part must come off one flat sheet. If it is already flat, sheet.unfold() says so (one
    flange, no bends) in the cheap path; if it genuinely needs bends, this tries the full unfold and reports
    WHY when it fails (not parallel, a closed loop, overlapping flanges, area/volume mismatch, ...). Either
    way a part that cannot be proven flat-and-bent should never read 'ready': seen in the wild as bends:[] /
    flat_pattern.unfolded:false yet status ok on a part built as two boxes glued at a corner (no real bend),
    and the same silent pass when a hole sits inside a bend zone and the unfold then fails downstream."""
    from fabrouter import sheet

    face, info = sheet.unfold(shape, t)
    if face is not None:
        return []
    return [
        issue(
            "NO_FLAT_PATTERN",
            "error",
            f"Could not unfold a flat pattern for laser_cut_bend: {info.get('reason', 'unknown reason')}.",
            "Redesign as flat flanges joined by simple straight bends, all with one consistent sheet "
            "thickness and one bend-axis direction (a bracket, channel or box unfolded one flange at a "
            "time), or choose cnc_milling instead.",
        )
    ]


@per_shape
def precise_bbox(shape: cq.Shape) -> cq.BoundBox:
    """Exact bounding box. The default one is padded by the shape's tolerance, so a 10 mm part imported from STEP
    reads 10.01 or more; this one uses the geometry itself."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    b = Bnd_Box()
    try:
        BRepBndLib.AddOptimal_s(shape.wrapped, b, False, False)
        return cq.BoundBox(b)
    except Exception:
        return shape.BoundingBox()


def check(
    shape: cq.Shape,
    process: str,
    tolerance=None,
    expects_hollow=False,
    thickness=None,
    deep=True,
    callouts: list[dict] | None = None,
    material: str | None = None,
    printer: dict | None = None,
):
    """``printer`` (fdm only, from printers.resolve) judges size against that printer's build volume and
    walls against its nozzle, instead of a print service's typical limits."""
    rules = PROCESS_RULES[process]
    if printer and process != "fdm":
        printer = None
    issues, facts = [], {}
    if not isinstance(shape, cq.Shape):
        issues.append(
            issue(
                "NO_SOLID",
                "error",
                "The file contains no solid geometry.",
                "Export the part as a solid body (not a sketch, surface or empty file).",
            )
        )
        return dict(
            ok=False,
            process=process,
            issues=issues,
            facts=facts,
            note="Advisory only; design responsibility stays with the customer.",
        )
    solids = shape.Solids()
    facts["solids"] = len(solids)
    if not solids or volume(shape) <= 1e-9:
        issues.append(
            issue(
                "NO_SOLID",
                "error",
                "The geometry is empty: no solid material is left.",
                "Check boolean cuts; one may have removed the whole part.",
            )
        )
        return dict(
            ok=False,
            process=process,
            issues=issues,
            facts=facts,
            note="Advisory only; design responsibility stays with the customer.",
        )
    from fabrouter import mesh

    mesh_issues, mesh_facts, go_on = mesh.issues(shape, process)
    facts.update(mesh_facts)
    issues += mesh_issues
    if not go_on:
        return dict(
            ok=False,
            process=process,
            issues=issues,
            facts=facts,
            note="Advisory only; design responsibility stays with the customer.",
        )
    # a mesh is valid when it is closed (reported above); OCCT's full check takes minutes on one
    facts["valid"] = True if mesh_facts else valid(shape)
    if not facts["valid"]:
        issues.append(
            issue(
                "INVALID_SOLID",
                "error",
                "Geometry is not a valid solid.",
                "Rebuild the failing operation; check fillets/shells for errors.",
            )
        )
    if len(solids) != 1:
        fix = ("Union the bodies, or, if this is an assembly of separate parts, call split_assembly: it writes "
               "one STEP per part, ready for plan_project.")
        if process == "laser_cut_bend":
            fix = (
                "Loose pieces fall out when cut: the insides of cut-out letters (O, A, B, D, P, R) and other "
                "islands need bridges (stencil-style tabs of at least the sheet thickness) to stay attached. "
                "Otherwise union the bodies or make them separate parts."
            )
        issues.append(
            issue(
                "SOLID_COUNT", "error", f"Expected 1 solid, found {len(solids)}.", fix
            )
        )
    vol = volume(shape)
    bb = precise_bbox(shape)
    box_vol = bb.xlen * bb.ylen * bb.zlen
    facts.update(
        volume_mm3=round(vol, 1),
        bbox_mm=[round(bb.xlen, 2), round(bb.ylen, 2), round(bb.zlen, 2)],
        fill_ratio=round(vol / box_vol, 3) if box_vol else None,
    )
    if vol <= 0:
        issues.append(
            issue(
                "ZERO_VOLUME",
                "error",
                "Part has no volume.",
                "Check units and that the part is closed.",
            )
        )
    if expects_hollow and facts["fill_ratio"] and facts["fill_ratio"] > 0.6:
        issues.append(
            issue(
                "SOLID_BLOCK",
                "error",
                f"Part should be hollow but fills {facts['fill_ratio']:.0%} of its bounding box.",
                "A shell/cut probably failed silently; check the exported volume before ordering.",
            )
        )
    dims = sorted(facts["bbox_mm"], reverse=True)
    if printer:
        facts["printer"] = printer
        vol_mm = sorted(printer["build_volume_mm"], reverse=True)
        if any(d > e for d, e in zip(dims, vol_mm)):
            issues.append(
                issue(
                    "TOO_BIG",
                    "error",
                    f"Part {dims} mm does not fit the {printer['name']} build volume "
                    f"{printer['build_volume_mm']} mm lying flat or on its side.",
                    "Try it diagonally on the bed, split it into pieces that fit (pins or dovetails to join "
                    "them), scale it down, or have it printed by a service (find_makers).",
                )
            )
    ex = sorted(rules["envelope"], reverse=True)
    if not printer and any(d > e for d, e in zip(dims, ex)):
        issues.append(
            issue(
                "TOO_BIG",
                "error",
                f"Part {dims} mm exceeds typical {process} envelope {ex} mm.",
                "Split the part or choose another process.",
            )
        )
    if max(dims) < 2:
        issues.append(
            issue(
                "UNITS",
                "warning",
                "Part is under 2 mm overall; units may be wrong (inches/metres?).",
                "Confirm the model is in millimetres.",
            )
        )
    # full circles = holes/bosses (fillet and bend arcs never go all the way round); some exporters
    # split a circle into arcs, so count arcs that close up too
    holes = sorted({round(2 * r, 2) for _, r in full_circles(shape.Edges())})
    facts["circle_diameters_mm"] = holes
    min_hole = (
        rules["min_hole"]
        if rules["min_hole"] is not None
        else (thickness * _min_hole_ratio(material) if thickness else None)
    )
    if min_hole and holes and holes[0] < min_hole:
        issues.append(
            issue(
                "HOLE_TOO_SMALL",
                "warning",
                f"Smallest round feature {holes[0]} mm is below {min_hole:g} mm for {process}"
                + (
                    f" ({material})."
                    if process == "laser_cut_bend" and material
                    else "."
                ),
                f"Use >= {min_hole:g} mm or drill/ream as a secondary op.",
            )
        )
    if tolerance is not None and tolerance < rules["min_tol"]:
        issues.append(
            issue(
                "TOLERANCE_TIGHT",
                "warning",
                f"Tolerance ±{tolerance} mm is tighter than typical ±{rules['min_tol']} mm for {process}.",
                "Loosen it, or flag the critical features on the drawing (adds cost).",
            )
        )
    if deep and len(solids) == 1 and facts["valid"] and vol > 0:
        try:
            issues += _geometry(shape, process, thickness, facts, printer)
        except Exception as e:  # analysis must never break the basic check
            facts["analysis_error"] = f"{type(e).__name__}: {e}"
    if len(solids) == 1 and vol > 0:
        try:
            from fabrouter import callouts as co
            from fabrouter.drawing import find_holes

            done, found = clock.attempt(CHECKS_SHARE, lambda: find_holes(shape))
            if not done and callouts:
                facts.setdefault("not_checked", []).append(CHECK_NAMES["callouts"])
            more, ops = co.check(callouts or [], found, process, rules["min_tol"], material) if done else ([], {})
            issues += [
                dict(location_mm=None, **i) if "location_mm" not in i else i
                for i in more
            ]
            if any(ops.values()):
                facts["callout_ops"] = ops
        except Exception as e:
            facts.setdefault("analysis_errors", []).append(
                f"callouts: {type(e).__name__}: {e}"
            )
    if facts.get("not_checked"):
        issues.append(
            dict(
                code="CHECK_INCOMPLETE",
                severity="warning",
                location_mm=None,
                message=f"This part is too detailed to check fully here in time. Not checked for {process}: "
                f"{', '.join(facts['not_checked'])}.",
                fix="Check it on your own computer, where there is no time limit (pip install fabrouter), or send a "
                "simpler version (without text, threads or logos).",
            )
        )
    ok = not any(i["severity"] == "error" for i in issues)
    return dict(
        ok=ok,
        process=process,
        issues=issues,
        facts=facts,
        note="Advisory only; design responsibility stays with the customer.",
    )


def _geometry(
    shape: cq.Shape, process: str, thickness: float | None, facts: dict, printer: dict | None = None
) -> list[dict]:
    """Located geometric checks (see dfm.py). Each runs on its own, so one failing analysis cannot hide the
    findings of the others; failures are listed in facts.analysis_errors."""
    from fabrouter import dfm
    from fabrouter.drawing import find_holes

    out: list[dict] = []
    errors: list[str] = []

    def run(name, fn):
        try:
            done, res = clock.attempt(CHECKS_SHARE, fn)
            if not done:
                facts.setdefault("not_checked", []).append(CHECK_NAMES.get(name, name))
                return
        except Exception as e:
            errors.append(f"{name}: {type(e).__name__}: {e}")
            return
        if isinstance(res, tuple):
            out.extend(res[0])
            facts.update(res[1])
        else:
            out.extend(res)

    tris = dfm.triangles(shape)
    done, samples = clock.attempt(CHECKS_SHARE, lambda: dfm.samples_of(shape))
    samples = samples if done else []  # every check below then finds no time left and says so
    if samples:
        facts["min_wall_mm"] = round(min(s for s, _ in dfm.walls(samples) or samples), 2)
    surface = sum(t.area for t in tris)
    run("voids", lambda: dfm.internal_voids(shape, process))
    if process == "laser_cut_bend":
        run("sheet", lambda: dfm.sheet_uniformity(shape, samples, thickness))
        if not any(i["code"] == "NOT_SHEET" for i in out):
            run(
                "sheet_form",
                lambda: dfm.sheet_form(
                    shape, thickness or facts.get("sheet_thickness_mm")
                ),
            )
            t_sheet = thickness or facts.get("sheet_thickness_mm")
            if t_sheet:
                run("bends", lambda: _bend_checks(shape, t_sheet))
                run("narrow", lambda: dfm.narrow_features(shape, t_sheet))
                run("feature_webs", lambda: dfm.feature_webs(shape, t_sheet))
                run("flat_pattern", lambda: _flat_pattern_check(shape, t_sheet))
    else:
        if printer:
            nozzle = printer["nozzle_mm"]
            wall_lim = dict(warn=round(2 * nozzle, 3), error=nozzle)
            run("walls", lambda: dfm.thin_walls(samples, process, wall_lim, f"a {nozzle:g} mm nozzle", surface))
        else:
            run("walls", lambda: dfm.thin_walls(samples, process, area=surface))
    if process == "cnc_milling":
        run("corners", lambda: dfm.cnc_corners(shape))
        run("access", lambda: dfm.tool_access(shape, tris))
        run("pockets", lambda: dfm.deep_narrow_pockets(shape))
    if process == "cnc_turning":
        run("turning", lambda: dfm.turnability(shape))
    if process in ("cnc_milling", "cnc_turning"):
        run("holes", lambda: dfm.deep_holes(find_holes(shape), process))
        run("d_bores", lambda: _d_bore_checks(shape, facts))
    if process == "fdm":
        run("support", lambda: dfm.fdm_orientation(tris))
    if process == "injection_moulding":
        run("moulding", lambda: dfm.moulding(shape, tris, samples))
    if process == "laser_cut_bend":
        t_web = thickness or facts.get("sheet_thickness_mm")
        # Warn below one sheet thickness (the conservative "hole/feature to edge" rule most laser-cut-and-bend
        # design guides quote); below half that, the web is thin enough it commonly warps, burns through or
        # falls out of the part during cutting or handling, so treat it as a blocking error, not advice.
        web, web_error = (t_web, 0.5 * t_web) if t_web else (None, None)
    elif printer:
        web, web_error = 2 * printer["nozzle_mm"], printer["nozzle_mm"]
    else:
        limits = dfm.WALL_LIMITS.get(process, {})
        web, web_error = limits.get("warn"), limits.get("error")
    if web:
        run("webs", lambda: dfm.hole_webs(shape, web, error_limit=web_error))
    if errors:
        facts["analysis_errors"] = errors
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("step")
    ap.add_argument("--process", required=True, choices=PROCESS_RULES)
    ap.add_argument("--tolerance", type=float)
    ap.add_argument("--thickness", type=float, help="sheet thickness (laser_cut_bend)")
    ap.add_argument("--expects-hollow", action="store_true")
    a = ap.parse_args(argv)
    shape = cq.importers.importStep(a.step).val()
    print(
        json.dumps(
            check(shape, a.process, a.tolerance, a.expects_hollow, a.thickness),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
