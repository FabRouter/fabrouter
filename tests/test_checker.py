import cadquery as cq
from fabrouter.checker import check
from fabrouter.parts import l_bracket, sheet_flange_plate, enclosure


def codes(r):
    return {i["code"] for i in r["issues"]}


def test_reference_parts_pass():
    assert check(l_bracket.make().val(), "cnc_milling", 0.1)["ok"]
    assert check(sheet_flange_plate.make().val(), "laser_cut_bend", 0.2, thickness=2)["ok"]
    assert check(enclosure.make().val(), "sls_mjf", expects_hollow=True)["ok"]


def test_solid_block_flagged():
    block = cq.Workplane().box(80, 60, 30).val()   # "enclosure" whose shell failed
    r = check(block, "sls_mjf", expects_hollow=True)
    assert not r["ok"] and "SOLID_BLOCK" in codes(r)


def test_small_hole_warned():
    plate = cq.Workplane().box(40, 40, 3).faces(">Z").workplane().hole(0.8).val()
    assert "HOLE_TOO_SMALL" in codes(check(plate, "cnc_milling"))


def test_units_warned():
    tiny = cq.Workplane().box(1, 0.5, 0.2).val()     # metres/inches mistake
    assert "UNITS" in codes(check(tiny, "cnc_milling"))


def test_too_big():
    big = cq.Workplane().box(500, 500, 500).val()
    assert "TOO_BIG" in codes(check(big, "sls_mjf"))


def test_tight_tolerance():
    assert "TOLERANCE_TIGHT" in codes(check(l_bracket.make().val(), "sls_mjf", 0.05))


def test_bend_arcs_not_counted_as_holes():
    r = check(sheet_flange_plate.make().val(), "laser_cut_bend", thickness=2)
    assert r["facts"]["circle_diameters_mm"] == [4.5]


def test_template_rules_enforced():
    import pytest
    with pytest.raises(ValueError):
        sheet_flange_plate.make(bend_radius=1.0)
    with pytest.raises(ValueError):
        l_bracket.make(thickness=1.0)


def test_new_templates_pass_and_enforce_rules():
    import pytest
    from fabrouter.parts import motor_plate, pcb_enclosure, standoff
    assert check(motor_plate.make().val(), "laser_cut_bend", 0.2, thickness=3)["ok"]
    assert check(motor_plate.make(frame=23, width=80, height=80).val(), "laser_cut_bend", thickness=3)["ok"]
    assert check(standoff.make().val(), "cnc_turning", 0.1)["ok"]
    assert check(pcb_enclosure.make().val(), "fdm", 0.3, expects_hollow=True)["ok"]
    for bad in (lambda: motor_plate.make(frame=14), lambda: motor_plate.make(width=30),
                lambda: standoff.make(outer_dia=4, inner_dia=3.4), lambda: standoff.make(length=100),
                lambda: pcb_enclosure.make(wall=0.8), lambda: pcb_enclosure.make(cutout_width=80)):
        with pytest.raises(ValueError):
            bad()
