"""Regressions for what the 2026-12-15 agent evaluation found in find_makers/plan_project/request_quotes
(reports in proof/agent_eval/r2/{hosted,students,drone}/REPORT.md):
1. find_makers's summary named makers from a different city than it claimed ("2 in Hyderabad" listing a
   Bengaluru/Mumbai shop) because the count and the example names came from different lists.
2. Makers were offered regardless of their own stated material, max sheet thickness, bending capability or
   minimum quantity/order value.
3. Overseas marketplaces (Hubs, Xometry) were not distinguished from local makers and could rank ahead of them.
4. A kept maker's stated minimum order charge was not exposed.
"""
import re

from fabrouter import server


def test_city_named_examples_match_the_stated_city_and_count():
    r = server.find_makers("laser_cut_bend", "IN", city="Hyderabad")
    in_city = [m for m in r["makers"] if (m.get("city") or "").split("(")[0].strip().lower() == "hyderabad"]
    n = int(re.search(r"(\d+) in Hyderabad", r["summary"]).group(1))
    assert n == len(in_city)
    named = re.search(r"in Hyderabad: ([^.]+)\.", r["summary"]).group(1).split(", ")
    assert all(name in {m["name"] for m in in_city} for name in named), r["summary"]
    assert "NEX-G" not in r["summary"] and "Imaginarium" not in r["summary"]  # Bengaluru / Mumbai, not Hyderabad


def test_city_match_is_exact_not_a_substring():
    # "Delhi" must not pull in Sonipat/Faridabad shops whose city field only has "(Delhi NCR)" as a region.
    r = server.find_makers("laser_cut_bend", "IN", city="Delhi")
    assert not any((m.get("city") or "").split("(")[0].strip().lower() == "delhi" for m in r["makers"])
    assert "none in that city" in r["summary"]


def test_material_outside_a_makers_stated_list_is_excluded():
    names_steel = {m["name"] for m in server.find_makers("laser_cut_bend", "IN", material="mild steel")["makers"]}
    names_alu = {m["name"] for m in server.find_makers("laser_cut_bend", "IN", material="aluminium")["makers"]}
    assert "Regal Profile" in names_steel  # states mild steel only
    assert "Regal Profile" not in names_alu


def test_thickness_over_a_makers_stated_max_is_excluded():
    thin = server.find_makers("laser_cut_bend", "IN", material="aluminium", thickness_mm=5)["makers"]
    thick = server.find_makers("laser_cut_bend", "IN", material="aluminium", thickness_mm=10)["makers"]
    assert any(m["name"] == "NEX-G Laser Fab" for m in thin)  # states Al up to 8 mm
    assert not any(m["name"] == "NEX-G Laser Fab" for m in thick)


def test_laser_only_shop_is_excluded_when_the_part_needs_bending():
    flat = server.find_makers("laser_cut_bend", "IN", material="mild steel", needs_bending=False)["makers"]
    bent = server.find_makers("laser_cut_bend", "IN", material="mild steel", needs_bending=True)["makers"]
    assert any(m["name"] == "Regal Profile" for m in flat)  # laser cutting only, states no bending
    assert not any(m["name"] == "Regal Profile" for m in bent)


def test_quantity_below_a_makers_stated_minimum_is_excluded():
    small = server.find_makers("laser_cut_bend", "IN", material="aluminium", quantity=5)["makers"]
    large = server.find_makers("laser_cut_bend", "IN", material="aluminium", quantity=25)["makers"]
    assert not any(m["name"] == "247 Cut Bend (Rishi Laser)" for m in small)  # states 20+ for aluminium
    assert any(m["name"] == "247 Cut Bend (Rishi Laser)" for m in large)


def test_uncertain_bending_is_kept_with_a_reason_not_silently_assumed():
    r = server.find_makers("laser_cut_bend", "IN", material="mild steel", needs_bending=True)
    by_name = {m["name"]: m for m in r["makers"]}
    assert "Khan Steels & Profile" in by_name  # notes never say whether it bends
    assert by_name["Khan Steels & Profile"].get("capability_note")
    assert "bend" in by_name["Khan Steels & Profile"]["capability_note"].lower()
    # a maker whose notes DO state bending gets no such note
    assert not by_name.get("Venus Metal Craft", {}).get("capability_note")


def test_min_order_value_is_exposed_from_a_makers_notes():
    r = server.find_makers("laser_cut_bend", "IN", material="mild steel")
    by_name = {m["name"]: m for m in r["makers"]}
    assert by_name["Regal Profile"]["min_order_value"] == {"amount": 5000, "currency": "INR"}
    assert "min_order_value" not in by_name.get("iMake", {})  # nothing stated: nothing invented


def test_cross_border_makers_are_flagged_and_rank_after_domestic_ones():
    r = server.find_makers("cnc_milling", "IN")
    by_name = {m["name"]: m for m in r["makers"]}
    assert by_name["iMake"]["cross_border"] is False
    assert by_name["Xometry"]["cross_border"] is True
    first_cross_border = next(i for i, m in enumerate(r["makers"]) if m["cross_border"])
    last_domestic = max(i for i, m in enumerate(r["makers"]) if not m["cross_border"])
    assert first_cross_border > last_domestic


def test_bent_part_drops_the_no_bending_maker_from_plan_and_request_quotes():
    plan = server.plan_project(
        [dict(name="bracket", template="sheet_flange_plate", quantity=10, material="steel")], "IN")
    assert "Regal Profile" not in plan["makers_by_process"]["laser_cut_bend"]
    assert "Regal Profile" not in plan["one_stop_makers"]
    detail = plan["makers_detail"]
    assert all("cross_border" in d for d in detail.values())


def test_request_quotes_exposes_cross_border_and_capability_fields_per_maker(tmp_path):
    r = server.request_quotes(
        [dict(name="bracket", template="sheet_flange_plate", quantity=10, material="steel")],
        "IN", out_dir=str(tmp_path))
    assert r["ready"]
    for m in r["makers"]:
        assert "cross_border" in m and "capability_note" in m and "min_order_value" in m
    assert not any(m["name"] == "Regal Profile" for m in r["makers"])


def test_india_has_enough_domestic_shops_for_one_stainless_turned_part():
    r = server.find_makers("cnc_turning", "IN", quantity=1, material="stainless steel 303")
    domestic = [m for m in r["makers"] if not m["cross_border"]]
    assert len(domestic) >= 10, [m["name"] for m in domestic]
    assert r["makers"][: len(domestic)] == domestic  # overseas services come after every Indian shop


def test_makers_entries_are_complete_and_unique():
    makers = server.MAKERS["makers"]
    assert len({m["name"] for m in makers}) == len(makers)
    for m in makers:
        assert m["url"].startswith("https://") and m["processes"] and m["notes"], m["name"]
        assert m["kind"] in {"local_shop", "online_quote", "online_instant_quote", "marketplace"}, m["name"]
