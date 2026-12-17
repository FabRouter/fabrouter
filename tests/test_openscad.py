"""build_part with OpenSCAD code. CI has no OpenSCAD, so a stand-in command renders `cube([x, y, z])`; a test
against the real program runs when it is installed."""

import os
import re
import stat
import sys

import pytest

from fabrouter import codebuild, server

STUB = """#!{python}
import re, sys
import cadquery as cq
args = sys.argv[1:]
out, src = args[args.index("-o") + 1], args[-1]
code = open(src).read()
if "syntax_error" in code:
    print("ERROR: Parser error in file part.scad, line 1", file=sys.stderr)
    sys.exit(1)
m = re.search(r"cube\\(\\[([\\d.]+),\\s*([\\d.]+),\\s*([\\d.]+)\\]\\)", code)
if not m:
    print("WARNING: Current top level object is empty.", file=sys.stderr)
    sys.exit(0)
x, y, z = map(float, m.groups())
part = cq.Workplane().box(x, y, z)
w = re.search(r"wall=([\\d.]+)", code)
if w:
    t = float(w.group(1))
    part = part.cut(cq.Workplane().box(x - 2 * t, y - 2 * t, z).translate((0, 0, t)))
cq.exporters.export(part, out)
"""


@pytest.fixture
def stub(tmp_path, monkeypatch):
    exe = tmp_path / "openscad"
    exe.write_text(STUB.format(python=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("FABROUTER_OPENSCAD", str(exe))
    return exe


def test_openscad_part_checked_and_priced(stub, tmp_path):
    r = server.build_part(
        "cube([40, 30, 20]); // wall=2",
        name="tray",
        language="openscad",
        quantity=10,
        country="IN",
        out_dir=str(tmp_path / "o"),
    )
    assert "error" not in r, r
    assert r["process"] in ("fdm", "sls_mjf") and r["check"]["ok"]
    assert r["check"]["facts"]["mesh"]["format"] == "stl"
    assert set(r["files"]) >= {"stl", "source_scad"} and "step" not in r["files"]
    assert r["estimate"]["unit_price"] and "STL" in r["note"]
    assert "find_makers" in r["next_step"] and "step_path" not in r["next_step"]


def test_openscad_thin_wall_fails(stub, tmp_path):
    r = server.build_part(
        "cube([40, 40, 20]); // wall=0.4",
        process="fdm",
        language="openscad",
        out_dir=str(tmp_path / "o"),
    )
    assert not r["check"]["ok"]
    assert any(i["code"] == "THIN_WALL" for i in r["check"]["issues"])
    assert "severity 'error'" in r["next_step"]


def test_openscad_refuses_machining(stub, tmp_path):
    r = server.build_part(
        "cube([10, 10, 10]);",
        process="cnc_milling",
        language="openscad",
        out_dir=str(tmp_path / "o"),
    )
    assert "mesh" in r["error"] and "fdm" in r["fix"]


def test_openscad_errors(stub, tmp_path):
    bad = server.build_part(
        "syntax_error(", language="openscad", out_dir=str(tmp_path / "a")
    )
    assert (
        bad["error"] == "OpenSCAD could not render the model"
        and "Parser error" in bad["detail"]
    )
    empty = server.build_part(
        "module m() { cube(1); }", language="openscad", out_dir=str(tmp_path / "b")
    )
    assert (
        empty["error"] == "the OpenSCAD model is empty" and "top-level" in empty["fix"]
    )


def test_openscad_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("FABROUTER_OPENSCAD", str(tmp_path / "nope"))
    r = server.build_part(
        "cube([1, 1, 1]);", language="openscad", out_dir=str(tmp_path / "o")
    )
    assert r["error"] == "OpenSCAD is not installed" and r["fix"].startswith("install OpenSCAD")


def test_unknown_language(tmp_path):
    r = server.build_part("x", language="fortran", out_dir=str(tmp_path / "o"))
    assert "unknown language" in r["error"]


@pytest.mark.skipif(
    codebuild.openscad_binary() is None or os.environ.get("FABROUTER_OPENSCAD"),
    reason="OpenSCAD is not installed",
)
def test_real_openscad(tmp_path):
    code = "difference() { cube([40, 30, 20], center=true); translate([0, 0, 2]) cube([36, 26, 20], center=true); }"
    r = server.build_part(code, language="openscad", out_dir=str(tmp_path / "o"))
    assert "error" not in r, r
    assert re.match(r"(fdm|sls_mjf)$", r["process"]) and r["check"]["ok"]
