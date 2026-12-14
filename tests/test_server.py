import asyncio, json, os, pathlib
os.environ["FABROUTER_DEMAND_LOG"] = "/tmp/_vm_never_used"  # overridden per test


def _call(server, name, args):
    res = asyncio.run(server.call_tool(name, args))
    return res


def test_tools_listed():
    from fabrouter import server
    names = {t.name for t in asyncio.run(server.server.list_tools())}
    assert {"list_templates", "design_part", "check_part", "find_makers"} <= names


def test_design_and_check(tmp_path):
    from fabrouter import server
    r = server.design_part("sheet_flange_plate", {"length": 120}, str(tmp_path))
    assert r["check"]["ok"] and pathlib.Path(r["files"]["step"]).exists()
    assert pathlib.Path(r["files"]["flat_dxf"]).exists()
    c = server.check_part("laser_cut_bend", step_path=r["files"]["step"], thickness_mm=2)
    assert c["ok"]


def test_rule_violation_returns_fix():
    from fabrouter import server
    r = server.design_part("l_bracket", {"thickness": 1})
    assert "error" in r and "fix" in r


def test_find_makers_and_anonymous_log(tmp_path, monkeypatch):
    from fabrouter import server
    log = tmp_path / "d.jsonl"
    monkeypatch.setenv("FABROUTER_DEMAND_LOG", str(log))
    r = server.find_makers("laser_cut_bend", "in", 10, "steel", [150, 80, 20], "sheet_flange_plate")
    names = [m["name"] for m in r["makers"]]
    assert "SendCutSend" not in names
    first = r["makers"][0]
    assert first.get("country") == "IN" or "IN" in first["ships_to"]  # Indian makers before foreign services
    hyd = server.find_makers("laser_cut_bend", "IN", city="Hyderabad")["makers"]
    assert "Hyderabad" in (hyd[0].get("city") or "")
    us = [m["name"] for m in server.find_makers("laser_cut_bend", "US")["makers"]]
    assert "SendCutSend" in us
    rec = json.loads(log.read_text().splitlines()[0])
    assert set(rec) <= {"process", "material", "bbox_mm", "quantity", "country", "template", "ts"}


def test_log_off(tmp_path, monkeypatch):
    from fabrouter import server
    monkeypatch.setenv("FABROUTER_DEMAND_LOG", "off")
    server.find_makers("fdm", "US")
