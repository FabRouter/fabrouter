"""The FabRouter project file: the schema, the documented example, and plan_project reading it."""

import asyncio
import base64
import json
import pathlib
import shutil
import zipfile

import cadquery as cq
import jsonschema
import pytest
from starlette.testclient import TestClient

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
                                             "expects_hollow", "callouts", "features", "spec", "placement"}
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
    assert "cannot read local files" in r["error"] and "contents" in r["fix"]


COLLAR = {"base": {"type": "revolve", "points": [[5, 0], [10, 0], [10, 30], [5, 30]]}}
BASE = "https://fr.example.test"


@pytest.fixture
def hosted(tmp_path, monkeypatch):
    (tmp_path / "files").mkdir()
    for k, v in dict(on=True, files_dir=tmp_path / "files", public_url=BASE, bucket=None).items():
        monkeypatch.setitem(server.HOSTED, k, v)
    monkeypatch.setenv("FABROUTER_DEMAND_LOG", "off")
    return tmp_path


def _saved(r: dict) -> dict:
    """The saved project a result links to, as the person would keep it."""
    url = r["project_file"]
    doc = json.loads(server._local_file(url).read_text() if server.HOSTED["on"] else pathlib.Path(url).read_text())
    assert _valid(doc), doc
    return doc


def _facts(r: dict) -> list:
    return [(p["name"], p["process"], p["quantity"], round(p["check"]["facts"]["volume_mm3"], 1),
             p["estimate"]["total"]) for p in r["parts"]]


def test_custom_part_in_a_plan_matches_custom_part(tmp_path):
    one = server.custom_part(spec=COLLAR, name="collar", quantity=2, country="IN", out_dir=str(tmp_path / "a"))
    r = server.plan_project(parts=[{"name": "collar", "spec": COLLAR, "quantity": 2}], country="IN",
                            out_dir=str(tmp_path / "b"))
    assert r["parts"][0]["status"] == "ok", r["parts"][0]
    assert r["parts"][0]["estimate"]["total"] == one["estimate"]["total"]


def test_a_spec_that_cannot_be_built_whole_is_not_priced(tmp_path):
    bad = {**COLLAR, "edges": [{"type": "fillet", "edges": "all", "size_mm": 50}]}
    r = server.plan_project(parts=[{"name": "a", "spec": bad}, {"name": "b", "spec": {"bose": 1}},
                                   {"name": "c", "spec": "collar"}], country="IN", out_dir=str(tmp_path))
    assert [p["status"] for p in r["parts"]] == ["error"] * 3
    assert "could not be built" in r["parts"][0]["error"]
    assert "unknown spec keys" in r["parts"][1]["error"]
    assert "project_file" not in r  # half a design must not be saved as the whole


def test_hosted_design_comes_back_from_the_saved_file(hosted):
    step = hosted / "block.step"
    cq.exporters.export(cq.Workplane().box(40, 30, 12), str(step))
    hole = [{"type": "hole", "face": "top", "x": 0, "y": 0, "dia_mm": 6}]
    first = server.plan_project(country="IN", city="Hyderabad", budget={"amount": 9000, "currency": "INR"}, parts=[
        {"name": "collar", "spec": COLLAR, "quantity": 4, "process": "cnc_turning", "material": "stainless steel 304"},
        {"name": "plate", "template": "motor_plate", "quantity": 2, "placement": {"translate": [0, 0, 5]}},
        {"name": "block", "step_base64": base64.b64encode(step.read_bytes()).decode(), "features": hole}])
    assert "project_file" in first["next_step"] and first["project_file"].endswith(".fabrouter.json")
    doc = _saved(first)
    assert "budget" not in doc and doc["city"] == "Hyderabad"
    assert doc["parts"][1]["placement"] == {"translate": [0, 0, 5]}
    link = first["project_file"]
    for source in (doc, json.dumps(doc), link):  # an object, the file's text, or this server's own link
        again = server.plan_project(project_file=source)
        assert _facts(again) == _facts(first)
    shutil.rmtree(server.HOSTED["files_dir"])  # a week later: every link is dead, the saved file still works
    server.HOSTED["files_dir"].mkdir()
    assert _facts(server.plan_project(project_file=doc)) == _facts(first)
    assert "expired" in server.plan_project(project_file=link)["error"]


