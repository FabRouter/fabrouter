import copy

import pytest

from fabrouter import custom, server

L_BRACKET = {
    "base": {"type": "extrude", "plane": "XZ", "height_mm": 30,
             "profile": {"shape": "polygon", "points": [[0, 0], [60, 0], [60, 5], [5, 5], [5, 40], [0, 40]]}},
    "edges": [{"type": "fillet", "edges": "vertical", "size_mm": 1}],
}
STANDOFF = {"base": {"type": "revolve", "points": [[0, 0], [5, 0], [5, 20], [3, 20], [3, 25], [0, 25]]}}


def test_l_bracket_from_a_description(tmp_path):
    r = server.custom_part(spec=L_BRACKET, name="l_bracket", quantity=10, country="IN", out_dir=str(tmp_path),
                           features=[{"type": "hole", "face": "bottom", "x": 15, "y": 0, "dia_mm": 5.5,
                                      "through": True}])
    assert set(r["files"]) >= {"step", "stl", "drawing_pdf"}
    assert r["geometry"]["bbox_mm"] == [60.0, 30.0, 40.0]
    assert r["geometry"]["edges"][0]["type"] == "fillet" and r["features"]["applied"][0]["type"] == "hole"
    assert "estimate" in r and "errors" not in r


def test_standoff_by_revolve_is_turnable(tmp_path):
    r = server.custom_part(spec=STANDOFF, name="standoff", process="cnc_turning", material="aluminium 6061",
                           quantity=20, out_dir=str(tmp_path))
    assert r["process"] == "cnc_turning"
    assert not [i for i in r["check"]["issues"] if i["severity"] == "error"]
    assert r["geometry"]["bbox_mm"] == [10.0, 10.0, 25.0]


def test_plate_with_boss_and_chamfer_is_one_solid():
    spec = {"base": {"type": "extrude", "height_mm": 4,
                     "profile": {"shape": "rect", "w_mm": 80, "h_mm": 50, "corner_radius_mm": 5}},
            "add": [{"face": "top", "x": 20, "y": 0, "height_mm": 8, "profile": {"shape": "circle", "dia_mm": 12}}],
            "edges": [{"type": "chamfer", "edges": "top", "size_mm": 0.5}]}
    shape, rep, errs, fatal = custom.build(spec)
    assert fatal is None and errs == [] and len(shape.Solids()) == 1 and shape.isValid()
    assert rep["bbox_mm"] == [80.0, 50.0, 12.0]


@pytest.mark.parametrize("spec,msg", [
    ("box", "spec must be an object"),
    ({"base": {"type": "loft"}}, "extrude or revolve"),
    ({"base": {"type": "extrude", "profile": {"shape": "rect", "w_mm": -1, "h_mm": 5}, "height_mm": 4}}, "w_mm"),
    ({"base": {"type": "extrude", "profile": {"shape": "star"}, "height_mm": 4}}, "shape must be one of"),
    ({"base": {"type": "revolve", "points": [[0, 0], [0, 5], [0, 9]]}}, "off the axis"),
    ({"base": {"type": "revolve", "points": [[-1, 0], [5, 0], [5, 5]]}}, "between 0"),
    ({"base": STANDOFF["base"], "code": "import os"}, "unknown spec keys"),
])
def test_bad_specs_are_refused_with_a_reason(spec, msg):
    r = server.custom_part(spec=spec)
    assert msg in r["error"] and "fix" in r


def test_failed_boss_or_edge_is_skipped_not_fatal(tmp_path):
    spec = {"base": {"type": "extrude", "height_mm": 4, "profile": {"shape": "rect", "w_mm": 20, "h_mm": 20}},
            "add": [{"face": "top", "x": 30, "y": 0, "height_mm": 3, "profile": {"shape": "circle", "dia_mm": 5}}],
            "edges": [{"type": "fillet", "edges": "vertical", "size_mm": 50}]}
    r = server.custom_part(spec=spec, out_dir=str(tmp_path))
    assert [e["where"] for e in r["errors"]] == ["add[0]", "edges[0]"]
    assert "step" in r["files"] and "could not be applied" in r["summary"]


def test_custom_part_works_when_hosted(tmp_path, monkeypatch):
    monkeypatch.setitem(server.HOSTED, "on", True)
    monkeypatch.setitem(server.HOSTED, "files_dir", tmp_path)
    monkeypatch.setitem(server.HOSTED, "public_url", "https://example.test")
    r = server.custom_part(spec=STANDOFF, name="standoff")
    assert "error" not in r and r["files"]["step"].startswith("https://")


