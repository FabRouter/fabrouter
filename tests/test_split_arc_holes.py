"""Holes whose rim is split into arcs (CADbuildr's IronStream and many CAD exporters write them that way)
must count the same as holes CadQuery writes as one closed circle."""

import cadquery as cq

from fabrouter import pricing, sheet
from fabrouter.checker import check
from fabrouter.circles import full_circles, wire_circle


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
