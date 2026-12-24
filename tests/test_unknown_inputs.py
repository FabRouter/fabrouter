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


def test_a_refusal_is_logged_without_the_input_names(monkeypatch, capsys) -> None:
    monkeypatch.setitem(server.HOSTED, "on", True)
    call("design_part", template="motor_plate", secret_project_name="x")
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["status"] == "tool_error" and line["asked"] == {"template": "motor_plate"}
    assert "secret" not in json.dumps(line)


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
