from __future__ import annotations

import cadquery as cq
import pytest

from fabrouter import features as F
from fabrouter import server


@pytest.fixture(scope="module")
def motor_plate(tmp_path_factory) -> str:
    plate = cq.Workplane("XY").box(90, 70, 6).translate((0, 0, 3)).val()
    s, _, errs, _ = F.edit(plate, [
        {"type": "mount", "part": "nema17", "face": "top", "x": -15, "y": 0, "through": True},
        {"type": "mount", "part": "bearing_608", "face": "top", "x": 28, "y": 15, "depth_mm": 5},
        {"type": "hole", "face": "top", "x": 30, "y": -20, "kind": "tapped", "callout": "M5", "depth_mm": 6},
    ])
    assert not errs
    p = tmp_path_factory.mktemp("hw") / "plate.step"
    cq.exporters.export(s, str(p))
    return str(p)


def _by(r: dict) -> dict:
    return {(i["item"], i["size"]): i for i in r["items"]}


def test_motor_plate_needs_screws_and_a_bearing(motor_plate):
    r = server.list_hardware(process="cnc_milling", step_path=motor_plate, quantity=5)
    by = _by(r)
    m3 = by[("socket head cap screw", "M3")]
    assert m3["per_part"] == 4 and m3["count"] == 20 and m3["length_mm"] == 12
    assert by[("ball bearing", "608 (8x22x7)")]["count"] == 5
    assert ("socket head cap screw", "M5") in by


def test_printed_part_gets_insert_note(motor_plate):
    r = server.list_hardware(process="fdm", step_path=motor_plate)
    assert any("insert" in n for n in r["notes"])


def test_plain_block_needs_nothing(tmp_path):
    p = tmp_path / "b.step"
    cq.exporters.export(cq.Workplane().box(20, 20, 20), str(p))
    r = server.list_hardware(process="cnc_milling", step_path=str(p))
    assert r["items"] == [] and "No screws" in r["summary"]


def test_plan_project_totals_hardware(motor_plate):
    r = server.plan_project(parts=[{"name": "plate", "quantity": 3, "step_path": motor_plate,
                                    "process": "cnc_milling"}], country="IN")
    m3 = next(h for h in r["hardware"] if h["size"] == "M3")
    assert m3["count"] == 12 and m3["used_by"] == ["plate"]
