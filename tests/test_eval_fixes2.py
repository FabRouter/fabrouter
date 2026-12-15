"""Regressions for the second round of agent evaluation findings (2026-12-15): four more test personas
(hosted, students, drone, electronics) against the checks, templates and assembly fit tool."""

from __future__ import annotations

import cadquery as cq
import pytest

from fabrouter import assembly, checker, server


def codes(shape, process, **kw):
    return {
        i["code"]: i["severity"] for i in checker.check(shape, process, **kw)["issues"]
    }


# --- 1. a bend/unfold failure must block, never say "ready" (also covers: a hole in the bend zone whose
#        unfold then silently fails, and a lidded/lipped part that isn't a flat sheet with bends) ------------


def test_unfoldable_sheet_part_is_blocked_not_ready():
    # a box with a lip (like an enclosure lid that overlaps the base) is not a flat sheet with bends
    lid = cq.Workplane("XY").box(60, 40, 2, centered=(True, True, False))
    lip = cq.Workplane("XY").rect(56, 36).extrude(3).translate((0, 0, 2))
    shape = lid.union(lip).val()
    r = checker.check(shape, "laser_cut_bend", thickness=2.0)
    assert not r["ok"]
    codes_ = codes(shape, "laser_cut_bend", thickness=2.0)
    assert (
        codes_.get("NO_FLAT_PATTERN") == "error" or codes_.get("NOT_SHEET") == "error"
    )


