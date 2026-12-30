"""Regressions for what the 2026-12-14 agent evaluation found: four test agents served real requests and these
were the wrong answers they got."""
import cadquery as cq
import pytest

from fabrouter import checker, dfm, server
from fabrouter.parts import shelf_bracket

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


def test_tubes_and_thick_plate_are_not_laser_sheet(tmp_path):
    tube = cq.Workplane().rect(20, 20).rect(16, 16).extrude(200).val()
    assert codes(tube, "laser_cut_bend").get("CLOSED_SECTION") == "error"
    assert "SHEET_THICK" not in codes(cq.Workplane().box(100, 60, 8).val(), "laser_cut_bend")
    assert "SHEET_THICK" not in codes(cq.Workplane().box(100, 60, 8.0000001).val(), "laser_cut_bend")
    assert codes(cq.Workplane().box(100, 60, 12).val(), "laser_cut_bend").get("SHEET_THICK") == "warning"
    assert "error" in codes(cq.Workplane().box(400, 300, 25).val(), "laser_cut_bend").values()
    for t in ("sheet_flange_plate", "motor_plate"):
        assert codes(server.TEMPLATES[t].make().val(), "laser_cut_bend") == {}
    plate = ("import cadquery as cq\nresult = cq.Workplane().box(100, 60, 12).faces('>Z').workplane()"
             ".rarray(70, 30, 2, 2).hole(6)")
    r = server.build_part(plate, name="thick", material="aluminium", out_dir=str(tmp_path))
    assert r["process"] != "laser_cut_bend"


def test_impossible_material_is_refused_when_building(tmp_path):
    r = server.build_part(HUB, name="hub", material="ABS", process="sls_mjf", out_dir=str(tmp_path))
    assert "error" in r and "fdm" in r["fix"]
    plan = server.plan_project([dict(name="x", template="standoff", material="PLA", process="cnc_turning")], "IN",
                               out_dir=str(tmp_path))
    assert plan["parts"][0]["status"] == "error" and "not made by" in plan["parts"][0]["error"]


def test_design_part_uses_the_quantity_asked_for(tmp_path):
    r = server.design_part("l_bracket", quantity=2, country="IN", out_dir=str(tmp_path))
    assert r["quantity"] == 2 and r["meta"]["qty"] == 2 and r["estimate"]["quantity"] == 2
    assert r["summary"].startswith("l_bracket: ready for cnc_milling") and r["process"] == "cnc_milling"


def test_new_templates_pass_their_own_process():
    for t in ("shelf_bracket", "d_shaft_knob"):
        m = server.TEMPLATES[t]
        r = checker.check(m.make().val(), m.META["process"], m.META["tolerance_mm"])
        assert r["ok"] and not [i for i in r["issues"] if i["severity"] == "warning"], (t, r["issues"])


def test_request_quotes_asks_local_shops_first(tmp_path):
    r = server.request_quotes([dict(name="plate", template="motor_plate", quantity=50),
                               dict(name="spacer", template="standoff", quantity=500)],
                              "IN", city="Mumbai", out_dir=str(tmp_path))
    assert r["makers"][0]["city"] == "Mumbai" and r["makers"][0]["parts"] == ["plate"]
    assert r["no_local_maker_for"] == ["cnc_turning"] and "No shop in Mumbai" in r["summary"]


def test_a_part_cut_away_to_nothing_is_blocked_not_a_crash(tmp_path):
    plan = server.plan_project([dict(template="d_shaft_knob"),
                                dict(template="sheet_flange_plate", parameters={"hole_dia": 287.0})], "IN",
                               out_dir=str(tmp_path))
    rows = plan["parts"]
    assert rows[0]["status"] == "ok"
    assert rows[1]["status"] == "blocked" and "drawing_pdf" not in rows[1]["files"]
    assert any(i["code"] == "NO_SOLID" for i in rows[1]["check"]["issues"])


def test_a_face_the_kernel_cannot_grow_back_is_not_too_narrow():
    """The CAD kernel fails to grow some shrunk outlines back; that read as "all of this face is too narrow"."""
    bracket = shelf_bracket.make(**shelf_bracket.DEFAULTS)
    for t in (1.5, 2, 3):
        assert dfm.narrow_features(bracket.val(), t) == [], t
    # still found: a 2 mm wide tab on 4 mm sheet
    tab = cq.Workplane().rect(60, 40).extrude(4).union(cq.Workplane().center(40, 0).rect(30, 2).extrude(4))
    assert "FEATURE_TOO_NARROW" in {i["code"] for i in dfm.narrow_features(tab.val(), 4)}
