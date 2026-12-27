"""Inputs a tool does not have are refused, not dropped: a misspelt size must never come back as a passing part."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import pytest

from fabrouter import server
from fabrouter.parts import motor_plate


def call(name: str, **arguments: Any) -> tuple[dict, bool]:
    r = asyncio.run(server.server.call_tool(name, arguments))
    return json.loads(r.content[0].text), bool(r.is_error)


def test_misspelt_parameters_are_refused(tmp_path) -> None:
    r, is_error = call("design_part", template="motor_plate", params={"thickness": 5}, out_dir=str(tmp_path))
    assert is_error and "params" in r["error"] and "Did you mean parameters" in r["fix"]
    assert not list(tmp_path.iterdir())


def test_design_part_says_where_sizes_material_and_process_go() -> None:
    r, _ = call("design_part", template="motor_plate", thickness=5, material="aluminium 6061", process="cnc_milling")
    assert "Put thickness inside parameters" in r["fix"] and "estimate_cost" in r["fix"]


def test_any_tool_refuses_and_lists_its_inputs() -> None:
    r, is_error = call("find_makers", process="fdm", contry="IN")
    assert is_error and "Did you mean country" in r["fix"]


@pytest.mark.parametrize("arguments", [{"_meta": {"a": 1}}, {"note": None}])
def test_client_metadata_and_nulls_are_allowed(arguments: dict) -> None:
    r, is_error = call("find_makers", process="fdm", country="IN", **arguments)
    assert not is_error and "error" not in r


def test_a_tool_without_inputs_accepts_a_dummy_one() -> None:
    r, is_error = call("start_here", random_string="x")
    assert not is_error and "what" in r


def test_a_refusal_is_logged_without_unknown_names(monkeypatch, capsys) -> None:
    monkeypatch.setitem(server.HOSTED, "on", True)
    call("design_part", template="motor_plate", secret_project_name="x")
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["status"] == "tool_error" and line["asked"] == {"template": "motor_plate"}
    assert "secret" not in json.dumps(line) and line["reason"] == "unknown input: ~"


def logged_reason(monkeypatch, capsys, tool: str, /, **arguments: Any) -> str:
    monkeypatch.setitem(server.HOSTED, "on", True)
    capsys.readouterr()
    try:
        asyncio.run(server.server.call_tool(tool, arguments))
    except Exception:  # input the MCP library rejects is raised here and answered by the server
        pass
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith('{"event": "tool_call"')]
    return lines[-1]["reason"]


REVOLVED = {"base": {"type": "revolve", "points": [[0, 0], [10, 0], [10, 30], [0, 30]]}}


def test_the_reason_names_a_near_miss_or_one_of_our_inputs(monkeypatch, capsys) -> None:
    assert logged_reason(monkeypatch, capsys, "custom_part", spec=REVOLVED, tolerance=0.1,
                         acme_pump_project="x") == "unknown input: tolerance, ~"
    assert logged_reason(monkeypatch, capsys, "design_part", template="motor_plate",
                         thickness=5) == "unknown input: thickness"


def test_the_reason_says_what_was_wrong_without_the_callers_values(monkeypatch, capsys) -> None:
    r = logged_reason(monkeypatch, capsys, "custom_part", name="hinge for water pump", process="cnc_turning",
                      spec={"base": {"type": "revolve", "profile": [[0, 0], [12.34, 0]]}})
    assert r == "base.points must be a list of # to # [a, b] pairs"
    r = logged_reason(monkeypatch, capsys, "custom_part", spec="hinge for Zyxcorp 4471")
    assert r.startswith("invalid input: spec")
    assert not re.search(r"hinge|zyxcorp|4471|input_value", r, re.I)


@pytest.mark.parametrize("message, arguments, expected", [
    ("cannot read 'plate for hole test'", {"name": "plate for hole test"}, "cannot read '~'"),
    ("cannot read plate_for_hole_test.step", {"name": "plate for hole test"}, "cannot read ~.step"),
    ("no file at https://example.com/private/plate.step", {}, "no file at ~"),
    ("process must be cnc_turning", {"process": "cnc_turning"}, "process must be cnc_turning"),
    ("thickness 4.25 mm is too small for Zyxcorp Müller", {}, "thickness # mm is too small for ~ ~"),
])
def test_a_reason_keeps_our_words_only(message: str, arguments: dict, expected: str) -> None:
    assert server._refusal_reason(message, arguments) == expected


def test_a_call_that_worked_has_no_reason(monkeypatch, capsys) -> None:
    monkeypatch.setitem(server.HOSTED, "on", True)
    call("find_makers", process="fdm", country="IN")
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith('{"event": "tool_call"')]
    assert lines[-1]["status"] == "ok" and "reason" not in lines[-1]


def test_a_part_in_a_list_is_checked_too(tmp_path) -> None:
    r = server.plan_project([{"name": "a", "template": "motor_plate", "params": {"thickness": 5}}], country="IN",
                            out_dir=str(tmp_path))
    text = json.dumps(r)
    assert "unknown field(s) params" in text and "Did you mean parameters" in text


def test_a_check_assembly_part_list_still_plans(tmp_path) -> None:
    r = server.plan_project([{"name": "a", "template": "motor_plate", "placement": [0, 0, 0]}], country="IN",
                            out_dir=str(tmp_path))
    assert "unknown field" not in json.dumps(r)


@pytest.mark.parametrize("sizes", [{"thickness": 5}, {"thickness": 4, "mount_hole_dia": 5.3},
                                   {"mount_hole_dia": 9.333}])
def test_the_inset_error_names_a_value_that_works(sizes: dict) -> None:
    with pytest.raises(ValueError, match="mount_hole_inset") as e:
        motor_plate.make(**sizes)
    least = float(re.search(r"at least ([0-9.]+) mm", str(e.value)).group(1))
    assert motor_plate.make(**sizes, mount_hole_inset=least).val().isValid()
