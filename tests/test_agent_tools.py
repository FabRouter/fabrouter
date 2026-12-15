"""Tools for agents doing real work: custom code, any STEP, process choice and multi-part projects."""

import base64
import pathlib

import cadquery as cq
import pytest
from fabrouter import server

BRACKET_CODE = """
import cadquery as cq
result = (cq.Workplane().box(80, 40, 8).faces(">Z").workplane().rarray(50, 16, 2, 2).hole(5)
          .edges("|Z").fillet(3))
"""
SHAFT_CODE = """
import cadquery as cq
result = cq.Workplane("XY").circle(10).extrude(40).faces(">Z").workplane().circle(6).extrude(10)
"""


def test_build_part_auto_process(tmp_path):
    r = server.build_part(
        SHAFT_CODE, name="Drive Shaft!", material_class="metal", out_dir=str(tmp_path)
    )
    assert r["name"] == "drive_shaft" and r["process"] == "cnc_turning", r.get(
        "process_ranking"
    )
    for key in ("step", "stl", "drawing_pdf", "source_py"):
        assert (tmp_path / r["files"][key].split("/")[-1]).exists()
    assert r["process_ranking"]["laser_cut_bend"]["ok"] is False


def test_build_part_reports_script_errors(tmp_path):
    r = server.build_part(
        "import cadquery as cq\nresult = cq.Workplane().box(1, 2)",
        out_dir=str(tmp_path),
    )
    assert "error" in r and "TypeError" in r["detail"]
    r = server.build_part("x = 1", out_dir=str(tmp_path))
    assert "result" in r["error"]


def test_build_part_refused_when_hosted(monkeypatch):
    monkeypatch.setitem(server.HOSTED, "on", True)
    assert "does not run code" in server.build_part(SHAFT_CODE)["error"]


def test_compare_and_drawing_for_any_step(tmp_path):
    r = server.build_part(
        BRACKET_CODE, name="plate", process="cnc_milling", out_dir=str(tmp_path)
    )
    step = r["files"]["step"]
    cmp = server.compare_processes(step_path=step, material_class="metal", quantity=10)
    assert (
        cmp["recommended"] == "laser_cut_bend"
    )  # an 8 mm flat plate with holes: cut it from sheet
    assert cmp["processes"]["laser_cut_bend"]["warnings"] == []
    cmp = server.compare_processes(
        step_base64=base64.b64encode(open(step, "rb").read()).decode(),
        material_class="plastic",
    )
    assert (
        cmp["recommended"] in ("fdm", "sls_mjf")
        and "laser_cut_bend" not in cmp["processes"]
    )
    d = server.make_drawing(step_path=step, name="plate", out_dir=str(tmp_path / "dwg"))
    assert d["holes"] == 4 and d["overall_mm"] == [80, 40, 8]


def test_plan_project_mixed_sources(tmp_path):
    step = server.build_part(BRACKET_CODE, name="plate", out_dir=str(tmp_path / "src"))[
        "files"
    ]["step"]
    bad = "import cadquery as cq\nresult = cq.Workplane().box(50, 50, 20).faces('>Z').shell(-0.4)"
    plan = server.plan_project(
        [
            dict(
                name="motor mount",
                template="motor_plate",
                parameters={"frame": 23, "width": 80, "height": 80},
                quantity=2,
            ),
            dict(name="shaft", code=SHAFT_CODE, material_class="metal", quantity=4),
            dict(name="plate", step_path=step, process="cnc_milling"),
            dict(name="cover", code=bad, process="sls_mjf"),
            dict(name="typo", template="motor_plate", parameters={"frmae": 17}),
        ],
        country="IN",
        out_dir=str(tmp_path / "out"),
    )
    by = {p["name"]: p for p in plan["parts"]}
    assert (
        by["motor_mount"]["process"] == "laser_cut_bend"
        and by["motor_mount"]["status"] == "ok"
    )
    assert by["shaft"]["process"] == "cnc_turning"
    assert by["cover"]["status"] == "blocked" and by["typo"]["status"] == "error"
    assert not plan["ready"]
    codes = {(b["part"], b["code"]) for b in plan["blocking"]}
    assert ("cover", "THIN_WALL") in codes and ("typo", "BUILD_FAILED") in codes
    assert all(
        b.get("location_mm") for b in plan["blocking"] if b["code"] == "THIN_WALL"
    )
    assert "iMake" in plan["makers_by_process"]["laser_cut_bend"]
    assert plan["one_stop_makers"], plan["makers_by_process"]


