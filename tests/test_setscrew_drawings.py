"""Regressions for agent-eval round 3 (proof/agent_eval/r3/FINDINGS.md sections B and C):
1. a radial set-screw hole must actually break into the bore/shaft hole it is aimed at;
2. rectangular through-cutouts (connector windows) must be dimensioned on the drawing;
3. deep, narrow milled pockets (tool reach/chatter) are flagged;
4. a tight FLATNESS callout needs grinding/lapping, not just milling/turning."""

import cadquery as cq
import pypdf

from fabrouter import callouts, checker, dfm, server
from fabrouter.drawing import DrawingInfo, find_cutouts, make_pdf


def _pdf_text(path) -> str:
    return "\n".join(pg.extract_text() for pg in pypdf.PdfReader(str(path)).pages)


def _hub(
    depth: float,
    offset_y: float = 0.0,
    knob_dia=20.0,
    shaft_dia=6.0,
    height=14.0,
    tap_drill=2.5,
):
    """A knob/hub with a through shaft bore (Z) and one radial tapped hole (X), drilled inward from the
    outer surface by `depth`, offset `offset_y` from the bore axis: the realistic set-screw-onto-shaft
    geometry the round-3 eval asked for (see d_shaft_knob.py / standoff.py for the same style of part)."""
    body = cq.Workplane("XY").circle(knob_dia / 2).extrude(height)
    body = body.cut(cq.Workplane("XY").circle(shaft_dia / 2).extrude(height))
    hole = (
        cq.Workplane("YZ", origin=(knob_dia / 2, 0, height / 2))
        .center(offset_y, 0)
        .circle(tap_drill / 2)
        .extrude(-depth)
    )
    return body.cut(hole).val()


def _codes(shape, process, co):
    return {i["code"]: i for i in checker.check(shape, process, callouts=co)["issues"]}


# ---- 1. set-screw must break into the bore it is aimed at --------------------------------------------


def test_setscrew_that_breaks_into_the_bore_is_clean():
    co, _ = callouts.normalize([{"hole_dia": 2.5, "thread": "M3"}])
    issues = _codes(_hub(depth=8.0), "cnc_milling", co)
    assert (
        "SETSCREW_MISSES_BORE" not in issues and "SETSCREW_SHORT_OF_BORE" not in issues
    )


def test_setscrew_too_shallow_to_reach_the_bore_is_flagged():
    co, _ = callouts.normalize([{"hole_dia": 2.5, "thread": "M3"}])
    issues = _codes(_hub(depth=2.0), "cnc_milling", co)
    assert issues["SETSCREW_SHORT_OF_BORE"]["severity"] == "error"
    assert issues["SETSCREW_SHORT_OF_BORE"]["location_mm"]


def test_setscrew_off_the_bore_axis_can_never_reach_it():
    co, _ = callouts.normalize([{"hole_dia": 2.5, "thread": "M3"}])
    issues = _codes(_hub(depth=8.0, offset_y=4.0), "cnc_milling", co)
    assert issues["SETSCREW_MISSES_BORE"]["severity"] == "error"


def test_ordinary_tapped_hole_with_no_bore_is_not_flagged():
    """A tapped hole with no wider cross-axis hole anywhere nearby (an everyday bracket hole, not a
    set-screw into a shaft) must not trip the bore-reach check at all."""
    plate = (
        cq.Workplane()
        .box(40, 30, 5)
        .faces(">Z")
        .workplane()
        .pushPoints([(10, 0)])
        .hole(2.5)
        .val()
    )
    co, _ = callouts.normalize([{"hole_dia": 2.5, "thread": "M3"}])
    issues = _codes(plate, "cnc_milling", co)
    assert (
        "SETSCREW_MISSES_BORE" not in issues and "SETSCREW_SHORT_OF_BORE" not in issues
    )


def test_setscrew_reach_is_clean_on_the_shipped_templates():
    for name in sorted(server.TEMPLATES):
        m = server.TEMPLATES[name]
        r = checker.check(
            m.make().val(), m.META["process"], callouts=m.META.get("callouts")
        )
        codes = {i["code"] for i in r["issues"]}
        assert not {"SETSCREW_MISSES_BORE", "SETSCREW_SHORT_OF_BORE"} & codes, name


# ---- 2. rectangular through-cutouts must be dimensioned on the drawing -------------------------------


def _box_with_connector_cutout() -> cq.Shape:
    """A hollow-walled box (not a solid block: a through-cutout needs a wall with air on both sides, or
    it is just a blind pocket) with a 6 x 10 mm window cut through one wall."""
    length, width, height, wall = 60, 40, 20, 3
    outer = cq.Workplane("XY").box(length, width, height, centered=(True, True, False))
    inner = (
        cq.Workplane("XY")
        .box(
            length - 2 * wall,
            width - 2 * wall,
            height - 2 * wall,
            centered=(True, True, False),
        )
        .translate((0, 0, wall))
    )
    shell = outer.cut(inner)
    cutout = (
        cq.Workplane("YZ", origin=(length / 2, 0, height / 2))
        .rect(10, 6)
        .extrude(-2 * wall)
    )
    return shell.cut(cutout).val()


