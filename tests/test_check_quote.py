from __future__ import annotations

import cadquery as cq
import pytest

from fabrouter import server


@pytest.fixture(scope="module")
def step(tmp_path_factory) -> str:
    p = tmp_path_factory.mktemp("q") / "plate.step"
    cq.exporters.export(cq.Workplane().box(60, 40, 8).faces(">Z").workplane().hole(6), str(p))
    return str(p)


def _q(step: str, total: float, **kw):
    quote = {"total": total, "currency": "INR", "quantity": 10, **kw}
    return server.check_quote(quote, process="cnc_milling", step_path=step, material="Al 6061", country="IN")


def test_verdicts_follow_the_estimate_range(step):
    lo, hi = server.estimate_cost(process="cnc_milling", step_path=step, material="Al 6061", quantity=10,
                                  country="IN")["unit_price"]
    assert _q(step, (lo + hi) / 2 * 10)["verdict"] == "in_range"
    assert _q(step, hi * 1.2 * 10)["verdict"] == "high"
    far = _q(step, hi * 3 * 10)
    assert far["verdict"] == "far_above" and far["questions_for_the_shop"]
    assert _q(step, lo * 0.5 * 10)["verdict"] == "low"


def test_quote_extras_and_lead_time_are_explained(step):
    r = _q(step, 3000, includes=["shipping", "tax"], lead_time_days=40)
    assert any("shipping, tax" in x for x in r["reasons"])
    assert r["lead_time_note"] and "longer" in r["lead_time_note"]


def test_bad_quotes_are_refused(step):
    assert "error" in _q(step, -5)
    assert "error" in _q(step, 100, includes=["bribe"])
    assert "error" in _q(step, 100, shop="ACME")
    r = server.check_quote({"total": 50, "currency": "USD"}, step_path=step, country="IN")
    assert "INR" in r["error"]
