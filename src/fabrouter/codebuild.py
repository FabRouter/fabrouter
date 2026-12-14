"""Build a part from agent-written CadQuery or build123d code, in a separate process with a time limit.

The script must leave the part in a variable named `result` (a CadQuery Workplane or Shape, or a build123d
Part/Solid/Compound). Local use only: running arbitrary code on a shared server is unsafe, so the hosted
server refuses it.
"""

from __future__ import annotations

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
    4: "`result` is not a CadQuery or build123d shape",
}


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
        fix="fix the script and call build_part again; it must assign the final part to `result`",
    )
