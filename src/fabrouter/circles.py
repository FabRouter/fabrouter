"""Full circles in a B-rep, whether an exporter wrote each as one closed edge or split it into arcs.

CadQuery writes a hole's rim as a single closed CIRCLE edge. Other kernels (CADbuildr's IronStream,
and many CAD exporters) split the same rim into two or more arcs, so code that only counts closed
CIRCLE edges misses those holes. These helpers treat a set of arcs on one circle that together go
all the way round as one full circle.
"""

from __future__ import annotations

import math

import cadquery as cq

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
