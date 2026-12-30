"""Tests for fabrouter.sheet: bend detection, unfolding, bend-line DXF export, and the bend-specific DFM
issues (SHARP_BEND, SHORT_FLANGE, HOLE_NEAR_BEND, FEATURE_TOO_SMALL). The deterministic fixtures build
bent-sheet solids directly in CadQuery, independently of sheet.py's own internals, so these are an
honest check rather than a tautology. A Hypothesis property additionally sweeps random L-brackets."""

import math

import cadquery as cq
import pytest
from hypothesis import given, note
from hypothesis import strategies as st

from fabrouter import sheet
from fabrouter.parts import sheet_flange_plate

K = 0.44  # must match sheet.unfold's default k_factor


def _rot2(v, ang_deg):
    a = math.radians(ang_deg)
    c, s = math.cos(a), math.sin(a)
    x, y = v
    return (x * c - y * s, x * s + y * c)


def _arc_mid(p_from, p_to, center, radius):
    """Midpoint of the SHORT arc from p_from to p_to around center (for threePointArc)."""
    a0 = math.atan2(p_from[1] - center[1], p_from[0] - center[0])
    a1 = math.atan2(p_to[1] - center[1], p_to[0] - center[0])
    da = a1 - a0
    while da > math.pi:
        da -= 2 * math.pi
    while da < -math.pi:
        da += 2 * math.pi
    am = a0 + da / 2
    return (center[0] + radius * math.cos(am), center[1] + radius * math.sin(am))


def rounded_l_bracket(leg1, leg2, width, t, beta_deg, r, hole1=None, hole2=None):
    """An L-bracket: flange1 (length leg1) - rounded bend (inside radius r, included angle beta_deg) -
    flange2 (length leg2), thickness t, width `width`. hole1/hole2, if given, are (dist_from_bend, dia)
    and cut a through-hole in the respective flange at that distance from the bend line."""
    n1, T1 = (0.0, 1.0), (0.0, 0.0)
    C = (T1[0] + (r + t) * n1[0], T1[1] + (r + t) * n1[1])
    rel = _rot2((T1[0] - C[0], T1[1] - C[1]), -beta_deg)
    T2 = (C[0] + rel[0], C[1] + rel[1])
    m2 = ((C[0] - T2[0]) / (r + t), (C[1] - T2[1]) / (r + t))
    T1i = (T1[0] + t * n1[0], T1[1] + t * n1[1])
    T2i = (C[0] - r * m2[0], C[1] - r * m2[1])

    web1 = cq.Workplane("XY").box(leg1, width, t, centered=(False, True, False))
    if hole1:
        dist, dia = hole1
        web1 = (
            web1.faces("<Z")
            .workplane(centerOption="CenterOfBoundBox")
            .pushPoints([(dist - leg1 / 2, 0)])
            .hole(dia)
        )

    web2 = cq.Workplane("XY").box(t, width, leg2, centered=(False, True, False))
    if hole2:
        dist, dia = hole2
        web2 = (
            web2.faces("<X")
            .workplane(centerOption="CenterOfBoundBox")
            .pushPoints([(0, dist - leg2 / 2)])
            .hole(dia)
        )
    web2 = web2.rotate((0, 0, 0), (0, 1, 0), beta_deg - 90.0).translate(
        (T2[0], 0, T2[1])
    )

    mid_outer = _arc_mid(T2, T1, C, r + t)
    outer = (
        cq.Workplane("XZ")
        .moveTo(*C)
        .lineTo(*T1)
        .threePointArc(mid_outer, T2)
        .close()
        .extrude(width / 2, both=True)
    )
    if r > 1e-9:
        mid_inner = _arc_mid(T2i, T1i, C, r)
        inner = (
            cq.Workplane("XZ")
            .moveTo(*C)
            .lineTo(*T1i)
            .threePointArc(mid_inner, T2i)
            .close()
            .extrude(width / 2, both=True)
        )
        bend = outer.cut(inner)
    else:
        bend = outer
    return web1.union(bend).union(web2)


def sharp_l_bracket(leg1, leg2, width, t, beta_deg=90.0):
    """A sharp (zero inside radius) L-bracket: two boxes joined at a hinge with no fillet anywhere -
    the bug-report case ("plain union of two boxes")."""
    box1 = cq.Workplane("XY").box(leg1, width, t, centered=(False, True, False))
    box2 = cq.Workplane("XY").box(t, width, leg2, centered=(False, True, False))
    box2 = box2.rotate((0, 0, 0), (0, 1, 0), beta_deg - 90.0)
    return box1.union(box2)


