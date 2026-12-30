"""Holes whose rim is split into arcs (CADbuildr's IronStream and many CAD exporters write them that way)
must count the same as holes CadQuery writes as one closed circle."""

import math

import cadquery as cq
import pytest
from fabrouter import dfm, pricing, sheet
from fabrouter.checker import check
from fabrouter.circles import full_circles, round_walls, wire_circle


def _plate(split: bool, d: float = 6.0) -> cq.Shape:
    """60 x 40 x 5 plate with two holes at x = -20 and 20, as castiron writes it (split) or as CadQuery does."""
    r = d / 2
    if not split:
        return cq.Workplane().box(60, 40, 5).faces(">Z").workplane().pushPoints([(-20, 0), (20, 0)]).hole(d).val()
    V = cq.Vector
    outer = cq.Wire.makePolygon([V(-30, -20, 0), V(30, -20, 0), V(30, 20, 0), V(-30, 20, 0)], close=True)
    rims = [
        cq.Wire.assembleEdges(
            [
                cq.Edge.makeThreePointArc(V(x + r, 0, 0), V(x, r, 0), V(x - r, 0, 0)),
                cq.Edge.makeThreePointArc(V(x - r, 0, 0), V(x, -r, 0), V(x + r, 0, 0)),
            ]
        )
        for x in (-20, 20)
    ]
    return cq.Solid.extrudeLinear(cq.Face.makeFromWires(outer, rims), V(0, 0, 5))


def test_split_rim_is_really_split():
    rims = [e for e in _plate(True).Edges() if e.geomType() == "CIRCLE"]
    assert rims and not any(e.IsClosed() for e in rims)


def test_full_circles_same_either_way():
    for split in (False, True):
        found = full_circles(_plate(split).Edges())
        assert sorted(round(2 * r, 3) for _, r in found) == [6.0] * 4, split


def test_checker_sees_split_holes():
    for split in (False, True):
        r = check(_plate(split), "cnc_milling")
        assert r["facts"]["circle_diameters_mm"] == [6.0], split


def test_small_split_hole_warned():
    r = check(_plate(True, d=0.8), "cnc_milling")
    assert "HOLE_TOO_SMALL" in {i["code"] for i in r["issues"]}


def test_pricing_counts_split_holes():
    assert pricing._holes(_plate(True)) == pricing._holes(_plate(False)) == 2


def test_wire_circle():
    top = _plate(True).faces(">Z")
    rims = [wire_circle(w) for w in top.innerWires()]
    assert len(rims) == 2 and all(c and abs(c[1] - 3) < 1e-6 for c in rims)
    assert wire_circle(top.outerWire()) is None
    assert sorted(round(c[0][0]) for c in sheet._hole_centers(top)) == [-20, 20]


def test_fillet_arcs_not_holes():
    rounded = cq.Workplane().box(40, 30, 5).edges("|Z").fillet(4).val()
    assert full_circles(rounded.Edges()) == []
    assert check(rounded, "cnc_milling")["facts"]["circle_diameters_mm"] == []


def _hole_at(split: bool, y: float, d: float, turn: float = 0) -> cq.Shape:
    """60 x 40 x 10 plate with one hole at (0, y), its wall whole or in two halves (seam turned by `turn` degrees)."""
    box = cq.Workplane().box(60, 40, 10)
    if not split:
        return box.cut(cq.Workplane().cylinder(20, d / 2).translate((0, y, 0))).val()
    V, r = cq.Vector, d / 2
    p = [V(r * math.cos(math.radians(turn + a)), y + r * math.sin(math.radians(turn + a)), 0) for a in (0, 90, 180, 270)]
    rim = cq.Wire.assembleEdges([cq.Edge.makeThreePointArc(p[0], p[1], p[2]), cq.Edge.makeThreePointArc(p[2], p[3], p[0])])
    outer = cq.Wire.makePolygon([V(-30, -20, 0), V(30, -20, 0), V(30, 20, 0), V(-30, 20, 0)], close=True)
    return cq.Solid.extrudeLinear(cq.Face.makeFromWires(outer, [rim]), V(0, 0, 10))


def _issue(part, code, process="cnc_milling"):
    return next((i for i in check(part, process)["issues"] if i["code"] == code), None)


@pytest.mark.parametrize("turn", [0, 45, 90])
@pytest.mark.parametrize("web,severity", [(0.4, "error"), (0.7, "warning")])
def test_split_hole_too_close_to_an_edge(web, severity, turn):
    whole, split = (_issue(_hole_at(s, 20 - 3 - web, 6, turn), "HOLE_NEAR_EDGE") for s in (False, True))
    assert whole and split, "missed"
    assert split["severity"] == whole["severity"] == severity
    assert split["value_mm"] == pytest.approx(web, abs=0.02)


def test_split_hole_with_room_is_fine():
    assert _issue(_hole_at(True, 10, 6), "HOLE_NEAR_EDGE") is None


def test_small_split_hole_is_not_an_internal_corner():
    for split in (False, True):
        assert _issue(_hole_at(split, 0, 1.6), "SMALL_INTERNAL_RADIUS") is None, split


def test_a_real_small_corner_still_warns():
    pocket = cq.Workplane().box(40, 40, 10).faces(">Z").workplane().rect(20, 20).extrude(-5, combine=False).edges("|Z").fillet(0.5)
    assert _issue(cq.Workplane().box(40, 40, 10).cut(pocket).val(), "SMALL_INTERNAL_RADIUS")


def test_round_walls():
    assert [len(g) for g in round_walls(_hole_at(False, 0, 6))] == [1]
    assert [len(g) for g in round_walls(_hole_at(True, 0, 6))] == [2]
    # rounded corners, slot ends and half-round notches are not holes
    assert round_walls(cq.Workplane().box(40, 30, 5).edges("|Z").fillet(4).val()) == []
    assert round_walls(cq.Workplane().box(40, 30, 5).faces(">Z").workplane().slot2D(20, 6).cutThruAll().val()) == []
    # two half-round notches on one axis, at different heights, do not make a hole between them
    notched = cq.Workplane().box(20, 20, 30)
    for x, z in ((1, 10), (-1, -10)):
        half = cq.Workplane().cylinder(5, 3).intersect(cq.Workplane().box(6, 6, 5).translate((3 * x, 0, 0)))
        notched = notched.cut(half.translate((0, 0, z)))
    assert round_walls(notched.val()) == []


def test_split_holes_in_two_lugs_are_two_holes():
    lug = _hole_at(True, 0, 6)
    both = cq.Compound.makeCompound([lug, lug.translate(cq.Vector(0, 0, 30))])
    assert [len(g) for g in round_walls(both)] == [2, 2]
    assert len(dfm.hole_webs(both, 100)) == 2
