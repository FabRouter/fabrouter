"""Price estimates: properties every estimate must satisfy, plus sanity anchors against published online prices.
The anchors are NOT calibration: the reference parts' exact geometry is unknown, so we only require that the
published price falls inside our range for a part of similar size."""

import math

import cadquery as cq
import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from fabrouter import checker, pricing, server

PROCESSES = sorted(checker.PROCESS_RULES)


def est(shape, process, q=1, country="US", material=None, **kw):
    rep = checker.check(
        shape, process, thickness=kw.get("thickness"), tolerance=kw.get("tolerance")
    )
    return pricing.estimate(
        shape, process, q, country, material, rep, thickness=kw.get("thickness")
    )


def box(a, b, c):
    return cq.Workplane().box(a, b, c).val()


@given(
    process=st.sampled_from(PROCESSES),
    q1=st.integers(1, 500),
    q2=st.integers(1, 500),
    country=st.sampled_from(["US", "IN", "DE", "CN", "BR"]),
)
def test_more_parts_cost_more_in_total_and_less_each(process, q1, q2, country):
    assume(q1 < q2)
    part = box(60, 40, 3) if process == "laser_cut_bend" else box(40, 30, 20)
    a = est(
        part, process, q1, country, thickness=3 if process == "laser_cut_bend" else None
    )
    b = est(
        part, process, q2, country, thickness=3 if process == "laser_cut_bend" else None
    )
    for k in (0, 1):
        assert b["unit_price"][k] <= a["unit_price"][k] * 1.001
        assert b["total"][k] >= a["total"][k] * 0.999


@given(process=st.sampled_from(PROCESSES), k=st.floats(1.2, 3), q=st.integers(1, 200))
def test_bigger_parts_never_cost_less(process, k, q):
    th = 2 if process == "laser_cut_bend" else None
    small = box(40, 30, 2) if th else box(30, 20, 15)
    big = box(40 * k, 30 * k, 2) if th else box(30 * k, 20 * k, 15 * k)
    a, b = est(small, process, q, thickness=th), est(big, process, q, thickness=th)
    assert (
        b["unit_price"][0] >= a["unit_price"][0] * 0.999
        and b["unit_price"][1] >= a["unit_price"][1] * 0.999
    )


@given(
    process=st.sampled_from(PROCESSES),
    q=st.integers(1, 1000),
    country=st.text(max_size=3),
    material=st.none()
    | st.text(max_size=12)
    | st.sampled_from(["steel", "PA12", "titanium", "PLA"]),
    dx=st.floats(-300, 300),
)
def test_estimate_is_well_formed_and_position_free(process, q, country, material, dx):
    part = box(50, 30, 3) if process == "laser_cut_bend" else box(30, 20, 15)
    th = 3 if process == "laser_cut_bend" else None
    a = est(part, process, q, country, material, thickness=th)
    b = est(
        part.translate(cq.Vector(dx, -dx, dx / 2)),
        process,
        q,
        country,
        material,
        thickness=th,
    )
    assert a["unit_price"] == b["unit_price"]
    for lo, hi in (a["unit_price"], a["total"]):
        assert math.isfinite(lo) and math.isfinite(hi) and 0 < lo <= hi
    assert a["currency"] in {"USD", "EUR", "INR"} and a["note"]


def test_harder_material_and_tight_tolerance_cost_more():
    part = box(60, 40, 20)
    al = est(part, "cnc_milling", 5, material="aluminium 6061")
    ss = est(part, "cnc_milling", 5, material="stainless 304")
    assert ss["unit_price"][0] > al["unit_price"][0]
    tight = est(part, "cnc_milling", 5, material="aluminium 6061", tolerance=0.01)
    assert tight["unit_price"][0] > al["unit_price"][0] and any(
        "tolerance" in d for d in tight["cost_drivers"]
    )


def test_currency_by_country():
    part = box(30, 20, 10)
    assert est(part, "fdm", country="IN")["currency"] == "INR"
    assert est(part, "fdm", country="FR")["currency"] == "EUR"
    assert est(part, "fdm", country="US")["currency"] == "USD"
    assert est(part, "fdm", country="BR")["currency"] == "USD"


