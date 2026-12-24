"""compare_versions: what changed between two versions of a part."""

import base64
import pathlib

import cadquery as cq
import pytest
from fabrouter import compare, server
from starlette.testclient import TestClient


def _save(folder: pathlib.Path, name: str, wp: cq.Workplane) -> str:
    path = str(folder / name)
    cq.exporters.export(wp, path)
    return path


def _tray(wall: float) -> cq.Workplane:
    return cq.Workplane().box(60, 40, 30).faces(">Z").shell(-wall)


def _plate(holes: list[tuple[float, float]], dia: float = 6.0, t: float = 10.0) -> cq.Workplane:
    return cq.Workplane().box(60, 40, t).faces(">Z").workplane().pushPoints(holes).hole(dia)


def _run(tmp_path: pathlib.Path, a: cq.Workplane, b: cq.Workplane, **kw) -> dict:
    r = server.compare_versions(before_step_path=_save(tmp_path, "a.step", a),
                                after_step_path=_save(tmp_path, "b.step", b), out_dir=str(tmp_path / "out"), **kw)
    assert "error" not in r, r
    return r


def test_a_thickened_wall_is_reported_fixed(tmp_path: pathlib.Path) -> None:
    r = _run(tmp_path, _tray(0.4), _tray(2.0), process="fdm")
    assert (r["ok_before"], r["ok"]) == (False, True)
    assert [i["code"] for i in r["fixed"]] == ["THIN_WALL"] and r["fixed"][0]["was"] == "error"
    assert "severity" not in r["fixed"][0]  # not an open issue: the usage log counts those by severity
    assert r["errors"] == {"before": 1, "after": 0}
    assert r["shape_change"]["material_added_mm3"] > 0 and r["shape_change"]["material_removed_mm3"] == 0
    assert r["price"]["change_pct"] > 0
    assert pathlib.Path(r["files"]["changes_png"]).read_bytes()[:4] == b"\x89PNG"
    assert "now passes" in r["summary"]


def test_a_change_that_breaks_the_part_says_so(tmp_path: pathlib.Path) -> None:
    r = _run(tmp_path, _tray(2.0), _tray(0.4), process="fdm")
    assert (r["ok_before"], r["ok"]) == (True, False)
    assert [i["code"] for i in r["new"]] == ["THIN_WALL"] and r["new"][0]["fix"]
    assert "now fails" in r["summary"] and "Fix every issue" in r["next_step"]


def test_a_wall_that_is_better_but_still_too_thin_stays_open(tmp_path: pathlib.Path) -> None:
    r = _run(tmp_path, _tray(0.4), _tray(0.6), process="fdm")
    thin = [i for i in r["remaining"] if i["code"] == "THIN_WALL"]
    assert thin and thin[0]["was_value_mm"] == pytest.approx(0.4, abs=0.02)
    assert not r["fixed"] and not r["new"]


def test_holes_added_removed_and_resized(tmp_path: pathlib.Path) -> None:
    a = _plate([(-20, 0), (20, 0)])
    b = _plate([(-20, 0)], dia=8.0).faces(">Z").workplane(origin=(0, 10, 0)).hole(5.0)
    h = _run(tmp_path, a, b, process="cnc_milling")["shape_change"]["holes"]
    assert [x["diameter"] for x in h["added"]] == [5.0]
    assert [x["center"][0] for x in h["removed"]] == [20.0]
    assert [(x["before"]["diameter"], x["after"]["diameter"]) for x in h["resized"]] == [(6.0, 8.0)]


def test_a_new_origin_is_not_a_change(tmp_path: pathlib.Path) -> None:
    a = _tray(0.4)
    r = _run(tmp_path, a, a.translate((100, 50, 7)))
    assert r["shape_change"]["identical"] and not r["files"]
    assert not r["fixed"] and not r["new"] and r["remaining"]
    assert "same shape" in r["summary"] and "moved" in r["notes"][0]


def test_both_versions_use_the_process_of_the_new_one(tmp_path: pathlib.Path) -> None:
    r = _run(tmp_path, _plate([(0, 0)]), _plate([(0, 0)], dia=8.0), material="aluminium 6061", quantity=10)
    assert r["process"] in server.checker.PROCESS_RULES and r["why"]
    assert r["price"]["quantity"] == 10 and "6061" in r["price"]["material"]


