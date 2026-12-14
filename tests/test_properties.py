"""Property-based tests: invariants the geometric checks must satisfy for EVERY part in a family, not just the
hand-picked examples. Hypothesis searches each family and shrinks any failure to the smallest counter-example."""
import math

import cadquery as cq
import pytest
from hypothesis import assume, example, given, note
from hypothesis import strategies as st

from fabrouter import checker, dfm

SEVERITIES = {"error", "warning", "info"}
mm = st.floats(min_value=0.0, max_value=1.0, allow_nan=False)


def run(shape, process, **kw):
    r = checker.check(shape, process, **kw)
    note(f"issues={[(i['code'], i['severity'], i.get('value_mm')) for i in r['issues']]} facts={r['facts']}")
    return {i["code"]: i for i in r["issues"]}, r


def away(x: float, *edges: float, gap: float = 0.03) -> bool:
    """Keep generated values clear of a threshold so sampling noise can't decide the test."""
    return all(abs(x - e) > gap * max(e, 1) for e in edges)


# ---- wall thickness -------------------------------------------------------------------------------------------

@given(t=st.floats(0.3, 12), w=st.floats(20, 120), l=st.floats(20, 120),
       process=st.sampled_from(sorted(dfm.WALL_LIMITS)))
@example(t=0.5, w=20, l=20, process="fdm")
def test_plate_thickness_is_measured_and_judged(t, w, l, process):
    lim = dfm.WALL_LIMITS[process]
    assume(away(t, lim["warn"], lim["error"]))
    issues, r = run(cq.Workplane().box(l, w, t).val(), process)
    assert r["facts"]["min_wall_mm"] == pytest.approx(t, rel=0.02, abs=0.02)
    if t < lim["error"]:
        assert issues["THIN_WALL"]["severity"] == "error" and not r["ok"]
    elif t < lim["warn"]:
        assert issues["THIN_WALL"]["severity"] == "warning"
    else:
        assert "THIN_WALL" not in issues


@given(wall=st.floats(0.3, 5), size=st.tuples(st.floats(30, 100), st.floats(30, 100), st.floats(15, 60)))
def test_shell_wall_is_measured(wall, size):
    try:
        part = cq.Workplane().box(*size).faces(">Z").shell(-wall).val()
    except Exception:
        assume(False)
    assume(part.isValid())
    _, r = run(part, "sls_mjf")
    assert r["facts"]["min_wall_mm"] == pytest.approx(wall, rel=0.03, abs=0.02)


# ---- rigid motion: where a part sits must not change the verdict -----------------------------------------------

def pocket_part(r_fillet: float, hole: float, depth: float):
    wp = cq.Workplane().box(80, 50, 30).faces(">Z").workplane().rect(40, 24).cutBlind(-depth)
    if r_fillet > 0:
        wp = wp.edges("|Z").edges(cq.selectors.BoxSelector((-21, -13, -40), (21, 13, 40))).fillet(r_fillet)
    return wp.faces("<Z").workplane().pushPoints([(30, 18)]).hole(hole, 25)


@given(dx=st.floats(-500, 500), dy=st.floats(-500, 500), dz=st.floats(-500, 500),
       ang=st.floats(0, 360), r_fillet=st.sampled_from([0, 0.4, 3]),
       process=st.sampled_from(["cnc_milling", "sls_mjf", "fdm"]))
def test_moving_a_part_changes_nothing(dx, dy, dz, ang, r_fillet, process):
    base = pocket_part(r_fillet, 3, 20).val()
    moved = base.rotate((0, 0, 0), (0, 0, 1), ang).translate(cq.Vector(dx, dy, dz))
    a, _ = run(base, process)
    b, _ = run(moved, process)
    assert {k: v["severity"] for k, v in a.items()} == {k: v["severity"] for k, v in b.items()}
    for k in a:
        if "value_mm" in a[k]:
            assert b[k]["value_mm"] == pytest.approx(a[k]["value_mm"], rel=0.03, abs=0.03), k
        if a[k].get("count") is not None:
            assert b[k]["count"] == a[k]["count"], k


# ---- CNC corners and radii ------------------------------------------------------------------------------------

@given(r=st.one_of(st.just(0.0), st.floats(0.1, 6)))
def test_internal_corner_rules(r):
    assume(away(r, dfm.MIN_MILL_RADIUS, gap=0.05))
    issues, _ = run(pocket_part(r, 6, 15).val(), "cnc_milling")
    assert ("SHARP_INTERNAL_CORNER" in issues) == (r == 0)
    if r == 0:
        assert issues["SHARP_INTERNAL_CORNER"]["count"] == 4
    assert ("SMALL_INTERNAL_RADIUS" in issues) == (0 < r < dfm.MIN_MILL_RADIUS)
    if 0 < r < dfm.MIN_MILL_RADIUS:
        assert issues["SMALL_INTERNAL_RADIUS"]["value_mm"] == pytest.approx(r, abs=0.01)


# ---- deep holes -----------------------------------------------------------------------------------------------

@given(d=st.floats(1, 10), ratio=st.floats(0.5, 20), thru=st.booleans())
def test_deep_hole_rule(d, ratio, thru):
    limit = 10 if thru else 6
    assume(away(ratio, limit, gap=0.05))
    depth = d * ratio
    height = depth if thru else depth + 5
    wp = cq.Workplane().box(d * 4 + 10, d * 4 + 10, height).faces(">Z").workplane()
    part = (wp.hole(d) if thru else wp.hole(d, depth)).val()
    issues, _ = run(part, "cnc_milling")
    assert ("DEEP_HOLE" in issues) == (ratio > limit)
    if ratio > limit:
        assert issues["DEEP_HOLE"]["value_mm"] == pytest.approx(depth, rel=0.01)


