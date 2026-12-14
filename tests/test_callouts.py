"""Threads, fits and single-feature tolerances: validated, checked against the model, priced and drawn."""
import cadquery as cq
import pytest
from hypothesis import given
from hypothesis import strategies as st

from fabrouter import callouts, checker, pricing
from fabrouter.drawing import DrawingInfo, find_holes, make_pdf

PLATE = cq.Workplane().box(80, 50, 5).faces(">Z").workplane().rarray(60, 30, 2, 2).hole(2.5).val()


def codes(shape, process, co):
    return {i["code"]: i for i in checker.check(shape, process, callouts=co)["issues"]}


def test_tap_drill_holes_suggest_a_thread_callout():
    assert codes(PLATE, "cnc_milling", [])["THREAD_CANDIDATE"]["count"] == 4


def test_thread_callout_is_priced_and_silences_the_hint():
    co, _ = callouts.normalize([{"hole_dia": 2.5, "thread": "m3 x 0.5"}])
    assert co[0]["thread"] == "M3x0.5"
    r = checker.check(PLATE, "cnc_milling", callouts=co)
    assert "THREAD_CANDIDATE" not in {i["code"] for i in r["issues"]} and r["facts"]["callout_ops"]["taps"] == 4
    plain = pricing.estimate(PLATE, "cnc_milling", 10, "US", "aluminium", checker.check(PLATE, "cnc_milling"))
    tapped = pricing.estimate(PLATE, "cnc_milling", 10, "US", "aluminium", r)
    assert tapped["unit_price"][0] > plain["unit_price"][0]


def test_wrong_tap_drill_and_printed_threads_and_fits_are_flagged():
    assert "THREAD_DRILL_MISMATCH" in codes(PLATE, "cnc_milling", callouts.normalize(
        [{"hole_dia": 2.5, "thread": "M4"}])[0])
    assert "THREAD_IN_PRINT" in codes(PLATE, "fdm", callouts.normalize([{"hole_dia": 2.5, "thread": "M3"}])[0])
    fit = callouts.normalize([{"hole_dia": 2.5, "fit": "H7"}])[0]
    assert "FIT_NOT_HELD" in codes(PLATE, "laser_cut_bend", fit)
    assert "FIT_NOT_HELD" not in codes(PLATE, "cnc_milling", fit)
    assert "CALLOUT_NO_MATCH" in codes(PLATE, "cnc_milling", callouts.normalize([{"hole_dia": 9, "fit": "H7"}])[0])


def test_feature_tolerance_stays_on_the_feature(tmp_path):
    co, _ = callouts.normalize([{"feature": "pocket depth 1.0", "tolerance_mm": 0.02}])
    r = checker.check(PLATE, "cnc_milling", callouts=co)
    assert "FEATURE_TOLERANCE_TIGHT" in {i["code"] for i in r["issues"]}
    assert "TOLERANCE_TIGHT" not in {i["code"] for i in r["issues"]}  # the part's general tolerance is untouched
    out = make_pdf(PLATE, str(tmp_path / "p.pdf"), DrawingInfo("p", callouts=co))
    assert out["sheets"] == 1


@given(st.lists(st.dictionaries(st.sampled_from(["hole_dia", "thread", "fit", "feature", "tolerance_mm", "note",
                                                  "depth_mm"]),
                                st.none() | st.booleans() | st.floats(allow_nan=True) | st.text(max_size=20)
                                | st.integers(-5, 600), max_size=4), max_size=5)
       | st.none() | st.text(max_size=5) | st.integers())
def test_any_callout_input_is_validated_never_crashes(raw):
    co, err = callouts.normalize(raw)
    assert (err is None) or (co == [] and isinstance(err, str))
    if err is None:
        callouts.check(co, find_holes(PLATE), "cnc_milling", 0.025)
