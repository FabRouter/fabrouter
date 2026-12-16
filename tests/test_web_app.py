"""The free web app at /app, and the hosted file route serving everything a result links to."""

from __future__ import annotations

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
