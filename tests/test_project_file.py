"""The FabRouter project file: the schema, the documented example, and plan_project reading it."""

import json
import pathlib

import cadquery as cq
import jsonschema
import pytest

from fabrouter import server

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "src/fabrouter/schemas/project-v1.json").read_text())
EXAMPLE = ROOT / "docs/examples/motor-mount.fabrouter.json"


def _valid(doc) -> bool:
    try:
        jsonschema.validate(doc, SCHEMA)
        return True
    except jsonschema.ValidationError:
        return False


def test_schema_is_valid_and_matches_the_server():
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA["$id"] == server.PROJECT_SCHEMA
    keys = set(SCHEMA["$defs"]["part"]["properties"])
    assert keys == set(server._SPEC_TEXT) | {"quantity", "parameters", "tolerance_mm", "thickness_mm",
                                             "expects_hollow", "callouts", "features"}
    assert SCHEMA["properties"]["parts"]["maxItems"] == server.MAX_PROJECT_PARTS
    procs = set(SCHEMA["$defs"]["part"]["properties"]["process"]["enum"])
    assert procs == {"auto"} | set(server.checker.PROCESS_RULES)


def test_schema_catches_mistakes():
    ok = {"fabrouter": 1, "country": "IN", "parts": [{"name": "a", "template": "l_bracket"}]}
    assert _valid(ok)
    assert not _valid({**ok, "parts": [{"name": "a", "template": "l_bracket", "code": "x"}]})  # two sources
    assert not _valid({**ok, "parts": [{"name": "a"}]})  # no source
    assert not _valid({**ok, "parts": [{"name": "a", "template": "l_bracket", "quantitiy": 3}]})  # typo
    assert not _valid({**ok, "fabrouter": 2})


def test_example_is_valid_and_plans(tmp_path):
    assert _valid(json.loads(EXAMPLE.read_text()))
    r = server.plan_project(project_file=str(EXAMPLE), out_dir=str(tmp_path))
    assert "error" not in r, r
    assert [p["name"] for p in r["parts"]] == ["motor_plate", "bracket"]
    assert all(p["status"] == "ok" for p in r["parts"]), [p.get("error") for p in r["parts"]]
    assert r["estimated_cost"]["currency"] == "INR"


def test_step_path_relative_to_file_and_overrides(tmp_path):
    d = tmp_path / "proj"
    (d / "cad").mkdir(parents=True)
    cq.exporters.export(cq.Workplane().box(30, 20, 10), str(d / "cad" / "block.step"))
    f = d / "block.fabrouter.json"
    f.write_text(json.dumps({"fabrouter": 1, "country": "IN",
                             "parts": [{"name": "block", "step_path": "cad/block.step", "process": "cnc_milling"}]}))
    r = server.plan_project(project_file=str(f), country="US", out_dir=str(tmp_path / "out"))
    assert r["parts"][0]["status"] == "ok", r["parts"][0]
    assert r["estimated_cost"]["currency"] == "USD"  # the argument wins over the file


@pytest.mark.parametrize("text,needle", [
    ("{not json", "line 1"),
    ('{"fabrouter": 2, "country": "IN", "parts": []}', "unsupported project format"),
    ('{"fabrouter": 1, "country": "IN"}', "parts list"),
])
def test_bad_files(tmp_path, text, needle):
    f = tmp_path / "p.json"
    f.write_text(text)
    r = server.plan_project(project_file=str(f))
    assert needle in r["error"] and r["fix"]


def test_missing_country_and_hosted(tmp_path, monkeypatch):
    r = server.plan_project(parts=[{"name": "a", "template": "l_bracket"}])
    assert r["error"] == "country is required"
    monkeypatch.setitem(server.HOSTED, "on", True)
    r = server.plan_project(project_file=str(EXAMPLE))
    assert "cannot read local files" in r["error"]
