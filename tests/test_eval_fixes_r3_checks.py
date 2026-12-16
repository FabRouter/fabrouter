"""Regressions for what the 2026-12-15 agent evaluation (round 3) found: drone, electronics and hosted
personas against check_assembly, dfm setup counting, the pcb_enclosure template, find_makers/request_quotes
and the callouts checks. Reports: proof/agent_eval/r3/{hosted,students,drone,electronics}/REPORT.md,
FINDINGS.md."""

from __future__ import annotations

import cadquery as cq
import pytest

from fabrouter import callouts, checker, server

# --- A2/A3: check_assembly only pairs holes whose footprints actually overlap across the contact face, and
#     the summary reports misaligned hole pairs separately from collisions (drone N1/N2, a1.json/a1b.json) --


def test_centre_bore_next_to_a_correct_bolt_pattern_is_not_misaligned(tmp_path):
    # mount: a motor plate with 2 arm-attachment holes (+-21, 0) and an 8 mm centre bore, same geometry the
    # eval used (req1/motor_mount_2806.step); arm: only the 2 matching 3.4 mm holes, no centre feature near
    # the bore at all. The bore (Ø8) and the nearest arm hole (Ø3.4, 21 mm away) do not overlap -- they are
    # unrelated features, not a misaligned pair.
    mount = (
        "import cadquery as cq\n"
        "r = cq.Workplane('XY').box(55, 28, 4, centered=(True, True, False))\n"
        "r = r.faces('>Z').workplane().pushPoints([(-21, 0), (21, 0)]).hole(3.4)\n"
        "r = r.faces('>Z').workplane().hole(8)\nresult = r"
    )
    arm = (
        "import cadquery as cq\n"
        "r = cq.Workplane('XY').box(200, 25, 3, centered=(True, True, False))\n"
        "r = r.faces('>Z').workplane().pushPoints([(-21, 0), (21, 0)]).hole(3.4)\nresult = r"
    )
    r = server.check_assembly(
        [
            dict(name="mount", code=mount, placement={"translate": [0, 0, 3]}),
            dict(name="arm", code=arm),
        ],
        out_dir=str(tmp_path),
    )
    assert r["ok"]
    assert "MISALIGNED_HOLES" not in {i["code"] for i in r["issues"]}
    assert r["summary"].startswith("2 parts: fit together")


def test_assembly_summary_reports_misaligned_holes_separately_from_collisions(tmp_path):
    base = (
        "import cadquery as cq\nr = cq.Workplane('XY').box(80, 60, 6, centered=(True, True, False))\n"
        "r = r.faces('>Z').workplane().pushPoints([(-20,-12),(20,-12),(-20,12),(20,12)]).hole(4.5)\nresult = r"
    )
    bracket = (
        "import cadquery as cq\nr = cq.Workplane('XY').box(60, 40, 4, centered=(True, True, False))\n"
        "r = r.faces('<Z').workplane().pushPoints([(-20,-12),(20,-12),(-20,12),(20,12)]).hole(4.5)\nresult = r"
    )
    r = server.check_assembly(
        [
            dict(name="base", code=base),
            dict(name="bracket", code=bracket, placement={"translate": [2.5, 0, 6]}),
        ],
        out_dir=str(tmp_path),
    )
    assert not r["ok"]
    mis = [i for i in r["issues"] if i["code"] == "MISALIGNED_HOLES"]
    assert len(mis) == 4
    assert "COLLISION" not in {i["code"] for i in r["issues"]}
    assert (
        "misaligned hole pair(s)" in r["summary"] and "collision(s)" not in r["summary"]
    )


# --- A6: a flat plate's raw, unmachined underside is not a real second CNC setup (drone P7, r1.json) --------