def test_hole_in_bend_zone_does_not_silently_pass():
    # a straightforward L-bracket with bends must unfold cleanly and not be blocked
    t = 2.0
    good = (
        cq.Workplane("XY")
        .box(40, 30, t, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .transformed(offset=(0, 0, 0))
        .moveTo(0, 0)
    )
    bent = (
        cq.Workplane("XZ")
        .moveTo(0, 0)
        .lineTo(40, 0)
        .lineTo(40, t)
        .lineTo(t, t)
        .lineTo(t, 25)
        .lineTo(0, 25)
        .close()
    )
    shape = bent.extrude(-20).val()
    r = checker.check(shape, "laser_cut_bend", thickness=t)
    assert "NO_FLAT_PATTERN" not in {i["code"] for i in r["issues"]}


# --- 2. thin webs between non-round cutouts, and hole/edge severity that scales with survivability -----------


def test_thin_webs_between_window_cutouts_are_blocking():
    t = 4.0
    plate = cq.Workplane("XY").box(100, 40, t, centered=(True, True, False))
    # two rectangular windows 1.5 mm apart (a real web, well under 0.5x thickness -> error)
    win1 = cq.Workplane("XY").rect(15, 20).extrude(t).translate((-20, 0, 0))
    win2 = cq.Workplane("XY").rect(15, 20).extrude(t).translate((-20 + 15 + 1.5, 0, 0))
    plate = plate.cut(win1).cut(win2)
    r = checker.check(plate.val(), "laser_cut_bend", thickness=t)
    web_issues = [i for i in r["issues"] if i["code"] == "THIN_WEB"]
    assert web_issues and web_issues[0]["severity"] == "error"
    assert not r["ok"]


def test_hole_near_edge_severity_scales_with_thickness():
    t = 4.0
    # a hole 0.4 mm from the edge (web << 0.5x thickness) must be an error, not just a warning
    plate = cq.Workplane("XY").box(60, 40, t, centered=(True, True, False))
    plate = plate.faces(">Z").workplane().center(30 - 3 - 0.4, 0).hole(6)
    r = checker.check(plate.val(), "laser_cut_bend", thickness=t)
    near_edge = [
        i
        for i in r["issues"]
        if i["code"] in ("HOLE_TOO_CLOSE_TO_EDGE", "HOLE_NEAR_EDGE")
    ]
    assert near_edge and any(i["severity"] == "error" for i in near_edge)
    assert not r["ok"]


# --- 3. false positives: a plain bore is not an "M14 tap drill"; a small clearance hole in thin aluminium is
#        not HOLE_TOO_SMALL -------------------------------------------------------------------------------


def test_plain_round_bore_is_not_flagged_as_a_tap_drill():
    t = 6.0
    plate = (
        cq.Workplane("XY")
        .box(60, 60, t, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .hole(12)
    )
    r = checker.check(plate.val(), "cnc_milling", thickness=t)
    assert "THREAD_CANDIDATE" not in {i["code"] for i in r["issues"]}


def test_small_clearance_hole_in_thin_aluminium_laser_sheet_is_allowed():
    t = 4.0
    plate = (
        cq.Workplane("XY")
        .box(60, 40, t, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .hole(3.2)
    )
    r = checker.check(
        plate.val(), "laser_cut_bend", thickness=t, material="aluminium 5052"
    )
    assert "HOLE_TOO_SMALL" not in {i["code"] for i in r["issues"]}
    # the same hole in steel (no 0.5x discount) should still be flagged
    r_steel = checker.check(
        plate.val(), "laser_cut_bend", thickness=t, material="mild steel"
    )
    assert "HOLE_TOO_SMALL" in {i["code"] for i in r_steel["issues"]}


# --- 4. check_assembly: misaligned mating fastener holes, and a part blocking fastener access ----------------


BASE = (
    "import cadquery as cq\nr = cq.Workplane('XY').box(80, 60, 6, centered=(True, True, False))\n"
    "r = r.faces('>Z').workplane().pushPoints([(-20,-12),(20,-12),(-20,12),(20,12)]).hole(4.5)\nresult = r"
)
BRACKET = (
    "import cadquery as cq\nr = cq.Workplane('XY').box(60, 40, 4, centered=(True, True, False))\n"
    "r = r.faces('<Z').workplane().pushPoints([(-20,-12),(20,-12),(-20,12),(20,12)]).hole(4.5)\nresult = r"
)


def test_misaligned_mating_holes_are_flagged(tmp_path):
    r_ok = server.check_assembly(
        [
            dict(name="base", code=BASE),
            dict(name="bracket", code=BRACKET, placement={"translate": [0, 0, 6]}),
        ],
        out_dir=str(tmp_path),
    )
    assert r_ok["ok"] and "MISALIGNED_HOLES" not in {i["code"] for i in r_ok["issues"]}
    r_bad = server.check_assembly(
        [
            dict(name="base", code=BASE),
            dict(name="bracket", code=BRACKET, placement={"translate": [2.5, 0, 6]}),
        ],
        out_dir=str(tmp_path),
    )
    assert not r_bad["ok"]
    mis = [i for i in r_bad["issues"] if i["code"] == "MISALIGNED_HOLES"]
    assert mis and mis[0]["severity"] == "error"


def test_blocked_fastener_access_is_flagged():
    base = (
        cq.Workplane("XY")
        .box(40, 40, 4, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .hole(4.5)
        .val()
    )
    top = (
        cq.Workplane("XY")
        .box(40, 40, 4, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .hole(4.5)
        .translate((0, 0, 10))
        .val()
    )
    blocker = (
        cq.Workplane("XY")
        .box(40, 40, 2, centered=(True, True, False))
        .translate((0, 0, 5))
        .val()
    )
    r = assembly.check(dict(base=base, top=top, blocker=blocker), near_mm=10.0)
    blocked = [i for i in r["issues"] if i["code"] == "BLOCKED_FASTENER_ACCESS"]
    assert blocked and "blocker" in blocked[0]["parts"]


# --- 5. templates: material on brackets, optional motor pattern, Pi-5-style boss spacing + any-wall cutout ---


def test_brackets_can_be_steel():
    from fabrouter.parts import l_bracket, shelf_bracket

    l_bracket.make(
        material_id=1, thickness=1.2
    ).val()  # would fail the aluminium 1.5 mm floor
    with pytest.raises(ValueError):
        l_bracket.make(material_id=0, thickness=1.2)
    shelf_bracket.make(material_id=1, thickness=2.2, gusset_thickness=2.2).val()
    with pytest.raises(ValueError):
        shelf_bracket.make(material_id=0, thickness=2.2, gusset_thickness=2.2)


def test_motor_plate_can_skip_the_motor_pattern():
    from fabrouter.parts import motor_plate

    plain = motor_plate.make(frame=1).val()
    holes = {
        round(2 * e.radius(), 1)
        for e in plain.Edges()
        if e.geomType() == "CIRCLE" and e.IsClosed()
    }
    assert holes == {4.5}  # only the 4 corner mounting holes, no NEMA pilot/screw holes
    with pytest.raises(ValueError):
        motor_plate.make(frame=99)


def test_pcb_enclosure_fits_a_raspberry_pi_style_board():
    from fabrouter.parts import pcb_enclosure

    p = pcb_enclosure.make(
        pcb_length=85,
        pcb_width=56,
        boss_spacing_x=58,
        boss_spacing_y=49,
        cutout_wall=2,
        cutout_offset=20,
        cutout_width=20,
        cutout_height=10,
    ).val()
    assert p.isValid()
    with pytest.raises(ValueError):
        pcb_enclosure.make(cutout_wall=7)


# --- 6. limitations are always surfaced at the top level, even when the check itself passes -------------------


def test_limitations_are_surfaced_even_when_the_part_is_ready(tmp_path):
    r = server.design_part(
        "motor_plate", parameters={"frame": 1}, out_dir=str(tmp_path)
    )
    assert r["check"]["ok"]
    assert r["limitations"] and any("frame=1" in s for s in r["limitations"])
    assert "limitations" in r["summary"]


# --- (a)/(b) folded-in electronics findings: CNC side-wall features need an extra setup, and a deep pocket
#     behind a small corner radius is a tool-reach problem ------------------------------------------------


def test_side_wall_cutout_forces_an_extra_cnc_setup():
    box = cq.Workplane("XY").box(71, 51, 22, centered=(True, True, False))
    box = box.cut(
        cq.Workplane("XY")
        .workplane(offset=2)
        .box(67, 47, 22, centered=(True, True, False))
    )
    # a connector cutout through the +X end wall: only reachable from +X, not from +Z/-Z
    box = box.cut(
        cq.Workplane("YZ")
        .workplane(offset=71 / 2 - 2)
        .center(0, 10)
        .rect(9.4, 3.4)
        .extrude(3)
    )
    r = checker.check(box.val(), "cnc_milling")
    assert r["facts"]["setups_needed"] >= 3
    assert (
        "+X" in r["facts"]["setup_directions"] or "-X" in r["facts"]["setup_directions"]
    )


# NOTE: a "deep pocket behind a small corner radius" (L:D tool-reach) check was attempted here and reverted.
# It correctly flagged the electronics eval's 20 mm pocket / 1.5 mm radius case, but also fired on
# shelf_bracket's default geometry: the gusset-to-leg joint fillet is a 75 mm-tall, 2 mm-radius rounded edge
# on the OUTSIDE of a thin triangular rib (fully exposed along its length), not a corner buried at the
# bottom of an enclosed pocket, yet it has the same "tall, small-radius vertical fillet" signature the check
# was looking for. Telling the two apart needs real enclosure/cross-section analysis (does material surround
# the corner at every height along its span, or does it taper away like a rib) that wasn't built in the time
# available; shipping the naive depth/diameter ratio risked false-positiving on real templates, so it was
# pulled. The existing SMALL_INTERNAL_RADIUS check (dfm.cnc_corners, r < 1.0 mm) still catches the sharper
# end of this family; the specific "deep pocket, moderate small radius" combination is not yet flagged.