# ---- lathe parts ----------------------------------------------------------------------------------------------

@given(steps=st.lists(st.tuples(st.floats(2, 30), st.floats(2, 30)), min_size=1, max_size=5),
       bore=st.floats(0, 1))
def test_any_revolved_profile_is_turnable(steps, bore):
    rmin = min(r for r, _ in steps)
    bore_r = bore * (rmin - 1) if rmin > 2 else 0
    pts, z = [(bore_r, 0)], 0.0
    for r, length in steps:
        pts += [(r, z), (r, z + length)]
        z += length
    pts.append((bore_r, z))
    try:
        part = cq.Workplane("XZ").polyline(pts).close().revolve(360, (0, 0, 0), (0, 1, 0)).val()
    except Exception:
        assume(False)
    assume(part.isValid() and part.Volume() > 0)
    issues, _ = run(part, "cnc_turning")
    assert "NOT_TURNABLE" not in issues and "OFF_AXIS_FEATURES" not in issues


# ---- robustness: random solids never crash the checker and always give a well-formed report --------------------

prim = st.one_of(
    st.builds(lambda a, b, c, x, y, z: cq.Workplane().box(a, b, c).translate((x, y, z)),
              st.floats(0.5, 80), st.floats(0.5, 80), st.floats(0.5, 80),
              st.floats(-40, 40), st.floats(-40, 40), st.floats(-40, 40)),
    st.builds(lambda r, h, x, y, ax: cq.Workplane(ax).circle(r).extrude(h).translate((x, y, 0)),
              st.floats(0.3, 40), st.floats(0.5, 80), st.floats(-40, 40), st.floats(-40, 40),
              st.sampled_from(["XY", "XZ", "YZ"])),
    st.builds(lambda r, x, y, z: cq.Workplane().sphere(r).translate((x, y, z)),
              st.floats(0.5, 40), st.floats(-40, 40), st.floats(-40, 40), st.floats(-40, 40)),
)


@given(first=prim, rest=st.lists(st.tuples(st.sampled_from(["union", "cut"]), prim), max_size=4),
       process=st.sampled_from(sorted(checker.PROCESS_RULES)), thickness=st.none() | st.floats(0.5, 10),
       hollow=st.booleans())
def test_checker_never_crashes_and_report_is_well_formed(first, rest, process, thickness, hollow):
    wp = first
    for op, p in rest:
        try:
            wp = getattr(wp, op)(p)
        except Exception:
            assume(False)
    shapes = [o for o in wp.vals() if isinstance(o, cq.Shape)]
    assume(shapes)
    shape = shapes[0] if len(shapes) == 1 else cq.Compound.makeCompound(shapes)
    issues, r = run(shape, process, thickness=thickness, expects_hollow=hollow)
    assert not {"analysis_error", "analysis_errors"} & set(r["facts"]), r["facts"]
    assert r["ok"] == (not any(i["severity"] == "error" for i in r["issues"]))
    for i in r["issues"]:
        assert i["severity"] in SEVERITIES and i["message"] and i["fix"]
        loc = i.get("location_mm")
        assert loc is None or (len(loc) == 3 and all(math.isfinite(c) for c in loc))
        if "value_mm" in i:
            assert math.isfinite(i["value_mm"]) and i["value_mm"] >= 0
    if "min_wall_mm" in r["facts"]:
        bb = shape.BoundingBox()
        assert 0 <= r["facts"]["min_wall_mm"] <= max(bb.xlen, bb.ylen, bb.zlen) + 0.01  # knife edges are 0


# ---- hole-to-edge web ------------------------------------------------------------------------------------------

@given(t=st.floats(1, 6), d=st.floats(2, 12), web=st.floats(0.3, 15))
def test_hole_web_is_measured(t, d, web):
    """A hole whose edge sits `web` mm from the plate edge reports that web whenever it is under the limit."""
    assume(away(web, t, gap=0.05))
    length = 60.0
    x = length / 2 - web - d / 2
    plate = cq.Workplane().box(length, 30, t).faces(">Z").workplane().center(x, 0).hole(d).val()
    issues, _ = run(plate, "laser_cut_bend", thickness=t)
    if web < t:
        assert issues["HOLE_NEAR_EDGE"]["value_mm"] == pytest.approx(web, rel=0.02, abs=0.02)
    else:
        assert "HOLE_NEAR_EDGE" not in issues


@given(depth=st.floats(2, 15), wing=st.floats(2, 10), closed=st.booleans())
def test_undercut_found_only_when_hidden(depth, wing, closed):
    """A T-slot whose wings are closed at both ends is an undercut; the same slot run through the part is not
    (a side cutter reaches it)."""
    slot_len = 40 if closed else 60
    part = (cq.Workplane().box(60, 40, 40)
            .cut(cq.Workplane().box(slot_len, 8, depth + 0.01).translate((0, 0, 20 - depth / 2)))
            .cut(cq.Workplane().box(slot_len, 8 + 2 * wing, 4).translate((0, 0, 20 - depth - 2)))).val()
    assume(part.isValid() and len(part.Solids()) == 1)
    issues, _ = run(part, "cnc_milling")
    assert ("UNDERCUT" in issues) == closed
