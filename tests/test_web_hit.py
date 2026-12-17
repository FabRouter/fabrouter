"""Anonymous web-app counts at /hit: what happened on the page, never who, and never what a visitor typed."""

from __future__ import annotations

import json

from starlette.testclient import TestClient

from fabrouter import server


def _post(monkeypatch, capsys, body: str | bytes, hosted: bool = True) -> list[dict]:
    monkeypatch.setitem(server.HOSTED, "on", hosted)
    with TestClient(server.http_app("0.0.0.0")) as c:
        r = c.post("/hit", content=body, headers={"content-type": "text/plain"})
    assert r.status_code == 204
    return [json.loads(x) for x in capsys.readouterr().out.splitlines() if '"event": "web"' in x]


def test_a_build_is_counted_with_only_known_fields(monkeypatch, capsys) -> None:
    lines = _post(monkeypatch, capsys, json.dumps({"kind": "build", "src": "make", "part": "pi_case", "ref": "reddit",
                                                   "from": "www.Reddit.com", "ok": True}))
    assert lines == [{"event": "web", "kind": "build", "src": "make", "part": "pi_case", "ref": "reddit",
                      "from": "reddit.com", "ok": True}]


def test_personal_or_odd_values_never_reach_the_log(monkeypatch, capsys) -> None:
    lines = _post(monkeypatch, capsys, json.dumps({
        "kind": "order", "email": "someone@example.com", "name": "A Person", "ref": "a@b.com",
        "from": "https://x.com/path?q=1", "part": "Pi Case <script>", "src": "upload", "ok": "yes"}))
    assert lines == [{"event": "web", "kind": "order"}]
    out = json.dumps(lines)
    assert "example.com" not in out and "Person" not in out


def test_unknown_kinds_junk_and_big_bodies_are_ignored(monkeypatch, capsys) -> None:
    assert _post(monkeypatch, capsys, json.dumps({"kind": "login"})) == []
    assert _post(monkeypatch, capsys, "not json") == []
    assert _post(monkeypatch, capsys, json.dumps({"kind": "view", "pad": "x" * 3000})) == []


def test_nothing_is_logged_when_running_locally(monkeypatch, capsys) -> None:
    assert _post(monkeypatch, capsys, json.dumps({"kind": "view"}), hosted=False) == []


def test_the_app_sends_counts_and_lets_the_owner_opt_out() -> None:
    html = (server._WEB_APP).read_text(encoding="utf-8")
    for kind in ("view", "build", "share", "order"):
        assert f'hit("{kind}"' in html, kind
    assert 'sendBeacon("/hit"' in html and "fabrouter_internal" in html and "navigator.webdriver" in html

