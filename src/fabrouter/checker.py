"""Advisory manufacturability checker. Never edits geometry.

Usage: python checker.py part.step --process cnc_milling [--tolerance 0.1] [--expects-hollow]
Returns JSON: {"ok": bool, "issues": [{"code", "severity", "message", "fix"}], "facts": {...}}
"""
import argparse, json, sys
import cadquery as cq

PROCESS_RULES = {
    "cnc_milling":    dict(min_hole=1.0,  min_tol=0.025, envelope=(1000, 500, 300)),
    "laser_cut_bend": dict(min_hole=None, min_tol=0.1,   envelope=(3000, 1500, 300)),  # min_hole = thickness
    "cnc_turning":    dict(min_hole=1.0,  min_tol=0.025, envelope=(500, 300, 300)),
    "sls_mjf":        dict(min_hole=1.5,  min_tol=0.2,   envelope=(380, 284, 380)),
    "fdm":            dict(min_hole=2.0,  min_tol=0.2,   envelope=(256, 256, 256)),
}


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
    return [dict(code="INTERNAL_FLAT", severity="warning", value_mm=h.flat, location_mm=list(h.center), count=len(d),
                 message=f"{len(d)} D-bore(s) (Ø{h.diameter:g} with a {h.flat:g} mm flat): a drill, lathe or end mill "
                         "leaves a round hole; the flat needs broaching or wire EDM, an extra operation.",
                 fix="Print or SLS it (the flat comes free), use a round bore with a set screw, or keep it and "
                     "expect the extra cost.")]


def _bend_checks(shape: cq.Shape, t: float) -> list[dict]:
    """Bend rules for a bent sheet part: sharp bends, flanges too short to grip, holes too close to a bend."""
    from fabrouter import sheet

    bends = sheet.find_bends(shape, t)
    if not bends:
        return []
    keep = ("SHARP_BEND", "SHORT_FLANGE", "HOLE_NEAR_BEND")  # hole-to-edge distance is already checked by webs
    return [i for i in sheet.bend_issues(shape, t, bends) if i["code"] in keep]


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


def check(shape: cq.Shape, process: str, tolerance=None, expects_hollow=False, thickness=None, deep=True,
          callouts: list[dict] | None = None):
    rules = PROCESS_RULES[process]
    issues, facts = [], {}
    if not isinstance(shape, cq.Shape):
        issues.append(issue("NO_SOLID", "error", "The file contains no solid geometry.",
                            "Export the part as a solid body (not a sketch, surface or empty file)."))
        return dict(ok=False, process=process, issues=issues, facts=facts,
                    note="Advisory only; design responsibility stays with the customer.")
    solids = shape.Solids()
    facts["solids"] = len(solids)
    if not solids or shape.Volume() <= 1e-9:
        issues.append(issue("NO_SOLID", "error", "The geometry is empty: no solid material is left.",
                            "Check boolean cuts; one may have removed the whole part."))
        return dict(ok=False, process=process, issues=issues, facts=facts,
                    note="Advisory only; design responsibility stays with the customer.")
    facts["valid"] = shape.isValid()
    if not facts["valid"]:
        issues.append(issue("INVALID_SOLID", "error", "Geometry is not a valid solid.",
                            "Rebuild the failing operation; check fillets/shells for errors."))
    if len(solids) != 1:
        fix = "Union the bodies, or make them separate parts."
        if process == "laser_cut_bend":
            fix = ("Loose pieces fall out when cut: the insides of cut-out letters (O, A, B, D, P, R) and other "
                   "islands need bridges (stencil-style tabs of at least the sheet thickness) to stay attached. "
                   "Otherwise union the bodies or make them separate parts.")
        issues.append(issue("SOLID_COUNT", "error", f"Expected 1 solid, found {len(solids)}.", fix))
    vol = shape.Volume()
    bb = precise_bbox(shape)
    box_vol = bb.xlen * bb.ylen * bb.zlen
    facts.update(volume_mm3=round(vol, 1), bbox_mm=[round(bb.xlen, 2), round(bb.ylen, 2), round(bb.zlen, 2)],
                 fill_ratio=round(vol / box_vol, 3) if box_vol else None)
    if vol <= 0:
        issues.append(issue("ZERO_VOLUME", "error", "Part has no volume.", "Check units and that the part is closed."))
    if expects_hollow and facts["fill_ratio"] and facts["fill_ratio"] > 0.6:
        issues.append(issue("SOLID_BLOCK", "error",
                            f"Part should be hollow but fills {facts['fill_ratio']:.0%} of its bounding box.",
                            "A shell/cut probably failed silently; check the exported volume before ordering."))
    ex = sorted(rules["envelope"], reverse=True)
    dims = sorted(facts["bbox_mm"], reverse=True)
    if any(d > e for d, e in zip(dims, ex)):
        issues.append(issue("TOO_BIG", "error", f"Part {dims} mm exceeds typical {process} envelope {ex} mm.",
                            "Split the part or choose another process."))
    if max(dims) < 2:
        issues.append(issue("UNITS", "warning", "Part is under 2 mm overall; units may be wrong (inches/metres?).",
                            "Confirm the model is in millimetres."))
    # full circular edges = holes/bosses (fillet and bend arcs are not closed circles)
    holes = sorted({round(2 * e.radius(), 2) for e in shape.Edges()
                    if e.geomType() == "CIRCLE" and e.IsClosed()})
    facts["circle_diameters_mm"] = holes
    min_hole = rules["min_hole"] if rules["min_hole"] is not None else thickness
    if min_hole and holes and holes[0] < min_hole:
        issues.append(issue("HOLE_TOO_SMALL", "warning",
                            f"Smallest round feature {holes[0]} mm is below {min_hole} mm for {process}.",
                            f"Use >= {min_hole} mm or drill/ream as a secondary op."))
    if tolerance is not None and tolerance < rules["min_tol"]:
        issues.append(issue("TOLERANCE_TIGHT", "warning",
                            f"Tolerance ±{tolerance} mm is tighter than typical ±{rules['min_tol']} mm for {process}.",
                            "Loosen it, or flag the critical features on the drawing (adds cost)."))
    if deep and len(solids) == 1 and facts["valid"] and vol > 0:
        try:
            issues += _geometry(shape, process, thickness, facts)
        except Exception as e:  # analysis must never break the basic check
            facts["analysis_error"] = f"{type(e).__name__}: {e}"
    if len(solids) == 1 and vol > 0:
        try:
            from fabrouter import callouts as co
            from fabrouter.drawing import find_holes

            more, ops = co.check(callouts or [], find_holes(shape), process, rules["min_tol"])
            issues += [dict(location_mm=None, **i) if "location_mm" not in i else i for i in more]
            if any(ops.values()):
                facts["callout_ops"] = ops
        except Exception as e:
            facts.setdefault("analysis_errors", []).append(f"callouts: {type(e).__name__}: {e}")
    ok = not any(i["severity"] == "error" for i in issues)
    return dict(ok=ok, process=process, issues=issues, facts=facts, note="Advisory only; design responsibility stays with the customer.")


