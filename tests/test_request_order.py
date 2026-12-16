from __future__ import annotations

import base64
import io
import zipfile

import pytest

from fabrouter import server

PARTS = [{"name": "plate", "template": "motor_plate", "quantity": 4}]


@pytest.fixture
def desk(monkeypatch, tmp_path):
    monkeypatch.setenv("FABROUTER_DEMAND_LOG", str(tmp_path / "d.jsonl"))
    calls: list = []

    def fake(method, path, body=None):
        calls.append((method, path, body))
        if method == "POST":
            return 201, {"order_id": "ab12cd34", "token": "t" * 32, "status": "awaiting_confirmation",
                         "summary": "Order AB12CD34 created."}
        return 200, {"status": "rfq_sent", "quotes": []}

    monkeypatch.setattr(server, "_desk", fake)
    return calls


def test_needs_consent(desk):
    r = server.request_order(PARTS, "A", "a@example.com", "Hyderabad", "500001", consent=False)
    assert "consent" in r["error"] and not desk


def test_sends_pack_to_desk(desk):
    r = server.request_order(PARTS, "A Person", "a@example.com", "Hyderabad", "500001", consent=True,
                             note="black anodise")
    assert r["sent"] and r["order_id"] == "ab12cd34" and r["token"]
    method, path, body = desk[0]
    assert (method, path) == ("POST", "/orders")
    assert body["consent"] is True and body["delivery"] == {"city": "Hyderabad", "pin": "500001", "country": "IN"}
    assert body["parts"][0]["quantity"] == 4 and body["parts"][0]["process"]
    names = zipfile.ZipFile(io.BytesIO(base64.b64decode(body["pack_zip_b64"]))).namelist()
    assert "RFQ.md" in names and any(n.endswith(".step") for n in names)
    assert "plate" in body["rfq"]


def test_blocked_parts_are_not_sent(desk):
    bad = [{"name": "x", "template": "nope", "quantity": 1}]
    r = server.request_order(bad, "A", "a@example.com", "Hyderabad", "500001", consent=True)
    assert r["sent"] is False and not desk


def test_desk_refusal_is_reported(monkeypatch, desk):
    monkeypatch.setattr(server, "_desk", lambda *a, **k: (429, {"error": "daily order limit reached"}))
    r = server.request_order(PARTS, "A", "a@example.com", "Hyderabad", "500001", consent=True)
    assert r["sent"] is False and "limit" in r["error"]


def test_order_status(desk):
    assert server.order_status("ab12cd34", "t" * 32)["status"] == "rfq_sent"
    assert desk[-1][1] == "/orders/ab12cd34?token=" + "t" * 32
    assert "error" in server.order_status("../x", "t" * 32)
