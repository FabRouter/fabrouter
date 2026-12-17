"""build_part with a CADbuildr foundation part: castiron compiles it offline and writes the STEP."""

import cadquery as cq
import pytest

from fabrouter import server

PLATE = """
from cadbuildr.foundation import Part, Sketch, Point, Line, Polygon, Extrusion, Circle


class Plate(Part):
    def __init__(self):
        s = Sketch(self.xy())
        p = [Point(s, 0, 0), Point(s, 60, 0), Point(s, 60, 40), Point(s, 0, 40)]
        self.add_operation(Extrusion(Polygon([Line(p[i], p[(i + 1) % 4]) for i in range(4)]), 5))
        for x in (10, 50):
            self.add_operation(Extrusion(Circle(Point(s, x, 20), 3), 5, cut=True))


result = Plate()
"""


def test_foundation_part_builds_and_checks(tmp_path):
    pytest.importorskip("castiron")
    r = server.build_part(PLATE, name="plate", process="cnc_milling", material="aluminium 6061", out_dir=str(tmp_path))
    assert "error" not in r, r
    step = tmp_path / r["files"]["step"].split("/")[-1]
    shape = cq.importers.importStep(str(step)).val()
    assert shape.isValid() and abs(shape.Volume() - (60 * 40 * 5 - 2 * 3.14159265 * 9 * 5)) < 1
    assert r["check"]["facts"]["circle_diameters_mm"] == [6.0]


def test_foundation_script_errors_reported(tmp_path):
    pytest.importorskip("castiron")
    r = server.build_part(PLATE.replace("Point(s, 0, 0)", "Point(s, 0)"), out_dir=str(tmp_path))
    assert "error" in r and r["detail"]


def test_missing_castiron_says_how_to_install(tmp_path):
    code = """
import sys
sys.modules["castiron"] = None  # as if castiron were not installed


class Part:
    pass


Part.__module__ = "cadbuildr.foundation"
result = Part()
"""
    r = server.build_part(code, out_dir=str(tmp_path))
    assert "castiron is not installed" in r["error"] and "fabrouter[cadbuildr]" in r["fix"]
