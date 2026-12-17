"""Build a part from agent-written CadQuery, build123d or CADbuildr foundation code, in a separate process
with a time limit.

The script must leave the part in a variable named `result` (a CadQuery Workplane or Shape, a build123d
Part/Solid/Compound, or a CADbuildr foundation Part). Foundation parts are compiled offline by castiron
(`pip install "fabrouter[cadbuildr]"`), which writes the STEP file; nothing is sent over the network.
Local use only: running arbitrary code on a shared server is unsafe, so the hosted
server refuses it.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile

RUNNER = r"""
import runpy, sys, traceback
import cadquery as cq
src, out = sys.argv[1], sys.argv[2]
try:
    ns = runpy.run_path(src, run_name="__fabrouter__")
except Exception:
    tb = traceback.format_exc().splitlines()
    print("SCRIPT_ERROR\n" + "\n".join(tb[-8:]), file=sys.stderr)
    sys.exit(2)
obj = ns.get("result")
if obj is None:
    print("NO_RESULT", file=sys.stderr)
    sys.exit(3)
if any(c.__module__.startswith("cadbuildr.") for c in type(obj).__mro__):
    # a CADbuildr foundation part (usually a subclass of foundation's Part): castiron writes the STEP
    try:
        from castiron import session
    except ImportError:
        print("NO_CASTIRON", file=sys.stderr)
        sys.exit(5)
    try:
        step = session.step(obj)
    except Exception:
        tb = traceback.format_exc().splitlines()
        print("CASTIRON_ERROR\n" + "\n".join(tb[-8:]), file=sys.stderr)
        sys.exit(2)
    with open(out, "wb") as f:
        f.write(step.encode() if isinstance(step, str) else step)
    print("OK")
    sys.exit(0)
if isinstance(obj, cq.Workplane):
    shapes = [o for o in obj.vals() if isinstance(o, cq.Shape)]
    shape = shapes[0] if len(shapes) == 1 else cq.Compound.makeCompound(shapes)
elif isinstance(obj, cq.Shape):
    shape = obj
elif hasattr(obj, "wrapped"):  # build123d and other OCP-based objects
    shape = cq.Shape.cast(obj.wrapped)
else:
    print(f"BAD_RESULT {type(obj).__name__}", file=sys.stderr)
    sys.exit(4)
cq.exporters.export(shape, out)
print("OK")
"""

ERRORS = {
    2: "your script raised an error",
    3: "the script did not set `result`",
    4: "`result` is not a CadQuery, build123d or CADbuildr foundation shape",
    5: "`result` is a CADbuildr foundation part, but castiron is not installed",
}
FIXES = {5: 'pip install "fabrouter[cadbuildr]" (castiron compiles foundation parts offline), then call build_part again'}


def build_step(code: str, out_step: pathlib.Path, timeout_s: int = 120) -> dict:
    """Run `code` and write its `result` to `out_step`. Returns {} on success or {error, fix, detail}."""
    with tempfile.TemporaryDirectory(prefix="fabrouter_code_") as td:
        src = pathlib.Path(td) / "part.py"
        src.write_text(code)
        runner = pathlib.Path(td) / "_runner.py"
        runner.write_text(RUNNER)
        try:
            r = subprocess.run(
                [sys.executable, "-I", str(runner), str(src), str(out_step)],
                cwd=td,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                env={**os.environ, "CADBUILDR_SHOW": "off"},  # foundation's show() would open a viewer
            )
        except subprocess.TimeoutExpired:
            return dict(
                error=f"script took longer than {timeout_s} s",
                fix="simplify the model or its loops",
            )
    if r.returncode == 0 and out_step.exists():
        return {}
    detail = "\n".join(
        ln
        for ln in r.stderr.splitlines()
        if "ACAD" not in ln and "header var" not in ln
    )[-1500:]
    return dict(
        error=ERRORS.get(r.returncode, "build failed"),
        detail=detail,
        fix=FIXES.get(
            r.returncode,
            "fix the script and call build_part again; it must assign the final part to `result`",
        ),
    )


def openscad_binary() -> str | None:
    """The OpenSCAD command: $FABROUTER_OPENSCAD, then PATH, then the usual app locations."""
    import shutil

    env = os.environ.get("FABROUTER_OPENSCAD")
    if env:
        return env if pathlib.Path(env).exists() else None
    found = shutil.which("openscad")
    if found:
        return found
    for p in ("/Applications/OpenSCAD.app/Contents/MacOS/OpenSCAD",
              r"C:\Program Files\OpenSCAD\openscad.exe"):
        if pathlib.Path(p).exists():
            return p
    return None


def build_scad(code: str, out_stl: pathlib.Path, timeout_s: int = 120) -> dict:
    """Render OpenSCAD `code` to a binary STL at `out_stl`. Returns {} on success or {error, fix, detail}."""
    exe = openscad_binary()
    if not exe:
        return dict(error="OpenSCAD is not installed",
                    fix="install OpenSCAD (https://openscad.org/downloads.html) or set FABROUTER_OPENSCAD to its "
                        "command, then call build_part again")
    with tempfile.TemporaryDirectory(prefix="fabrouter_scad_") as td:
        src = pathlib.Path(td) / "part.scad"
        src.write_text(code)
        try:
            r = subprocess.run([exe, "--export-format", "binstl", "-o", str(out_stl), str(src)],
                               cwd=td, capture_output=True, text=True, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            return dict(error=f"OpenSCAD took longer than {timeout_s} s",
                        fix="lower $fn, or simplify minkowski() and hull() calls")
    if r.returncode == 0 and out_stl.exists() and out_stl.stat().st_size > 84:
        return {}
    detail = "\n".join(ln for ln in r.stderr.splitlines() if ln.strip())[-1500:]
    empty = "empty" in detail.lower() or (r.returncode == 0 and out_stl.exists())
    return dict(error="the OpenSCAD model is empty" if empty else "OpenSCAD could not render the model",
                detail=detail,
                fix="make sure the file draws a top-level 3D object (not only modules or 2D shapes)" if empty
                else "fix the OpenSCAD code and call build_part again")