def test_plan_project_limits():
    assert "error" in server.plan_project([], "US")
    assert "error" in server.plan_project([{"template": "standoff"}] * 51, "US")


def test_custom_flat_laser_part_gets_a_cutting_dxf(tmp_path):
    code = (
        "import cadquery as cq\nresult = cq.Workplane().polyline([(0, 0), (90, 0), (70, 40), (0, 25)]).close()"
        ".extrude(2).faces('>Z').workplane().center(20, 10).hole(5)"
    )
    r = server.build_part(
        code,
        name="tab",
        process="laser_cut_bend",
        thickness_mm=2,
        out_dir=str(tmp_path),
    )
    dxf = r["files"]["flat_dxf"]
    flat = cq.importers.importDXF(dxf).wires().toPending().extrude(2).val()
    assert (
        abs(flat.Volume() - cq.importers.importStep(r["files"]["step"]).val().Volume())
        < 1
    )


def test_powder_bed_material_is_never_sent_to_fdm(tmp_path):
    step = server.design_part("enclosure", None, str(tmp_path))["files"]["step"]
    c = server.compare_processes(step_path=step, material="PA12 nylon", quantity=5)
    assert "fdm" not in c["processes"] and c["recommended"] == "sls_mjf"
    c = server.compare_processes(step_path=step, material="PLA", quantity=5)
    assert set(c["processes"]) == {"fdm"}


def test_plan_project_budget_check(tmp_path):
    plan = server.plan_project(
        [
            dict(
                name="bracket",
                template="l_bracket",
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            )
        ],
        "IN",
        budget={"amount": 500, "currency": "INR"},
        out_dir=str(tmp_path),
    )
    bc = plan["budget_check"]
    assert bc["status"] == "over budget" and bc["over_by"] > 0 and bc["under_by"] == 0
    assert bc["top_cost_drivers_to_change"]
    big_budget = server.plan_project(
        [
            dict(
                name="bracket",
                template="l_bracket",
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            )
        ],
        "IN",
        budget={"amount": 1_000_000, "currency": "INR"},
        out_dir=str(tmp_path / "b"),
    )["budget_check"]
    assert big_budget["status"] == "within budget" and big_budget["over_by"] == 0
    mismatch = server.plan_project(
        [
            dict(
                name="bracket",
                template="l_bracket",
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            )
        ],
        "IN",
        budget={"amount": 100, "currency": "USD"},
        out_dir=str(tmp_path / "c"),
    )["budget_check"]
    assert "error" in mismatch
    no_budget = server.plan_project(
        [
            dict(
                name="bracket",
                template="l_bracket",
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            )
        ],
        "IN",
        out_dir=str(tmp_path / "d"),
    )
    assert "budget_check" not in no_budget


def test_plan_project_order_minimum_and_quantity_breaks(tmp_path):
    plan = server.plan_project(
        [
            dict(
                name="bracket",
                template="l_bracket",
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            )
        ],
        "IN",
        out_dir=str(tmp_path),
    )
    est = plan["parts"][0]["estimate"]
    assert est["order_minimum"] > 0
    breaks = est["unit_price_by_quantity"]
    assert set(breaks) == {"1", "5", "10"}
    assert breaks["10"][0] <= breaks["5"][0] <= breaks["1"][0]
    assert "minimum_order_note" in plan["estimated_cost"]


def test_request_quotes_strips_budget_from_note(tmp_path):
    r = server.request_quotes(
        [
            dict(
                name="bracket",
                template="l_bracket",
                process="cnc_milling",
                material="aluminium 6061",
                quantity=5,
            )
        ],
        "IN",
        note="Our budget is Rs 15,000 total. Please anodise black.",
        out_dir=str(tmp_path),
    )
    assert r.get("warnings")
    rfq = (
        pathlib.Path(r["files"]["rfq_sheet"]).read_text()
        if "rfq_sheet" in r.get("files", {})
        else (tmp_path / "rfq.md").read_text()
    )
    assert "budget" not in rfq.lower() and "15,000" not in rfq and "anodise" in rfq