def test_setups_collapse_for_a_thin_plate_with_tapped_and_through_holes():
    r = (
        cq.Workplane("XY")
        .box(55, 28, 4, centered=(True, True, False))
        .edges("|Z")
        .fillet(4)
    )
    r = (
        r.faces(">Z")
        .workplane()
        .pushPoints([(-9.5, -8), (9.5, -8), (-9.5, 8), (9.5, 8)])
        .hole(2.5)
    )
    r = r.faces(">Z").workplane().pushPoints([(-21, 0), (21, 0)]).hole(3.4)
    r = r.faces(">Z").workplane().hole(8)
    result = checker.check(r.val(), "cnc_milling")
    assert result["facts"]["setups_needed"] == 1
    assert result["facts"]["setup_directions"] in (["+Z"], ["-Z"])
    # a part with a real feature off a second axis must still need its own setup
    boxed = cq.Workplane("XY").box(55, 28, 20, centered=(True, True, False))
    boxed = boxed.faces(">Z").workplane().hole(8)
    boxed = boxed.faces(">X").workplane().center(0, 0).hole(4)
    r2 = checker.check(boxed.val(), "cnc_milling")
    assert r2["facts"]["setups_needed"] >= 2


# --- A7: pcb_enclosure boss pattern can be offset from the board centre, for a Raspberry Pi 4/5 whose holes
#     are not centred on the board (hosted P1) -----------------------------------------------------------


def test_pcb_enclosure_boss_offset_matches_a_raspberry_pi_hole_pattern():
    from fabrouter.drawing import find_holes
    from fabrouter.parts import pcb_enclosure

    shape = pcb_enclosure.make(
        pcb_length=85,
        pcb_width=56,
        boss_spacing_x=58,
        boss_spacing_y=49,
        boss_offset_x=-10,
        boss_offset_y=0,
        pilot_dia=2.1,
    ).val()
    assert shape.isValid()
    pilots = [h for h in find_holes(shape) if abs(h.diameter - 2.1) < 0.1]
    xs = sorted({round(h.center[0], 1) for h in pilots})
    ys = sorted({round(h.center[1], 1) for h in pilots})
    assert xs == [
        -39.0,
        19.0,
    ]  # board corner holes (3.5, 3.5)/(61.5, 52.5) relative to the 42.5 mm centre
    assert ys == [-24.5, 24.5]
    # old centred calls (no offset) are unaffected
    old = pcb_enclosure.make(
        pcb_length=85, pcb_width=56, boss_spacing_x=58, boss_spacing_y=49
    ).val()
    assert old.isValid()


def test_pcb_enclosure_rejects_an_offset_that_pushes_bosses_outside_the_cavity():
    from fabrouter.parts import pcb_enclosure

    with pytest.raises(ValueError):
        pcb_enclosure.make(boss_spacing_x=58, boss_spacing_y=49, boss_offset_x=50)


# --- A10: cross_border must come from a real country mismatch, not from a missing "country" field on a
#     maker whose ships_to already says who it reaches (electronics N5) -----------------------------------


def test_us_buyer_does_not_see_worldwide_or_us_makers_flagged_cross_border():
    r = server.find_makers("cnc_milling", "US")
    by_name = {m["name"]: m for m in r["makers"]}
    assert by_name["Xometry"]["cross_border"] is False
    assert by_name["Protolabs Network (Hubs)"]["cross_border"] is False
    # a maker genuinely based elsewhere is still flagged for a US buyer
    assert by_name["JLC3DP / JLCCNC"]["cross_border"] is True
    r2 = server.find_makers("laser_cut_bend", "US")
    by_name2 = {m["name"]: m for m in r2["makers"]}
    assert by_name2["SendCutSend"]["cross_border"] is False
    assert by_name2["OSH Cut"]["cross_border"] is False


def test_in_buyer_still_sees_the_us_marketplaces_flagged_cross_border():
    r = server.find_makers("cnc_milling", "IN")
    by_name = {m["name"]: m for m in r["makers"]}
    assert by_name["Xometry"]["cross_border"] is True
    assert by_name["Protolabs Network (Hubs)"]["cross_border"] is True
    assert by_name["iMake"]["cross_border"] is False


# --- C: missed checks in callouts.py --------------------------------------------------------------------


