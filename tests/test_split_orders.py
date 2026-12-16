"""Regressions for proof/agent_eval/r3 FINDINGS.md item D2 (drone/electronics/students REPORT.md):
1. request_quotes favoured makers that cover the WHOLE order and left out local/domestic process
   specialists (a Hyderabad laser shop, a Mumbai turner, US sheet shops SendCutSend/OSH Cut) even when
   they would have given a part more quotes or better local coverage. It should propose a split across
   specialists (per process) alongside any one-stop option, with at least 2 makers per part where the
   directory allows, and show the routing (which maker gets which parts, and why).
2. request_quotes had no notion of a deadline: it could not flag a maker whose own lead time (or the
   part's price estimate) plus shipping time would miss a stated date, and kept offering cross-border
   makers even when a deadline left no time for international shipping.
"""

import datetime

from fabrouter import server


def test_domestic_sheet_specialists_are_not_crowded_out_by_global_marketplaces():
    # A US buyer with no city: Hubs and Xometry alone make the whole order (laser_cut_bend + sls_mjf), so
    # the OLD routing stopped there and never asked SendCutSend or OSH Cut -- real sheet-metal specialists
    # -- for the laser_cut_bend part at all.
    r = server.request_quotes(
        [
            dict(
                name="bracket",
                template="sheet_flange_plate",
                quantity=20,
                material="steel",
            ),
            dict(name="enclosure_base", template="enclosure", quantity=20),
        ],
        "US",
        out_dir="/tmp/fabrouter_test_split_us",
    )
    names = {m["name"] for m in r["makers"]}
    assert {"SendCutSend", "OSH Cut"} & names, r["makers"]
    bracket_makers = [m["name"] for m in r["makers"] if "bracket" in m["parts"]]
    assert len(bracket_makers) >= 2


def test_every_part_gets_at_least_two_makers_where_the_directory_allows():
    r = server.request_quotes(
        [
            dict(
                name="plate",
                template="sheet_flange_plate",
                quantity=20,
                material="steel",
            ),
            dict(name="shaft", template="standoff", quantity=20, material="aluminium"),
            dict(name="bracket", template="l_bracket", quantity=20),
        ],
        "IN",
        city="Hyderabad",
        max_makers=15,
        out_dir="/tmp/fabrouter_test_split_hyd",
    )
    for part in ("plate", "shaft", "bracket"):
        covering = [m["name"] for m in r["makers"] if part in m["parts"]]
        assert len(covering) >= 2, (part, covering)


def test_mumbai_local_turner_gap_still_reported_and_local_shop_still_first():
    # Regression guard: the split-order fill must not push the local shop out of first place (it ranks
    # first in plan["makers_by_process"] already) or stop reporting a genuine local gap.
    r = server.request_quotes(
        [
            dict(name="plate", template="motor_plate", quantity=50),
            dict(name="spacer", template="standoff", quantity=500),
        ],
        "IN",
        city="Mumbai",
        out_dir="/tmp/fabrouter_test_split_mumbai",
    )
    assert r["makers"][0]["city"] == "Mumbai" and r["makers"][0]["parts"] == ["plate"]
    assert r["no_local_maker_for"] == ["cnc_turning"]


def test_routing_shows_which_maker_gets_which_parts_and_why():
    r = server.request_quotes(
        [
            dict(
                name="plate",
                template="sheet_flange_plate",
                quantity=20,
                material="steel",
            ),
            dict(name="shaft", template="standoff", quantity=20, material="aluminium"),
        ],
        "IN",
        city="Hyderabad",
        out_dir="/tmp/fabrouter_test_routing",
    )
    routing = {row["process"]: row for row in r["routing"]}
    assert routing["laser_cut_bend"]["parts"] == ["plate"]
    assert routing["cnc_turning"]["parts"] == ["shaft"]
    assert all(row["makers"] for row in routing.values())
    assert all(m["reason"] for row in routing.values() for m in row["makers"])
    for m in r["makers"]:
        assert m["why"] and set(m["why"]) <= {"laser_cut_bend", "cnc_turning"}
        assert all(m["why"].values())


def test_needed_by_and_deadline_days_are_mutually_exclusive_and_validated():
    part = [dict(name="x", template="standoff", quantity=1)]
    assert "error" in server.request_quotes(
        part,
        "IN",
        needed_by="2027-01-01",
        deadline_days=5,
        out_dir="/tmp/fabrouter_test_dl_bad1",
    )
    assert "error" in server.request_quotes(
        part, "IN", needed_by="not-a-date", out_dir="/tmp/fabrouter_test_dl_bad2"
    )
    assert "error" in server.request_quotes(
        part, "IN", needed_by="2000-01-01", out_dir="/tmp/fabrouter_test_dl_bad3"
    )


def test_deadline_appears_on_rfq_and_messages_even_without_free_text_deadline():
    target = (datetime.date.today() + datetime.timedelta(days=9)).isoformat()
    r = server.request_quotes(
        [dict(name="x", template="standoff", quantity=1)],
        "IN",
        needed_by=target,
        out_dir="/tmp/fabrouter_test_dl_rfq",
    )
    rfq = open(r["files"]["rfq_sheet"]).read()
    assert target in rfq
    assert any(target in m["message"] for m in r["makers"])
    assert r["deadline"]["needed_by"] == target and r["deadline"]["available_days"] == 9


def test_makers_own_stated_lead_time_is_used_over_the_generic_estimate():
    # Unique3D states its own lead time (2-3 working days FDM) in makers.json; a tight deadline must flag
    # it using THAT number, not silently fall back to the part's generic price-estimate lead time.
    r = server.request_quotes(
        [dict(name="knob", template="d_shaft_knob", quantity=5)],
        "IN",
        deadline_days=1,
        out_dir="/tmp/fabrouter_test_dl_source",
    )
    u = next(m for m in r["makers"] if m["name"] == "Unique3D")
    assert (
        u.get("deadline_risk") and "maker's stated lead time" in u["deadline_risk"][0]
    )


def test_short_deadline_drops_cross_border_makers_but_keeps_a_sole_survivor():
    # GB + cnc_turning: only cross-border services (Xometry, Hubs, JLC3DP) reach GB for this process. A
    # 2-day deadline is far short of the cross-border shipping default, so all but one must be dropped --
    # dropping every last one would leave the part with no maker to ask at all.
    plan = server.plan_project(
        [dict(name="shaft", template="standoff", quantity=5)], "GB"
    )
    assert all(
        n in {"JLC3DP / JLCCNC", "Protolabs Network (Hubs)", "Xometry"}
        for n in plan["makers_by_process"]["cnc_turning"]
    )
    r = server.request_quotes(
        [dict(name="shaft", template="standoff", quantity=5)],
        "GB",
        deadline_days=2,
        out_dir="/tmp/fabrouter_test_dl_cb",
    )
    assert len(r["makers"]) == 1 and r["makers"][0]["cross_border"] is True
    assert len(r["deadline"]["dropped_cross_border"]) == 2


def test_dropping_cross_border_never_discards_a_domestic_specialist():
    r = server.request_quotes(
        [
            dict(
                name="bracket",
                template="sheet_flange_plate",
                quantity=20,
                material="steel",
            )
        ],
        "US",
        deadline_days=3,
        out_dir="/tmp/fabrouter_test_dl_domestic_kept",
    )
    names = {m["name"] for m in r["makers"]}
    assert {"SendCutSend", "OSH Cut"} <= names
    assert "dropped_cross_border" in r["deadline"]
