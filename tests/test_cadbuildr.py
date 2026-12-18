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


# CADbuildr's sheet-metal L bracket, shared by its author under MIT as a test fixture (FabRouter/fabrouter#38).
# castiron writes the 1 mm bend as flat facets; it must still unfold and pick laser_cut_bend.
L_BRACKET = """
from cadbuildr.foundation import Part, Sketch, Rectangle, Line, Point
from cadbuildr.foundation import SheetMetalBaseFlange, SheetMetalEdgeFlange, SheetMetalToSolid


class SheetMetalLBracket(Part):
    def __init__(self, width=60, depth=40, thickness=2, wall_height=20):
        s = Sketch(self.xy())
        plate = Rectangle.from_center_and_sides(s.origin, width, depth)
        base = SheetMetalBaseFlange(profile=plate, thickness=thickness)
        front_edge = Line(Point(s, -width / 2, -depth / 2), Point(s, width / 2, -depth / 2))
        bracket = SheetMetalEdgeFlange(body=base, edge=front_edge, length=wall_height)
        self.add_operation(SheetMetalToSolid(body=bracket))


result = SheetMetalLBracket()
"""


def test_foundation_sheet_metal_bracket_unfolds(tmp_path):
    pytest.importorskip("castiron")
    r = server.build_part(L_BRACKET, name="bracket", material="steel", quantity=10, out_dir=str(tmp_path))
    assert "error" not in r, r
    assert r["check"]["process"] == "laser_cut_bend", r.get("why")
    assert not [i for i in r["check"]["issues"] if i["severity"] == "error"]
    assert r["check"]["facts"]["sheet_thickness_mm"] == 2.0
    assert "flat_dxf" in r["files"]
