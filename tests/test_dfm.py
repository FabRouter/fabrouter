"""Each geometric check must fire on a part that has the defect, point at it, and stay quiet on good parts."""
import math

import cadquery as cq
import pytest
from fabrouter import checker, dfm, server


def codes(shape, process, **kw):
    r = checker.check(shape, process, **kw)
    return {i["code"]: i for i in r["issues"]}, r


@pytest.mark.parametrize("name", sorted(server.TEMPLATES))
def test_templates_have_no_geometry_errors(name):
    m = server.TEMPLATES[name]
    issues, r = codes(m.make().val(), m.META["process"], tolerance=m.META.get("tolerance_mm"),
                      thickness=m.DEFAULTS.get("thickness"), expects_hollow=bool(m.META.get("hollow")))
    assert r["ok"], r["issues"]
    assert "analysis_error" not in r["facts"] and "analysis_errors" not in r["facts"], r["facts"]
    assert not {"THIN_WALL", "NOT_SHEET", "SHARP_INTERNAL_CORNER", "NOT_TURNABLE", "DEEP_HOLE"} & set(issues)


def test_thin_wall_found_and_located():
    shell = cq.Workplane().box(50, 50, 20).faces(">Z").shell(-0.4).val()
    issues, r = codes(shell, "sls_mjf")
    i = issues["THIN_WALL"]
    assert i["severity"] == "error" and abs(i["value_mm"] - 0.4) < 0.05 and len(i["location_mm"]) == 3
    assert not r["ok"]


def test_sharp_pocket_corners_counted():
    pocket = cq.Workplane().box(60, 40, 20).faces(">Z").workplane().rect(40, 20).cutBlind(-15).val()
    issues, _ = codes(pocket, "cnc_milling")
    assert issues["SHARP_INTERNAL_CORNER"]["count"] == 4


def test_filleted_pocket_passes_but_tiny_radius_warns():
    base = cq.Workplane().box(60, 40, 20).faces(">Z").workplane().rect(40, 20).cutBlind(-15)
    good = base.edges("|Z").edges(cq.selectors.BoxSelector((-21, -11, -20), (21, 11, 20))).fillet(4).val()
    issues, _ = codes(good, "cnc_milling")
    assert "SHARP_INTERNAL_CORNER" not in issues and "SMALL_INTERNAL_RADIUS" not in issues
    tiny = base.edges("|Z").edges(cq.selectors.BoxSelector((-21, -11, -20), (21, 11, 20))).fillet(0.3).val()
    issues, _ = codes(tiny, "cnc_milling")
    assert issues["SMALL_INTERNAL_RADIUS"]["value_mm"] == pytest.approx(0.3, abs=0.01)


def test_deep_hole():
    deep = cq.Workplane().box(20, 20, 60).faces(">Z").workplane().hole(3, 40).val()
    issues, _ = codes(deep, "cnc_milling")
    assert issues["DEEP_HOLE"]["value_mm"] == pytest.approx(40, abs=0.1)


def test_not_sheet():
    boss = cq.Workplane().box(100, 60, 3).faces(">Z").workplane().rect(20, 20).extrude(10).val()
    issues, r = codes(boss, "laser_cut_bend", thickness=3)
    assert issues["NOT_SHEET"]["severity"] == "error" and not r["ok"]
    plate = cq.Workplane().box(100, 60, 3).faces(">Z").workplane().rarray(20, 20, 4, 2).hole(4).val()
    issues, r = codes(plate, "laser_cut_bend", thickness=3)
    assert r["ok"] and "NOT_SHEET" not in issues


def test_turnability():
    shaft = cq.Workplane("XY").circle(10).extrude(40).faces(">Z").workplane().circle(6).extrude(10).val()
    assert "NOT_TURNABLE" not in codes(shaft, "cnc_turning")[0]
    cross = cq.Workplane("XY").circle(10).extrude(40).cut(
        cq.Workplane("YZ").center(0, 20).circle(2).extrude(15, both=True)).val()
    assert codes(cross, "cnc_turning")[0]["OFF_AXIS_FEATURES"]["severity"] == "warning"
    assert codes(cq.Workplane().box(10, 10, 10).val(), "cnc_turning")[0]["NOT_TURNABLE"]["severity"] == "error"


def test_fdm_support_and_orientation():
    tee = cq.Workplane().box(10, 10, 30).faces(">Z").workplane().rect(60, 10).extrude(5).val()
    issues, r = codes(tee, "fdm")
    assert "SUPPORT_NEEDED" in issues
    assert r["facts"]["best_print_face_down"] == "+Z"