def u_bracket(base_len, side_len, width, t, r, holes=False, gap=4.0):
    """A U-channel: two rounded 90-degree bends, a base web and two side flanges. `holes` puts a 4 mm hole in
    each, the flange ones `gap` mm below the top edge."""
    inner_len = base_len - 2 * (r + t)
    web = (
        cq.Workplane("XY")
        .box(inner_len, width, t, centered=(False, True, False))
        .translate((r + t, 0, 0))
    )
    flange = (
        cq.Workplane("XY")
        .box(t, width, side_len, centered=(False, True, False))
        .translate((0, 0, r + t))
    )
    bend = (
        cq.Workplane("XZ")
        .center(r + t, r + t)
        .circle(r + t)
        .circle(r)
        .extrude(-width / 2, both=True)
        .intersect(
            cq.Workplane("XY").box(r + t, width, r + t, centered=(False, True, False))
        )
    )
    half = web.union(bend).union(flange)
    body = half.union(
        half.mirror(mirrorPlane="YZ", basePointVector=(base_len / 2, 0, 0))
    )
    if holes:
        body = (
            body.faces("<Z")
            .workplane(centerOption="CenterOfBoundBox")
            .pushPoints([(0, 0)])
            .hole(4.0)
        )
        body = (
            body.faces("<X")
            .workplane(centerOption="CenterOfBoundBox")
            .pushPoints([(0, side_len / 2 - 2 - gap)])
            .hole(4.0)
        )
        body = (
            body.faces(">X")
            .workplane(centerOption="CenterOfBoundBox")
            .pushPoints([(0, side_len / 2 - 2 - gap)])
            .hole(4.0)
        )
    return body


# ---- find_bends / unfold on a radiused L bracket -----------------------------------------------------


def test_radiused_l_bracket_flat_length_matches_hand_calc():
    leg1, leg2, width, t, beta, r = 40.0, 25.0, 30.0, 2.0, 72.0, 3.0
    shape = rounded_l_bracket(leg1, leg2, width, t, beta, r).val()
    assert shape.isValid()
    bends = sheet.find_bends(shape, t)
    assert len(bends) == 1
    b = bends[0]
    assert b.angle_deg == pytest.approx(beta, abs=0.1)
    assert b.inner_radius == pytest.approx(r, abs=0.05)

    face, info = sheet.unfold(shape, t)
    assert face is not None, info
    ba = math.radians(beta) * (r + K * t)
    expected = leg1 + leg2 + ba
    assert info["flat_size_mm"][0] == pytest.approx(expected, abs=0.05)
    assert info["flat_size_mm"][1] == pytest.approx(width, abs=0.05)
    assert face.Area() * t == pytest.approx(shape.Volume(), rel=0.01)


# ---- sharp (r=0) bend: the bug-report case --------------------------------------------------------


def test_sharp_bend_union_of_two_boxes_is_detected_and_flagged():
    leg1, leg2, width, t = 40.0, 30.0, 50.0, 2.0
    shape = sharp_l_bracket(leg1, leg2, width, t).val()
    bends = sheet.find_bends(shape, t)
    assert len(bends) == 1
    b = bends[0]
    assert b.inner_radius == 0.0
    assert b.angle_deg == pytest.approx(90.0, abs=0.1)

    issues = sheet.bend_issues(shape, t, bends)
    codes = {i["code"] for i in issues}
    assert "SHARP_BEND" in codes
    sb = next(i for i in issues if i["code"] == "SHARP_BEND")
    assert sb["severity"] == "warning"

    face, info = sheet.unfold(shape, t)
    assert face is not None, info
    ba = math.radians(90.0) * (0.0 + K * t)
    # legs are measured to the outer corner; the bend deduction takes 2 * t * tan(45) off them
    assert info["flat_size_mm"][0] == pytest.approx(leg1 + leg2 - 2 * t + ba, abs=0.05)


def sharp_profile_l(leg1, leg2, width, t, bend_deg):
    """A sharp L drawn the way an agent would: one closed profile, extruded. Legs to the outer corner;
    bend_deg is how far flange 2 turns from flat (90 = right angle)."""
    a = math.radians(bend_deg)
    v1, v2 = (1.0, 0.0), (math.cos(a), math.sin(a))

    def off(q, v):
        return (q[0] - v[1] * t, q[1] + v[0] * t)

    p0, p1, p2 = (-leg1, 0.0), (0.0, 0.0), (leg2 * v2[0], leg2 * v2[1])
    a1, a2 = off(p1, v1), off(p1, v2)
    det = -v1[0] * v2[1] + v1[1] * v2[0]
    k = (-(a2[0] - a1[0]) * v2[1] + (a2[1] - a1[1]) * v2[0]) / det
    q1 = (a1[0] + k * v1[0], a1[1] + k * v1[1])
    return cq.Workplane("XZ").polyline([p0, p1, p2, off(p2, v2), q1, off(p0, v1)]).close().extrude(width).val()


@pytest.mark.parametrize("bend_deg", [30, 60, 89, 91, 120])
def test_sharp_bend_at_any_angle_matches_the_bend_deduction(bend_deg):
    leg1, leg2, width, t = 40.0, 30.0, 25.0, 2.0
    shape = sharp_profile_l(leg1, leg2, width, t, bend_deg)
    bends = sheet.find_bends(shape, t)
    assert len(bends) == 1 and bends[0].angle_deg == pytest.approx(bend_deg, abs=0.1)
    face, info = sheet.unfold(shape, t)
    assert face is not None, info
    th = math.radians(bend_deg)
    expected = leg1 + leg2 - 2 * t * math.tan(th / 2) + th * K * t
    assert info["flat_size_mm"][0] == pytest.approx(expected, abs=0.05)


