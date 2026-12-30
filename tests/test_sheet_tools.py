"""Bent custom sheet parts through the tools: checked as sheet, unfolded to a flat DXF with bend lines."""
import cadquery as cq

from fabrouter import checker, server
from test_sheet import rounded_l_bracket, u_bracket


def _step(shape, path):
    cq.exporters.export(shape, str(path))
    return str(path)


def test_holes_touching_the_flange_edge_are_flagged():
    # a hole that touches the edge is stored with its wall in pieces, and used to pass
    r = checker.check(u_bracket(60, 30, 40, 2.0, 2.0, holes=True, gap=0).val(), "laser_cut_bend")
    assert not r["ok"] and "HOLE_NEAR_EDGE" in {i["code"] for i in r["issues"] if i["severity"] == "error"}


def test_custom_u_bracket_gets_a_flat_dxf_with_bend_lines(tmp_path):
    u = u_bracket(60, 30, 40, 2.0, 2.0, holes=True)
    shape = u.val() if hasattr(u, "val") else u
    assert checker.check(shape, "laser_cut_bend")["ok"]
    r = server.plan_project([dict(name="u", step_path=_step(shape, tmp_path / "u.step"), process="laser_cut_bend",
                                  material="mild steel", quantity=10)], "IN", out_dir=str(tmp_path / "o"))
    row = r["parts"][0]
    assert row["status"] == "ok" and row["files"]["flat_dxf"].endswith("_flat.dxf")
    fp = row["check"]["facts"]["flat_pattern"]
    assert fp["unfolded"] and fp["bends"] == 2
    text = open(row["files"]["flat_dxf"]).read()
    assert "BEND" in text  # bend lines on their own layer


def test_hole_too_close_to_a_bend_is_reported():
    shape = rounded_l_bracket(30.0, 25.0, 30.0, 2.0, 90.0, 2.0, hole2=(2.5, 3.0))
    shape = shape.val() if hasattr(shape, "val") else shape
    codes = {i["code"] for i in checker.check(shape, "laser_cut_bend")["issues"]}
    assert "HOLE_NEAR_BEND" in codes


def _narrow(shape):
    return [i for i in checker.check(shape, "laser_cut_bend")["issues"] if i["code"] == "FEATURE_TOO_NARROW"]


def test_slot_narrower_than_the_sheet_is_flagged_once():
    t = 1.5
    plate = (cq.Workplane().box(100, 60, t).faces(">Z").workplane().center(-20, 0).slot2D(20, 0.8, 0).cutThruAll()
             .center(40, 0).rect(10, 10).cutThruAll()).val()
    found = _narrow(plate)
    assert len(found) == 1 and found[0]["location_mm"][:2] == [-20.0, 0.0]


def test_thin_tab_on_the_outline_is_flagged():
    comb = cq.Workplane().rect(60, 20).extrude(1.5).union(cq.Workplane().center(0, 15).rect(1.0, 10).extrude(1.5))
    assert len(_narrow(comb.val())) == 1


def test_slots_at_least_one_thickness_wide_pass():
    plate = cq.Workplane().box(100, 60, 1.5).faces(">Z").workplane().slot2D(20, 3, 0).cutThruAll().val()
    assert _narrow(plate) == []
    for name in ("sheet_flange_plate", "motor_plate"):
        assert _narrow(server.TEMPLATES[name].make().val()) == []
