"""STL to STEP: exact on CAD meshes, a second converter for free-form ones, and nothing handed over that does not
match the mesh."""

import base64
import subprocess
import sys

import cadquery as cq
import numpy as np
import pytest

from fabrouter import cli, mesh, server, stl_step
from fabrouter.stl_step import fit, solid


def plate():
    return (cq.Workplane().box(60, 40, 8).edges("|Z").fillet(6).faces(">Z").workplane()
            .rect(40, 20, forConstruction=True).vertices().hole(4.5).faces(">Z").workplane().hole(16, 4))


def wavy():
    """A block with one free-form side: no plane, cylinder or cone fits it."""
    top = [(0, 10), (8, 13), (16, 9), (24, 14), (30, 10)]
    return cq.Workplane("XZ").lineTo(0, 10).spline(top[1:], includeCurrent=True).lineTo(30, 0).close().extrude(12)


def stl(tmp_path, shape, name="part.stl", tol=0.02, scale=1.0):
    p = tmp_path / name
    v = shape.val() if hasattr(shape, "val") else shape
    if scale != 1.0:
        v = v.scale(scale)
    cq.exporters.export(cq.Workplane(obj=v), str(p), tolerance=tol * scale, angularTolerance=0.2)
    return p


def test_a_cad_mesh_comes_back_exactly(tmp_path):
    part = plate()
    r = server.stl_to_step(stl_path=str(stl(tmp_path, part)), name="plate", out_dir=str(tmp_path / "o"))
    assert "error" not in r, r
    back = cq.importers.importStep(r["files"]["step"]).val()
    assert back.isValid() and len(back.Solids()) == 1
    assert back.Volume() == pytest.approx(part.val().Volume(), rel=1e-5)
    assert len(back.Faces()) == len(part.val().Faces())
    holes = sorted(round(f._geomAdaptor().Cylinder().Radius(), 3) for f in back.Faces() if f.geomType() == "CYLINDER")
    assert holes == [2.25] * 4 + [6.0] * 4 + [8.0]
    assert r["converter"] == "exact" and r["fit"]["corners_mm"] < 0.01
    assert "triangles became" in r["summary"] and "compare_processes" in r["next_step"]


def test_the_result_gets_the_same_answers_as_the_original(tmp_path):
    original = tmp_path / "original.step"
    cq.exporters.export(plate(), str(original))
    p = stl(tmp_path, plate())
    refused = server.make_drawing(step_path=str(p), out_dir=str(tmp_path / "d"))
    assert "stl_to_step" in refused["fix"]
    step = server.stl_to_step(stl_path=str(p), out_dir=str(tmp_path / "o"))["files"]["step"]
    a, b = (server.compare_processes(step_path=str(x), material_class="metal") for x in (original, step))
    assert a["recommended"] == b["recommended"] and a["processes"] == b["processes"]


def test_free_form_goes_to_the_second_converter(tmp_path):
    part = wavy()
    shape, r = stl_step.convert(str(stl(tmp_path, part, tol=0.01)), seconds=300)
    assert shape is not None, r
    assert r["converter"] == "refit" and [t["converter"] for t in r["tried"]] == ["exact", "refit"]
    assert shape.Volume() == pytest.approx(part.val().Volume(), rel=3e-3)
    assert r["fit"]["corners_mm"] < 0.05


def test_out_of_time_says_what_to_do(tmp_path, monkeypatch):
    monkeypatch.setattr(stl_step, "_refit", lambda tris, out, seconds: (None, {"refused": "ran out of time"}))
    shape, r = stl_step.convert(str(stl(tmp_path, wavy())), seconds=60)
    assert shape is None and "stl-to-step" in r["fix"] and r["tried"][-1]["result"] == "ran out of time"


def test_a_rough_draft_kept_at_the_time_limit_gets_the_same_advice(tmp_path, monkeypatch):
    def draft(tris, out, seconds):
        cq.exporters.export(cq.Workplane().box(30, 12, 9), str(out))
        return out, {"stopped": True}

    monkeypatch.setattr(stl_step, "_refit", draft)
    shape, r = stl_step.convert(str(stl(tmp_path, wavy())), seconds=60)
    assert shape is None and "mm off" in r["tried"][-1]["result"] and "stl-to-step" in r["fix"]


def test_a_slow_run_is_really_stopped(tmp_path):
    out = tmp_path / "w" / "out.step"
    out.parent.mkdir()
    tris, _ = mesh.read_triangles(str(stl(tmp_path, wavy(), tol=0.001)))
    made, info = stl_step._refit(tris, out, 1.0)
    assert made is None and info["refused"] == "ran out of time"


