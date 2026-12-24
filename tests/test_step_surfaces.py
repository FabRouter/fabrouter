"""STEP files that hold watertight surfaces instead of a solid, as CadQuery writes a part that ends in .shell()."""

import pathlib

import cadquery as cq
import pytest
from fabrouter import server


def test_a_watertight_surface_step_is_read_as_a_solid(tmp_path: pathlib.Path) -> None:
    tray = cq.Workplane().box(60, 40, 30).faces(">Z").shell(-2)
    path = tmp_path / "tray.step"
    cq.exporters.export(tray, str(path))
    assert "MANIFOLD_SOLID_BREP" not in path.read_text()  # otherwise this test no longer covers the case
    shape, err = server._load_step(str(path), None)
    assert err is None and len(shape.Solids()) == 1 and shape.isValid()
    assert shape.Volume() == pytest.approx(tray.val().Volume())
    assert server.check_part("fdm", step_path=str(path))["ok"]


def test_an_open_surface_is_still_refused(tmp_path: pathlib.Path) -> None:
    faces = cq.Workplane().box(60, 40, 30).faces("not >Z").vals()
    path = tmp_path / "open.step"
    cq.exporters.export(cq.Workplane(cq.Shell.makeShell(faces)), str(path))
    assert "no solid" in server.check_part("fdm", step_path=str(path))["error"]