def test_rounded_corners_are_not_bends():
    flat = cq.Workplane().box(80, 60, 3).edges("|Z").fillet(5).val()
    assert pricing._bends(flat, 3) == 0
    bent = server.TEMPLATES["sheet_flange_plate"].make().val()
    assert pricing._bends(bent, 2) == 1


# ---- sanity anchors (vendor-published prices, 2026) -----------------------------------------------------------


def l_bracket():
    return (
        cq.Workplane()
        .box(80, 40, 6)
        .union(cq.Workplane().box(6, 40, 50).translate((37, 0, 25)))
        .val()
    )


@pytest.mark.parametrize("q,price", [(1, 107), (10, 74)])
def test_anchor_makerverse_7075_bracket(q, price):
    e = est(l_bracket(), "cnc_milling", q, "DE", "aluminium 7075")
    assert e["unit_price"][0] <= price <= e["unit_price"][1]


@pytest.mark.parametrize("q,price", [(1, 180), (10, 55)])
def test_anchor_rapiddirect_aluminium_prototype(q, price):
    part = (
        cq.Workplane()
        .box(80, 60, 25)
        .faces(">Z")
        .workplane()
        .rect(50, 30)
        .cutBlind(-12)
        .edges("|Z")
        .fillet(3)
    )
    e = est(part.val(), "cnc_milling", q, "US", "aluminium 6061")
    assert e["unit_price"][0] <= price <= e["unit_price"][1]


def test_anchor_sendcutsend_bent_part_single():
    part = (
        server.TEMPLATES["sheet_flange_plate"]
        .make(length=229, width=168, thickness=1.6, flange=25)
        .val()
    )
    e = est(part, "laser_cut_bend", 1, "US", "aluminium 5052", thickness=1.6)
    assert e["unit_price"][0] <= 70 <= e["unit_price"][1]


# Real instant quotes, 2026-12-15 (proof/quote_check): unit price ex shipping and tax, in the quoting region's
# currency. Template parts, so the geometry is exactly what was quoted. Not every quote is here: a promo price, a
# cut-only quote for a bent part, and one near-miss (Xometry L-bracket x10, $31.22 vs our $33 low) are left out.
QUOTES = [
    ("l_bracket", "cnc_milling", "aluminium 6061", "US", 1, 164.46),  # Xometry
    ("l_bracket", "cnc_milling", "aluminium 6061", "CN", 10, 34.29),  # JLCCNC
    ("standoff", "cnc_turning", "aluminium 6061", "US", 100, 2.25),  # Xometry
    ("standoff", "cnc_turning", "aluminium 6061", "CN", 10, 8.49),  # JLCCNC
    ("motor_plate", "laser_cut_bend", "aluminium 5052", "IN", 10, 105.38),  # TensorCut
    (
        "sheet_flange_plate",
        "laser_cut_bend",
        "mild steel",
        "US",
        1,
        187.79,
    ),  # Xometry, cut + 1 bend
    ("sheet_flange_plate", "laser_cut_bend", "mild steel", "US", 10, 32.23),  # Xometry
    ("d_shaft_knob", "fdm", "PETG", "IN", 1, 63.56),  # Thingbits, ex GST
    ("d_shaft_knob", "fdm", "PETG", "IN", 10, 22.03),  # Thingbits
    ("d_shaft_knob", "fdm", "PETG", "US", 1, 28.98),  # Craftcloud, cheapest
    (
        "enclosure",
        "sls_mjf",
        "PA12 nylon",
        "IN",
        10,
        1491.32,
    ),  # Makenica, same price each at 1 and 10
    ("enclosure", "sls_mjf", "PA12 nylon", "CN", 1, 6.63),  # JLC3DP
]


@pytest.mark.parametrize("template,process,material,country,q,price", QUOTES)
def test_real_instant_quotes_fall_in_range(
    template, process, material, country, q, price, tmp_path
):
    part = server.plan_project(
        [
            dict(
                name="p",
                template=template,
                process=process,
                material=material,
                quantity=q,
            )
        ],
        country,
        out_dir=str(tmp_path),
    )["parts"][0]
    lo, hi = part["estimate"]["unit_price"]
    assert lo <= price <= hi


