"""The first call: start_here explains the server, and the main tools' results say what to do next."""

import cadquery as cq

from fabrouter import server


def test_start_here_local_and_hosted(monkeypatch):
    local = server.start_here()
    assert "build_part" in local["start_with"]["the user wants a new part"]
    assert local["server"].startswith("local")
    monkeypatch.setitem(server.HOSTED, "on", True)
    hosted = server.start_here()
    assert "build_part" not in hosted["start_with"]["the user wants a new part"]
    assert "step_url" in hosted["server"] and any("3 MB" in r for r in hosted["rules"])


def test_start_here_names_real_tools():
    tools = {t.name for t in server.server._tool_manager.list_tools()}
    text = str(server.start_here())
    for name in ("compare_processes", "check_part", "design_part", "custom_part", "plan_project", "find_makers",
                 "request_quotes", "list_standard_parts", "edit_part", "check_quote", "split_assembly"):
        assert name in text and name in tools


def test_next_step_on_pass_and_fail(tmp_path):
    ok = server.design_part("l_bracket", out_dir=str(tmp_path / "a"))
    assert ok["check"]["ok"] and "compare_processes" in ok["next_step"]
    step = tmp_path / "thin.step"
    cq.exporters.export(cq.Workplane().box(40, 40, 20).cut(cq.Workplane().box(39.2, 39.2, 20).translate((0, 0, 0.5))), str(step))
    bad = server.check_part("fdm", step_path=str(step))
    assert not bad["ok"] and "severity 'error'" in bad["next_step"] and "check_part" in bad["next_step"]


def test_errors_keep_their_fix():
    r = server.check_part("not_a_process", step_path="x.step")
    assert "error" in r and "next_step" not in r


def test_guided_tools_keep_their_schema():
    t = {t.name: t for t in server.server._tool_manager.list_tools()}["check_part"]
    assert "process" in t.parameters["properties"] and "step_path" in t.parameters["properties"]
