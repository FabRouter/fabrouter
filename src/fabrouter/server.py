"""FabRouter MCP connector: agents design, check and find where to make parts.

Local (stdio, for Claude Code / Cursor / Codex):  fabrouter
Hosted (streamable HTTP at /mcp):                  fabrouter --http [--host 0.0.0.0] [--port 8000]

Hosted mode never touches caller-supplied paths. Generated files go to a private directory and are
returned as download URLs that expire after FABROUTER_FILE_TTL_HOURS (default 24). STEP files to check
are sent inline as base64.

Demand log: each find_makers call appends ONE anonymous line (process, material, size, quantity,
country — never files, names or emails) to $FABROUTER_DEMAND_LOG (default ./demand.jsonl).
Set FABROUTER_DEMAND_LOG=off to disable.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import datetime
import json
import os
import pathlib
import re
import shutil
import tempfile
import time
import uuid
from typing import Any

import cadquery as cq
from cadquery import exporters
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response

from fabrouter import __version__, checker
from fabrouter.drawing import DrawingInfo, make_pdf
from fabrouter.parts import (
    enclosure,
    l_bracket,
    motor_plate,
    pcb_enclosure,
    sheet_flange_plate,
    standoff,
)

ROOT = pathlib.Path(__file__).parent
TEMPLATES = {
    m.META["name"]: m
    for m in (
        l_bracket,
        sheet_flange_plate,
        enclosure,
        motor_plate,
        standoff,
        pcb_enclosure,
    )
}
MAKERS = json.loads((ROOT / "makers.json").read_text())
MAX_STEP_BYTES = 3 * 1024 * 1024
_FILE_ID = re.compile(r"^[0-9a-f]{32}$")
_FILE_NAME = re.compile(r"^[a-z0-9_]+(\.step|\.stl|\.pdf|_flat\.dxf)$")

# Set by main() when serving over HTTP.
HOSTED: dict[str, Any] = {"on": False, "files_dir": None, "public_url": None}

server = MCPServer(
    name="fabrouter",
    version=__version__,
    instructions=(
        "Design manufacturable parts from templates, check them, and find services that can make "
        "and ship them to the buyer. Checks are advisory; the user owns the design."
    ),
)


def _demand_log(event: dict[str, Any]) -> None:
    path = os.environ.get(
        "FABROUTER_DEMAND_LOG", str(pathlib.Path.cwd() / "demand.jsonl")
    )
    if path.lower() == "off":
        return
    allowed = {"process", "material", "bbox_mm", "quantity", "country", "template"}
    rec = {k: v for k, v in event.items() if k in allowed}
    rec["ts"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    with open(path, "a") as f:
        f.write(json.dumps(rec) + "\n")


def _cleanup_expired(files_dir: pathlib.Path) -> None:
    ttl = float(os.environ.get("FABROUTER_FILE_TTL_HOURS", "24")) * 3600
    now = time.time()
    for d in files_dir.iterdir():
        if d.is_dir() and _FILE_ID.match(d.name) and now - d.stat().st_mtime > ttl:
            shutil.rmtree(d, ignore_errors=True)


@server.tool()
def list_templates() -> list[dict]:
    """List part templates with their process, material and adjustable parameters (mm)."""
    return [
        dict(
            name=n,
            process=m.META["process"],
            material=m.META["material"],
            doc=(m.__doc__ or "").strip(),
            parameters=m.DEFAULTS,
        )
        for n, m in TEMPLATES.items()
    ]


@server.tool()
def design_part(
    template: str, parameters: dict | None = None, out_dir: str | None = None
) -> dict:
    """Build a part from a template with optional parameter overrides (mm). Exports STEP, STL, a dimensioned
    PDF shop drawing (plus a flat DXF for sheet metal) and runs the manufacturability check.
    Locally, files go to out_dir (or a temp dir). When hosted, out_dir is ignored and files come back as URLs."""
    if template not in TEMPLATES:
        return {"error": f"unknown template; choose one of {sorted(TEMPLATES)}"}
    mod = TEMPLATES[template]
    params = parameters or {}
    unknown = set(params) - set(mod.DEFAULTS)
    if unknown:
        return {
            "error": f"unknown parameters {sorted(unknown)}",
            "fix": f"use only {sorted(mod.DEFAULTS)}",
        }
    try:
        part = mod.make(**params)
    except (ValueError, TypeError) as e:
        return {"error": str(e), "fix": "adjust the parameter to meet the process rule"}

    file_id = None
    if HOSTED["on"]:
        _cleanup_expired(HOSTED["files_dir"])
        file_id = uuid.uuid4().hex
        out = HOSTED["files_dir"] / file_id
    else:
        out = (
            pathlib.Path(out_dir)
            if out_dir
            else pathlib.Path(tempfile.mkdtemp(prefix="part_"))
        )
    out.mkdir(parents=True, exist_ok=True)

    files: dict[str, str] = {}
    for ext in ("step", "stl"):
        p = out / f"{template}.{ext}"
        exporters.export(part, str(p))
        files[ext] = str(p)
    extra: dict[str, Any] = {}
    if hasattr(mod, "flat_pattern"):
        blank, info = mod.flat_pattern(**params)
        p = out / f"{template}_flat.dxf"
        exporters.export(blank.section(), str(p))
        files["flat_dxf"] = str(p)
        extra = info
    merged = {**mod.DEFAULTS, **params}
    M = mod.META
    report = checker.check(
        part.val(),
        M["process"],
        M.get("tolerance_mm"),
        expects_hollow=bool(M.get("hollow")),
        thickness=merged.get("thickness"),
    )
    notes = (
        [f"FLAT LENGTH {extra['flat_length']} MM (K=0.44); FLAT PATTERN IN DXF."]
        if "flat_length" in extra
        else []
    )
    pdf = out / f"{template}.pdf"
    make_pdf(
        part.val(),
        str(pdf),
        DrawingInfo(
            template,
            M["material"],
            M["finish"],
            M["qty"],
            M.get("tolerance_mm"),
            M["process"],
            key_dims=merged,
        ),
        extra_notes=notes,
    )
    files["drawing_pdf"] = str(pdf)

    if HOSTED["on"]:
        base = HOSTED["public_url"].rstrip("/")
        files = {
            k: f"{base}/files/{file_id}/{pathlib.Path(v).name}"
            for k, v in files.items()
        }
        ttl = os.environ.get("FABROUTER_FILE_TTL_HOURS", "24")
        extra["files_expire_hours"] = float(ttl)
    return dict(files=files, meta=M, parameters=merged, check=report, **extra)


@server.tool()
def check_part(
    process: str,
    step_path: str | None = None,
    step_base64: str | None = None,
    tolerance_mm: float | None = None,
    thickness_mm: float | None = None,
    expects_hollow: bool = False,
) -> dict:
    """Advisory manufacturability check of a STEP file for a process
    (cnc_milling, cnc_turning, laser_cut_bend, sls_mjf, fdm). Never edits the design.
    Pass step_path locally, or step_base64 (max 3 MB) to the hosted server."""
    if process not in checker.PROCESS_RULES:
        return {"error": f"process must be one of {sorted(checker.PROCESS_RULES)}"}
    if step_base64:
        try:
            data = base64.b64decode(step_base64, validate=True)
        except (binascii.Error, ValueError):
            return {"error": "step_base64 is not valid base64"}
        if len(data) > MAX_STEP_BYTES:
            return {"error": "STEP file too large (max 3 MB)"}
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "upload.step"
            p.write_bytes(data)
            try:
                shape = cq.importers.importStep(str(p)).val()
            except Exception:
                return {"error": "could not read the STEP data"}
    elif step_path and not HOSTED["on"]:
        shape = cq.importers.importStep(step_path).val()
    else:
        return {
            "error": "send step_base64"
            if HOSTED["on"]
            else "pass step_path or step_base64"
        }
    return checker.check(shape, process, tolerance_mm, expects_hollow, thickness_mm)


@server.tool()
def find_makers(
    process: str,
    country: str,
    quantity: int = 1,
    material: str | None = None,
    bbox_mm: list[float] | None = None,
    template: str | None = None,
) -> dict:
    """Find services that make this process and ship to the buyer's country (ISO code, e.g. US, IN).
    Records one anonymous demand line (no files or personal data)."""
    c = country.strip().upper()[:2]
    hits = [
        m
        for m in MAKERS["makers"]
        if process in m["processes"] and ("*" in m["ships_to"] or c in m["ships_to"])
    ]
    hits.sort(key=lambda m: (0 if c in m["ships_to"] else 1, m["kind"] != "local_shop"))
    _demand_log(
        dict(
            process=process,
            country=c,
            quantity=quantity,
            material=material,
            bbox_mm=bbox_mm,
            template=template,
        )
    )
    return dict(
        country=c,
        process=process,
        makers=hits,
        last_checked=MAKERS["last_checked"],
        note=MAKERS["note"]
        + " Upload the STEP file on the maker's site to get a quote.",
    )


@server.custom_route("/files/{file_id}/{name}", methods=["GET"])
async def get_file(request: Request) -> Response:
    file_id, name = request.path_params["file_id"], request.path_params["name"]
    if not HOSTED["on"] or not _FILE_ID.match(file_id) or not _FILE_NAME.match(name):
        return Response(status_code=404)
    path = HOSTED["files_dir"] / file_id / name
    if not path.is_file():
        return Response(status_code=404)
    return FileResponse(path, filename=name)


@server.custom_route("/healthz", methods=["GET"])
async def healthz(request: Request) -> Response:
    return JSONResponse({"ok": True, "version": __version__})


def main() -> None:
    ap = argparse.ArgumentParser(prog="fabrouter", description="FabRouter MCP server")
    ap.add_argument(
        "--http",
        action="store_true",
        help="serve streamable HTTP at /mcp instead of stdio",
    )
    ap.add_argument("--host", default=os.environ.get("FABROUTER_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    ap.add_argument(
        "--public-url",
        default=os.environ.get("FABROUTER_PUBLIC_URL"),
        help="base URL clients use to download files (default http://host:port)",
    )
    ap.add_argument("--files-dir", default=os.environ.get("FABROUTER_FILES_DIR"))
    a = ap.parse_args()
    if not a.http:
        server.run("stdio")
        return
    files_dir = pathlib.Path(a.files_dir or tempfile.mkdtemp(prefix="fabrouter_files_"))
    files_dir.mkdir(parents=True, exist_ok=True)
    HOSTED.update(
        on=True,
        files_dir=files_dir,
        public_url=a.public_url or f"http://{a.host}:{a.port}",
    )
    server.run("streamable-http", host=a.host, port=a.port, stateless_http=True)


if __name__ == "__main__":
    main()
