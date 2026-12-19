"""live_quotes and the service adapters, with fake HTTP: no test sends anything to a real service."""

from __future__ import annotations

import json
import time

import cadquery as cq
import pytest

from fabrouter import server, vendors


class FakeHTTP:
    def __init__(self, replies: list[tuple[str, str, int, dict]]):
        self.replies = list(replies)
        self.calls: list[tuple[str, str, dict, bytes | None]] = []

    def __call__(self, method, url, *, body=None, headers=None, timeout=60):
        self.calls.append((method, url, headers or {}, body))
        for i, (m, frag, status, reply) in enumerate(self.replies):
            if m == method and frag in url:
                self.replies.pop(i)
                return status, reply
        raise AssertionError(f"unexpected {method} {url}")


def _far() -> float:
    return time.monotonic() + 60


def test_material_matching_is_exact():
    assert vendors._match("aluminium 6061", vendors.KINETICAD_MATERIALS)[0] == "aluminum-6061"
    assert vendors._match("Aluminium 7075-T6", vendors.KINETICAD_MATERIALS)[0] == "aluminum-7075"
    assert vendors._match("aluminium", vendors.KINETICAD_MATERIALS)[0] == "aluminum-6061"
    assert vendors._match("stainless steel 304", vendors.KINETICAD_MATERIALS)[0] == "stainless-304"
    assert vendors._match("stainless steel 316", vendors.KINETICAD_MATERIALS) is None
    assert vendors._match("mild steel", vendors.KINETICAD_MATERIALS) is None
    assert vendors._match("Delrin", vendors.KINETICAD_MATERIALS)[0] == "acetal"
    mpn = vendors.MAKEPARTSNOW_MATERIALS
    assert vendors._match("PETG-CF", mpn["fdm"])[0] == "fdm_petg_cf"
    assert vendors._match("PETG", mpn["fdm"])[0] == "fdm_petg"
    assert vendors._match("PA12 nylon", mpn["sls"])[0] == "sls_pa12"
    assert vendors._match("aluminium 7075", mpn["cnc"]) is None
    assert vendors._match("aluminium 5052", mpn["cnc"]) is None


def test_kineticad_priced_after_planning():
    http = FakeHTTP([
        ("POST", "/parts", 201, {"part_id": "p1", "warnings": [], "links": {"see_in_3d": "https://k/make?d=p1"}}),
        ("POST", "/parts/p1/price", 200, {"status": "planning", "retry_after_seconds": 1}),
        ("POST", "/parts/p1/price", 200, {"status": "priced", "unit_price": 42.5, "total": 212.5,
                                          "delivery_date": "2027-01-10", "plan": {"watch_out": ["3 setups"]}}),
    ])
    o = vendors.kineticad(b"ISO-10303-21;", "step", "plate", "cnc_milling", "aluminium 6061", 5, _far(),
                          http=http, sleep=lambda s: None)
    assert o["status"] == "priced" and o["total"] == 212.5 and o["unit_price"] == 42.5
    assert o["link"] == "https://k/make?d=p1" and o["watch_out"] == ["3 setups"]
    price_body = json.loads(http.calls[1][3])
    assert price_body["material"] == "aluminum-6061" and price_body["quantity"] == 5
    assert b'name="file"; filename="plate.step"' in http.calls[0][3]
    assert all("order" not in c[1] for c in http.calls)


def test_kineticad_skips_without_calling():
    http = FakeHTTP([])
    for args in (("fdm", "aluminium"), ("cnc_milling", "titanium")):
        o = vendors.kineticad(b"x", "step", "p", args[0], args[1], 1, _far(), http=http)
        assert o["status"] == "skipped"
    assert vendors.kineticad(b"x", "stl", "p", "cnc_milling", "aluminium", 1, _far(), http=http)["status"] == "skipped"
    assert http.calls == []


def test_makepartsnow_needs_users_own_key(monkeypatch):
    monkeypatch.delenv("MAKEPARTSNOW_API_KEY", raising=False)
    http = FakeHTTP([])
    o = vendors.makepartsnow(b"x", "stl", "p", "fdm", "PETG", 1, _far(), http=http)
    assert o["status"] == "skipped" and "MAKEPARTSNOW_API_KEY" in o["reason"] and http.calls == []