def test_step_url_is_saved_as_the_step_itself(hosted):
    url = server.custom_part(spec=COLLAR, name="collar")["files"]["step"]
    doc = _saved(server.plan_project(parts=[{"name": "collar", "step_url": url}], country="US"))
    assert "step_url" not in doc["parts"][0] and doc["parts"][0]["step_base64"]
    assert not list(server.HOSTED["files_dir"].rglob("*_source.step"))


def test_single_part_tools_save_a_project_too(hosted):
    a = server.custom_part(spec=COLLAR, name="collar", quantity=3, country="DE", process="cnc_turning")
    assert _saved(a)["parts"] == [{"name": "collar", "spec": COLLAR, "quantity": 3, "process": "cnc_turning"}]
    assert _saved(a)["country"] == "DE" and "24 hours" in a["next_step"]
    b = server.design_part("motor_plate", parameters={"width": 80}, quantity=5, country="IN")
    assert _saved(b)["parts"] == [{"name": "motor_plate", "template": "motor_plate", "parameters": {"width": 80},
                                   "quantity": 5}]
    assert _facts(server.plan_project(project_file=_saved(b)))[0][4] == b["estimate"]["total"]
    skipped = server.custom_part(spec=COLLAR, features=[{"type": "hole", "face": "nowhere", "dia_mm": 3}])
    assert "project_file" not in skipped


def test_project_file_is_downloadable(hosted):
    url = server.custom_part(spec=COLLAR, name="collar")["project_file"]
    with TestClient(server.http_app("0.0.0.0")) as c:
        got = c.get(url[len(BASE):])
    assert got.status_code == 200 and got.json()["parts"][0]["name"] == "collar"


def test_step_files_too_big_to_embed_are_said_so(hosted, monkeypatch):
    url = server.custom_part(spec=COLLAR, name="collar")["files"]["step"]
    monkeypatch.setattr(server, "MAX_STEP_BYTES", 1000)
    r = server.plan_project(parts=[{"name": "collar", "step_url": url}], country="US")
    assert "project_file" not in r and "3 MB" in r["project_note"]


def test_local_project_points_at_the_persons_own_cad_file(tmp_path):
    step = tmp_path / "block.step"
    cq.exporters.export(cq.Workplane().box(30, 20, 10), str(step))
    r = server.plan_project(parts=[{"name": "block", "step_path": str(step)}], country="US",
                            out_dir=str(tmp_path / "out"))
    assert _saved(r)["parts"][0]["step_path"] == str(step.resolve())
    data = base64.b64encode(step.read_bytes()).decode()
    r = server.plan_project(parts=[{"name": "block", "step_base64": data}], country="US", out_dir=str(tmp_path / "o2"))
    assert _saved(r)["parts"][0]["step_path"] == "block_source.step"
    assert _facts(server.plan_project(project_file=r["project_file"])) == _facts(r)


def test_a_returning_design_is_counted_and_nothing_more(hosted, capsys):
    doc = {"fabrouter": 1, "name": "Zyxcorp pump", "country": "IN", "parts": [{"name": "zyxcorp", "spec": COLLAR}]}
    asyncio.run(server.server.call_tool("plan_project", {"project_file": doc}))
    line = [x for x in capsys.readouterr().out.splitlines() if x.startswith('{"event": "tool_call"')][-1]
    assert json.loads(line)["saved"] is True and "yxcorp" not in line


def test_quote_pack_leaves_the_project_file_out(hosted):
    r = server.request_quotes(parts=[{"name": "collar", "spec": COLLAR, "process": "cnc_turning"}], country="IN")
    with zipfile.ZipFile(server._local_file(r["files"]["rfq_zip"])) as z:
        assert z.namelist() and not [n for n in z.namelist() if "fabrouter.json" in n]


def test_assembly_takes_custom_specs(tmp_path):
    r = server.check_assembly(out_dir=str(tmp_path), parts=[
        {"name": "a", "spec": COLLAR}, {"name": "b", "spec": COLLAR, "placement": {"translate": [0, 0, 40]}}])
    assert "error" not in r, r
