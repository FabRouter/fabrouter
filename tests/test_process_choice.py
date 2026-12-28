"""Which process is recommended when the cheap one has a small warning and the clean one costs far more."""

import cadquery as cq
import pytest

from fabrouter import server


def _ranked(monkeypatch, costs: dict, warns: dict):
    def check(shape, proc, *a, **k):
        issues = [dict(code=c, severity="warning", message="m", fix="f") for c in warns.get(proc, [])]
        return dict(ok=proc in costs, issues=issues, facts={})

    monkeypatch.setattr(server.checker, "check", check)
    monkeypatch.setattr(server, "_price", lambda shape, proc, *a, **k: dict(
        currency="USD", unit_price=[costs[proc]] * 2, total=[costs[proc]] * 2, lead_time_business_days=[1, 2]))
    return server._rank_processes(cq.Workplane().box(10, 10, 10).val(), None, None, None)


@pytest.mark.parametrize("print_cost, warning, best", [
    (45, "THIN_WALL", "fdm"),  # 20 times cheaper, one spot a little thin
    (45, "HOLE_NEAR_EDGE", "fdm"),
    (400, "THIN_WALL", "cnc_milling"),  # not far cheaper: avoid the warning
    (45, "THREAD_IN_PRINT", "cnc_milling"),  # a printed thread does not do the job, whatever it costs
])
def test_a_small_warning_does_not_send_a_print_to_the_mill(monkeypatch, print_cost, warning, best):
    r = _ranked(monkeypatch, {"fdm": print_cost, "cnc_milling": 950}, {"fdm": [warning]})
    assert r["recommended"] == best
    if best == "fdm":
        assert warning in r["why"] and "cnc_milling" in r["why"]


def test_no_warning_free_process_keeps_the_cheapest(monkeypatch):
    r = _ranked(monkeypatch, {"fdm": 45, "sls_mjf": 60}, {"fdm": ["THIN_WALL"], "sls_mjf": ["THIN_WALL"]})
    assert r["recommended"] == "fdm"
