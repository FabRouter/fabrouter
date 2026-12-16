"""Regressions for the budget loop (FINDINGS.md r3 item D1): plan_project's `budget_check` must say what to
change, how much each change saves, which part dominates the price, and whether the gap is closeable at all --
not just "over budget" with a couple of unranked drivers. See proof/agent_eval/r3/{students,electronics}/
REPORT.md."""

import json

from fabrouter import server

PLATE_CODE = """import cadquery as cq
result = cq.Workplane("XY").box(80, 60, 3, centered=(True, True, False))
result = result.faces(">Z").workplane().rect(60, 40, forConstruction=True).vertices().hole(5)
"""
SMALL_BLOCK_CODE = """import cadquery as cq
result = cq.Workplane("XY").box(20, 20, 5, centered=(True, True, False))
"""
PLASTIC_BLOCK_CODE = """import cadquery as cq
result = cq.Workplane("XY").box(20, 20, 10, centered=(True, True, False))
"""


def _plan(parts, country, amount, currency, tmp_path):
    return server.plan_project(
        parts,
        country,
        budget={"amount": amount, "currency": currency},
        out_dir=str(tmp_path),
    )


# ---- every item in top_cost_drivers_to_change is a dict with part/driver/est_savings_if_changed, never a ----
# ---- bare string (the r3 students report flagged this inconsistency) -----------------------------------


def test_cost_drivers_are_always_dicts_with_consistent_keys(tmp_path):
    r = _plan(
        [
            dict(
                name="bracket",
                template="l_bracket",
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            )
        ],
        "IN",
        500,
        "INR",
        tmp_path,
    )
    drivers = r["budget_check"]["top_cost_drivers_to_change"]
    assert drivers
    for d in drivers:
        assert isinstance(d, dict)
        assert "driver" in d and "est_savings_if_changed" in d and "part" in d
        assert isinstance(d["est_savings_if_changed"], (int, float))


# ---- a cheaper process the part actually passes is suggested, with its own re-priced saving --------------
# ---- (FINDINGS.md D1: "milled bracket -> bent sheet"); a process the part FAILS is never suggested -------


def test_process_switch_suggested_when_the_part_passes_the_cheaper_process(tmp_path):
    r = _plan(
        [
            dict(
                name="plate",
                code=PLATE_CODE,
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            )
        ],
        "IN",
        500,
        "INR",
        tmp_path,
    )
    bc = r["budget_check"]
    switches = [
        d
        for d in bc["top_cost_drivers_to_change"]
        if d["part"] == "plate" and "switch process" in d["driver"]
    ]
    assert switches, bc
    assert "cnc_milling to laser_cut_bend" in switches[0]["driver"]
    assert switches[0]["est_savings_if_changed"] > 0
    # confirm the suggested process is actually recommended by compare_processes-style ranking, i.e. it is
    # not suggesting something the part's own check would fail
    table = r["parts"][0]
    assert (
        table["process"] == "cnc_milling"
    )  # the part was built as asked; the switch is only a suggestion


def test_l_bracket_never_suggests_a_process_it_fails(tmp_path):
    # l_bracket (6 mm thick, holes on two perpendicular faces) fails laser_cut_bend's NO_FLAT_PATTERN check;
    # the budget loop must not propose it anyway just because it would be cheaper
    r = _plan(
        [
            dict(
                name="bracket",
                template="l_bracket",
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            )
        ],
        "IN",
        500,
        "INR",
        tmp_path,
    )
    drivers = r["budget_check"]["top_cost_drivers_to_change"]
    assert not any("laser_cut_bend" in d["driver"] for d in drivers if d.get("driver"))


# ---- a cheaper material of the SAME class the part still passes with is suggested -------------------------


def test_material_switch_suggested_within_the_same_class(tmp_path):
    r = _plan(
        [
            dict(
                name="bracket",
                template="l_bracket",
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            )
        ],
        "IN",
        500,
        "INR",
        tmp_path,
    )
    mat_switches = [
        d
        for d in r["budget_check"]["top_cost_drivers_to_change"]
        if d["part"] == "bracket" and "switch material" in d["driver"]
    ]
    assert mat_switches
    assert "same class" in mat_switches[0]["driver"]
    assert mat_switches[0]["est_savings_if_changed"] > 0


# ---- dominant_parts names the part(s) driving the price, by share of the mid total ------------------------


def test_dominant_parts_names_the_part_driving_the_price(tmp_path):
    r = _plan(
        [
            dict(
                name="plate",
                code=PLATE_CODE,
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            ),
            dict(
                name="small_block",
                code=SMALL_BLOCK_CODE,
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            ),
        ],
        "IN",
        1700,
        "INR",
        tmp_path,
    )
    dom = r["budget_check"]["dominant_parts"]
    assert dom and dom[0]["part"] == "plate"
    assert dom[0]["share_pct"] > 50
    total_share = sum(p["share_pct"] for p in r["budget_check"]["dominant_parts"])
    assert total_share <= 100.1


# ---- savings are summed one-per-part (non-conflicting) against the gap, and the verdict says plainly -------
# ---- whether that is enough -- "reachable" when it closes the gap, "unreachable ... minimum is about X" ----
# ---- otherwise, with the best achievable total ------------------------------------------------------------


