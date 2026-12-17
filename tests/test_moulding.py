"""Injection moulding: pull direction, undercuts and side actions, draft, wall thickness, and the mould in the price."""

from __future__ import annotations

import cadquery as cq
import pytest

from fabrouter.checker import check
from fabrouter.pricing import estimate, material_for, processes_for
from fabrouter.server import _canonical_process

P = "injection_moulding"


def _cup(side_hole: bool = False) -> cq.Shape:
    wp = cq.Workplane().box(60, 40, 30).faces(">Z").shell(-2)
    if side_hole:
        wp = wp.faces(">X").workplane().hole(8)
    return wp.val()


def _drafted_cup(flip: bool = False) -> cq.Shape:
    small, big = (58, 38), (60, 40)
    lo, hi = (big, small) if flip else (small, big)
    return (
        cq.Workplane()
        .rect(*lo)
        .workplane(offset=30)
        .rect(*hi)
        .loft()
        .faces(">Z")
        .shell(-2)
        .val()
    )


def _codes(r: dict) -> dict[str, str]:
    return {i["code"]: i["severity"] for i in r["issues"]}


def test_drafted_cup_is_clean() -> None:
    r = check(_drafted_cup(), P)
    assert r["ok"], r["issues"]
    f = r["facts"]
    assert f["pull_direction"] == "Z" and f["side_actions"] == 0
    assert f["typical_wall_mm"] == pytest.approx(2.0, abs=0.2)
    assert not {"UNDERCUT", "NO_DRAFT", "THICK_SECTION", "UNEVEN_WALLS"} & set(
        _codes(r)
    )


def test_straight_walls_need_draft() -> None:
    r = check(_cup(), P)
    assert _codes(r).get("NO_DRAFT") == "warning"
    assert r["facts"]["no_draft_area_mm2"] > 5000
    # a 2 mm cup is not a thick part: rays running along the walls from the rim must not count
    assert "THICK_SECTION" not in _codes(r)
    assert r["facts"]["thickest_wall_mm"] < 3


def test_side_hole_needs_one_side_action() -> None:
    r = check(_cup(side_hole=True), P)
    u = next(i for i in r["issues"] if i["code"] == "UNDERCUT")
    assert u["severity"] == "warning" and u["count"] == 1 and u["location_mm"]
    assert r["facts"]["side_actions"] == 1 and r["ok"]


def test_walls_leaning_the_wrong_way_cannot_release() -> None:
    r = check(_drafted_cup(flip=True), P)
    assert _codes(r).get("NOT_MOULDABLE") == "error"
    assert not r["ok"]


def test_solid_block_is_a_thick_section() -> None:
    r = check(cq.Workplane().box(40, 40, 20).val(), P)
    t = next(i for i in r["issues"] if i["code"] == "THICK_SECTION")
    assert t["value_mm"] == pytest.approx(20, abs=1)


def test_aliases_and_materials() -> None:
    for a in ("injection_molding", "molding", "moulding"):
        assert _canonical_process(a) == P
    assert material_for(None, P)[0].name == "ABS"
    assert material_for("polypropylene", P)[0].name == "polypropylene (PP)"
    assert material_for("PC ", P)[0].name == "polycarbonate (PC)"
    assert P in processes_for("ABS") and P in processes_for("PP")
    assert P not in processes_for("copper")  # "pp" sits inside "copper"
    assert P not in processes_for("PLA")


def test_mould_dominates_small_runs_and_amortises() -> None:
    s = _cup(side_hole=True)
    r = check(s, P)
    one = estimate(s, P, 1, "US", "ABS", r)
    many = estimate(s, P, 10_000, "US", "ABS", r)
    assert one["unit_price"][0] > 1000  # the whole mould on one part
    assert many["unit_price"][1] < 2
    assert any("mould is most of the price" in w for w in one["warnings"])
    assert "warnings" not in many or not any("mould" in w for w in many["warnings"])
    assert any("side action" in d for d in many["cost_drivers"])
    # no machining multiplier for the undercut: it is priced as a side action in the mould
    assert not any("5-axis" in d for d in many["cost_drivers"])
    assert one["lead_time_business_days"] == [10, 20]
    # the side action raises the mould price
    plain = estimate(_cup(), P, 1, "US", "ABS", check(_cup(), P))
    assert (
        plain["breakdown_mid"]["setup_per_order"]
        < one["breakdown_mid"]["setup_per_order"]
    )


def test_regions_price_the_mould_differently() -> None:
    s = _cup()
    r = check(s, P)
    us = estimate(s, P, 1, "US", "ABS", r)["breakdown_mid"]["setup_per_order"]
    cn = estimate(s, P, 1, "CN", "ABS", r)["breakdown_mid"]["setup_per_order"]
    inr = estimate(s, P, 1, "IN", "ABS", r)
    assert cn < us
    assert (
        inr["currency"] == "INR" and inr["breakdown_mid"]["setup_per_order"] / 85 < us
    )
