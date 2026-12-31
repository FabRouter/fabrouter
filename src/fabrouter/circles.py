"""Full circles in a B-rep, whether an exporter wrote each as one closed edge or split it into arcs.

CadQuery writes a hole's rim as a single closed CIRCLE edge. Other kernels (CADbuildr's IronStream,
and many CAD exporters) split the same rim into two or more arcs, so code that only counts closed
CIRCLE edges misses those holes. These helpers treat a set of arcs on one circle that together go
all the way round as one full circle.
"""

from __future__ import annotations

import math

import cadquery as cq
from fabrouter import occ  # noqa: F401 - makes Faces() and Edges() quick
from fabrouter.once import per_shape
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepGProp import BRepGProp_Face
from OCP.gp import gp_Pnt, gp_Vec

Circle = tuple[tuple[float, float, float], float]  # (centre, radius)


def _circ(e: cq.Edge):
    c = e._geomAdaptor().Circle()
    loc, ax = c.Location(), c.Axis().Direction()
    d = (ax.X(), ax.Y(), ax.Z())
    if max(d, key=abs) < 0:  # an axis and its reverse are the same circle
        d = tuple(-v for v in d)
    return (loc.X(), loc.Y(), loc.Z()), d, c.Radius()


def _key(centre, axis, r) -> tuple:
    return tuple(round(v, 3) for v in (*centre, *axis, r))


def _goes_round(length: float, r: float) -> bool:
    return abs(length - 2 * math.pi * r) <= 1e-3 * max(1.0, r)


def full_circles(edges) -> list[Circle]:
    """Every full circle among `edges`: one closed CIRCLE edge, or arcs on the same circle whose
    lengths add up to the whole circumference."""
    groups: dict[tuple, list] = {}
    for e in edges:
        if e.geomType() != "CIRCLE":
            continue
        centre, axis, r = _circ(e)
        g = groups.setdefault(_key(centre, axis, r), [centre, r, 0.0])
        g[2] += e.Length()
    return [(c, r) for c, r, length in groups.values() if _goes_round(length, r)]


def wire_circle(w: cq.Wire) -> Circle | None:
    """The circle if this wire is exactly one full circle (whole or in arcs), else None."""
    es = w.Edges()
    if not es or any(e.geomType() != "CIRCLE" for e in es):
        return None
    keys = {_key(*_circ(e)) for e in es}
    if len(keys) != 1:
        return None
    found = full_circles(es)
    return found[0] if len(found) == 1 else None


@per_shape
def round_walls(shape: cq.Shape) -> list[list[cq.Face]]:
    """Every cylindrical wall that goes all the way round (a hole, bore, boss or shaft), as the faces it is made
    of: one face, or the halves or quarters many CAD exporters split it into. Faces belong together when they are
    on the same cylinder, face the same way and lie side by side; fillets, bends and slot ends never go all the
    way round, so they are left out."""
    groups: list[tuple] = []  # (faces inward, radius, axis direction, axis foot, pieces)
    for f in shape.Faces():
        if f.geomType() != "CYLINDER":
            continue
        cyl = BRepAdaptor_Surface(f.wrapped).Cylinder()
        o, d = cq.Vector(cyl.Axis().Location()), cq.Vector(cyl.Axis().Direction())
        if max(d.toTuple(), key=abs) < 0:  # an axis and its reverse are the same line
            d = d * -1
        foot = o - d * o.dot(d)  # where the axis passes closest to the origin: the same for every piece
        u0, u1, v0, v1 = f._uvBounds()
        p, n = gp_Pnt(), gp_Vec()
        BRepGProp_Face(f.wrapped).Normal((u0 + u1) / 2, (v0 + v1) / 2, p, n)
        out = cq.Vector(p) - foot
        inward = cq.Vector(n).dot(out - d * out.dot(d)) < 0
        same = cq.Vector(cyl.Axis().Direction()).dot(d)
        lo, hi = sorted(o.dot(d) + same * v for v in (v0, v1))
        for side, r, axis, at, pieces in groups:
            if side == inward and abs(r - cyl.Radius()) < 1e-3 and axis.dot(d) > 1 - 1e-8 and (at - foot).Length < 1e-3:
                break
        else:
            pieces = []
            groups.append((inward, cyl.Radius(), d, foot, pieces))
        pieces.append((lo, hi, u1 - u0, f))
    walls = []
    for *_, pieces in groups:
        run: list = []
        top = -math.inf
        for piece in [*sorted(pieces, key=lambda x: x[:2]), None]:
            if piece is None or piece[0] >= top - 1e-3:  # a gap along the axis: the next hole starts here
                if sum(x[2] for x in run) >= 1.9 * math.pi:
                    walls.append([x[3] for x in run])
                run, top = [], -math.inf
            if piece:
                run.append(piece)
                top = max(top, piece[1])
    return walls