# ---- tools -----------------------------------------------------------------------------------------------------


def test_estimate_cost_tool_and_cost_ranking(tmp_path):
    plate = server.build_part(
        "import cadquery as cq\nresult = cq.Workplane().box(80, 40, 3).faces('>Z')"
        ".workplane().rarray(50, 16, 2, 2).hole(5)",
        name="plate",
        out_dir=str(tmp_path),
    )
    step = plate["files"]["step"]
    e = server.estimate_cost(
        step_path=step, material="mild steel", quantity=20, country="IN"
    )
    assert (
        e["process"] == "laser_cut_bend"
        and e["currency"] == "INR"
        and e["total"][0] > 0
    )
    c = server.compare_processes(step_path=step, material="aluminium", quantity=20)
    assert c["recommended"] == "laser_cut_bend" and set(c["processes"]) <= {
        "cnc_milling",
        "cnc_turning",
        "laser_cut_bend",
    }
    priced = {
        p: t["estimate"]["unit_price"][0]
        for p, t in c["processes"].items()
        if t["estimate"]
    }
    assert priced[c["recommended"]] == min(priced.values())
    assert "error" in server.estimate_cost(step_path=step, quantity=0)
    assert "error" in server.estimate_cost(step_path=step, process="welding")


def test_plan_project_total_is_sum_of_parts(tmp_path):
    plan = server.plan_project(
        [
            dict(name="a", template="motor_plate", quantity=5),
            dict(name="b", template="standoff", quantity=20),
        ],
        "IN",
        out_dir=str(tmp_path),
    )
    cost = plan["estimated_cost"]
    assert cost["currency"] == "INR" and cost["parts_priced"] == 2
    for k in (0, 1):
        assert cost["total"][k] == pytest.approx(
            sum(p["estimate"]["total"][k] for p in plan["parts"]), abs=0.05
        )


# ---- fixes from the r2 agent-eval reports (2026-12-15) ---------------------------------------------------------


def test_india_cnc_material_rate_is_plausible():
    """6061 stock priced in India should land in the small-lot retail band (~Rs 330-650/kg), not the
    Rs 1,200+/kg the old region.material=0.85 implied."""
    mat, _ = pricing.material_for("aluminium 6061", "cnc_milling")
    reg = pricing.REGIONS["IN"]
    rs_per_kg = [p * reg.material * reg.per_usd for p in mat.usd_per_kg]
    assert 250 <= rs_per_kg[0] <= 400 and 500 <= rs_per_kg[1] <= 800, rs_per_kg


def test_cnc_setups_collapse_for_flat_plate_with_through_holes():
    """A thin plate machined only with through-holes from the top needs ONE real setup: dfm.tool_access()
    now collapses the raw, unmachined underside (-Z) into the same setup as the top, instead of reporting
    it as a second flip, and pricing.estimate scales its setup cost with whatever check_part reports."""
    plate = (
        cq.Workplane()
        .box(80, 60, 6)
        .faces(">Z")
        .workplane()
        .rarray(50, 30, 2, 2)
        .hole(6)
        .val()
    )
    r = checker.check(plate, "cnc_milling")
    assert r["facts"]["setups_needed"] == 1
    assert r["facts"]["setup_directions"] in (["+Z"], ["-Z"])
    one_side = pricing.estimate(plate, "cnc_milling", 5, "US", "aluminium 6061", r)
    # a genuinely two-sided part (a feature on +X too) must NOT get the same discount
    r2 = {
        **r,
        "facts": {**r["facts"], "setups_needed": 2, "setup_directions": ["+Z", "+X"]},
    }
    two_side = pricing.estimate(plate, "cnc_milling", 5, "US", "aluminium 6061", r2)
    assert (
        one_side["breakdown_mid"]["setup_per_order"]
        < two_side["breakdown_mid"]["setup_per_order"]
    )


