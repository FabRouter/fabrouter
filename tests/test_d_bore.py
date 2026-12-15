"""D-bores: recognised, dimensioned across the flat, and flagged as an extra operation on machines."""
import cadquery as cq

from fabrouter import checker, server
from fabrouter.drawing import find_holes


def _d_block():
    body = cq.Workplane().box(30, 30, 10).faces(">Z").workplane().circle(4).cutThruAll()
    return body.union(cq.Workplane().box(8, 2, 10).translate((0, -3.5, 0))).val()


def test_d_bore_is_found_with_its_across_flat_size():
    holes = find_holes(_d_block())
    assert [(h.diameter, h.flat) for h in holes] == [(8.0, 6.5)]
    knob = find_holes(server.TEMPLATES["d_shaft_knob"].make().val())
    assert [(h.diameter, h.flat) for h in knob] == [(6.2, 4.7)]


def test_slot_ends_are_not_d_bores():
    slot = cq.Workplane().box(60, 30, 5).faces(">Z").workplane().slot2D(20, 6).cutThruAll().val()
    assert find_holes(slot) == []


def test_machining_a_d_bore_is_flagged_and_printing_is_not():
    codes = {i["code"] for i in checker.check(_d_block(), "cnc_milling")["issues"]}
    assert "INTERNAL_FLAT" in codes
    assert "INTERNAL_FLAT" not in {i["code"] for i in checker.check(_d_block(), "fdm")["issues"]}


def test_drawing_hole_table_gives_the_flat(tmp_path):
    from pypdf import PdfReader

    step = tmp_path / "d.step"
    cq.exporters.export(_d_block(), str(step))
    d = server.make_drawing(step_path=str(step), name="d", out_dir=str(tmp_path))
    text = "".join(p.extract_text() for p in PdfReader(d["files"]["drawing_pdf"]).pages)
    assert "D-FLAT 6.5" in text