def test_shallow_tapped_hole_is_flagged_by_material_ratio():
    # M3 through a 1 mm aluminium plate: 1 mm of engagement, 0.33xD, far under the ~1.5xD aluminium needs
    plate = (
        cq.Workplane()
        .box(20, 20, 1)
        .faces(">Z")
        .workplane()
        .pushPoints([(0, 0)])
        .hole(2.5)
        .val()
    )
    co, err = callouts.normalize([{"hole_dia": 2.5, "thread": "M3"}])
    assert err is None
    r = checker.check(plate, "cnc_milling", callouts=co, material="aluminium 6061")
    shallow = [i for i in r["issues"] if i["code"] == "THREAD_SHALLOW"]
    assert shallow and shallow[0]["severity"] == "warning"
    # the same thread with enough engagement (a thick steel boss) is not flagged
    thick = (
        cq.Workplane()
        .box(20, 20, 6)
        .faces(">Z")
        .workplane()
        .pushPoints([(0, 0)])
        .hole(2.5)
        .val()
    )
    co2, _ = callouts.normalize([{"hole_dia": 2.5, "thread": "M3"}])
    r2 = checker.check(thick, "cnc_milling", callouts=co2, material="mild steel")
    assert "THREAD_SHALLOW" not in {i["code"] for i in r2["issues"]}


def test_clearance_sized_hole_with_a_thread_callout_is_not_treated_as_tapped():
    # "M4" called out on a Ø4.5 hole (at/above the M4 screw's own 4 mm diameter): a clearance hole, not a tap
    plate = (
        cq.Workplane()
        .box(80, 50, 3)
        .faces(">Z")
        .workplane()
        .pushPoints([(0, 0)])
        .hole(4.5)
        .val()
    )
    co, err = callouts.normalize([{"hole_dia": 4.5, "thread": "M4"}])
    assert err is None
    assert callouts.is_clearance(co[0])
    assert callouts.spec_for(4.5, co) == "M4 CLEARANCE"
    r = checker.check(plate, "cnc_milling", callouts=co, material="mild steel")
    codes = {i["code"] for i in r["issues"]}
    assert "THREAD_DRILL_MISMATCH" not in codes and "THREAD_SHALLOW" not in codes
    assert r["facts"].get("callout_ops", {}).get("taps", 0) == 0
    # a genuinely mis-drilled tap (too loose for the tap drill, but still well under nominal) is still flagged
    loose = (
        cq.Workplane()
        .box(80, 50, 3)
        .faces(">Z")
        .workplane()
        .pushPoints([(0, 0)])
        .hole(3.6)
        .val()
    )
    co2, _ = callouts.normalize([{"hole_dia": 3.6, "thread": "M4"}])
    r2 = checker.check(loose, "cnc_milling", callouts=co2, material="mild steel")
    assert "THREAD_DRILL_MISMATCH" in {i["code"] for i in r2["issues"]}


def test_insert_callout_checks_hole_against_install_diameter():
    plate = (
        cq.Workplane()
        .box(30, 30, 5)
        .faces(">Z")
        .workplane()
        .pushPoints([(0, 0)])
        .hole(4.0)
        .val()
    )
    co, err = callouts.normalize([{"hole_dia": 4.0, "insert": "M3"}])
    assert err is None
    assert callouts.spec_for(4.0, co) == "M3 INSERT"
    r = checker.check(plate, "fdm", callouts=co)
    assert "INSERT_HOLE_MISMATCH" not in {i["code"] for i in r["issues"]}
    small = (
        cq.Workplane()
        .box(30, 30, 5)
        .faces(">Z")
        .workplane()
        .pushPoints([(0, 0)])
        .hole(3.2)
        .val()
    )
    co2, _ = callouts.normalize(
        [{"hole_dia": 3.2, "insert": "M3"}]
    )  # M3 insert wants about Ø4.0
    r2 = checker.check(small, "fdm", callouts=co2)
    mism = [i for i in r2["issues"] if i["code"] == "INSERT_HOLE_MISMATCH"]
    assert mism and mism[0]["severity"] == "warning"



def test_design_part_with_a_hole_that_eats_the_plate_is_blocked_not_a_crash(tmp_path):
    r = server.design_part(template="sheet_flange_plate", parameters={"hole_dia": 287.0}, out_dir=str(tmp_path))
    assert "drawing_pdf" not in r["files"]
    assert any(i["code"] == "NO_SOLID" for i in r["check"]["issues"])
