"""0.3.6: fixes from the hosted agent run (validation/agent-run-2026-12-15)."""

from __future__ import annotations

import pathlib

import pytest

from fabrouter import server

BASE = "https://fr.example.test"


@pytest.fixture
def hosted(tmp_path, monkeypatch):
    monkeypatch.setitem(server.HOSTED, "on", True)
    monkeypatch.setitem(server.HOSTED, "files_dir", tmp_path)
    monkeypatch.setitem(server.HOSTED, "public_url", BASE)
    monkeypatch.setitem(server.HOSTED, "bucket", None)
    monkeypatch.setenv("FABROUTER_DEMAND_LOG", str(tmp_path / "demand.jsonl"))
    return tmp_path


def _step_url(hosted: pathlib.Path) -> str:
    r = server.design_part("standoff")
    url = r["files"]["step"]
    assert url.startswith(BASE + "/files/") and url.endswith(".step")
    return url


def test_step_url_works_in_every_step_tool(hosted):
    url = _step_url(hosted)
    assert server.check_part("cnc_turning", step_url=url)["ok"] is True
    assert server.compare_processes(step_url=url)["recommended"]
    assert (
        server.estimate_cost(process="cnc_turning", step_url=url, country="IN")[
            "currency"
        ]
        == "INR"
    )
    assert server.make_drawing(step_url=url, name="spacer")["files"][
        "drawing_pdf"
    ].startswith(BASE)


def test_returned_url_passed_as_step_path_is_accepted(hosted):
    url = _step_url(hosted)
    assert server.check_part("cnc_turning", step_path=url)["ok"] is True


def test_plan_project_accepts_step_url(hosted):
    url = _step_url(hosted)
    r = server.plan_project(
        [{"name": "spacer", "quantity": 4, "step_url": url}], country="IN"
    )
    assert r["parts"][0]["status"] in ("ok", "blocked")


@pytest.mark.parametrize(
    "bad",
    [
        "https://evil.example.com/files/"
        + "a" * 32
        + "/x.step",  # another host: never fetched
        BASE + "/files/../../etc/passwd",
        BASE + "/files/" + "a" * 32 + "/../x.step",
        BASE + "/files/" + "a" * 32 + "/part.pdf",  # not a STEP file
        BASE + "/files/notanid/part.step",
    ],
)
def test_step_url_only_reads_own_step_files(hosted, bad):
    r = server.check_part("cnc_milling", step_url=bad)
    assert "error" in r and r["fix"]


def test_expired_step_url_says_so(hosted):
    r = server.check_part(
        "cnc_milling", step_url=BASE + "/files/" + "b" * 32 + "/part.step"
    )
    assert "expired" in r["error"]


def test_step_url_refused_locally():
    r = server.check_part(
        "cnc_milling", step_url=BASE + "/files/" + "b" * 32 + "/part.step"
    )
    assert "hosted server only" in r["error"]


def test_missing_step_has_a_fix(hosted):
    r = server.check_part("cnc_milling")
    assert r["error"] == "no STEP file given" and "step_base64" in r["fix"]
    r = server.check_part("cnc_milling", step_path="/home/me/part.step")
    assert "local paths" in r["error"] and "step_base64" in r["fix"]


def test_hosted_code_refusal_names_the_alternatives(hosted):
    r = server.build_part("result = None")
    assert "template" in r["fix"] and "step_base64" in r["fix"]
    assert server.build_part.__doc__.startswith("LOCAL SERVER ONLY")


def test_build_failed_has_a_real_fix(hosted):
    r = server.plan_project(
        [
            {"name": "a", "code": "result = 1"},
            {"name": "b", "template": "nope"},
            {"name": "c", "step_base64": "!!!"},
        ],
        country="IN",
    )
    fixes = {b["part"]: b["fix"] for b in r["blocking"] if b["code"] == "BUILD_FAILED"}
    assert "template" in fixes["a"] and "step_base64" in fixes["a"]
    assert "l_bracket" in fixes["b"]
    assert "STEP" in fixes["c"]
    assert "fix the part definition" not in fixes.values()


def test_every_template_states_its_limitations():
    for t in server.list_templates():
        assert t["limitations"], t["name"]
    r = server.design_part("l_bracket")
    assert any("NEMA" in x for x in r["limitations"])
    assert "limitations" in r["summary"]


def test_makenica_is_in_bengaluru():
    m = next(m for m in server.MAKERS["makers"] if m["name"] == "Makenica")
    assert m["city"] == "Bengaluru"


def test_find_makers_documents_marketplace_and_city_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("FABROUTER_DEMAND_LOG", str(tmp_path / "d.jsonl"))
    assert "marketplace:" in server.find_makers.__doc__
    r = server.find_makers("cnc_milling", "US", city="Austin")
    assert "none in that city" in r["summary"]


def test_public_http_app_answers_cors_preflight():
    from starlette.testclient import TestClient

    with TestClient(server.http_app("0.0.0.0")) as c:
        r = c.options("/mcp", headers={"Origin": "https://inspector.example",
                                       "Access-Control-Request-Method": "POST",
                                       "Access-Control-Request-Headers": "content-type,mcp-protocol-version"})
        assert r.status_code == 200
        assert r.headers["access-control-allow-origin"] == "*"
        r = c.post("/mcp", headers={"Origin": "https://inspector.example", "content-type": "application/json",
                                    "accept": "application/json, text/event-stream"},
                   json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "t", "version": "1"}}})
        assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "*"
        assert "mcp-session-id" in r.headers["access-control-expose-headers"]


def test_loopback_http_app_adds_no_cors():
    from starlette.testclient import TestClient

    with TestClient(server.http_app("127.0.0.1"), base_url="http://127.0.0.1:8000") as c:
        r = c.options("/mcp", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
        assert "access-control-allow-origin" not in r.headers


def test_hosted_instructions_do_not_point_at_build_part():
    assert "does NOT run code" in server.HOSTED_INSTRUCTIONS
    assert "build_part" not in server.HOSTED_INSTRUCTIONS


def test_every_tool_has_a_title_and_explicit_hints():
    import asyncio

    tools = asyncio.run(server.server.list_tools())
    assert len(tools) == 24
    for t in tools:
        a = t.annotations
        assert t.title and a and a.title == t.title, t.name
        for h in (a.read_only_hint, a.destructive_hint, a.idempotent_hint, a.open_world_hint):
            assert isinstance(h, bool), t.name
        assert a.destructive_hint is False
        assert a.open_world_hint is (t.name in ("request_order", "order_status", "live_quotes")), t.name
    ro = {t.name for t in tools if t.annotations.read_only_hint}
    assert ro == {"start_here", "list_templates", "list_standard_parts", "check_quote", "order_status", "suggest_tolerances", "list_hardware", "check_part", "find_makers", "compare_processes", "estimate_cost"}
