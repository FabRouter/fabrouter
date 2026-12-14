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


def check(shape: cq.Shape, process: str, tolerance=None, expects_hollow=False, thickness=None):
    rules = PROCESS_RULES[process]
    issues, facts = [], {}
    solids = shape.Solids()
    facts["solids"] = len(solids)
    facts["valid"] = shape.isValid()
    if not facts["valid"]:
        issues.append(issue("INVALID_SOLID", "error", "Geometry is not a valid solid.",
                            "Rebuild the failing operation; check fillets/shells for errors."))
    if len(solids) != 1:
        issues.append(issue("SOLID_COUNT", "error", f"Expected 1 solid, found {len(solids)}.",
                            "Union the bodies or split into separate parts."))
    vol = shape.Volume()
    bb = shape.BoundingBox()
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
    ok = not any(i["severity"] == "error" for i in issues)
    return dict(ok=ok, process=process, issues=issues, facts=facts, note="Advisory only; design responsibility stays with the customer.")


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
