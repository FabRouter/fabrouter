from __future__ import annotations

import cadquery as cq
import numpy as np
import pytest

from fabrouter import preview, server


@pytest.fixture(scope="module")
def box_step(tmp_path_factory) -> str:
    p = tmp_path_factory.mktemp("v") / "box.step"
    shape = cq.Workplane().box(60, 40, 20).faces(">Z").shell(-2).val()  # open-top box, 2 mm walls
    cq.exporters.export(shape, str(p))
    return str(p)


def test_views_png_with_section(box_step, tmp_path):
    r = server.render_views(step_path=box_step, out_dir=str(tmp_path))
    assert r["layout"] == [["iso", "front", "top"], ["right", "iso_back", "section"]]
    assert r["section_faces"] >= 1 and "section_error" not in r
    data = open(r["files"]["views_png"], "rb").read()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"


def test_section_face_is_drawn_in_the_cut_colour(box_step):
    shape = cq.importers.importStep(box_step).val()
    img, _ = preview.views_sheet(shape, cell=160)
    cell = img[161:, 322:]  # bottom-right tile
    orange = np.all(np.abs(cell.astype(int) - preview.CUT.astype(int)) < 90, axis=2) & (cell[..., 0] > cell[..., 2] + 60)
    assert orange.sum() > 50


@pytest.mark.parametrize("axis", ["x", "y", "z"])
def test_every_axis_cuts(box_step, axis):
    shape = cq.importers.importStep(box_step).val()
    cut, faces, at = preview.section(shape, axis)
    assert faces and cut.Volume() < shape.Volume()


def test_bad_arguments(box_step):
    assert "error" in server.render_views(step_path=box_step, section_axis="w")
    assert "error" in server.render_views(step_path=box_step, section_at=1.5)
