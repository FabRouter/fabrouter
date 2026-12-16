from __future__ import annotations

import cadquery as cq
import pytest

from fabrouter import features as F
from fabrouter import server, tolerances as T


@pytest.fixture(scope="module")
def part() -> cq.Shape:
    plate = cq.Workplane("XY").box(90, 70, 10).translate((0, 0, 5)).val()
    s, _, errs, _ = F.edit(plate, [
        {"type": "mount", "part": "bearing_6001", "face": "top", "x": -20, "y": 0, "depth_mm": 8},
        {"type": "hole", "face": "top", "x": 25, "y": 20, "kind": "tapped", "callout": "M5", "depth_mm": 10},
        {"type": "hole", "face": "top", "x": 25, "y": -20, "kind": "clearance", "callout": "M4", "through": True},
        {"type": "hole", "face": "top", "x": 30, "y": 0, "dia_mm": 6, "through": True},
    ])
    assert not errs
    return s


def test_holes_are_classified_by_function(part):
    a = T.advise(part, "cnc_milling")
    roles = {h["dia_mm"]: h["role"] for h in a["holes"]}
    assert roles[4.2] == "tapped M5" and roles[4.5] == "clearance for M4"
    assert "6001" in roles[28.0] and roles[6.0] == "unknown"
    assert {"hole_dia": 28.0, "fit": "H7"} in a["callouts_to_add"]
    assert a["questions"] and "6 mm" in a["questions"][0]
    assert a["general_tolerance"]["standard"] == "ISO 2768-m"


def test_printed_parts_get_inserts_not_threads(part):
    a = T.advise(part, "fdm")
    tap = next(h for h in a["holes"] if h["dia_mm"] == 4.2)
    assert "insert" in tap["suggestion"] and not a["callouts_to_add"]


def test_existing_callouts_are_kept(part):
    a = T.advise(part, "cnc_milling", callouts=[{"hole_dia": 6.0, "fit": "H7"}])
    six = next(h for h in a["holes"] if h["dia_mm"] == 6.0)
    assert six["role"] == "already called out" and not a["questions"]


def test_iso2768_table():
    assert T.general_tol(90, "m") == 0.3 and T.general_tol(10, "f") == 0.1 and T.general_tol(2500, "c") == 3.0


def test_blanket_tolerance_costs_money(part, tmp_path):
    p = tmp_path / "p.step"
    cq.exporters.export(part, str(p))
    r = server.suggest_tolerances(process="cnc_milling", step_path=str(p), material="Al 6061", quantity=10,
                                  country="IN", tolerance_mm=0.02)
    eff = r["blanket_tolerance"]["price_effect"]
    assert eff["saving_pct"] > 0 and "saves" in r["summary"]
    ok = server.suggest_tolerances(process="cnc_milling", step_path=str(p), tolerance_mm=0.5)
    assert "fine" in ok["blanket_tolerance"]["verdict"]