@pytest.mark.skipif(sys.platform == "win32", reason="no such signal on Windows")
def test_running_out_of_memory_is_named(tmp_path, monkeypatch):
    killed = tmp_path / "killed.py"
    killed.write_text("import os; os.kill(os.getpid(), 9)")
    monkeypatch.setattr(stl_step, "REFIT", killed)
    tris, _ = mesh.read_triangles(str(stl(tmp_path, cq.Workplane().box(5, 5, 5))))
    assert stl_step._refit(tris, tmp_path / "out.step", 60) == (None, {"refused": "ran out of memory"})


@pytest.mark.parametrize("wrong, says", [
    (lambda: cq.Workplane().box(60, 40, 8.9), "mm off"),
    (lambda: cq.Workplane().box(60, 40, 8).faces(">Z").workplane().hole(3), "mm off"),
    (lambda: cq.Workplane().box(60, 40, 8).faces(">Z"), "not a valid solid"),
])
def test_a_wrong_result_is_never_handed_over(tmp_path, monkeypatch, wrong, says):
    def bad(tris, out, seconds):
        cq.exporters.export(cq.Workplane(obj=wrong().val()), str(out))
        return out, {}

    box = stl(tmp_path, cq.Workplane().box(60, 40, 8))
    tris, _ = mesh.read_triangles(str(box))
    assert says in fit.measure(wrong().val(), tris)[1]
    monkeypatch.setattr(stl_step, "_exact", bad)
    monkeypatch.setattr(stl_step, "_refit", bad)
    shape, r = stl_step.convert(str(box))
    assert shape is None and "error" in r and len(r["tried"]) == 2


def test_units(tmp_path):
    p = str(stl(tmp_path, cq.Workplane().box(60, 40, 8), scale=0.001))
    shape, r = stl_step.convert(p)
    assert shape is None and "units" in r["fix"] and "0.06" in r["error"]
    shape, r = stl_step.convert(p, units="m")
    assert r["size_mm"] == [60, 40, 8] and shape.Volume() == pytest.approx(60 * 40 * 8, rel=1e-5)
    assert "units" in stl_step.convert(p, units="feet")[1]["error"]


def test_separate_bodies_and_inside_out_meshes(tmp_path):
    two = cq.Workplane().box(10, 10, 10).union(cq.Workplane().center(30, 0).box(8, 8, 8))
    p = stl(tmp_path, cq.Compound.makeCompound(two.val().Solids()))
    r = server.stl_to_step(stl_path=str(p), out_dir=str(tmp_path / "o"))
    assert r["bodies"] == 2 and any("split_assembly" in n for n in r["notes"])
    tris, _ = mesh.read_triangles(str(p))
    mesh._write_stl(tris[:, ::-1], str(p))
    shape, _ = stl_step.convert(str(p))
    assert shape.Volume() == pytest.approx(1512, rel=1e-5)


def test_inputs_are_checked(tmp_path, monkeypatch):
    assert "error" in server.stl_to_step()
    assert "error" in server.stl_to_step(stl_path=str(tmp_path / "missing.stl"))
    assert "error" in server.stl_to_step(stl_base64="not base64!")
    assert "error" in server.stl_to_step(stl_url="https://example.com/part.stl")
    text = tmp_path / "x.stl"
    text.write_text("hello")
    assert "error" in server.stl_to_step(stl_path=str(text))
    data = base64.b64encode(stl(tmp_path, cq.Workplane().box(5, 5, 5)).read_bytes()).decode()
    assert "files" in server.stl_to_step(stl_base64=data, out_dir=str(tmp_path / "o"))
    monkeypatch.setitem(server.HOSTED, "on", True)
    assert "local paths" in server.stl_to_step(stl_path=str(text))["error"]


def test_command_line(tmp_path, capsys):
    p = stl(tmp_path, plate())
    with pytest.raises(SystemExit) as e:
        cli.main(["stl-to-step", str(p)])
    assert e.value.code == 0 and (tmp_path / "part.step").is_file()
    assert "CAD faces" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        cli.main(["stl-to-step", str(tmp_path / "nope.stl")])
    assert e.value.code == 2


def test_the_copy_of_refit_never_installs_anything():
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import refit, inspect; from refit import deps; "
            "s = inspect.getsource(deps); assert 'pip' not in s and 'urllib' not in s and 'subprocess' not in s")
    subprocess.run([sys.executable, "-c", code, str(stl_step.REFIT.parent)], check=True, timeout=120)


def test_exact_converter_says_no_to_free_form(tmp_path):
    tris, _ = mesh.read_triangles(str(stl(tmp_path, wavy())))
    shape, info = solid.convert(np.asarray(tris, float))
    assert shape is None and "free-form" in info["refused"]


def test_converter_page_opens_on_the_converter():
    from starlette.testclient import TestClient

    with TestClient(server.http_app("0.0.0.0")) as c:
        page, app = c.get("/stl-to-step"), c.get("/app").text
    assert page.status_code == 200 and "<title>STL to STEP converter" in page.text
    assert "Will your part <em>" not in page.text and "Will your part <em>" in app
    for old, _ in server._STL_PAGE:
        assert old in app, old  # every replacement still finds its text