def test_meshes_are_checked_without_a_shape_change(tmp_path: pathlib.Path) -> None:
    r = server.compare_versions(before_step_path=_save(tmp_path, "a.stl", _tray(0.4)),
                                after_step_path=_save(tmp_path, "b.stl", _tray(2.0)), printer="Bambu Lab A1")
    assert r["process"] == "fdm" and r["ok"] and r["shape_change"] is None and "STEP" in r["notes"][0]


def test_a_failed_boolean_still_returns_the_checks(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a, **_k):
        raise RuntimeError("no")

    monkeypatch.setattr(compare, "shape_changes", boom)
    r = _run(tmp_path, _tray(0.4), _tray(2.0), process="fdm")
    assert r["ok"] and r["fixed"] and r["shape_change"] is None and not r["files"] and r["notes"]


def test_the_picture_colours_only_what_changed(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fabrouter import preview

    seen: dict[str, float] = {}

    def spy(img, *a, **k):
        r, g, b = (img[..., c].astype(int) for c in range(3))
        body = (img < 240).any(axis=2).sum()
        seen.update(green=((g > r + 30) & (g > b + 30)).sum() / body, red=((r > g + 40) & (r > b + 40)).sum() / body)
        return real(img, *a, **k)

    real = preview.png_bytes
    monkeypatch.setattr(preview, "png_bytes", spy)
    a = _plate([(-30, 0)])
    rib = a.union(cq.Workplane(origin=(0, 0, 5)).rect(4, 20).extrude(6))  # stands on the middle of the top face
    _run(tmp_path, a, rib, process="cnc_milling")
    assert 0.01 < seen["green"] < 0.25 and seen["red"] == 0
    _run(tmp_path, a, a.edges("|Z and >X and >Y").chamfer(10), process="cnc_milling")
    assert 0.01 < seen["red"] < 0.25 and seen["green"] == 0


def test_errors_name_the_version(tmp_path: pathlib.Path) -> None:
    p = _save(tmp_path, "a.step", _tray(2.0))
    assert server.compare_versions(after_step_path=p)["error"].startswith("before:")
    assert server.compare_versions(before_step_path=p)["error"].startswith("after:")
    assert "process" in server.compare_versions(before_step_path=p, after_step_path=p, process="magic")["error"]
    assert "printer" in server.compare_versions(before_step_path=p, after_step_path=p, process="cnc_milling",
                                                printer="Bambu Lab A1")["error"]


def test_same_code_pairs_with_the_nearest_and_counts() -> None:
    def hole(x: float, severity: str = "error") -> dict:
        return dict(code="HOLE_TOO_SMALL", severity=severity, message="m", fix="f", location_mm=[x, 0, 0])

    r = compare.issue_changes([hole(0), hole(50)], [hole(49, "warning")])
    assert [i["location_mm"][0] for i in r["fixed"]] == [0]
    assert r["remaining"][0]["was"] == "error" and not r["new"]
    assert len(compare.issue_changes([hole(0)], [hole(0), hole(9)])["new"]) == 1


def test_hosted_takes_both_files_and_returns_a_link(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "files").mkdir()
    for k, v in dict(on=True, public_url="https://x.example", files_dir=tmp_path / "files", bucket=None).items():
        monkeypatch.setitem(server.HOSTED, k, v)
    a, b = (base64.b64encode(pathlib.Path(_save(tmp_path, n, w)).read_bytes()).decode()
            for n, w in (("a.step", _tray(0.4)), ("b.step", _tray(2.0))))
    r = server.compare_versions(before_step_base64=a, after_step_base64=b, process="fdm")
    url = r["files"]["changes_png"]
    assert r["ok"] and url.startswith("https://x.example/files/")
    got = TestClient(server.http_app("x.example"), base_url="https://x.example").get(url)
    assert got.status_code == 200 and got.content[:4] == b"\x89PNG"  # the link must really download


def test_single_part_checks_point_to_plan_project(tmp_path: pathlib.Path) -> None:
    good, bad = _save(tmp_path, "g.step", _tray(2.0)), _save(tmp_path, "b.step", _tray(0.4))
    for r in (server.check_part("fdm", step_path=good), server.check_part("fdm", step_path=bad),
              server.estimate_cost("fdm", step_path=good), server.compare_processes(step_path=good)):
        assert "plan_project" in r["next_step"] and "compare_versions" in r["next_step"]
