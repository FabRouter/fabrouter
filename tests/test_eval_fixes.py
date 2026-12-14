"""Regressions for what the 2026-12-14 agent evaluation found: four test agents served real requests and these
were the wrong answers they got."""
import cadquery as cq
import pytest

from fabrouter import checker, server

HUB = ("import cadquery as cq\nresult = cq.Workplane('XY').circle(7.5).extrude(12).faces('>Z').workplane().hole(10)"
       ".cut(cq.Workplane('YZ').circle(1.5).extrude(10).translate((0, 0, 6)))")
LINK = ("import cadquery as cq\nresult = (cq.Workplane('XY').slot2D(180, 40).extrude(8).faces('>Z').workplane()"
        ".pushPoints([(-75, 0), (75, 0)]).hole(22).faces('>Z').workplane().rect(80, 14).cutThruAll())")


def codes(shape, process, **kw):
    return {i["code"]: i["severity"] for i in checker.check(shape, process, **kw)["issues"]}


def test_a_tube_is_not_sheet_metal():
    hub = cq.Workplane("XY").circle(7.5).extrude(12).faces(">Z").workplane().hole(10).val()
    assert codes(hub, "laser_cut_bend").get("NOT_SHEET") == "error"


def test_a_plate_is_not_a_lathe_part():
    plate = cq.Workplane().box(80, 50, 5).faces(">Z").workplane().rarray(60, 30, 2, 2).hole(2.5).val()
    assert codes(plate, "cnc_turning").get("NOT_TURNABLE") == "error"
    assert codes(server.TEMPLATES["standoff"].make().val(), "cnc_turning") == {}


def test_auto_sends_round_parts_to_the_lathe_and_tight_parts_to_the_mill(tmp_path):
    hub = server.build_part(HUB, name="hub", material="aluminium 6061", quantity=10, out_dir=str(tmp_path))
    assert hub["process"] == "cnc_turning" and "second" in " ".join(hub["estimate"]["cost_drivers"])
    link = server.build_part(LINK, name="link", material="aluminium 6061", quantity=4, tolerance_mm=0.02,
                             out_dir=str(tmp_path))
    assert link["process"] == "cnc_milling" and "laser_cut_bend" in link["why"]
    assert link["summary"].startswith("link: ready for cnc_milling")


def test_material_the_process_cannot_use_is_refused(tmp_path):
    hub = server.build_part(HUB, name="hub", material="aluminium", out_dir=str(tmp_path))
    r = server.estimate_cost(step_path=hub["files"]["step"], process="sls_mjf", material="ABS")
    assert "error" in r and "fdm" in r["fix"]


def test_missing_material_is_said_out_loud(tmp_path):
    r = server.build_part(HUB, name="hub", out_dir=str(tmp_path))
    assert r["estimate"]["material_source"] == "default (none given)"
    assert any("No material given" in w for w in r["estimate"]["warnings"])


def test_price_breaks_fall_with_quantity(tmp_path):
    hub = server.build_part(HUB, name="hub", material="aluminium", out_dir=str(tmp_path))
    e = server.estimate_cost(step_path=hub["files"]["step"], process="cnc_turning", material="aluminium",
                             quantity=500, country="IN")
    lows = [v[0] for _, v in sorted(e["unit_price_by_quantity"].items(), key=lambda kv: int(kv[0]))]
    assert lows == sorted(lows, reverse=True) and lows[-1] < lows[0] / 10


def test_plan_rows_always_have_the_same_keys(tmp_path):
    plan = server.plan_project([dict(name="ok", template="standoff", quantity=2),
                                dict(name="bad", code="raise SystemExit(1)", quantity=1)], "IN", out_dir=str(tmp_path))
    for row in plan["parts"]:
        assert {"process", "estimate", "check", "files", "summary"} <= set(row)
    assert plan["estimated_cost"]["warning"] and "bad" in plan["estimated_cost"]["warning"]


def test_material_caveats_travel_with_the_estimate(tmp_path):
    r = server.build_part(HUB, name="hub", material="PLA", process="fdm", out_dir=str(tmp_path))
    notes = " ".join(r["estimate"]["material_notes"])
    assert "55-60 C" in notes and "layers" in notes
    steel = server.build_part(HUB, name="hub2", material="mild steel", process="cnc_turning", out_dir=str(tmp_path))
    assert any("Rusts" in n for n in steel["estimate"]["material_notes"])


def test_loose_letter_islands_are_explained_for_laser():
    # cutting a ring (an "O") leaves its middle as a separate loose piece
    ring = cq.Workplane().circle(6).circle(3).extrude(4).translate((0, 0, -2))
    shape = cq.Workplane().box(60, 20, 1.5).cut(ring).val()
    assert len(shape.Solids()) == 2
    i = codes(shape, "laser_cut_bend")
    r = checker.check(shape, "laser_cut_bend")
    sc = next(x for x in r["issues"] if x["code"] == "SOLID_COUNT")
    assert "bridges" in sc["fix"] and i["SOLID_COUNT"] == "error"