def _geometry(shape: cq.Shape, process: str, thickness: float | None, facts: dict) -> list[dict]:
    """Located geometric checks (see dfm.py). Each runs on its own, so one failing analysis cannot hide the
    findings of the others; failures are listed in facts.analysis_errors."""
    from fabrouter import dfm
    from fabrouter.drawing import find_holes

    out: list[dict] = []
    errors: list[str] = []

    def run(name, fn):
        try:
            res = fn()
        except Exception as e:
            errors.append(f"{name}: {type(e).__name__}: {e}")
            return
        if isinstance(res, tuple):
            out.extend(res[0])
            facts.update(res[1])
        else:
            out.extend(res)

    tris = dfm.triangles(shape)
    samples = dfm.wall_samples(shape, tris)
    if samples:
        facts["min_wall_mm"] = round(min(s for s, _ in samples), 2)
    run("voids", lambda: dfm.internal_voids(shape, process))
    if process == "laser_cut_bend":
        run("sheet", lambda: dfm.sheet_uniformity(shape, samples, thickness))
        if not any(i["code"] == "NOT_SHEET" for i in out):
            run("sheet_form", lambda: dfm.sheet_form(shape, thickness or facts.get("sheet_thickness_mm")))
            t_sheet = thickness or facts.get("sheet_thickness_mm")
            if t_sheet:
                run("bends", lambda: _bend_checks(shape, t_sheet))
                run("narrow", lambda: dfm.narrow_features(shape, t_sheet))
    else:
        run("walls", lambda: dfm.thin_walls(samples, process))
    if process == "cnc_milling":
        run("corners", lambda: dfm.cnc_corners(shape))
        run("access", lambda: dfm.tool_access(shape, tris))
    if process == "cnc_turning":
        run("turning", lambda: dfm.turnability(shape))
    if process in ("cnc_milling", "cnc_turning"):
        run("holes", lambda: dfm.deep_holes(find_holes(shape), process))
        run("d_bores", lambda: _d_bore_checks(shape, facts))
    if process == "fdm":
        run("support", lambda: dfm.fdm_orientation(tris))
    web = (thickness or facts.get("sheet_thickness_mm")) if process == "laser_cut_bend" \
        else dfm.WALL_LIMITS.get(process, {}).get("warn")
    if web:
        run("webs", lambda: dfm.hole_webs(shape, web))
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
    print(json.dumps(check(shape, a.process, a.tolerance, a.expects_hollow, a.thickness), indent=2))


if __name__ == "__main__":
    main()
