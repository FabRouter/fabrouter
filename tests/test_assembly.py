"""check_assembly: collisions, tight gaps and floating parts, on parts given in assembled position."""
import json

from fabrouter import server

BOX = "import cadquery as cq\nresult = cq.Workplane().box(20, 20, 10)"
PIN = "import cadquery as cq\nresult = cq.Workplane().circle({r}).extrude(30).translate((0, 0, -10))"
HOLED = "import cadquery as cq\nresult = cq.Workplane().box(20, 20, 10).faces('>Z').workplane().hole(6)"


def codes(r):
    return {i["code"] for i in r["issues"]}


def test_pin_through_a_hole(tmp_path):
    ok = server.check_assembly([dict(name="block", code=HOLED), dict(name="pin", code=PIN.format(r=2.8))],
                               out_dir=str(tmp_path))
    assert ok["ok"] and not codes(ok) and ok["pairs"][0]["gap_mm"] == 0.2
    assert ok["summary"].startswith("2 parts: fit together")
    tight = server.check_assembly([dict(name="block", code=HOLED), dict(name="pin", code=PIN.format(r=2.97))],
                                  out_dir=str(tmp_path))
    assert codes(tight) == {"TIGHT_CLEARANCE"}
    clash = server.check_assembly([dict(name="block", code=HOLED), dict(name="pin", code=PIN.format(r=3.2))],
                                  out_dir=str(tmp_path))
    assert not clash["ok"] and codes(clash) == {"COLLISION"} and clash["issues"][0]["location_mm"]
    press = server.check_assembly([dict(name="block", code=HOLED), dict(name="pin", code=PIN.format(r=3.02))],
                                  allow_press=[["pin", "block"]], out_dir=str(tmp_path))
    assert press["ok"]
    json.dumps(press)


def test_placement_and_floating_part(tmp_path):
    r = server.check_assembly([
        dict(name="a", code=BOX),
        dict(name="b", code=BOX, placement={"translate": [0, 0, 10]}),
        dict(name="lost", template="standoff", placement={"translate": [200, 0, 0]}),
    ], out_dir=str(tmp_path))
    assert r["ok"] and codes(r) == {"FLOATING_PART", "ZERO_CLEARANCE"}
    assert next(i for i in r["issues"] if i["code"] == "FLOATING_PART")["parts"] == ["lost"]
    assert "touching with zero clearance" in r["summary"]
    assert r["files"]["assembly_step"].endswith(".step")


def test_bad_input_is_an_error_not_a_crash(tmp_path):
    for parts in (None, [], [dict(code=BOX)], [dict(code=BOX), 3],
                  [dict(code=BOX), dict(code=BOX, placement={"translate": [1, "x", 2]})],
                  [dict(code=BOX), dict(template="nope")]):
        r = server.check_assembly(parts, out_dir=str(tmp_path))
        assert "error" in r, parts
    assert "error" in server.check_assembly([dict(code=BOX)] * 2, allow_press=[["a"]], out_dir=str(tmp_path))


def test_line_to_line_pin_is_reported(tmp_path):
    r = server.check_assembly([dict(name="block", code=HOLED), dict(name="pin", code=PIN.format(r=3))],
                              out_dir=str(tmp_path))
    assert r["ok"] and "ZERO_CLEARANCE" in codes(r)
