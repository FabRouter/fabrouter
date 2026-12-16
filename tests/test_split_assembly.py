from __future__ import annotations

import base64

import cadquery as cq
import pytest

from fabrouter import server


@pytest.fixture(scope="module")
def arm(tmp_path_factory) -> str:
    p = tmp_path_factory.mktemp("asm") / "arm.step"
    (cq.Assembly(name="robot_arm")
     .add(cq.Workplane().box(80, 40, 6), name="base_plate")
     .add(cq.Workplane().cylinder(20, 4), name="pin", loc=cq.Location((50, 0, 0)))
     .add(cq.Workplane().cylinder(20, 4), name="pin_2", loc=cq.Location((-50, 0, 0), (1, 0, 0), 90))
     .add(cq.Workplane().cylinder(20, 4), name="pin_b", loc=cq.Location((0, 60, 0)))).export(str(p))
    return str(p)


def test_assembly_splits_into_named_parts_with_quantities(arm, tmp_path):
    r = server.split_assembly(step_path=arm, out_dir=str(tmp_path))
    by = {p["name"]: p for p in r["parts"]}
    assert set(by) == {"base_plate", "pin"} and by["pin"]["quantity"] == 3 and by["base_plate"]["quantity"] == 1
    assert sorted(by["base_plate"]["bbox_mm"]) == [6.0, 40.0, 80.0]
    for p in r["parts"]:
        assert len(cq.importers.importStep(p["step"]).val().Solids()) == 1


def test_split_parts_go_straight_into_plan_project(arm, tmp_path):
    r = server.split_assembly(step_path=arm, out_dir=str(tmp_path))
    plan = server.plan_project(parts=r["plan_project_parts"], country="IN")
    assert plan["ready"] is True


def test_base64_upload_and_unlabelled_multibody(tmp_path):
    shape = cq.Workplane().box(10, 10, 10).union(cq.Workplane().box(10, 10, 10).translate((30, 0, 0))).val()
    two = cq.Compound.makeCompound([cq.Workplane().box(10, 10, 10).val(),
                                    cq.Workplane().sphere(5).translate((30, 0, 0)).val()])
    p = tmp_path / "multi.step"
    cq.exporters.export(two, str(p))
    r = server.split_assembly(step_base64=base64.b64encode(p.read_bytes()).decode(), out_dir=str(tmp_path / "o"))
    assert len(r["parts"]) == 2 and all(x["name"].startswith("part_") for x in r["parts"])
    assert shape.Volume() > 0


def test_bad_input_is_refused(tmp_path):
    assert "error" in server.split_assembly(step_base64="not base64!!")
    assert "error" in server.split_assembly(step_path=str(tmp_path / "missing.step"))


def test_solid_count_points_to_split_assembly(arm):
    r = server.check_part(step_path=arm, process="cnc_milling")
    sc = next(i for i in r["issues"] if i["code"] == "SOLID_COUNT")
    assert "split_assembly" in sc["fix"]


def test_hardware_named_parts_are_left_out_of_the_plan(tmp_path):
    p = tmp_path / "with_screws.step"
    (cq.Assembly(name="bracket_asm")
     .add(cq.Workplane().box(50, 30, 5), name="bracket")
     .add(cq.Workplane().cylinder(12, 1.5), name="M3x12_screw", loc=cq.Location((10, 0, 0)))
     .add(cq.Workplane().cylinder(7, 11), name="bearing_608", loc=cq.Location((-30, 40, 0)))).export(str(p))
    r = server.split_assembly(step_path=str(p), out_dir=str(tmp_path / "o"))
    assert [x["name"] for x in r["plan_project_parts"]] == ["bracket"]
    assert {b["name"] for b in r["bought_parts"]} == {"M3x12_screw", "bearing_608"}