def test_find_cutouts_sees_a_through_window_find_holes_and_find_slots_cannot():
    from fabrouter.drawing import find_holes, find_slots

    shape = _box_with_connector_cutout()
    assert find_holes(shape) == [] and find_slots(shape) == []
    (ct,) = find_cutouts(shape)
    assert {ct.width, ct.height} == {6.0, 10.0}


def test_cutout_table_is_drawn_and_dimensioned(tmp_path):
    shape = _box_with_connector_cutout()
    s = make_pdf(shape, str(tmp_path / "p.pdf"), DrawingInfo("p"))
    assert s["cutouts"] == 1
    text = _pdf_text(tmp_path / "p.pdf")
    assert "CUTOUT TABLE" in text and "6 x 10" in text


def test_pcb_enclosure_connector_cutout_is_dimensioned_not_the_open_top(tmp_path):
    """Guards find_cutouts against the open-top/open-box false positive: an open-top enclosure's own
    opening (seen while building this fix) must not read as a giant rectangular cutout."""
    m = server.TEMPLATES["pcb_enclosure"]
    shape = m.make().val()
    cts = find_cutouts(shape)
    assert len(cts) == 1
    assert {cts[0].width, cts[0].height} == {
        m.DEFAULTS["cutout_width"],
        m.DEFAULTS["cutout_height"],
    }
    s = make_pdf(shape, str(tmp_path / "p.pdf"), DrawingInfo("pcb_enclosure"))
    assert s["cutouts"] == 1
    text = _pdf_text(tmp_path / "p.pdf")
    assert "CUTOUT TABLE" in text


def test_templates_without_cutouts_render_no_cutout_table(tmp_path):
    for name in (
        "motor_plate",
        "shelf_bracket",
        "l_bracket",
        "enclosure",
        "d_shaft_knob",
    ):
        m = server.TEMPLATES[name]
        s = make_pdf(m.make().val(), str(tmp_path / f"{name}.pdf"), DrawingInfo(name))
        assert s["cutouts"] == 0, name
        assert "CUTOUT TABLE" not in _pdf_text(tmp_path / f"{name}.pdf")


# ---- 3. deep, narrow milled pockets (tool reach/chatter) -----------------------------------------------


def _block_with_pocket(depth: float, width: float) -> cq.Shape:
    block = cq.Workplane("XY").box(40, 40, 30, centered=(True, True, False))
    pocket = cq.Workplane("XY").workplane(offset=30).rect(width, width).extrude(-depth)
    return block.cut(pocket).val()


def test_deep_narrow_pocket_is_flagged():
    (issue,) = dfm.deep_narrow_pockets(_block_with_pocket(depth=28.0, width=6.0))
    assert issue["code"] == "DEEP_POCKET" and issue["severity"] == "warning"
    assert issue["location_mm"]


def test_shallow_or_wide_pocket_is_not_flagged():
    assert dfm.deep_narrow_pockets(_block_with_pocket(depth=10.0, width=20.0)) == []
    assert dfm.deep_narrow_pockets(_block_with_pocket(depth=8.0, width=6.0)) == []


def test_deep_pocket_check_runs_inside_the_full_checker():
    r = checker.check(_block_with_pocket(depth=28.0, width=6.0), "cnc_milling")
    assert "DEEP_POCKET" in {i["code"] for i in r["issues"]}


def test_deep_narrow_pockets_clean_on_the_shipped_templates():
    for name in sorted(server.TEMPLATES):
        m = server.TEMPLATES[name]
        if m.META["process"] != "cnc_milling":
            continue
        assert dfm.deep_narrow_pockets(m.make().val()) == [], name


# ---- 4. a tight FLATNESS callout needs grinding/lapping -----------------------------------------------


PLATE = cq.Workplane().box(80, 50, 5).val()


def test_tight_flatness_callout_needs_grinding():
    co, _ = callouts.normalize([{"feature": "flatness", "tolerance_mm": 0.02}])
    issues = _codes(PLATE, "cnc_milling", co)
    assert issues["FLATNESS_NEEDS_GRINDING"]["severity"] == "warning"


def test_loose_flatness_callout_is_not_flagged():
    co, _ = callouts.normalize([{"feature": "flatness", "tolerance_mm": 0.08}])
    issues = _codes(PLATE, "cnc_milling", co)
    assert "FLATNESS_NEEDS_GRINDING" not in issues


def test_non_flatness_feature_tolerance_is_unaffected():
    co, _ = callouts.normalize([{"feature": "pocket depth 1.0", "tolerance_mm": 0.02}])
    issues = _codes(PLATE, "cnc_milling", co)
    assert "FLATNESS_NEEDS_GRINDING" not in issues
    assert "FEATURE_TOLERANCE_TIGHT" in issues
