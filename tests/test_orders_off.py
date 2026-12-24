"""An HTTP server offers no ordering unless FABROUTER_ORDERS=on."""

import subprocess
import sys

import pytest

CODE = """
import asyncio, sys, uvicorn
from fabrouter import server
uvicorn.run = lambda *a, **k: None
sys.argv = ["fabrouter", "--http"]
server.main()
print("TOOLS", *[t.name for t in asyncio.run(server.server.list_tools())])
from starlette.requests import Request
page = asyncio.run(server.web_app(Request({"type": "http", "headers": []}))).body.decode()
print("PAGE", "const ORDERS = true;" in page)
"""


@pytest.mark.parametrize("flag,on", [(None, False), ("off", False), ("on", True)])
def test_ordering_follows_the_flag(flag: str | None, on: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FABROUTER_ORDERS", raising=False)
    if flag:
        monkeypatch.setenv("FABROUTER_ORDERS", flag)
    out = subprocess.run([sys.executable, "-c", CODE], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    tools = next(line for line in out.stdout.splitlines() if line.startswith("TOOLS")).split()
    assert ("request_order" in tools, "order_status" in tools) == (on, on)
    assert "request_quotes" in tools
    assert f"PAGE {on}" in out.stdout
