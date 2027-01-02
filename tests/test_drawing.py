import itertools
import re

import cadquery as cq
import pytest
from fabrouter import server
from fabrouter.drawing import DrawingInfo, boxes_overlap, find_holes, make_pdf, tight_bbox


def _layout_ok(summary: dict) -> None:
    L = summary["layout"]
    border = L["border"]
    for name, b in L.items():
        if name == "border":
            continue
        assert b[0] >= border[0] and b[1] >= border[1] and b[2] <= border[2] and b[3] <= border[3], f"{name} outside border"

    def sheet(name: str) -> str:
        return name.split("_")[0] if name.startswith("sheet") else "sheet1"

    items = [(k, v) for k, v in L.items() if k != "border"]
    for (n1, b1), (n2, b2) in itertools.combinations(items, 2):
        if sheet(n1) == sheet(n2):
            assert not boxes_overlap(b1, b2), f"{n1} overlaps {n2}"


@pytest.mark.parametrize("name", sorted(server.TEMPLATES))
def test_template_drawings_layout(name, tmp_path):
    m = server.TEMPLATES[name]
    M = m.META
    s = make_pdf(m.make().val(), str(tmp_path / f"{name}.pdf"),
                 DrawingInfo(name, M["material"], M["finish"], M["qty"], M["tolerance_mm"], M["process"], key_dims=m.DEFAULTS))
    _layout_ok(s)
    assert s["sheets"] == 1


def test_tight_bbox_has_no_tolerance_gap():
    b = tight_bbox(cq.Workplane().cylinder(12, 4).val())
    assert (round(b.xlen, 6), round(b.zlen, 6)) == (8.0, 12.0)


def test_many_holes_overflow_to_second_sheet(tmp_path):
    pts = [(x, y) for x in range(-90, 91, 12) for y in range(-40, 41, 12)]
    plate = cq.Workplane().box(200, 100, 3).faces(">Z").workplane().pushPoints(pts).hole(3).val()
    assert len(find_holes(plate)) == len(pts)
    s = make_pdf(plate, str(tmp_path / "many.pdf"), DrawingInfo("many"))
    _layout_ok(s)
    assert s["sheets"] == 2
    import pypdf
    text = "\n".join(pg.extract_text() for pg in pypdf.PdfReader(str(tmp_path / "many.pdf")).pages)
    ids = [ln.split()[0] for ln in text.splitlines() if ln.startswith("H") and ln.split()[0][1:].isdigit()]
    assert len(ids) == len(set(ids)) == len(pts)


def test_huge_hole_count_spans_more_sheets(tmp_path):
    pts = [(x, y) for x in range(-190, 191, 20) for y in range(-90, 91, 20)]
    plate = cq.Workplane().box(400, 200, 3).faces(">Z").workplane().pushPoints(pts).hole(3).val()
    s = make_pdf(plate, str(tmp_path / "huge.pdf"), DrawingInfo("huge"))
    _layout_ok(s)
    assert s["sheets"] >= 3


@pytest.mark.parametrize("dims", [(2, 2, 1), (600, 40, 3), (40, 40, 400)])
def test_extreme_aspect_ratios_layout(dims, tmp_path):
    s = make_pdf(cq.Workplane().box(*dims).val(), str(tmp_path / "x.pdf"), DrawingInfo("x"))
    _layout_ok(s)


def test_blind_vs_thru():
    m = server.TEMPLATES["enclosure"]
    hs = find_holes(m.make().val())
    assert sum(not h.thru for h in hs) == 4 and sum(h.thru for h in hs) == 1


def test_hole_entering_a_curved_surface_has_its_real_depth():
    rod = cq.Workplane("YZ").circle(9).extrude(100)
    rod = rod.cut(cq.Workplane("XY").circle(3.1).extrude(8).translate((50, 0, -9.5))).val()  # socket from below
    (h,) = find_holes(rod)
    assert h.diameter == 6.2 and not h.thru and 7 < h.depth < 8.5


def test_cross_hole_through_a_tube_is_one_through_hole():
    tube = cq.Workplane("YZ").circle(10).extrude(50).faces("<X").workplane().hole(12)
    tube = tube.cut(cq.Workplane("XY").circle(2).extrude(30).translate((25, 0, -15))).val()
    cross = [h for h in find_holes(tube) if h.diameter == 4.0]
    assert len(cross) == 1 and cross[0].thru


def _pdf_text(path) -> str:
    import pypdf

    return "\n".join(pg.extract_text() for pg in pypdf.PdfReader(str(path)).pages)


@pytest.mark.parametrize("name", ["l_bracket", "sheet_flange_plate"])
def test_hole_table_has_no_noise_after_meshing(name, tmp_path):
    """An STL export meshes the part; the hole table used to read the padded mesh box and print Z -0.01."""
    from cadquery import exporters

    shape = server.TEMPLATES[name].make().val()
    exporters.export(shape, str(tmp_path / "p.stl"))
    bb = tight_bbox(shape)
    for h in find_holes(shape):
        assert all(c == round(c, 3) for c in h.center)
        assert h.center[{"X": 0, "Y": 1, "Z": 2}[h.axis]] - (bb.xmin, bb.ymin, bb.zmin)["XYZ".index(h.axis)] >= 0
    make_pdf(shape, str(tmp_path / "p.pdf"), DrawingInfo(name))
    text = _pdf_text(tmp_path / "p.pdf")
    table = re.sub(r"\d{4}-\d\d-\d\d", "", text[text.index("HOLE TABLE"):])  # the drawing's date: 2027-01-02
    assert "-0" not in table and "0.01" not in table


def test_hole_coordinates_snap_near_zero():
    from fabrouter.drawing import _coord

    assert [_coord(v) for v in (-0.01, 0.049, -0.049, 0.05, 12.504, -3.0)] == ["0", "0", "0", "0.05", "12.5", "-3"]


def test_sheet_drawing_states_thickness_and_bends(tmp_path):
    m = server.TEMPLATES["sheet_flange_plate"]
    s = make_pdf(m.make().val(), str(tmp_path / "s.pdf"),
                 DrawingInfo("s", process="laser_cut_bend", thickness_mm=2.0))
    assert s["sheet"] == dict(thickness_mm=2.0,
                              bends=[dict(angle_deg=90.0, inner_radius_mm=2.0, flange_length_mm=16.0, count=1)])
    text = _pdf_text(tmp_path / "s.pdf")
    assert "SHEET THICKNESS 2 MM" in text and "1 x 90° INSIDE R2, FLANGE 16" in text and "THICKNESS" in text
    _layout_ok(s)


def test_non_sheet_drawing_has_no_sheet_block(tmp_path):
    s = make_pdf(server.TEMPLATES["l_bracket"].make().val(), str(tmp_path / "b.pdf"),
                 DrawingInfo("b", process="cnc_milling", thickness_mm=6.0))
    assert s["sheet"] is None and "SHEET THICKNESS" not in _pdf_text(tmp_path / "b.pdf")


def test_make_drawing_measures_sheet_thickness(tmp_path):
    from cadquery import exporters

    step = tmp_path / "plate.step"
    exporters.export(server.TEMPLATES["sheet_flange_plate"].make().val(), str(step))
    d = server.make_drawing(step_path=str(step), process="laser_cut_bend", out_dir=str(tmp_path))
    assert d["sheet"]["thickness_mm"] == pytest.approx(2.0, abs=0.01) and d["sheet"]["bends"][0]["count"] == 1