def test_makepartsnow_quote():
    http = FakeHTTP([
        ("POST", "/uploads", 201, {"id": "prt_1"}),
        ("GET", "/parts/prt_1", 200, {"status": "processing"}),
        ("GET", "/parts/prt_1", 200, {"status": "ready"}),
        ("POST", "/quotes", 201, {"id": "qt_1", "ready": True, "share_url": "https://mpn/q/1",
                                   "expires_at": "2027-01-18T00:00:00Z", "totals": {"total_before_tax": 30.0},
                                   "items": [{"pricing": {"unit_price": 10.0, "warnings": []}}],
                                   "tiers": [{"speed": "standard", "price": 30.0, "arrive_by": "2027-01-02"}]}),
    ])
    o = vendors.makepartsnow(b"solid x", "stl", "bracket", "fdm", "PETG", 3, _far(), http=http,
                             sleep=lambda s: None, api_key="k")
    assert o["status"] == "priced" and o["total"] == 30.0 and o["unit_price"] == 10.0
    assert o["link"] == "https://mpn/q/1" and o["expires_at"].startswith("2027")
    up = json.loads(http.calls[0][3])
    assert up["no_controlled_data"] is True and up["filename"] == "bracket.stl"
    assert http.calls[0][2]["Authorization"] == "Bearer k" and http.calls[0][2]["Idempotency-Key"]
    q = json.loads(http.calls[-1][3])
    assert q["items"][0]["config"] == {"process": "fdm", "material": "fdm_petg"} and "ship_to" not in q
    assert all("checkout" not in c[1] and "/pay" not in c[1] for c in http.calls)


def test_gather_orders_and_filters_country():
    def cheap(*a): return {"vendor": "a", "status": "priced", "total": 10}
    def dear(*a): return {"vendor": "b", "status": "priced", "total": 99}
    def boom(*a): raise RuntimeError("bug")
    adapters = {"a": cheap, "b": dear, "c": boom}
    vendors.SHIPS_TO.update({"a": {"US"}, "b": {"US"}, "c": {"US"}})
    try:
        out = vendors.gather(["b", "c", "a", "zzz"], b"", "step", "p", "cnc_milling", "x", 1, "US",
                             adapters=adapters)
        assert [o["vendor"] for o in out] == ["a", "b", "c", "zzz"]
        assert out[2]["status"] == "error" and out[3]["status"] == "skipped"
        de = vendors.gather(["a"], b"", "step", "p", "cnc_milling", "x", 1, "DE", adapters=adapters)
        assert de[0]["status"] == "skipped"
    finally:
        for k in "abc":
            vendors.SHIPS_TO.pop(k, None)


@pytest.fixture
def box_step(tmp_path):
    p = tmp_path / "box.step"
    cq.exporters.export(cq.Workplane("XY").box(40, 30, 10), str(p))
    return p


def test_live_quotes_guards(box_step, monkeypatch):
    called = []
    monkeypatch.setattr(vendors, "gather", lambda *a, **k: called.append(a) or [])
    r = server.live_quotes("cnc_milling", "aluminium 6061", ["kineticad"], False, step_path=str(box_step))
    assert "error" in r and "controlled" in r["error"] and not called
    monkeypatch.setitem(server.HOSTED, "on", True)
    r = server.live_quotes("cnc_milling", "aluminium 6061", ["kineticad"], True, step_path=str(box_step))
    assert "local" in r["error"] and not called


def test_live_quotes_sends_only_after_check(box_step, monkeypatch):
    seen = {}

    def fake_gather(services, data, kind, name, process, material, quantity, country):
        seen.update(services=services, kind=kind, name=name, process=process, country=country)
        return [{"vendor": "kineticad", "status": "priced", "total": 50, "unit_price": 50}]

    monkeypatch.setattr(vendors, "gather", fake_gather)
    r = server.live_quotes("CNC", "aluminium 6061", ["kineticad"], True, step_path=str(box_step), country="us")
    assert r["sent"] == ["kineticad"] and "Nothing has been ordered" in r["summary"]
    assert seen == dict(services=["kineticad"], kind="step", name="box", process="cnc_milling", country="US")


def test_live_quotes_blocked_part_is_not_sent(tmp_path, monkeypatch):
    p = tmp_path / "thin.step"
    cq.exporters.export(cq.Workplane("XY").box(80, 80, 0.2), str(p))
    monkeypatch.setattr(vendors, "gather", lambda *a, **k: pytest.fail("must not send a failing part"))
    r = server.live_quotes("cnc_milling", "aluminium 6061", ["kineticad"], True, step_path=str(p))
    assert r["sent"] == [] and r["check"]["ok"] is False
