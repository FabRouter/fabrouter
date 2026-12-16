"""Regressions for what the 2026-12-15 agent evaluation (round 3) found: material_id not flowing to price/
label/finish, auto process + material_class "plastic" silently switching to metal, CNC-in-plastic priced like
metal, sheet-metal bends adding a flat per-part cost that ignores quantity, a blocked part passing
budget_check as "within budget", unknown alloys silently priced as a known one, and an FDM order minimum far
below a maker's own stated minimum. Reports: proof/agent_eval/r3/{hosted,students,drone,electronics}/
REPORT.md, FINDINGS.md."""

import cadquery as cq

from fabrouter import checker, pricing, server

MOTOR_BRACKET_NO_FLAT = """import cadquery as cq
t = 3.0
base = cq.Workplane("XY").box(50, 42, t, centered=(True, True, False))
up = cq.Workplane("XY").box(t, 42, 42, centered=(True, True, False)).translate((-25 + t / 2, 0, 0))
result = base.union(up)
result = result.edges("|Y").edges(cq.selectors.BoxSelector((-26, -30, t - 0.1), (-20, 30, t + 0.1))).fillet(3.0)
pts = [(sy * 15.5, 21 + sz * 15.5) for sy in (-1, 1) for sz in (-1, 1)]
for y, z in pts:
    result = result.cut(cq.Workplane("YZ").workplane(offset=-30).center(y, z).circle(1.6).extrude(20))
result = result.cut(cq.Workplane("YZ").workplane(offset=-30).center(0, 21).circle(11).extrude(20))
for y in (-15, 15):
    result = result.cut(cq.Workplane("XY").workplane(offset=-1).center(10, y).circle(2.6).extrude(6))
"""

ENCLOSURE_CODE = """import cadquery as cq
L, W, wall, fl, H = 75.0, 63.0, 3.0, 2.5, 18.0
b = cq.Workplane("XY").box(L, W, H, centered=(True, True, False)).edges("|Z").fillet(3)
cav = cq.Workplane("XY").workplane(offset=fl).rect(L - 2 * wall, W - 2 * wall).extrude(H)
result = b.cut(cav)
"""


# ---- A1. shelf_bracket/l_bracket material_id must flow to price, label and finish, not just the check rule


def test_shelf_bracket_material_id_flows_to_price_label_and_finish(tmp_path):
    al = server.design_part(
        "shelf_bracket", {"material_id": 0}, str(tmp_path / "al"), quantity=10, country="US"
    )
    steel = server.design_part(
        "shelf_bracket", {"material_id": 1}, str(tmp_path / "steel"), quantity=10, country="US"
    )
    assert al["material"] == "Al 6061-T6" and al["meta"]["finish"] == "anodised"
    assert steel["material"] == "mild steel" and steel["meta"]["finish"] == "none (deburr)"
    assert steel["estimate"]["material"] == "mild steel"
    assert al["estimate"]["unit_price"] != steel["estimate"]["unit_price"]
    assert "anodised" not in steel["summary"]


def test_l_bracket_material_id_flows_to_price_label_and_finish(tmp_path):
    steel = server.design_part("l_bracket", {"material_id": 2}, str(tmp_path), quantity=5, country="US")
    assert steel["material"] == "stainless steel 304" and steel["meta"]["finish"] == "as machined"
    assert steel["estimate"]["material"] == "stainless steel 304"


# ---- A4. auto process + material_class "plastic" + a thread callout must not silently switch to metal -----


def test_auto_process_with_plastic_class_and_thread_callout_stays_plastic(tmp_path):
    r = server.build_part(
        ENCLOSURE_CODE,
        name="enc_base",
        process="auto",
        material_class="plastic",
        quantity=20,
        country="US",
        expects_hollow=True,
        out_dir=str(tmp_path),
        callouts=[{"hole_dia": 2.1, "thread": "M2.5x0.45"}],
    )
    mat = pricing.material_for(None, r["process"], "plastic")[0]
    assert mat.kind == "plastic"
    assert r["estimate"]["material"] == mat.name


# ---- B. CNC in plastic must use plastic stock/machining rates, not come out priced like metal -------------


def test_cnc_plastic_prices_below_cnc_metal_for_the_same_part():
    part = cq.Workplane().box(75, 63, 18).faces(">Z").workplane().rect(69, 57).cutBlind(-15.5).val()
    rep = checker.check(part, "cnc_milling")
    abs_e = pricing.estimate(part, "cnc_milling", 20, "US", "ABS", rep)
    al_e = pricing.estimate(part, "cnc_milling", 20, "US", "aluminium 6061", rep)
    assert abs_e["unit_price"][0] < al_e["unit_price"][0] * 0.9
    assert abs_e["unit_price"][1] < al_e["unit_price"][1] * 0.9


# ---- A5. sheet-metal bends must not add a flat per-part extra that ignores quantity, and must be listed -----
# as a cost driver


def test_bend_cost_shrinks_with_quantity_and_is_listed_as_a_driver():
    part = server.TEMPLATES["sheet_flange_plate"].make().val()
    rep = checker.check(part, "laser_cut_bend")
    e1 = pricing.estimate(part, "laser_cut_bend", 1, "US", "mild steel", rep)
    e500 = pricing.estimate(part, "laser_cut_bend", 500, "US", "mild steel", rep)
    assert any("bend" in d for d in e1["cost_drivers"])
    mid500 = sum(e500["unit_price"]) / 2
    assert e500["breakdown_mid"]["extras_per_part"] < 0.2 * mid500


# ---- A8. a blocked part must never pass budget_check as "within budget" ------------------------------------


def test_blocked_part_is_not_within_budget(tmp_path):
    r = server.plan_project(
        [
            dict(
                name="motor_bracket",
                quantity=4,
                code=MOTOR_BRACKET_NO_FLAT,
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
    assert r["budget_check"]["status"] != "within budget"


# ---- A9. unknown alloys (e.g. "aluminium 1050") must not be silently priced as a known one with -----------
# material_source "given"


def test_unknown_alloy_is_flagged_as_an_assumption():
    part = cq.Workplane().box(60, 40, 10).val()
    rep = checker.check(part, "cnc_milling")
    e = pricing.estimate(part, "cnc_milling", 20, "US", "aluminium 1050", rep)
    assert e["material"] == "aluminium 6061" and e["material_source"] != "given"
    assert any("1050" in w for w in e.get("warnings", []))
    known = pricing.estimate(part, "cnc_milling", 20, "US", "aluminium 6061", rep)
    assert known["material_source"] == "given"


# ---- A11. the generic order minimum must surface a maker's own higher stated minimum when one is known -----


def test_fdm_order_minimum_surfaces_known_maker_minimum(tmp_path):
    code = "import cadquery as cq\nresult = cq.Workplane().box(20, 15, 8)"
    r = server.build_part(
        code, name="sensor_mount", process="fdm", material="PETG", quantity=1, country="IN",
        out_dir=str(tmp_path),
    )
    assert any("249" in w and "Unique3D" in w for w in r["estimate"].get("warnings", []))
    r_us = server.build_part(
        code, name="sensor_mount_us", process="fdm", material="PETG", quantity=1, country="US",
        out_dir=str(tmp_path / "us"),
    )
    assert not any("minimum order" in w for w in r_us["estimate"].get("warnings", []))