def test_undercut_and_setups():
    box = cq.Workplane().box(60, 40, 20).faces(">Z").workplane().rect(30, 20).cutBlind(-10).edges("|Z").fillet(2)
    issues, r = codes(box.val(), "cnc_milling")
    assert "UNDERCUT" not in issues and r["facts"]["setups_needed"] == 2
    closed_t = (cq.Workplane().box(60, 40, 30).cut(cq.Workplane().box(40, 8, 20).translate((0, 0, 5)))
                .cut(cq.Workplane().box(40, 24, 6).translate((0, 0, -2))).val())
    issues, r = codes(closed_t, "cnc_milling")
    assert issues["UNDERCUT"]["severity"] == "error" and not r["ok"]
    loc = issues["UNDERCUT"]["location_mm"]
    assert abs(loc[0]) <= 20.5 and abs(loc[1]) <= 12.5 and -5.5 <= loc[2] <= 1.5  # inside the hidden wings


@pytest.mark.parametrize("process,severity", [("cnc_milling", "error"), ("sls_mjf", "warning"), ("fdm", "info")])
def test_sealed_cavity(process, severity):
    cav = cq.Workplane().box(40, 40, 40).cut(cq.Workplane().box(10, 10, 10)).val()
    assert codes(cav, process)[0]["INTERNAL_VOID"]["severity"] == severity


def test_hole_too_close_to_edge():
    near = cq.Workplane().box(40, 20, 3).faces(">Z").workplane().center(16.5, 0).hole(6).val()
    i = codes(near, "laser_cut_bend", thickness=3)[0]["HOLE_NEAR_EDGE"]
    assert i["value_mm"] == pytest.approx(0.5, abs=0.02) and i["location_mm"][0] == pytest.approx(19.75, abs=0.1)
    fine = cq.Workplane().box(40, 20, 3).faces(">Z").workplane().hole(6).val()
    assert "HOLE_NEAR_EDGE" not in codes(fine, "laser_cut_bend", thickness=3)[0]


def test_mass_estimate(tmp_path):
    r = server.build_part("import cadquery as cq\nresult = cq.Workplane().box(100, 50, 10)", material="Aluminium 6061",
                          process="cnc_milling", out_dir=str(tmp_path))
    assert r["check"]["facts"]["mass_g"] == pytest.approx(135.0, abs=0.1)  # 50 cm3 x 2.70 g/cm3


# ---- walls against edges and specks (found on real parts from public hardware projects, Dec 2026)

def _wedge(degrees: float):
    """A long solid wedge: two faces that meet at an angle, with no thin wall anywhere."""
    h = 40 * math.tan(math.radians(degrees))
    return cq.Workplane("XZ").polyline([(0, 0), (40, 0), (40, h)]).close().extrude(60)


@pytest.mark.parametrize("degrees", [20, 30, 45])
def test_a_sharp_edge_is_not_a_thin_wall(degrees):
    issues, r = codes(_wedge(degrees).val(), "fdm")
    assert "THIN_WALL" not in issues and r["ok"], r["issues"]


def test_a_sharp_edge_on_a_mesh_is_not_a_thin_wall(tmp_path):
    from fabrouter import mesh

    cq.exporters.export(_wedge(30), str(tmp_path / "w.stl"))
    shape, _ = mesh.load(str(tmp_path / "w.stl"))
    assert "THIN_WALL" not in codes(shape, "fdm")[0]


def test_a_dovetail_still_passes_and_a_thin_fin_beside_it_does_not():
    base = cq.Workplane().box(60, 60, 10)
    rail = cq.Workplane("XZ", origin=(0, 30, 5)).polyline([(-8, 0), (8, 0), (14, 8), (-14, 8)]).close().extrude(60)
    assert "THIN_WALL" not in codes(base.union(rail).val(), "fdm")[0]
    fin = cq.Workplane().box(0.5, 50, 20).translate((25, 0, 14))
    issues, r = codes(base.union(rail).union(fin).val(), "fdm")
    assert issues["THIN_WALL"]["severity"] == "error" and not r["ok"]


def test_a_speck_of_thin_material_warns_but_does_not_fail_the_part():
    part = cq.Workplane().box(30, 30, 20).val()
    walls = [(0.5, t) for t in _specks(part, 2)] + [(20.0, t) for t in _specks(part, 1198)]
    found = dfm.thin_walls(walls, "fdm", area=6000.0)[0]
    assert found["severity"] == "warning" and "small spot" in found["message"]
    walls = [(0.5, t) for t in _specks(part, 60)] + [(20.0, t) for t in _specks(part, 1140)]
    assert dfm.thin_walls(walls, "fdm", area=6000.0)[0]["severity"] == "error"


def _specks(part, n):
    return dfm.sample_points(dfm.triangles(part), n, seed=1)