def test_mount_places_real_motor_holes_and_bearing_fit():
    import cadquery as cq

    from fabrouter import features as F

    plate = cq.Workplane("XY").box(80, 80, 6).translate((0, 0, 3)).val()
    s, applied, errs, co = F.edit(plate, [
        {"type": "mount", "part": "nema17", "face": "top", "x": 0, "y": 0, "through": True},
    ])
    assert not errs and applied[0]["holes"] == 5 and applied[0]["screws"] == "M3"
    # an M3 clearance hole (3.4 mm) at each corner of the 31 mm square
    for hx, hy in [(15.5, 15.5), (-15.5, 15.5), (15.5, -15.5), (-15.5, -15.5)]:
        assert not s.isInside(cq.Vector(hx, hy, 3)) and s.isInside(cq.Vector(hx + 2.5, hy, 3))
    assert not s.isInside(cq.Vector(0, 0, 3))  # pilot opening
    _, _, errs, co = F.edit(plate, [{"type": "mount", "part": "bearing_608", "face": "top", "x": 0, "y": 0,
                                     "depth_mm": 4}])
    assert not errs and co and co[0]["fit"] == "H7" and co[0]["hole_dia"] == 22.0


def test_mount_rejects_bad_parts_and_patterns():
    import cadquery as cq

    from fabrouter import features as F

    plate = cq.Workplane("XY").box(60, 60, 4).translate((0, 0, 2)).val()
    _, applied, errs, _ = F.edit(plate, [
        {"type": "mount", "part": "nema99", "face": "top", "x": 0, "y": 0, "through": True},
        {"type": "mount", "part": "fan_120mm", "face": "top", "x": 0, "y": 0, "through": True},
        {"type": "mount", "part": "nema17", "face": "top", "x": 0, "y": 0, "through": True,
         "pattern": {"kind": "linear", "count": 2, "pitch_mm": 10}},
    ])
    assert not applied and [e["index"] for e in errs] == [0, 1, 2]
    assert "list_standard_parts" in errs[0]["reason"] and "fit" in errs[1]["reason"]


def test_list_standard_parts_matches_known_dimensions():
    names = {p["name"]: p for p in server.list_standard_parts()}
    assert names["nema17"]["holes_mm"][1][0] - names["nema17"]["holes_mm"][0][0] == 31.0
    assert names["raspberry_pi_5"]["screws"] == "M2.5" and names["bearing_608"]["center_fit"] == "H7"
    assert all(p["source"] for p in names.values())


def test_every_part_gets_a_preview_png(tmp_path):
    import zlib

    r = server.custom_part(spec={"base": {"type": "extrude", "plane": "XY",
                                          "profile": {"shape": "rect", "w_mm": 60, "h_mm": 40}, "height_mm": 5}},
                           features=[{"type": "mount", "part": "fan_30mm", "face": "top", "x": 0, "y": 0,
                                      "through": True}],
                           name="fan_plate", out_dir=str(tmp_path))
    png = r["files"]["preview_png"]
    data = open(png, "rb").read()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    idat = data[data.index(b"IDAT") + 4:data.index(b"IEND") - 8]
    raw = zlib.decompress(idat)
    assert len(raw) == 480 * (1 + 640 * 3)
    # the part is drawn: not every pixel is background
    assert raw.count(bytes([247, 247, 245])) < 640 * 480 * 0.95


PLATE = {"shape": "rect", "w_mm": 80, "h_mm": 40}


@pytest.mark.parametrize(
    "spec",
    [
        {"profile": PLATE, "extrude": 3},
        {"profile": PLATE, "extrude": {"distance_mm": 3}},
        {"extrude": {"profile": {"w_mm": 80, "h_mm": 40}, "height_mm": 3}},
        {"profile": [[0, 0], [80, 0], [80, 40], [0, 40]], "extrude": {"height": 3}},
        {"base": {"profile": PLATE, "thickness_mm": 3}},
    ],
)
def test_the_same_plate_said_other_ways(spec):
    asked = copy.deepcopy(spec)
    shape, report, errors, fatal = custom.build(spec)
    assert not fatal and not errors and spec == asked
    assert report["base"]["type"] == "extrude" and report["bbox_mm"] == [80, 40, 3]
    assert shape.Volume() == pytest.approx(80 * 40 * 3)


def test_a_revolve_without_its_type_and_what_stays_refused():
    outline = [[0, 0], [5, 0], [5, 20], [0, 20]]
    assert custom.build({"revolve": outline})[1]["base"]["type"] == "revolve"
    assert custom.build({"base": {"points": outline}})[1]["base"]["type"] == "revolve"
    for spec in (
        {"profile": PLATE, "extrude": 3, "revolve": outline},  # two parts in one
        {"profile": PLATE, "extrude": {"height": 3, "depth": 4}},  # which of them?
        {"profile": PLATE, "extrude": 3, "holes": []},
        {"profile": PLATE},
    ):
        assert custom.build(spec)[3]
    assert custom.EXAMPLE in custom.build({"extrude": 3, "revolve": outline})[3]