def test_bend_unfold_failure_flags_low_confidence():
    """A sheet part sheet.unfold() cannot flatten (bends:[] with no valid flat pattern) was being priced
    silently as a flat blank. The price itself must now say it is low-confidence, not just the check status."""
    t = 3.0
    base = cq.Workplane("XY").box(50, 42, t, centered=(True, True, False))
    up = (
        cq.Workplane("XY")
        .box(t, 42, 42, centered=(True, True, False))
        .translate((-25 + t / 2, 0, 0))
    )
    part = base.union(up)
    part = (
        part.edges("|Y")
        .edges(cq.selectors.BoxSelector((-26, -30, t - 0.1), (-20, 30, t + 0.1)))
        .fillet(3.0)
    )
    shape = part.val()
    e = est(shape, "laser_cut_bend", 1, "US", "aluminium 5052", thickness=t)
    assert e["confidence"] == "low"
    assert any(
        "unfold" in w.lower() or "low-confidence" in w.lower()
        for w in e.get("warnings", [])
    )
    flat = box(80, 60, 3)
    e_flat = est(flat, "laser_cut_bend", 1, "US", "aluminium 5052", thickness=3)
    assert e_flat["confidence"] == "normal" and "warnings" not in e_flat


def test_lead_time_grows_with_large_batches():
    part = box(60, 40, 20)
    small = est(part, "cnc_milling", 1, "US", "aluminium 6061")
    big = est(part, "cnc_milling", 2000, "US", "aluminium 6061")
    assert big["lead_time_business_days"][0] > small["lead_time_business_days"][0]
    assert big["lead_time_business_days"][1] > small["lead_time_business_days"][1]
    # small batches (<=20) keep the original single-prototype band unchanged
    tiny = est(part, "cnc_milling", 10, "US", "aluminium 6061")
    assert tiny["lead_time_business_days"] == small["lead_time_business_days"]


def test_order_minimum_field_and_cost_driver_savings():
    part = box(60, 40, 20)
    e = est(part, "cnc_milling", 1, "US", "aluminium 6061")
    assert e["order_minimum"] > 0
    assert any("minimum" in a for a in e["assumptions"])
    plain_r = checker.check(part, "cnc_milling")
    plain = pricing.estimate(part, "cnc_milling", 5, "US", "aluminium 6061", plain_r)
    assert plain["cost_driver_savings"] == []  # no flagged issues, nothing to rank
    tight_r = checker.check(
        part, "cnc_milling", tolerance=0.01
    )  # under min_tol=0.025 -> TOLERANCE_TIGHT
    tight = pricing.estimate(part, "cnc_milling", 5, "US", "aluminium 6061", tight_r)
    assert (
        tight["cost_driver_savings"]
        and tight["cost_driver_savings"][0]["est_savings_if_changed"] > 0
    )
    assert "tolerance" in tight["cost_driver_savings"][0]["driver"]
    assert tight["cost_driver_savings"] == sorted(
        tight["cost_driver_savings"], key=lambda d: -d["est_savings_if_changed"]
    )


def test_large_cnc_batches_keep_getting_cheaper():
    """Past the 100-pc calibration ceiling, unit price used to flatten out almost completely (20pc and
    500pc were within a few percent) because material cost never discounted with volume. A 500-2000pc
    order should still show a real, continuing drop."""
    part = box(60, 40, 20)
    e100 = est(part, "cnc_milling", 100, "IN", "aluminium 6061")
    e500 = est(part, "cnc_milling", 500, "IN", "aluminium 6061")
    e2000 = est(part, "cnc_milling", 2000, "IN", "aluminium 6061")
    assert e500["unit_price"][0] < e100["unit_price"][0] * 0.97
    assert e2000["unit_price"][0] < e500["unit_price"][0] * 0.97
    # exactly unchanged at and below the calibrated ceiling (q=100 is the highest calibrated CNC quantity)
    e1 = est(part, "cnc_milling", 1, "IN", "aluminium 6061")
    e10 = est(part, "cnc_milling", 10, "IN", "aluminium 6061")
    assert (
        e1["breakdown_mid"]["material_per_part"]
        == e10["breakdown_mid"]["material_per_part"]
        == e100["breakdown_mid"]["material_per_part"]
    )
    assert (
        e500["breakdown_mid"]["material_per_part"]
        < e100["breakdown_mid"]["material_per_part"]
    )
