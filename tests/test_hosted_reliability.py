"""Hosted-server reliability: plain JSON replies, no standalone SSE stream, process-name aliases in
find_makers, and the anonymous per-call usage line."""

from __future__ import annotations

import json
from typing import Any

import pytest
from starlette.testclient import TestClient

from fabrouter import server

HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "User-Agent": "Claude-User/1.0 (private detail)",
}


def _rpc(client: TestClient, method: str, params: dict[str, Any], rid: int = 1) -> Any:
    return client.post("/mcp", json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params},
                       headers=HEADERS)


@pytest.fixture
def client() -> Any:
    with TestClient(server.http_app("0.0.0.0"), base_url="http://fabrouter.example.com") as c:
        yield c


def test_post_replies_are_plain_json_not_sse(client: TestClient) -> None:
    init = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}
    for method, params in [("initialize", init), ("tools/list", {}),
                           ("tools/call", {"name": "list_templates", "arguments": {}})]:
        r = _rpc(client, method, params)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/json")
        assert "result" in r.json()


def test_get_mcp_is_refused_instead_of_holding_a_stream(client: TestClient) -> None:
    r = client.get("/mcp", headers=HEADERS)
    assert r.status_code == 405
    assert "POST" in r.headers["allow"]


def test_cors_preflight_still_works(client: TestClient) -> None:
    r = client.options("/mcp", headers={"Origin": "https://inspector.example", "Access-Control-Request-Method": "POST"})
    assert r.status_code == 200


@pytest.mark.parametrize("name, canonical", [
    ("laser_cut", "laser_cut_bend"), ("sheet_laser", "laser_cut_bend"), ("Sheet Metal", "laser_cut_bend"),
    ("CNC", "cnc_milling"), ("lathe", "cnc_turning"), ("SLS/MJF", "sls_mjf"), ("FFF", "fdm"), ("fdm", "fdm"),
])
def test_find_makers_maps_common_process_names(name: str, canonical: str) -> None:
    r = server.find_makers(process=name, country="IN")
    assert r["process"] == canonical
    assert r["makers"], f"{name} should find makers in IN"


@pytest.mark.parametrize("name", ["test", "welding", "", "3D printing"])
def test_find_makers_unknown_process_is_an_error_not_zero_makers(name: str) -> None:
    r = server.find_makers(process=name, country="IN")
    assert "error" in r and "fix" in r
    assert "laser_cut_bend" in r["fix"]
    if name == "3D printing":
        assert "fdm" in r["fix"] and "sls_mjf" in r["fix"]


def test_usage_line_is_anonymous(client: TestClient, capsys: pytest.CaptureFixture[str],
                                 monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(server.HOSTED, "on", True)
    capsys.readouterr()
    _rpc(client, "tools/call", {"name": "find_makers", "arguments": {"process": "laser_cut", "country": "IN",
                                                                    "city": "Hyderabad"}}, 1)
    _rpc(client, "tools/call", {"name": "find_makers", "arguments": {"process": "test", "country": "IN"}}, 2)
    _rpc(client, "tools/call", {"name": "design_part", "arguments": {}}, 3)
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith('{"event": "tool_call"')]
    assert [(x["tool"], x["status"]) for x in lines] == [
        ("find_makers", "ok"), ("find_makers", "tool_error"), ("design_part", "rejected_or_failed")]
    for x in lines:
        assert set(x) == {"event", "tool", "status", "ms", "client"}
        assert x["client"] == "Claude-User"
    assert "Hyderabad" not in json.dumps(lines)


def test_no_usage_line_when_local(client: TestClient, capsys: pytest.CaptureFixture[str]) -> None:
    assert server.HOSTED["on"] is False
    capsys.readouterr()
    _rpc(client, "tools/call", {"name": "list_templates", "arguments": {}})
    assert '"event": "tool_call"' not in capsys.readouterr().out


@pytest.mark.parametrize("path, needle", [
    ("/.well-known/glama.json", "viratkota316"), ("/robots.txt", "User-agent"), ("/llms.txt", "/mcp"),
    ("/.well-known/security.txt", "Contact:"),
])
def test_crawler_files_are_served(client: TestClient, path: str, needle: str) -> None:
    r = client.get(path)
    assert r.status_code == 200 and needle in r.text


def test_glama_json_matches_repo_file(client: TestClient) -> None:
    import pathlib
    repo = json.loads((pathlib.Path(__file__).parents[1] / "glama.json").read_text())
    assert client.get("/.well-known/glama.json").json() == repo


def test_http_error_reason_is_logged_without_client_input(client: TestClient, capsys: pytest.CaptureFixture[str],
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(server.HOSTED, "on", True)
    capsys.readouterr()
    client.post("/mcp", content=b"{not json secret-token-123", headers=HEADERS)
    client.post("/mcp", json={"hello": "secret-value-456"}, headers=HEADERS)
    out = capsys.readouterr().out
    lines = [json.loads(x) for x in out.splitlines() if x.startswith('{"event": "http_error"')]
    assert [(x["status"], x["reason"]) for x in lines] == [(400, "Parse error"), (400, "Validation error")]
    assert "secret" not in out