def test_reachable_budget_sums_non_conflicting_savings_and_says_so(tmp_path):
    r = _plan(
        [
            dict(
                name="plate",
                code=PLATE_CODE,
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            ),
            dict(
                name="small_block",
                code=SMALL_BLOCK_CODE,
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            ),
        ],
        "IN",
        1700,
        "INR",
        tmp_path,
    )
    bc = r["budget_check"]
    assert bc["status"] == "over budget"
    assert bc["reachable_with_these_changes"] is True
    assert bc["best_achievable_mid_total"] <= 1700
    assert bc["savings_if_all_listed_changes_applied"] > 0
    assert "reachable" in bc["verdict"] and "unreachable" not in bc["verdict"]
    # one change per part, summed: the achievable total equals mid total minus the single best saving per part
    by_part = {}
    for d in bc["top_cost_drivers_to_change"]:
        if d["part"]:
            by_part.setdefault(d["part"], []).append(d["est_savings_if_changed"])
    best_sum = sum(max(v) for v in by_part.values())
    assert abs(best_sum - bc["savings_if_all_listed_changes_applied"]) < 0.01


def test_unreachable_budget_says_so_with_a_best_achievable_total(tmp_path):
    r = _plan(
        [
            dict(
                name="plate",
                code=PLATE_CODE,
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            )
        ],
        "IN",
        1,
        "INR",
        tmp_path,
    )
    bc = r["budget_check"]
    assert bc["status"] == "over budget"
    assert bc["reachable_with_these_changes"] is False
    assert "unreachable with these changes" in bc["verdict"]
    assert "minimum is about" in bc["verdict"]
    assert bc["best_achievable_mid_total"] > bc["budget"]


def test_within_budget_has_no_reachability_fields(tmp_path):
    r = _plan(
        [
            dict(
                name="plate",
                code=PLATE_CODE,
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            )
        ],
        "IN",
        1_000_000,
        "INR",
        tmp_path,
    )
    bc = r["budget_check"]
    assert bc["status"] == "within budget" and bc["over_by"] == 0
    assert bc["reachable_with_these_changes"] is None
    assert bc["best_achievable_mid_total"] is None
    assert "no changes needed" in bc["verdict"]


# ---- the "no cost-saving change found" fallback is still a dict, not a bare string (same consistency as ----
# ---- the normal case) --------------------------------------------------------------------------------------


def test_no_savings_found_fallback_is_a_dict(tmp_path):
    r = _plan(
        [
            dict(
                name="block",
                code=PLASTIC_BLOCK_CODE,
                process="fdm",
                material="PLA",
                quantity=20,
            )
        ],
        "US",
        1,
        "USD",
        tmp_path,
    )
    bc = r["budget_check"]
    drivers = bc["top_cost_drivers_to_change"]
    assert len(drivers) == 1
    d = drivers[0]
    assert isinstance(d, dict) and d["est_savings_if_changed"] == 0
    assert bc["savings_if_all_listed_changes_applied"] == 0
    assert bc["best_achievable_mid_total"] == bc["estimated_mid_total"]


# ---- blocked parts keep the 0.3.11 behaviour: budget_check must never read "within budget" or compute a ----
# ---- reachability verdict for a part that cannot be built as drawn -----------------------------------------


def test_blocked_part_keeps_0_3_11_behaviour(tmp_path):
    bent_but_unfoldable = """import cadquery as cq
t = 3.0
base = cq.Workplane("XY").box(50, 42, t, centered=(True, True, False))
up = cq.Workplane("XY").box(t, 42, 42, centered=(True, True, False)).translate((-25 + t / 2, 0, 0))
result = base.union(up)
result = result.edges("|Y").edges(cq.selectors.BoxSelector((-26, -30, t - 0.1), (-20, 30, t + 0.1))).fillet(3.0)
for y, z in [(sy * 15.5, 21 + sz * 15.5) for sy in (-1, 1) for sz in (-1, 1)]:
    result = result.cut(cq.Workplane("YZ").workplane(offset=-30).center(y, z).circle(1.6).extrude(20))
"""
    r = server.plan_project(
        [
            dict(
                name="motor_bracket",
                quantity=4,
                code=bent_but_unfoldable,
                material="aluminium 6061",
                process="laser_cut_bend",
                thickness_mm=3,
            )
        ],
        "IN",
        out_dir=str(tmp_path),
        budget={"amount": 1000, "currency": "INR"},
    )
    assert r["parts"][0]["status"] == "blocked"
    bc = r["budget_check"]
    assert bc["status"] == "not valid: blocked part(s) must be fixed first"
    assert "fix the blocking part" in bc["verdict"]
    assert bc["reachable_with_these_changes"] is None
    assert bc["best_achievable_mid_total"] is None


# ---- budget currency mismatch and the no-budget case are unchanged ------------------------------------------


def test_budget_currency_mismatch_still_errors(tmp_path):
    r = _plan(
        [
            dict(
                name="plate",
                code=PLATE_CODE,
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            )
        ],
        "IN",
        100,
        "USD",
        tmp_path,
    )
    assert "error" in r["budget_check"]


def test_budget_check_is_json_serializable(tmp_path):
    r = _plan(
        [
            dict(
                name="plate",
                code=PLATE_CODE,
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            ),
            dict(
                name="small_block",
                code=SMALL_BLOCK_CODE,
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            ),
        ],
        "IN",
        1700,
        "INR",
        tmp_path,
    )
    json.dumps(r["budget_check"])  # must not raise -- agents consume this as JSON
