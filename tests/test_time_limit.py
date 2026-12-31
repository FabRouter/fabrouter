"""Big parts: the same facts are worked out once, CadQuery's lists are read quickly but unchanged, and when time runs
out the caller gets what is done, with the rest named."""

from __future__ import annotations

import time

import cadquery as cq
import pytest
from cadquery.occ_impl import shapes
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedMapOfShape

from fabrouter import checker, clock, drawing, once, server
from fabrouter.dfm import _edge_faces
from fabrouter.occ import items


@pytest.fixture
def plate() -> cq.Shape:
    return cq.Workplane().box(80, 50, 3).faces(">Z").workplane().rarray(20, 20, 3, 2).hole(5).val()


def _step(tmp_path, shape: cq.Shape, name: str = "p") -> str:
    path = tmp_path / f"{name}.step"
    cq.exporters.export(cq.Workplane(shape), str(path))
    return str(path)


@pytest.mark.parametrize("kind", ["Vertex", "Edge", "Wire", "Face", "Shell", "Solid"])
def test_lists_read_by_number_match_the_library_loop(plate: cq.Shape, kind: str) -> None:
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(plate.wrapped, shapes.inverse_shape_LUT[kind], found)
    slow, quick = list(found), plate._entities(kind)
    assert len(slow) == len(quick) > 0
    assert all(a.IsSame(b) and a.Orientation() == b.Orientation() for a, b in zip(slow, quick))


def test_items_matches_the_library_loop_and_leaves_the_list_alone(plate: cq.Shape) -> None:
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_VERTEX
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    at_corners = TopTools_IndexedDataMapOfShapeListOfShape()  # three edges or more at each corner
    TopExp.MapShapesAndAncestors_s(plate.wrapped, TopAbs_VERTEX, TopAbs_EDGE, at_corners)
    for m in (_edge_faces(plate), at_corners):
        for i in range(1, m.Extent() + 1):
            got = items(m.FindFromIndex(i))
            again = list(m.FindFromIndex(i))
            assert len(got) == len(again) and all(a.IsSame(b) for a, b in zip(got, again))


def test_a_fact_is_worked_out_once_and_callers_cannot_spoil_it(plate: cq.Shape) -> None:
    calls = []

    @once.per_shape
    def ask(shape, k):
        calls.append(k)
        return [k], {"k": k}

    ask(plate, 1)[0].append("spoiled")
    assert ask(plate, 1) == ([1], {"k": 1}) and calls == [1]
    ask(plate, 2)
    ask(plate.copy(), 1)
    assert calls == [1, 2, 1]
    drawing.find_holes(plate).clear()
    assert len(drawing.find_holes(plate)) == 6


def test_a_shape_moved_in_place_is_asked_again(plate: cq.Shape) -> None:
    before = checker.precise_bbox(plate).xmin
    plate.move(cq.Location(cq.Vector(10, 0, 0)))
    assert checker.precise_bbox(plate).xmin == pytest.approx(before + 10)


def test_without_a_limit_everything_runs() -> None:
    assert clock.left() is None and not clock.gone(0.0)
    assert clock.attempt(0.0, lambda: 7) == (True, 7)
    clock.tick()


def test_a_step_is_left_when_its_share_is_gone_even_past_except_exception() -> None:
    def forever() -> None:
        while True:
            try:
                clock.tick()
            except Exception:  # what the checks themselves do with a failure
                pass

    t = time.monotonic()
    with clock.limit(0.4):
        assert clock.attempt(0.5, forever) == (False, None)
        assert time.monotonic() - t < 0.35
        clock.tick()  # outside a step nothing is interrupted
        assert clock.attempt(0.5, lambda: 1) == (False, None)
        assert clock.attempt(1.0, lambda: 1) == (True, 1)
    assert clock.left() is None


def test_each_part_gets_a_share_and_quick_parts_pass_theirs_on() -> None:
    with clock.limit(30):
        have = [clock.left() for _ in clock.each([1, 2, 3])]
        assert have == pytest.approx([22, 26, 30], abs=0.5)
        assert clock.left() == pytest.approx(30, abs=0.5)
    assert list(clock.each([1, 2])) == [1, 2]


def test_a_part_with_no_time_for_checks_is_not_called_ready(plate: cq.Shape) -> None:
    with clock.limit(0):
        r = checker.check(plate, "cnc_milling")
    assert {"wall thickness", "tool access", "material around holes"} <= set(r["facts"]["not_checked"])
    issue = next(i for i in r["issues"] if i["code"] == "CHECK_INCOMPLETE")
    assert issue["severity"] == "warning" and issue["message"] and issue["fix"]
    assert "ready" not in server._summary("p", "cnc_milling", r, None)
    full = checker.check(plate, "cnc_milling")
    assert "not_checked" not in full["facts"] and "ready" in server._summary("p", "cnc_milling", full, None)


def test_plan_out_of_time_still_answers(plate: cq.Shape, tmp_path) -> None:
    part = {"name": "a", "step_path": _step(tmp_path, plate)}
    with clock.limit(0):
        r = server.plan_project([part, {**part, "name": "b"}], "US", out_dir=str(tmp_path / "out"))
    a, b = r["parts"]
    assert not r["ready"] and a["files"]["step"] and a["process"]
    assert a["check"]["facts"]["not_checked"] and {"drawing", "picture", "price"} <= set(a["not_made"])
    assert "drawing_pdf" not in a["files"] and "drawing" in a["not_made_note"]
    assert b["status"] == "error" and r["blocking"][-1]["fix"].startswith("send this part again")


def test_plan_with_time_has_nothing_left_out(plate: cq.Shape, tmp_path) -> None:
    part = {"name": "a", "step_path": _step(tmp_path, plate)}
    with clock.limit(100):
        r = server.plan_project([part], "US", out_dir=str(tmp_path / "out"))
    assert r["ready"] and "not_made" not in r["parts"][0] and r["parts"][0]["files"]["drawing_pdf"]


def test_ranking_stops_once_a_process_passes_and_half_the_time_is_gone(plate: cq.Shape, monkeypatch) -> None:
    real = checker.check

    def slow(*args, **kwargs):
        r = real(*args, **kwargs)
        time.sleep(0.6)
        return r

    monkeypatch.setattr(checker, "check", slow)
    with clock.limit(1.0):
        r = server._rank_processes(plate, None, None, None)
    assert r["recommended"] == "laser_cut_bend" and "cnc_milling" in r["not_compared"]
    assert "Not compared" in r["why"]


def test_a_part_not_shown_to_be_sheet_is_not_called_sheet_metal(tmp_path) -> None:
    block = {"name": "a", "step_path": _step(tmp_path, cq.Workplane().box(40, 30, 25).val())}
    with clock.limit(0):
        p = server.plan_project([block], "US", out_dir=str(tmp_path / "out"))["parts"][0]
    assert p["process"] != "laser_cut_bend" and "laser_cut_bend" not in p["process_ranking"]


def test_hosted_tools_run_under_the_limit(monkeypatch) -> None:
    seen = []

    def make_drawing() -> dict:
        seen.append(clock.left())
        return {}

    monkeypatch.setitem(server.HOSTED, "on", True)
    server._guided(make_drawing)()
    monkeypatch.setitem(server.HOSTED, "on", False)
    server._guided(make_drawing)()
    assert seen[0] == pytest.approx(clock.HOSTED_SECONDS, abs=1) and seen[1] is None
