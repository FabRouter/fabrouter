"""Surfaces as other CAD tools write them (found on parts from public hardware projects, Dec 2026)."""
import cadquery as cq
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.Geom import Geom_CylindricalSurface, Geom_RectangularTrimmedSurface
from OCP.gp import gp_Ax3
import math

from fabrouter.drawing import _is_concave


def test_a_cylinder_trimmed_away_from_its_origin_is_read():
    # the hole starts 16 mm up its own axis, so its surface has no point near the origin: this used to crash the
    # drawing and with it the whole check
    surface = Geom_RectangularTrimmedSurface(Geom_CylindricalSurface(gp_Ax3(), 2.75), 0, 2 * math.pi, 16.2, 21.8, True, True)
    boss = cq.Face(BRepBuilderAPI_MakeFace(surface, 1e-6).Face())
    hole = cq.Face(boss.wrapped.Reversed())
    assert _is_concave(hole) and not _is_concave(boss)
