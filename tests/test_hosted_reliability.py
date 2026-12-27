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
        assert {"event", "tool", "status", "ms", "client"} <= set(x) <= {
            "event", "tool", "status", "ms", "client", "errors", "warnings", "asked", "reason"}
        assert x["client"] == "Claude-User"
    # a refused call keeps only the catalogue names asked for, never other arguments
    assert "asked" not in lines[0] and lines[1]["asked"] == {"process": "test", "country": "IN"}
    assert "Hyderabad" not in json.dumps(lines)
    assert "reason" not in lines[0] and lines[1]["reason"] and "template" in lines[2]["reason"]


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


def test_rpc_method_is_logged_without_params(capsys, monkeypatch, client):
    monkeypatch.setitem(server.HOSTED, "on", True)
    c = client
    h = {"accept": "application/json, text/event-stream", "content-type": "application/json",
         "user-agent": "Claude-User/1.0 (secret stuff)"}
    c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=h)
    c.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "weird/secret-method", "params": {"x": "SECRET"}},
           headers=h)
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if '"event": "rpc"' in x]
    assert {"event": "rpc", "method": "tools/list", "client": "Claude-User"} in lines
    assert {"event": "rpc", "method": "other", "client": "Claude-User"} in lines
    assert "SECRET" not in json.dumps(lines) and "secret" not in json.dumps(lines)


def test_rpc_methods_parser_handles_batches_and_junk():
    assert server._rpc_methods(b'[{"method":"initialize"},{"id":1,"result":{}}]') == ["initialize", "response"]
    assert server._rpc_methods(b"not json") == ["unparsed"]


def test_first_prompts_are_listed_and_render():
    import asyncio

    names = {p.name for p in asyncio.run(server.server.list_prompts())}
    assert names >= {"make_a_part", "check_my_step", "case_for_a_board", "get_quotes_ready"}
    text = server.make_a_part("a NEMA 17 bracket", "10", "DE")
    assert "NEMA 17" in text and "custom_part" in text and "DE" in text
    assert "suggest a first ask" in server.HOSTED_INSTRUCTIONS


MODERN = {**HEADERS, "MCP-Protocol-Version": "2026-07-28"}
ENVELOPE = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}


def test_modern_clients_are_not_offered_a_listen_stream(client: TestClient) -> None:
    """On the 2026-07-28 protocol a client opens subscriptions/listen when the server advertises listChanged.
    FabRouter's lists never change, so it advertises nothing to listen for and refuses the stream at once
    instead of holding it open until Lambda's 120 s timeout."""
    r = client.post("/mcp", headers={**MODERN, "Mcp-Method": "server/discover"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {"_meta": ENVELOPE}})
    assert r.status_code == 200, r.text
    caps = r.json()["result"]["capabilities"]
    assert not caps["tools"].get("listChanged") and not caps["prompts"].get("listChanged")
    assert not caps.get("resources", {}).get("listChanged") and not caps.get("resources", {}).get("subscribe")

    listen = {"jsonrpc": "2.0", "id": 2, "method": "subscriptions/listen",
              "params": {"_meta": ENVELOPE, "notifications": {"toolsListChanged": True}}}
    r = client.post("/mcp", headers={**MODERN, "Mcp-Method": "subscriptions/listen"}, json=listen)
    assert r.json()["error"]["code"] == -32601  # method not found, answered immediately


def test_modern_tool_call_still_works(client: TestClient) -> None:
    body = {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"_meta": ENVELOPE, "name": "start_here", "arguments": {}}}
    r = client.post("/mcp", headers={**MODERN, "Mcp-Method": "tools/call", "Mcp-Name": "start_here"}, json=body)
    assert r.status_code == 200, r.text
    assert r.json()["result"]["isError"] is False


@pytest.mark.parametrize("body, reason", [
    (b'{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"Parse error"}}', "Parse error"),
    (b'{"jsonrpc":"2.0","id":null,"error":{"code":-32600,"message":"Body must be a single JSON-RPC message"}}',
     "Validation error"),
    (b'{"jsonrpc":"2.0","id":null,"error":{"code":-32602,"message":"Validation error: 11 validation errors"}}',
     "Validation error"),
    (b'{"jsonrpc":"2.0","id":null,"error":{"code":-32600,"message":"Invalid request"}}', "Validation error"),
    (b"Not Acceptable: Client must accept text/event-stream", "Not Acceptable"),
    (b'{"jsonrpc":"2.0","id":null,"error":{"code":-1,"message":"secret-value"}}', "other"),
])
def test_error_reason_across_sdk_versions(body: bytes, reason: str) -> None:
    assert server._error_reason(body) == reason