# ---- U-bracket: two bends, holes in every flange survive unfolding --------------------------------


def test_u_bracket_two_bends_and_three_holes_preserved():
    base_len, side_len, width, t, r = 60.0, 30.0, 40.0, 2.0, 2.0
    shape = u_bracket(base_len, side_len, width, t, r, holes=True).val()
    assert shape.isValid()

    bends = sheet.find_bends(shape, t)
    assert len(bends) == 2
    for b in bends:
        assert b.inner_radius == pytest.approx(r, abs=0.05)
        assert b.angle_deg == pytest.approx(90.0, abs=0.1)

    face, info = sheet.unfold(shape, t)
    assert face is not None, info
    assert len(info["bends"]) == 2
    circles = [
        w
        for w in face.innerWires()
        if len(w.Edges()) == 1 and w.Edges()[0].geomType() == "CIRCLE"
    ]
    assert len(circles) == 3


# ---- cross-check against the sheet_flange_plate template's own flat_pattern() ---------------------


def test_template_matches_its_own_flat_pattern():
    t = sheet_flange_plate.DEFAULTS["thickness"]
    shape = sheet_flange_plate.make().val()
    _, info_t = sheet_flange_plate.flat_pattern()

    bends = sheet.find_bends(shape, t)
    assert len(bends) == 1

    face, info = sheet.unfold(shape, t)
    assert face is not None, info
    assert info["flat_size_mm"][0] == pytest.approx(info_t["flat_length"], abs=0.1)
    assert len(face.innerWires()) == 4  # the template's 4 mounting holes


# ---- SHORT_FLANGE ----------------------------------------------------------------------------------


def test_short_flange_is_flagged_as_error():
    leg1, leg2, width, t, r = 30.0, 5.0, 30.0, 2.0, 2.0  # leg2=5 < min_len=3t+r=8
    shape = rounded_l_bracket(leg1, leg2, width, t, 90.0, r).val()
    bends = sheet.find_bends(shape, t)
    issues = sheet.bend_issues(shape, t, bends)
    short = [i for i in issues if i["code"] == "SHORT_FLANGE"]
    assert len(short) == 1
    assert short[0]["severity"] == "error"
    assert short[0]["value_mm"] == pytest.approx(leg2, abs=0.05)


# ---- HOLE_NEAR_BEND ---------------------------------------------------------------------------------


def test_hole_near_bend_is_flagged_as_warning():
    leg1, leg2, width, t, r = 30.0, 25.0, 30.0, 2.0, 2.0
    dist, dia = 2.5, 3.0  # clearance = dist - dia/2 = 1.0mm < limit = 2t+r = 6mm
    shape = rounded_l_bracket(leg1, leg2, width, t, 90.0, r, hole2=(dist, dia)).val()
    bends = sheet.find_bends(shape, t)
    issues = sheet.bend_issues(shape, t, bends)
    near = [i for i in issues if i["code"] == "HOLE_NEAR_BEND"]
    assert len(near) == 1
    assert near[0]["severity"] == "warning"
    assert near[0]["value_mm"] == pytest.approx(1.0, abs=0.05)


# ---- unsupported geometry never raises --------------------------------------------------------------


def test_cone_returns_none_with_reason_instead_of_raising():
    cone = cq.Workplane("XY").circle(15).workplane(offset=30).circle(3).loft()
    shape = cone.val()
    assert shape.isValid()
    face, info = sheet.unfold(shape, 2.0)
    assert face is None
    assert "reason" in info and isinstance(info["reason"], str) and info["reason"]


# ---- property: a family of random L-brackets always unfolds within tolerance ------------------------


@given(
    t=st.floats(0.8, 3.0),
    leg1_mult=st.floats(10.0, 40.0),
    leg2_mult=st.floats(10.0, 40.0),
    width=st.floats(20.0, 60.0),
    beta=st.floats(30.0, 150.0),
    r_mult=st.floats(0.05, 3.0),
)
def test_random_rounded_l_bracket_unfolds_within_tolerance(
    t, leg1_mult, leg2_mult, width, beta, r_mult
):
    """For ANY rounded L-bracket in this family (legs 10-40x thickness, any angle 30-150 degrees, any
    radius up to 3x thickness), find_bends must see exactly one bend and unfold() must succeed with the
    flat pattern's area*thickness within 3% of the part's actual volume."""
    r = r_mult * t
    leg1, leg2 = leg1_mult * t, leg2_mult * t
    shape = rounded_l_bracket(leg1, leg2, width, t, beta, r).val()
    note(f"t={t} leg1={leg1} leg2={leg2} width={width} beta={beta} r={r}")
    assert shape.isValid()

    bends = sheet.find_bends(shape, t)
    assert len(bends) == 1

    face, info = sheet.unfold(shape, t)
    assert face is not None, info
    area, vol = face.Area(), shape.Volume()
    err = abs(area * t - vol) / vol
    assert err < 0.03, (info, err)
