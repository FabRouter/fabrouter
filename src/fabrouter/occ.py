"""Quick reading of OCCT's own lists.

Looping over one from Python takes about 4.5 ms to start (pybind11 sets up a new iterator type each time); reading it
by number takes 0.01 ms. CadQuery loops over one for every Faces(), Edges() or Wires(), so checking a part with a
thousand faces spent most of a minute on nothing. Importing this module makes CadQuery read them by number: same
shapes, same order.
"""

from __future__ import annotations

import cadquery as cq
from fabrouter.clock import tick
from cadquery.occ_impl import shapes
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS_Shape
from OCP.TopTools import TopTools_IndexedMapOfShape, TopTools_ListOfShape


def _entities(self: cq.Shape, topo_type: str) -> list[TopoDS_Shape]:
    tick()  # nearly every long loop over a part comes through here
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(self.wrapped, shapes.inverse_shape_LUT[topo_type], found)
    return [found.FindKey(i) for i in range(1, found.Extent() + 1)]


if hasattr(cq.Shape, "_entities") and hasattr(shapes, "inverse_shape_LUT"):  # another CadQuery: slower, not broken
    cq.Shape._entities = _entities


def items(shapes_list: TopTools_ListOfShape) -> list[TopoDS_Shape]:
    """What is in the list, in order."""
    n = shapes_list.Extent()
    if n <= 2:  # an edge nearly always has two faces
        return [shapes_list.First(), shapes_list.Last()][:n] if n else []
    rest, out = TopTools_ListOfShape(), []
    rest.Assign(shapes_list)
    while not rest.IsEmpty():
        out.append(rest.First())
        rest.RemoveFirst()
    return out
