import asyncio
import base64
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def hosted(tmp_path_factory):
    port = _free_port()
    files = tmp_path_factory.mktemp("files")
    log = tmp_path_factory.mktemp("log") / "demand.jsonl"
    env = {**os.environ, "FABROUTER_DEMAND_LOG": str(log)}
    proc = subprocess.Popen([sys.executable, "-m", "fabrouter.server", "--http", "--port", str(port),
                             "--files-dir", str(files)], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/healthz", timeout=1)
            break
        except Exception:
            time.sleep(0.2)
    else:
        proc.kill()
        pytest.fail("hosted server did not start")
    yield base, files, log
    proc.terminate()
    proc.wait(10)


def _call(base: str, tool: str, args: dict) -> dict:
    async def go() -> dict:
        async with streamable_http_client(base + "/mcp") as (r, w, *_):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.call_tool(tool, args)
                return json.loads(res.content[0].text)
    return asyncio.run(go())


def test_design_returns_downloadable_urls(hosted, tmp_path):
    base, files, _ = hosted
    out = _call(base, "design_part", {"template": "standoff", "parameters": {"length": 20},
                                      "out_dir": str(tmp_path / "evil")})
    assert out["check"]["ok"]
    assert not (tmp_path / "evil").exists(), "hosted mode must ignore out_dir"
    for url in out["files"].values():
        assert url.startswith(base + "/files/")
        assert len(urllib.request.urlopen(url).read()) > 100
    step = urllib.request.urlopen(out["files"]["step"]).read()
    chk = _call(base, "check_part", {"process": "cnc_turning", "step_base64": base64.b64encode(step).decode()})
    assert chk["ok"]


def test_hosted_refuses_server_paths(hosted):
    base, _, _ = hosted
    out = _call(base, "check_part", {"process": "cnc_milling", "step_path": "/etc/hosts"})
    assert "error" in out


@pytest.mark.parametrize("path", ["/files/../../etc/passwd", "/files/abc/standoff.step",
                                  "/files/" + "0" * 32 + "/..%2Fserver.py", "/files/" + "0" * 32 + "/x.py"])
def test_file_route_rejects_traversal(hosted, path):
    base, _, _ = hosted
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(base + path)
    assert e.value.code == 404


def test_hosted_demand_log_is_anonymous(hosted):
    base, _, log = hosted
    _call(base, "find_makers", {"process": "cnc_turning", "country": "us", "quantity": 50})
    rec = json.loads(log.read_text().splitlines()[-1])
    assert rec["country"] == "US" and rec["quantity"] == 50
    assert set(rec) <= {"process", "material", "bbox_mm", "quantity", "country", "template", "ts"}


def test_unknown_parameter_rejected(hosted):
    base, _, _ = hosted
    out = _call(base, "design_part", {"template": "standoff", "parameters": {"lenght": 20}})
    assert "error" in out and "lenght" in out["error"]


def test_hosted_plan_project(hosted):
    base, _, _ = hosted
    out = _call(base, "design_part", {"template": "l_bracket"})
    step = urllib.request.urlopen(out["files"]["step"]).read()
    plan = _call(base, "plan_project", {"country": "US", "parts": [
        {"name": "bracket", "step_base64": base64.b64encode(step).decode(), "quantity": 3},
        {"name": "spacer", "template": "standoff", "quantity": 10},
        {"name": "custom", "code": "result = 1"},
    ]})
    by = {p["name"]: p for p in plan["parts"]}
    assert by["bracket"]["status"] == "ok" and by["bracket"]["files"]["drawing_pdf"].startswith(base + "/files/")
    assert len(urllib.request.urlopen(by["bracket"]["files"]["drawing_pdf"]).read()) > 1000
    assert by["spacer"]["process"] == "cnc_turning"
    assert "does not run code" in by["custom"]["error"]
    tools = asyncio.run(_list_tools(base))
    assert {"build_part", "compare_processes", "make_drawing", "plan_project"} <= tools


async def _list_tools(base: str) -> set[str]:
    async with streamable_http_client(base + "/mcp") as (r, w, *_):
        async with ClientSession(r, w) as s:
            await s.initialize()
            return {t.name for t in (await s.list_tools()).tools}


def test_hosted_server_sends_hosted_instructions(hosted):
    async def go() -> str:
        async with streamable_http_client(hosted[0] + "/mcp") as (r, w, *_):
            async with ClientSession(r, w) as s:
                return (await s.initialize()).instructions or ""

    text = asyncio.run(go())
    assert "does NOT run code" in text and "step_url" in text
