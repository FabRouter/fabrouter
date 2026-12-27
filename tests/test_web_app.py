"""The free web app at /app, and the hosted file route serving everything a result links to."""

from __future__ import annotations

import json

from starlette.testclient import TestClient

from fabrouter import server

BASE = "https://fr.example.test"


def _hosted(tmp_path, monkeypatch) -> None:
    monkeypatch.setitem(server.HOSTED, "on", True)
    monkeypatch.setitem(server.HOSTED, "files_dir", tmp_path)
    monkeypatch.setitem(server.HOSTED, "public_url", BASE)
    monkeypatch.setitem(server.HOSTED, "bucket", None)
    monkeypatch.setenv("FABROUTER_DEMAND_LOG", "off")


def test_app_page_is_served() -> None:
    with TestClient(server.http_app("0.0.0.0")) as c:
        r = c.get("/app")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "Will your part" in r.text and 'fetch("/mcp"' in r.text


def test_every_file_a_result_links_to_is_served(tmp_path, monkeypatch) -> None:
    _hosted(tmp_path, monkeypatch)
    plan = server.plan_project(parts=[{"name": "plate", "quantity": 2, "template": "motor_plate"}], country="IN")
    r = plan["parts"][0]
    assert r["files"], r
    with TestClient(server.http_app("0.0.0.0")) as c:
        for kind, url in r["files"].items():
            assert url.startswith(BASE + "/files/"), (kind, url)
            got = c.get(url[len(BASE):])
            assert got.status_code == 200, (kind, url, got.status_code)
    assert "preview_png" in r["files"]


def test_app_calls_only_tools_that_exist() -> None:
    import asyncio
    import re

    page = (server._WEB_APP).read_text()
    called = set(re.findall(r'rpc\("([a-z_]+)"', page))
    tools = {t.name for t in asyncio.run(server.server.list_tools())}
    assert called and called <= tools, called - tools


def test_hit_line_keeps_only_known_anonymous_fields():
    from fabrouter.server import _hit_line

    assert _hit_line({"kind": "useful", "ok": True, "src": "file"}) == {"event": "web", "kind": "useful", "src": "file", "ok": True}
    assert _hit_line({"kind": "useful", "ok": False}) == {"event": "web", "kind": "useful", "ok": False}
    assert _hit_line({"kind": "useful", "why": "price"}) == {"event": "web", "kind": "useful", "why": "price"}
    # free text, emails or unknown reasons never reach the log
    leaky = _hit_line({"kind": "useful", "ok": False, "why": "email me at a@b.com", "note": "my name", "email": "a@b.com"})
    assert leaky == {"event": "web", "kind": "useful", "ok": False}
    assert _hit_line({"kind": "build", "why": "price"}) == {"event": "web", "kind": "build"}
    assert _hit_line({"kind": "spam"}) is None


def test_coming_back_is_counted_without_an_id():
    line = server._hit_line({"kind": "view", "saved": True, "parts": ["bracket for Acme"], "id": "abc"})
    assert line == {"event": "web", "kind": "view", "saved": True}
    assert server._hit_line({"kind": "compare", "src": "file"}) == {"event": "web", "kind": "compare", "src": "file"}
    assert "saved" not in server._hit_line({"kind": "view", "saved": "yes, 3 parts"})


def test_the_page_keeps_parts_in_the_browser_and_saves_valid_project_files():
    page = server._WEB_APP.read_text()
    assert 'indexedDB.open("fabrouter"' in page and "Kept in this browser only" in page
    assert server.PROJECT_SCHEMA in page and f"fabrouter: {server.PROJECT_FORMAT}, name: e.title" in page
    assert "document.cookie" not in page
    assert '"compare_versions"' in page and "whatChanged" in page


def test_results_page_asks_was_this_useful():
    from fabrouter.server import _WEB_APP

    page = _WEB_APP.read_text(encoding="utf-8")
    assert "Was this useful?" in page
    for why in ("price", "check", "missing", "confusing", "other"):
        assert f'data-why="{why}"' in page
    assert 'feedback({ok: true})' in page and 'fetch("/feedback"' in page


def test_feedback_endpoint_logs_one_anonymous_line(tmp_path, monkeypatch, capsys):
    _hosted(tmp_path, monkeypatch)
    client = TestClient(server.server.streamable_http_app())
    for body in ('{"ok": false}', '{"why": "price"}', '{"why": "call me", "email": "a@b.com"}', 'not json', '{"kind": "order"}'):
        assert client.post("/feedback", content=body).status_code == 204
    lines = [line for line in capsys.readouterr().out.splitlines() if '"event": "web"' in line]
    assert lines == ['{"event": "web", "kind": "useful", "ok": false}', '{"event": "web", "kind": "useful", "why": "price"}']


def test_usage_line_keeps_issue_codes_and_refused_catalogue_names(monkeypatch, capsys):
    import types

    monkeypatch.setitem(server.HOSTED, "on", True)
    ok = types.SimpleNamespace(structured_content={"result": {"check": {"issues": [
        {"code": "THIN_WALL", "severity": "error", "message": "wall 0.4 mm at x=3", "location_mm": [3, 0, 0]},
        {"code": "SHARP_CORNER", "severity": "warning", "message": "secret"},
        {"code": "not a code", "severity": "error"}]}}})
    server._usage_line("check_part", "ok", 0.0, None, ok, {"process": "fdm", "step_base64": "AAAA"})
    refused = types.SimpleNamespace(structured_content={"error": "unknown printer", "fix": "pick one"})
    server._usage_line("check_part", "tool_error", 0.0, None, refused,
                       {"process": "fdm", "printer": {"name": "Ender 3 V2"}, "material": "x" * 80,
                        "step_base64": "AAAA", "notes": "call me"})
    first, second = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert first["errors"] == ["THIN_WALL"] and first["warnings"] == ["SHARP_CORNER"]
    assert "asked" not in first and "secret" not in json.dumps(first) and "AAAA" not in json.dumps(first)
    assert second["asked"] == {"process": "fdm", "printer": "Ender 3 V2"}
    assert "call me" not in json.dumps(second) and "AAAA" not in json.dumps(second)
