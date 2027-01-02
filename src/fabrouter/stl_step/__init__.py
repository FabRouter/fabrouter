"""STL (or 3MF) to STEP: a mesh turned back into a CAD solid with real planes, cylinders and other surfaces.

Two converters. `exact` (surfaces.py, solid.py) takes seconds and recovers the surfaces from the mesh's corners; it
says no to free-form shapes and to anything it isn't sure of. Refit (vendored, MIT) is slower and also handles
free-form surfaces. Whatever either makes is written, read back and measured against the mesh (fit.py) before anyone
gets it."""
from __future__ import annotations

import collections
import contextlib
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time

import cadquery as cq
import numpy as np

from fabrouter import mesh
from fabrouter.stl_step.repair import repair

UNITS = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "inch": 25.4}
LOCAL_SECONDS, HOSTED_SECONDS = 900.0, 90.0
REFIT = pathlib.Path(__file__).resolve().parent.parent / "_vendor" / "refit_stl" / "run.py"
KINDS = {"PLANE": "flat", "CYLINDER": "cylinder", "CONE": "cone", "SPHERE": "sphere", "TORUS": "torus"}


def _run(cmd: list[str], work: pathlib.Path, seconds: float, env: dict) -> tuple[int | None, str]:
    """(exit code, or None when stopped for time, and what it printed). A crash there costs only that process."""
    p = subprocess.Popen(cmd, cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace", start_new_session=os.name != "nt")
    if sys.platform == "linux":  # short of memory, the system ends this process and not the server
        with contextlib.suppress(OSError):
            pathlib.Path(f"/proc/{p.pid}/oom_score_adj").write_text("1000")
    try:
        log, _ = p.communicate(timeout=max(1.0, seconds))
        return p.returncode, log or ""
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            p.kill()
        else:
            os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        return None, ""


def _exact(tris: np.ndarray, out: pathlib.Path, seconds: float) -> tuple[pathlib.Path | None, dict]:
    src = out.parent / "in.npy"
    np.save(src, tris)
    env = {**os.environ, "PYTHONPATH": str(pathlib.Path(__file__).resolve().parents[2]), "PYTHONUTF8": "1"}
    env["OPENBLAS_NUM_THREADS"] = "1"  # its matrices are small, and every thread counts against its time
    cmd = [sys.executable, "-m", "fabrouter.stl_step.solid", str(src), str(out), str(seconds)]
    code, log = _run(cmd, out.parent, 1.4 * seconds + 5, env)  # its search has the time given, its building the rest
    if code is None:
        return None, {"refused": "ran out of time"}
    said = [line[7:] for line in log.splitlines() if line.startswith("RESULT ")]
    info = json.loads(said[-1]) if said else {"refused": "ran out of memory" if code == -9 else "stopped"}
    return (out, info) if out.is_file() and "refused" not in info else (None, info)


def _refit(tris: np.ndarray, out: pathlib.Path, seconds: float) -> tuple[pathlib.Path | None, dict]:
    """Refit in its own process, so a crash or a run that takes too long costs only that process."""
    work = out.parent
    stl = work / "in.stl"
    mesh._write_stl(tris, str(stl))
    env = {**os.environ, "REFIT_CACHE": str(work / "cache"), "TMPDIR": str(work), "PYTHONUTF8": "1"}
    env.pop("PYTHONPATH", None)
    workers = max(1, min(4, (os.cpu_count() or 2) - 2))
    code, log = _run([sys.executable, str(REFIT), str(stl), "-o", str(out), "-j", str(workers)], work, seconds, env)
    if code is None:
        first = work / "temp" / f"{out.stem}_pass1.step"  # its first full result, kept while it looks for a better one
        return (first, {"stopped": True}) if first.is_file() else (None, {"refused": "ran out of time"})
    if out.is_file():
        return out, {}
    if code == -9:
        return None, {"refused": "ran out of memory"}
    last = [line.strip() for line in log.splitlines() if line.strip()]
    return None, {"refused": f"stopped: {last[-1][:120]}" if last else "stopped"}


def _read(path: pathlib.Path) -> cq.Shape | None:
    """The STEP as a user's CAD program would get it, as one solid per body."""
    from OCP.BRep import BRep_Tool
    from OCP.TopoDS import TopoDS

    shape = cq.importers.importStep(str(path)).val()
    shells = [TopoDS.Shell_s(s.wrapped) for s in shape.Shells()]
    if not shells or not all(BRep_Tool.IsClosed_s(s) for s in shells):
        return None
    if len(shells) != len(shape.Solids()) or len(shells) > 1:
        shape = mesh._solid_from_shells(shells)
    elif len(shape.Solids()) == 1:
        shape = shape.Solids()[0]
    return shape


def _saves(shape: cq.Shape, path: pathlib.Path) -> bool:
    """Whether the shape is still valid in the file that is handed over: its curves are written anew there."""
    cq.exporters.export(cq.Workplane(obj=shape), str(path))
    back = _read(path)
    return back is not None and back.isValid()


def convert(path: str, units: str = "mm", seconds: float = LOCAL_SECONDS) -> tuple[cq.Shape | None, dict]:
    """(solid, report), or (None, {error, fix}). report: converter, faces by kind, fit, size_mm, seconds, tried."""
    if units not in UNITS:
        return None, {"error": f"units must be one of {list(UNITS)}", "fix": "pass the units the STL was saved in"}
    start = time.monotonic()
    try:
        tris, _ = mesh.read_triangles(path)
    except mesh.MeshError as e:
        return None, {"error": str(e), "fix": "send an STL or 3MF file; a STEP file needs no conversion"}
    if len(tris) < 4:
        return None, {"error": "the mesh has no closed surface", "fix": "export the part again"}
    tris = np.asarray(tris, float) * UNITS[units]
    size = np.ptp(tris.reshape(-1, 3), axis=0)
    if size.max() < 1.0:
        return None, {"error": "the part reads as {:.3g} x {:.3g} x {:.3g} mm".format(*size),
                      "fix": "an STL file does not say its units: pass units, \"m\" if it was drawn in metres"}
    if _signed(tris) < 0:
        tris = tris[:, ::-1]
    count = len(tris)
    tris, put_back = repair(tris)
    spare, tried, left = None, [], lambda: seconds - (time.monotonic() - start)
    with tempfile.TemporaryDirectory(prefix="fabrouter_stl_") as td:
        for name, run, share in (("exact", _exact, min(150.0, 0.6 * seconds)), ("refit", _refit, None)):
            t, work = time.monotonic(), pathlib.Path(td) / name
            work.mkdir()
            made, info = run(tris, work / "out.step", share or left() - 5)
            shape, fit, why = None, {}, info.get("refused")
            if made:
                try:
                    shape = _read(made)
                    fit, why = _measure(shape, tris, info.get("sag", (0.0, 0.0)))
                    if not why and not _saves(shape, work / "again.step"):
                        why = "the result does not hold together once saved"
                except Exception as e:  # noqa: BLE001 - an unreadable result is no result
                    why = f"the result could not be read back ({type(e).__name__})"
            tried.append({"converter": name, "result": why or "converted", "seconds": round(time.monotonic() - t, 1)})
            if why or shape is None:
                continue
            kinds = collections.Counter(KINDS.get(f.geomType(), "free-form") for f in shape.Faces())
            report = {"converter": name, "bodies": len(shape.Solids()), "faces": dict(kinds.most_common()),
                      "triangles": count, "size_mm": [round(float(x), 3) for x in size], "fit": fit,
                      "tried": tried, "seconds": round(time.monotonic() - start, 1)}
            if put_back:
                report["faces_put_back"] = put_back
            if info.get("maybe_round"):
                report["maybe_round"] = info["maybe_round"]
            if info.get("sag"):
                report["mesh_cuts_mm"] = round(info["sag"][0], 2)
            if info.get("faceted", 0) > 0.005:  # part of it is still the mesh's own flats: a last resort, and said so
                report["faceted_pct"] = round(100 * info["faceted"], 1)
                spare = shape, report
                continue
            return shape, report
    if spare:
        spare[1]["seconds"] = round(time.monotonic() - start, 1)
        return spare
    slow = info.get("stopped") or tried[-1]["result"] in ("ran out of time", "ran out of memory")
    return None, {"error": "this mesh could not be turned into a STEP file that matches it", "tried": tried,
                  "fix": "it needs more than this server allows: run it on your computer with `pip install fabrouter`, then "
                         "`fabrouter stl-to-step part.stl`" if slow and seconds < LOCAL_SECONDS else
                         "ask for the original CAD file (STEP), or print it: the STL can still be checked and priced for "
                         "3D printing"}


def summary(report: dict) -> str:
    """The result in one line, for people."""
    n = sum(report["faces"].values())
    many = {"cylinder": "cylinders", "cone": "cones", "sphere": "spheres", "torus": "ring-shaped"}
    kinds = ", ".join(f"{k} {many.get(name, name) if k > 1 or name == 'torus' else name}" for name, k in report["faces"].items())
    off = max(report["fit"]["corners_mm"], 0.001)
    rest = report.get("faceted_pct")
    note = f" About {rest:g}% of the surface could not be recovered and keeps the mesh's own flats." if rest else ""
    cuts = report.get("mesh_cuts_mm")
    if cuts:
        note += (f" The mesh is coarse: between its corners it cuts across the curved faces by up to {cuts:g} mm. The STEP "
                 "follows the curves, so its volume differs a little from the mesh's.")
    lost = report.get("faces_put_back")
    if lost:
        where = "; ".join("{} at {:g}, {:g}, {:g}".format(f["kind"], *f["location_mm"]) for f in lost[:4])
        note += (f" The mesh had {'a hole' if len(lost) == 1 else f'{len(lost)} holes'} where a face was missing, closed with "
                 f"the simplest face that fits ({where}{' ...' if len(lost) > 4 else ''}, in mm). Check there.")
    return (f"{report['triangles']} triangles became {n} CAD faces ({kinds}). The corners of the mesh lie within {off:.3f} mm of the "
            f"new surface, checked at up to {_samples()} points.{note}")


def _samples() -> int:
    from fabrouter.stl_step import fit

    return fit.SAMPLES


def main(argv: list[str]) -> int:
    """`fabrouter stl-to-step part.stl [-o part.step] [--units mm]`"""
    import argparse

    a = argparse.ArgumentParser(prog="fabrouter stl-to-step", description="Turn an STL or 3MF mesh into a STEP file with "
                                "real faces, measured against the mesh. Nothing leaves your computer.")
    a.add_argument("mesh", help="the .stl or .3mf file")
    a.add_argument("-o", "--output", help="the STEP to write (default: next to the mesh)")
    a.add_argument("--units", default="mm", choices=list(UNITS), help="units the mesh was saved in (default mm)")
    a.add_argument("--minutes", type=float, default=LOCAL_SECONDS / 60, help="how long to try (default %(default)g)")
    o = a.parse_args(argv)
    src = pathlib.Path(o.mesh)
    if not src.is_file():
        print(f"No such file: {src}", file=sys.stderr)
        return 2
    print("Converting. Simple parts take seconds, free-form ones several minutes.", file=sys.stderr)
    shape, r = convert(str(src), o.units, max(10.0, 60 * o.minutes))
    if shape is None:
        print(f"Not converted: {r['error']}.\nWhat to do: {r['fix']}.", file=sys.stderr)
        for t in r.get("tried", []):
            print(f"  {t['converter']}: {t['result']} ({t['seconds']:g} s)", file=sys.stderr)
        return 1
    out = pathlib.Path(o.output) if o.output else src.with_suffix(".step")
    cq.exporters.export(cq.Workplane(obj=shape), str(out))
    print(f"{out}\n{summary(r)}")
    return 0


def _signed(tris: np.ndarray) -> float:
    return float(np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum())


def _measure(shape: cq.Shape | None, tris: np.ndarray, sag: tuple = (0.0, 0.0)) -> tuple[dict, str | None]:
    from fabrouter.stl_step import fit

    return fit.measure(shape, tris, sag) if shape is not None else ({}, "the result is not closed")
