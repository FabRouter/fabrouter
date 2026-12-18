"""Bends written as runs of flat facets (IronStream/CADbuildr and other faceted STEP exporters) unfold like true arcs."""

from __future__ import annotations

import math

import cadquery as cq
import pytest

from fabrouter import checker, sheet

T, RI, BASE, WALL, WIDTH = 2.0, 1.0, 40.0, 20.0, 60.0


def _l_bracket(facets: int | None) -> cq.Shape:
    """An L bracket in the YZ profile, extruded along X: a base flange, a 90 degree bend of inside radius RI,
    and an upright wall. `facets` None draws the bend as true arcs, otherwise as that many flat facets."""
    ro = RI + T
    cy, cz = 0.0, ro

    def arc(r: float, a0: float, a1: float) -> list[tuple[float, float]]:
        n = facets or 1
        return [
            (
                cy + r * math.cos(math.radians(a0 + (a1 - a0) * k / n)),
                cz + r * math.sin(math.radians(a0 + (a1 - a0) * k / n)),
            )
            for k in range(n + 1)
        ]

    if facets is None:
        mid_o = (
            cy + ro * math.cos(math.radians(-135)),
            cz + ro * math.sin(math.radians(-135)),
        )
        mid_i = (
            cy + RI * math.cos(math.radians(-135)),
            cz + RI * math.sin(math.radians(-135)),
        )
        wp = (
            cq.Workplane("YZ")
            .moveTo(BASE, 0)
            .lineTo(0, 0)
            .threePointArc(mid_o, (-ro, cz))
            .lineTo(-ro, cz + WALL)
            .lineTo(-RI, cz + WALL)
            .lineTo(-RI, cz)
            .threePointArc(mid_i, (0, T))
            .lineTo(BASE, T)
            .close()
        )
    else:
        pts = (
            [(BASE, 0.0)]
            + arc(ro, -90, -180)
            + [(-ro, cz + WALL), (-RI, cz + WALL)]
            + arc(RI, -180, -90)
        )
        pts.append((BASE, T))
        wp = cq.Workplane("YZ").polyline(pts).close()
    return wp.extrude(WIDTH).val()


@pytest.mark.parametrize("facets", [4, 16])
def test_faceted_bend_is_found_with_its_radius(facets: int) -> None:
    s = _l_bracket(facets)
    assert all(f.geomType() == "PLANE" for f in s.Faces())
    bends = sheet.find_bends(s, T)
    assert len(bends) == 1
    b = bends[0]
    assert b.angle_deg == pytest.approx(90, abs=0.01)
    assert b.inner_radius == pytest.approx(RI, abs=0.01)
    assert b.length == pytest.approx(WIDTH, abs=0.01)


def test_faceted_bend_unfolds_like_the_true_arc() -> None:
    flat_true, info_true = sheet.unfold(_l_bracket(None), T)
    flat_facet, info_facet = sheet.unfold(_l_bracket(16), T)
    assert flat_true is not None and flat_facet is not None, (info_true, info_facet)
    assert info_facet["flat_size_mm"] == pytest.approx(
        info_true["flat_size_mm"], abs=0.05
    )
    # legs measured from the tangent lines, plus the bend allowance angle * (r + k t)
    expected = BASE + WALL + math.pi / 2 * (RI + 0.44 * T)
    assert info_facet["flat_size_mm"][1] == pytest.approx(expected, abs=0.05)


def test_faceted_bracket_passes_laser_cut_bend() -> None:
    r = checker.check(_l_bracket(16), "laser_cut_bend", material="steel")
    codes = {i["code"] for i in r["issues"]}
    assert r["ok"], r["issues"]
    assert "NO_FLAT_PATTERN" not in codes and "SHARP_BEND" not in codes


def test_faceted_tube_is_not_a_bend() -> None:
    """A finely faceted round tube has no flat flanges: no bends, and no flat pattern."""
    tube = cq.Workplane("XY").polygon(64, 40).polygon(64, 36).extrude(50).val()
    assert sheet.find_bends(tube, T) == []
    assert sheet.unfold(tube, T)[0] is None
