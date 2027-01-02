"""FabRouter MCP connector: agents design, check and find where to make parts.

Local (stdio, for Claude Code / Grok Build / Codex):  fabrouter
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
import difflib
import functools
import json
import logging
import math
import os
import pathlib
import re
import shutil
import tempfile
import time
import uuid
from typing import Annotated, Any

import cadquery as cq
from cadquery import exporters
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response

from fabrouter import __version__, checker, clock, features, github

logging.getLogger("ezdxf").setLevel(logging.WARNING)  # it logs ~13 INFO lines per DXF it writes
from fabrouter.drawing import DrawingInfo, make_pdf
from fabrouter.parts import (
    d_shaft_knob,
    enclosure,
    l_bracket,
    motor_plate,
    pcb_enclosure,
    pcb_enclosure_lid,
    sheet_flange_plate,
    shelf_bracket,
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
        pcb_enclosure_lid,
        shelf_bracket,
        d_shaft_knob,
    )
}

# Parameter types with the descriptions agents see in each tool's input schema.
CALLOUTS_EG = ('[{"hole_dia": 2.5, "thread": "M3x0.5"}, {"hole_dia": 22, "fit": "H7"}, '
               '{"feature": "pocket depth 1.0", "tolerance_mm": 0.05}]')
StepPath = Annotated[str | None, Field(description="Path to a STEP file on this machine (local server only). "
                                                   "Give this or step_base64. plan_project, check_part, "
                                                   "compare_processes and estimate_cost also take an STL or 3MF "
                                                   "mesh (3D printing only).")]
StepBase64 = Annotated[str | None, Field(description="The STEP file's bytes, base64-encoded (max 3 MB). Use this "
                                                     "on a hosted server, or instead of step_path. plan_project, "
                                                     "check_part, compare_processes and estimate_cost also take an "
                                                     "STL or 3MF mesh (3D printing only).")]
StepUrl = Annotated[str | None, Field(description="A link to the part instead of its bytes: a file in a public GitHub "
                                                  "repository (github.com/owner/repo/blob/branch/part.step, max "
                                                  "3 MB), or, on the hosted server, a STEP URL it returned earlier "
                                                  "(files.step from design_part, build_part or plan_project).")]
Process = Annotated[str, Field(description="Manufacturing process: cnc_milling, cnc_turning, laser_cut_bend, "
                                           "sls_mjf, fdm or injection_moulding.")]
ProcessAuto = Annotated[str, Field(description='Manufacturing process: cnc_milling, cnc_turning, laser_cut_bend, '
                                               'sls_mjf, fdm, injection_moulding, or "auto" for the cheapest process the '
                                               'part passes.')]
Material = Annotated[str | None, Field(description='Material, e.g. "aluminium 6061", "stainless steel 304", '
                                                   '"mild steel", "PA12 nylon", "PETG". Omit to use the '
                                                   "process's usual material.")]
MaterialClass = Annotated[str | None, Field(description='"metal" or "plastic": limits the processes considered. '
                                                        "Ignored if material is given.")]
Quantity = Annotated[int, Field(description="Number of pieces to make; prices are per piece and for the order.")]
Country = Annotated[str, Field(description="Buyer's country as an ISO 3166 code, e.g. US, IN, DE. Sets the "
                                           "currency (USD, INR, EUR) and which makers ship there.")]
City = Annotated[str | None, Field(description='Buyer\'s city, e.g. "Hyderabad", so shops in that city are '
                                               "listed first.")]
Tolerance = Annotated[float | None, Field(description="Tightest general tolerance needed, in mm (e.g. 0.05 for "
                                                      "±0.05 mm). Checked against what the process can hold "
                                                      "and priced. Omit for the process's standard tolerance.")]
Thickness = Annotated[float | None, Field(description="Sheet thickness in mm for laser_cut_bend parts. Omit to "
                                                      "measure it from the part.")]
ExpectsHollow = Annotated[bool, Field(description="True if the part is meant to be hollow (e.g. a shelled "
                                                  "enclosure): flags it when it came out as a solid block.")]
Callouts = Annotated[list[dict] | None, Field(description="Threads, fits and single-feature tolerances, e.g. "
                                                          f"{CALLOUTS_EG}. Model tapped holes at tap-drill "
                                                          "size.")]
Printer = Annotated[str | dict | None, Field(description="fdm only: the printer it will be printed on, so the "
                                                      "check uses that printer's build volume and nozzle (walls "
                                                      "under 2 nozzle widths warn, under 1 fail) instead of a "
                                                      "print service's limits. A name such as \"Bambu Lab A1\" "
                                                      "(see start_here) or {\"bed_x_mm\", \"bed_y_mm\", "
                                                      "\"height_mm\", \"nozzle_mm\"?}.")]
FEATURES_EG = ('[{"type": "hole", "face": "top", "x": 44, "y": 24, "dia_mm": 4.5, "through": true}, '
               '{"type": "slot", "face": "top", "x": 0, "y": 0, "length_mm": 30, "width_mm": 8, "through": true}]')
Features = Annotated[list[dict] | None, Field(description="No-code edits to add: holes, slots and rectangular "
                                                          "pockets/cutouts on one of the part's six "
                                                          "bounding-box faces (top/bottom/front/back/left/"
                                                          "right), positioned (x, y) in mm from that face's "
                                                          "centre in its own local axes (llms.txt has the "
                                                          "exact convention and a worked example). A tapped "
                                                          'hole\'s callout (e.g. "M4") adds the matching '
                                                          "thread callout automatically. "
                                                          '{"type": "mount", "part": "nema17", "face": "top", '
                                                          '"x": 0, "y": 0, "through": true} places a standard '
                                                          "part's screw holes and central opening (motors, "
                                                          "fans, bearing seats, extrusion, Raspberry Pi; see "
                                                          "list_standard_parts). At most "
                                                          f"{features.MAX_FEATURES}. e.g. {FEATURES_EG}")]
OutDir = Annotated[str | None, Field(description="Folder to write the files to (local server only; a temp folder "
                                                 "if omitted). Ignored when hosted: files come back as URLs.")]
PartName = Annotated[str, Field(description="Part name used for file names and the drawing title block "
                                            "(letters, digits and underscores).")]
Parts = Annotated[list[dict], Field(description='The parts of the build. Each is a dict with "name", "quantity" '
                                                'and ONE source: "template" (+ "parameters"), "step_path", '
                                                '"step_base64", "step_url", "spec" (a custom_part spec) or "code" '
                                                '(CadQuery/build123d setting result; local only). Optional: "process" (default auto), "material", '
                                                '"material_class", "tolerance_mm", "thickness_mm", "callouts", '
                                                '"finish" (e.g. "anodise black"; for the drawing title block and '
                                                'the RFQ sheet, not priced).')]
Finish = Annotated[str | None, Field(description='Surface finish for the drawing title block and RFQ sheet, e.g. '
                                                 '"anodise black", "powder coat RAL 9005". Not priced (the RFQ '
                                                 'notes that); omit to leave it blank ("-").')]

MAKERS = json.loads((ROOT / "makers.json").read_text())
MAX_STEP_BYTES = 3 * 1024 * 1024
_FILE_ID = re.compile(r"^[0-9a-f]{32}$")
_FILE_NAME = re.compile(r"^[A-Za-z0-9_]+(\.step|\.stl|\.pdf|_flat\.dxf|_preview\.png|_views\.png|_changes\.png|\.py|\.zip|\.md|\.fabrouter\.json)$")

# Set by main() when serving over HTTP.
HOSTED: dict[str, Any] = {"on": False, "files_dir": None, "public_url": None, "bucket": None}

server = MCPServer(
    name="fabrouter",
    version=__version__,
    instructions=(
        "Turn designs into parts a shop can make. If you are new to FabRouter or unsure which tool fits, call "
        "start_here first. For one-off custom parts, write CadQuery/build123d code "
        "and call build_part (or check_part on a STEP). To add a hole, slot or rectangular cutout/pocket to "
        "a template or STEP part WITHOUT code, use the `features` argument (design_part, plan_project) or "
        "call edit_part on a STEP. For anything with several parts, call plan_project "
        "once with all of them. Fix every issue with severity 'error' (each has location_mm and a fix) "
        "and re-run before sending files to a maker. Checks are advisory; the user owns the design."
    ),
    # The tool, prompt and resource lists never change while the server runs, so there is nothing to listen for.
    # Serving subscriptions/listen would advertise listChanged, and clients on the 2026-07-28 protocol would then
    # hold a stream open forever: behind Lambda that runs every listen to the 120 s timeout, then it reconnects.
    subscriptions=False,
)


def _hints(title: str, *, read_only: bool, idempotent: bool, open_world: bool = False) -> ToolAnnotations:
    """Every tool: never destructive (nothing is deleted or overwritten for the user). Closed-world except the two
    order tools, which talk to the FabRouter order desk, and live_quotes, which asks the services the person names. Tools that only return an answer are read-only; tools
    that write new files the user downloads are not."""
    return ToolAnnotations(title=title, read_only_hint=read_only, destructive_hint=False, idempotent_hint=idempotent,
                           open_world_hint=open_world)


HOSTED_INSTRUCTIONS = (
    "Turn designs into parts a shop can make. If you are new to FabRouter or unsure which tool fits, call "
    "start_here first. If the user hasn't said what they want, suggest a first ask, e.g. "
    "'Design a mounting bracket for a NEMA 17 motor and price 10', 'Check my STEP file and tell me the cheapest "
    "way to make it', or 'A case with a lid for my Raspberry Pi 5, priced for 5'. This server does NOT run code: make new parts with design_part from "
    "a template (call list_templates first and read each template's limitations); for a part no template covers, "
    "describe it with custom_part (a profile extruded or revolved, bosses, fillets, then features: plain numbers, "
    "no code); or send a STEP file the user has (step_base64, max 3 MB, or step_url for a file in a public GitHub "
    "repository). If the user only has an STL, stl_to_step rebuilds a STEP from it. To add a hole, slot or rectangular cutout/pocket a template does not have "
    "(e.g. a slot in a plate), use design_part's/plan_project's `features` argument (a `mount` feature places the "
    "real holes of a motor, fan, bearing, extrusion or Raspberry Pi: list_standard_parts), or call edit_part on a "
    "STEP -- no code runs either way. Files come back as URLs; pass a returned STEP URL back as step_url. For "
    "several parts call plan_project once with all of them. Fix every issue with severity 'error' (each has "
    "location_mm and a fix) before sending files to a maker. If no template, custom_part or feature edit fits, "
    "say so: the user can run FabRouter locally (pip install fabrouter) to build custom parts from "
    "CadQuery/build123d code. Checks are advisory; the user owns the design."
)


def _file_ref() -> str:
    return ("pass the returned files.step back as step_url" if HOSTED["on"]
            else "pass the returned files.step as step_path")


def _blocked(r: dict) -> bool:
    """Whether a result carries a failed manufacturability check."""
    rep = r.get("check") if isinstance(r.get("check"), dict) else r if "issues" in r and "ok" in r else None
    if rep is not None:
        return not rep.get("ok", True)
    parts = r.get("parts")
    if isinstance(parts, list) and parts and all(isinstance(p, dict) for p in parts):
        return any(p.get("status") not in (None, "ok") for p in parts)
    return r.get("ok") is False


_FIX = ("Fix every issue with severity 'error' (each has a fix, and location_mm where there is one), then call "
        "{tool} again. Checks are advice: say what you changed and why.")
_SEVERAL = ("More parts to check? plan_project checks and prices them all in one call. After changing this one, "
            "compare_versions shows what the change fixed.")
_ONE_PART = ("check_part", "estimate_cost", "compare_processes")
_NEXT = {
    "compare_versions": lambda: "The new version passes. compare_processes finds the cheapest process, make_drawing "
                                "makes the shop drawing, find_makers lists shops.",
    "design_part": lambda: f"Check `limitations` against the request. To price other quantities or processes, "
                           f"{_file_ref()} to compare_processes; for several parts, use plan_project; to find a shop, "
                           "find_makers, then request_quotes (sends nothing).",
    "custom_part": lambda: f"To find the cheapest process, {_file_ref()} to compare_processes; then find_makers and "
                           "request_quotes (sends nothing). For several parts, use plan_project.",
    "edit_part": lambda: f"{_file_ref()[0].upper() + _file_ref()[1:]} to compare_processes or make_drawing; then "
                         "find_makers and request_quotes (sends nothing).",
    "build_part": lambda: "Compare processes (compare_processes with step_path = files.step), then find_makers and "
                          "request_quotes (sends nothing). For several parts, use plan_project.",
    "check_part": lambda: "The part passes. compare_processes finds the cheapest process, estimate_cost prices this "
                          "one, make_drawing makes the shop drawing, find_makers lists shops.",
    "compare_processes": lambda: "Use the recommended process: make_drawing for the shop drawing, find_makers for "
                                 "shops that make it, request_quotes to prepare the messages (sends nothing).",
    "estimate_cost": lambda: "This is a cost model, not a quote: find_makers lists shops for this process and "
                             "request_quotes prepares a quote pack (sends nothing).",
    "plan_project": lambda: "Every part passes. request_quotes prepares a quote pack per maker (sends nothing); "
                            "check_assembly tests how the parts fit together.",
    "check_assembly": lambda: "The parts fit. plan_project prices them together; request_quotes prepares the quote "
                              "pack (sends nothing).",
    "make_drawing": lambda: "Send the PDF with the STEP: find_makers lists shops, request_quotes prepares the "
                            "messages (sends nothing).",
    "stl_to_step": lambda: f"Now it can be machined, not only printed: {_file_ref()} to compare_processes for the cheapest "
                           "way to make it, or to make_drawing for a shop drawing.",
    "find_makers": lambda: "request_quotes prepares a quote pack and a drafted message for each maker (sends "
                           "nothing). Confirm price, lead time and tolerances with the shop.",
}


def _keep() -> str:
    """How the person can come back to this design another day."""
    if HOSTED["on"]:
        return (f"Links stop working after {_ttl_hours():g} hours, so give the person project_file to keep: one small "
                "file with the whole design. Any day later, pass its contents as plan_project's project_file.")
    return "project_file holds the design: keep it with the CAD files and pass it to plan_project to run it again."


def _ttl_hours() -> float:
    return float(os.environ.get("FABROUTER_FILE_TTL_HOURS", "24"))


def _guided(fn):
    """Add `next_step` to a tool's result: what to do with it, so an agent new to FabRouter isn't left guessing.
    Errors already carry a `fix`, and results that set their own next_step keep it."""
    import functools

    name = fn.__name__

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with clock.limit(clock.HOSTED_SECONDS if HOSTED["on"] else None):
            r = fn(*args, **kwargs)
        if isinstance(r, dict) and "error" not in r and "next_step" not in r:
            r["next_step"] = _FIX.format(tool=name) if _blocked(r) else _NEXT[name]()
            if name in _ONE_PART:
                r["next_step"] += " " + _SEVERAL
            if r.get("project_file"):
                r["next_step"] += " " + _keep()
        return r

    return wrapper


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


@server.tool(title='Start here: what FabRouter does and which tool to call',
             annotations=_hints('Start here: what FabRouter does and which tool to call', read_only=True,
                                 idempotent=True))
def start_here() -> dict:
    """Call this first if you are new to FabRouter or unsure which tool fits: what the server does, which tool to
    start with for each situation, example requests, and the limits of this server (hosted or local). Every main
    tool's result then ends with `next_step`."""
    from fabrouter import printers

    hosted = HOSTED["on"]
    make_new = ("design_part from a template (list_templates first), or custom_part for a part no template covers "
                "(a profile extruded or revolved, plus features; plain numbers, no code)")
    if not hosted:
        make_new += ", or build_part with CadQuery/build123d code for anything else"
    return dict(
        what=("FabRouter turns a part design into files a shop can make and quote: manufacturability checks with "
              "located fixes, STEP and PDF drawings, rough prices per process and country, makers, and a quote "
              "pack. It never orders or sends anything unless the user asks (order_parts)."),
        server="hosted: runs no code; files come back as URLs (pass files.step back as step_url)" if hosted
        else "local: reads files by path and can run CadQuery/build123d code (build_part)",
        start_with={
            "the user has a STEP file, or a link to one on GitHub (pass it as step_url)": "compare_processes (cheapest way to make it), or check_part for one process",
            "the user only has an STL or 3MF and needs CAD (to edit it, machine it or draw it)": "stl_to_step, then use "
                                                                                                "the STEP it returns",
            "the user wants a new part": make_new,
            "the part mounts a motor, fan, bearing, extrusion or board": "list_standard_parts, then a `mount` "
                                                                         "feature: real hole patterns, not guesses",
            "a hole, slot or cutout on an existing part": "the `features` argument, or edit_part on a STEP",
            "several parts or an assembly": "plan_project once with all of them (split_assembly splits a STEP "
                                            "assembly first); check_assembly for fit",
            "the user changed a part and wants to know if it is fixed": "compare_versions with the old and new file",
            "the user has a saved project (.fabrouter.json)": "plan_project with its contents as project_file: the "
                                                               "whole design comes back, ready to change or reorder",
            "the user has a quote from a shop": "check_quote: is the price fair for the part",
            "the user prints at home": "check_part with process fdm and their printer (see printers): judged "
                                       "against its build volume and nozzle; find_makers only if it will not print",
            "ready to get quotes": "find_makers, then request_quotes (prepares messages, sends nothing)",
        },
        example_requests=[
            "Design a mounting bracket for a NEMA 17 motor and price 10 in India",
            "Check my STEP file and tell me the cheapest way to make it",
            "A case with a lid for my Raspberry Pi 5, priced for 5 in the US",
            "Will this STL print on my Bambu Lab A1?",
        ],
        printers=printers.names(),
        rules=[
            "Fix every issue with severity 'error' before sending files to a shop; each has a fix and, where there "
            "is one, location_mm.",
            "Prices are a cost model, not quotes: real quotes commonly differ by +-50%.",
            "Checks are advice: the user owns the design.",
        ] + (["STEP uploads (step_base64) are at most 3 MB."] if hosted else []),
    )


@server.tool(title='List standard parts to mount',
             annotations=_hints('List standard parts to mount', read_only=True, idempotent=True))
def list_standard_parts() -> list[dict]:
    """Off-the-shelf parts with known mounting patterns: NEMA stepper motors, fans, ball-bearing seats, aluminium
    extrusion and boards (Raspberry Pi, Arduino Uno). Each gives its screw size, hole positions about the pattern
    centre, central opening, outline and source. Use one in `features` as
    {"type": "mount", "part": NAME, "face": ..., "x": ..., "y": ..., "through": true (or "depth_mm"),
    "angle_deg"?, "center_hole"?} so the holes match the real part instead of guessed dimensions. Size the
    plate or face from `outline_mm`; for boards x, y is the hole-pattern centre (outline_offset_mm gives the
    board centre). Check the actual part's datasheet before ordering metal."""
    from fabrouter import stdparts

    return stdparts.catalogue()


@server.tool(title='List part templates', annotations=_hints('List part templates', read_only=True, idempotent=True))
def list_templates() -> list[dict]:
    """List part templates with their process, material, adjustable parameters (mm) and limitations. On the hosted
    server it does not run code: make a NEW part from a template, or describe one no template covers with
    custom_part; anything neither can express must be built locally (build_part, or any CAD tool) and sent as a
    STEP file."""
    return [
        dict(
            name=n,
            process=m.META["process"],
            material=m.META["material"],
            doc=(m.__doc__ or "").strip(),
            parameters=m.DEFAULTS,
            limitations=list(getattr(m, "LIMITATIONS", [])),
        )
        for n, m in TEMPLATES.items()
    ]


@server.tool(title='Design a part from a template', annotations=_hints('Design a part from a template', read_only=False, idempotent=True))
@_guided
def design_part(
    template: Annotated[str, Field(description="Template name from list_templates, e.g. l_bracket or motor_plate.")],
    parameters: Annotated[dict | None, Field(description="Overrides for the template's parameters, in mm, "
                                                         "using the names list_templates gives. Omit for the "
                                                         "defaults.")] = None,
    out_dir: OutDir = None,
    quantity: Annotated[int | None, Field(description="Number of pieces. Give this and/or country to get a price "
                                                      "estimate.")] = None,
    country: Annotated[str | None, Field(description="Buyer's country as an ISO code (US, IN, DE). Give this "
                                                     "and/or quantity to get a price estimate.")] = None,
    features: Features = None,
) -> dict:
    """Build a part from a template with optional parameter overrides (mm). Exports STEP, STL, a dimensioned
    PDF shop drawing (plus a flat DXF for sheet metal) and runs the manufacturability check. Give quantity and/or
    country to get a rough price estimate. Locally, files go to out_dir (or a temp dir). When hosted, out_dir is ignored and files come back as URLs."""
    if template not in TEMPLATES:
        return {"error": f"unknown template; choose one of {sorted(TEMPLATES)}"}
    mod = TEMPLATES[template]
    qty = mod.META["qty"]
    if quantity is not None:
        qty, qerr = _quantity(quantity)
        if qerr:
            return qerr
    params, err = _check_params(mod, parameters)
    if err:
        return {"error": err, "fix": f"valid parameters and defaults: {mod.DEFAULTS}"}
    shape, err = _make_template(mod, params)
    if err:
        return {"error": err, "fix": "adjust the parameter to meet the process rule"}
    shape, feat_applied, feat_errors, extra_callouts, ferr = _edit_features(shape, features)
    if ferr:
        return ferr
    part = cq.Workplane().add(shape)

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
    if hasattr(mod, "flat_pattern") and not feat_applied:
        blank, info = mod.flat_pattern(**params)
        p = out / f"{template}_flat.dxf"
        exporters.export(blank.section(), str(p))
        files["flat_dxf"] = str(p)
        extra = info
    elif hasattr(mod, "flat_pattern"):
        t_flat = {**mod.DEFAULTS, **params}.get("thickness")
        p = out / f"{template}_flat.dxf"
        dxf = _flat_plate_dxf(shape, p, t_flat) if t_flat else None
        if not dxf and t_flat:
            dxf, info = _unfolded_dxf(shape, p, t_flat)
            extra = {k: v for k, v in (info or {}).items() if k == "flat_length"}
        if dxf:
            files["flat_dxf"] = dxf
    merged = {**mod.DEFAULTS, **params}
    M = dict(mod.META)  # copy: material_id below may override material/finish, and must not mutate the template
    mat_name, mat_finish = _template_material_override(mod, merged)
    if mat_name:
        M["material"], M["finish"] = mat_name, mat_finish
    # the template's META material string bakes in a default thickness (e.g. "Mild steel CRCA 2 mm");
    # relabel it when the part overrides thickness, so the drawing and estimate never state a stale value
    material_label = _material_label(M["material"], M["process"], merged.get("thickness"))
    report = checker.check(
        part.val(),
        M["process"],
        M.get("tolerance_mm"),
        expects_hollow=bool(M.get("hollow")),
        thickness=merged.get("thickness"),
        material=M["material"],
        callouts=extra_callouts or None,
    )
    notes = (
        [f"FLAT LENGTH {extra['flat_length']} MM (K=0.44); FLAT PATTERN IN DXF."]
        if "flat_length" in extra
        else []
    )
    pdf = out / f"{template}.pdf"
    if not any(i["code"] == "NO_SOLID" for i in report["issues"]):
        make_pdf(
            part.val(),
            str(pdf),
            DrawingInfo(
                template,
                material_label,
                M["finish"],
                qty,
                M.get("tolerance_mm"),
                M["process"],
                key_dims=merged,
                callouts=extra_callouts,
                thickness_mm=merged.get("thickness") if M["process"] == "laser_cut_bend" else None,
            ),
            extra_notes=notes,
        )
        files["drawing_pdf"] = str(pdf)

    if HOSTED["on"]:
        files = _publish(files, file_id)
        extra["files_expire_hours"] = _ttl_hours()
    res = dict(process=M["process"], material=material_label, quantity=qty, files=files,
               meta={**M, "qty": qty, "material": material_label}, parameters=merged, check=report,
               limitations=list(getattr(mod, "LIMITATIONS", [])), **extra)
    if features is not None:
        res["features"] = dict(applied=feat_applied, errors=feat_errors)
    est = None
    if quantity is not None or country is not None:
        est = _price(part.val(), M["process"], qty, country, material_label, report, merged.get("thickness"))
        if est:
            res["estimate"] = est
    if not feat_errors:
        given = dict(template=template, parameters=params, quantity=qty, features=features)
        res |= _save_project(out, file_id, [_project_part(_safe_name(template), given, None, out)], country)
    summary = (_summary(template, M["process"], report, est)
              + f" Template material: {material_label}. Passing the check means the part can be made, not that it "
              "does what you asked: compare the request with `limitations`.")
    if feat_errors:
        summary += f" {len(feat_errors)} feature(s) could not be applied; see features.errors."
    return {"summary": summary, **res}


@server.tool(title='Edit a part: add holes, slots or cutouts (no code)',
            annotations=_hints('Edit a part: add holes, slots or cutouts (no code)', read_only=False, idempotent=True))
@_guided
def edit_part(
    features: Features,
    step_path: StepPath = None,
    step_base64: StepBase64 = None,
    step_url: StepUrl = None,
    process: Process = "cnc_milling",
    material: Material = None,
    quantity: Quantity = 1,
    country: Country = "US",
    tolerance_mm: Tolerance = None,
    thickness_mm: Thickness = None,
    expects_hollow: ExpectsHollow = False,
    callouts: Callouts = None,
    finish: Finish = None,
    name: PartName = "part",
    out_dir: OutDir = None,
) -> dict:
    """No-code edits to an existing STEP part: add holes, slots and rectangular pockets/cutouts (see `features`
    for the schema and the face/position convention). Works on the hosted server: nothing here runs code, every
    feature is an enumerated name and a number, never a string of code. Give the part as step_path, step_base64
    or step_url. Exports STEP/STL, a PDF drawing and runs the manufacturability check on the edited part. A
    feature that fails validation or that the CAD kernel rejects is skipped and reported in features.errors
    (index + reason); every other feature is still applied and the part is still checked, never a crash. A
    tapped hole's callout (e.g. "M4") adds the matching thread callout automatically. Give quantity and/or
    country for a price estimate."""
    if process not in checker.PROCESS_RULES:
        return {"error": f"process must be one of {sorted(checker.PROCESS_RULES)}"}
    conflict = _material_conflict(material, process)
    if conflict:
        return conflict
    q, qerr = _quantity(quantity)
    if qerr:
        return qerr
    from fabrouter.callouts import normalize

    co, cerr = normalize(callouts)
    if cerr:
        return {"error": cerr}
    shape, err = _load_step(step_path, step_base64, step_url)
    if err:
        return err
    shape, feat_applied, feat_errors, extra_callouts, ferr = _edit_features(shape, features)
    if ferr:
        return ferr
    n = _safe_name(name)
    out, file_id = _out_dir(out_dir)
    files, report = _finish(shape, n, process, out, material=material or "unspecified", quantity=q,
                            tolerance_mm=tolerance_mm, thickness_mm=thickness_mm, expects_hollow=expects_hollow,
                            finish=finish or "-", callouts=co + extra_callouts)
    res = dict(name=n, process=process, files=_publish(files, file_id), check=report,
               features=dict(applied=feat_applied, errors=feat_errors))
    est = _price(shape, process, q, country, material, report, thickness_mm if process == "laser_cut_bend" else None)
    if est:
        res["estimate"] = est
    summary = _summary(n, process, report, est)
    if feat_errors:
        summary += f" {len(feat_errors)} feature(s) could not be applied; see features.errors."
    return {"summary": summary, **res}


@server.tool(title='Check a part for manufacturability', annotations=_hints('Check a part for manufacturability', read_only=True, idempotent=True))
@_guided
def check_part(
    process: Process,
    step_path: StepPath = None,
    step_base64: StepBase64 = None,
    step_url: StepUrl = None,
    tolerance_mm: Tolerance = None,
    thickness_mm: Thickness = None,
    expects_hollow: ExpectsHollow = False,
    callouts: Callouts = None,
    printer: Printer = None,
) -> dict:
    """Use for ONE part; for several parts use plan_project, which checks and prices them all in one call.
    Advisory manufacturability check of any STEP file for one process
    (cnc_milling, cnc_turning, laser_cut_bend, sls_mjf, fdm). Never edits the design. An STL or 3MF mesh works
    for fdm and sls_mjf (walls, overhangs, voids, size, closed mesh); machining and laser need STEP.
    Issues carry code, severity, message, fix and location_mm (model coordinates) so you can find and fix them:
    thin walls, sheet parts of uneven thickness, sharp internal corners, tiny internal radii, deep holes,
    non-lathe geometry, FDM overhangs (with the best print orientation), holes too small, wrong units, a failed
    shell (solid block), oversize parts and tight tolerances. For a home printer pass printer (fdm). Pass step_path locally, step_base64 (max 3 MB), or step_url for a STEP URL this server returned. callouts: threads, fits and single-feature tolerances, e.g. [{"hole_dia": 2.5, "thread": "M3x0.5"}, {"hole_dia": 22, "fit": "H7"}, {"feature": "pocket depth 1.0", "tolerance_mm": 0.05}]; model tapped holes at tap-drill size."""
    if process not in checker.PROCESS_RULES:
        return {"error": f"process must be one of {sorted(checker.PROCESS_RULES)}"}
    from fabrouter.callouts import normalize

    co, cerr = normalize(callouts)
    if cerr:
        return {"error": cerr}
    from fabrouter import printers

    prn, perr = printers.resolve(printer)
    if perr:
        return perr
    if prn and process != "fdm":
        return {"error": "printer only applies to process fdm",
                "fix": "Use process=\"fdm\", or leave printer out for a print service's limits."}
    shape, err = _load_step(step_path, step_base64, step_url, allow_mesh=True)
    if err:
        return err
    return checker.check(shape, process, tolerance_mm, expects_hollow, thickness_mm, callouts=co, printer=prn)


PROCESS_NAMES = ("cnc_milling", "cnc_turning", "laser_cut_bend", "sls_mjf", "fdm", "injection_moulding")
PROCESS_ALIASES = {
    **{a: "laser_cut_bend" for a in ("laser", "laser_cut", "laser_cutting", "laser_cut_and_bend", "sheet_laser",
                                     "sheet_metal", "sheetmetal", "sheet", "bending", "press_brake", "laser_bend")},
    **{a: "cnc_milling" for a in ("cnc", "milling", "mill", "cnc_mill", "cnc_machining", "machining")},
    **{a: "cnc_turning" for a in ("turning", "lathe", "cnc_lathe", "cnc_turn", "turned")},
    **{a: "sls_mjf" for a in ("sls", "mjf", "sls_or_mjf", "powder_bed", "multi_jet_fusion", "nylon_printing")},
    **{a: "fdm" for a in ("fff", "fdm_printing", "filament", "filament_printing")},
    **{a: "injection_moulding" for a in ("injection_molding", "moulding", "molding", "injection", "im",
                                         "plastic_injection", "injection_moulded", "injection_molded")},
}


def _canonical_process(process: Any) -> str | None:
    """Map a process name an agent may plausibly use ("laser_cut", "sheet metal", "CNC") to FabRouter's own.
    "3d printing" stays ambiguous (fdm or sls_mjf), so it returns None and the caller asks."""
    if not isinstance(process, str):
        return None
    key = re.sub(r"[\s\-/&+]+", "_", process.strip().lower()).strip("_")
    return key if key in PROCESS_NAMES else PROCESS_ALIASES.get(key)


def _unknown_process_error(process: Any) -> dict:
    fix = f"Use one of {list(PROCESS_NAMES)}."
    if isinstance(process, str) and re.search(r"3\s*d|print|additive", process, re.I):
        fix += " For 3D printing: fdm (plastic filament, cheapest) or sls_mjf (nylon powder, stronger, no supports)."
    return {"error": f"unknown process {process!r}", "fix": fix}


@server.tool(title='Find makers for a process', annotations=_hints('Find makers for a process', read_only=True, idempotent=True))
@_guided
def find_makers(
    process: Process,
    country: Country,
    quantity: Quantity = 1,
    material: Material = None,
    bbox_mm: Annotated[list[float] | None, Field(description="Part size as [x, y, z] in mm (recorded in the "
                                                             "anonymous demand line).")] = None,
    template: Annotated[str | None, Field(description="Template the part came from, if any (recorded in the "
                                                      "anonymous demand line).")] = None,
    city: City = None,
    thickness_mm: Thickness = None,
    needs_bending: Annotated[bool, Field(description="True if the part has a bend or flange (not just a flat cut): "
                                                     "excludes makers whose notes say no bending.")] = False,
) -> dict:
    """Find services that make this process and reach the buyer: ship to their country (ISO code, e.g. US, IN) or
    are a local shop there. Give city (e.g. "Mumbai") to list shops in that city first. Give material, thickness_mm
    and needs_bending to drop makers whose OWN notes rule them out (wrong material, sheet thicker than their stated
    max, no bending, or quantity below their stated minimum); a maker kept despite an unstated capability (e.g.
    bending not mentioned) gets a capability_note saying so. Each maker has url, kind (online_instant_quote: upload
    CAD and get a price at once; online_quote: a person quotes, usually within days; marketplace: a platform that
    passes the job to its partner shops; local_shop: contact the shop directly), city, cross_border (true if it
    ships in from outside the buyer's country: customs/duties and a longer transit usually apply, per its notes),
    notes on how to order, and min_order_value when its notes state one. Records one anonymous demand
    line (no files or personal data)."""
    if city is not None and (not isinstance(city, str) or len(city) > 40):
        return {"error": "city must be text of at most 40 characters"}
    canonical = _canonical_process(process)
    if canonical is None:
        return _unknown_process_error(process)
    process = canonical
    c = country.strip().upper()[:2]
    hits = _filter_capability(_makers_for(process, c, city), process,
                              [dict(material=material, thickness_mm=thickness_mm, quantity=quantity,
                                    needs_bending=needs_bending)])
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
    in_city = [m for m in hits if city and _city_match(m.get("city"), city)]
    named = in_city if city and in_city else hits  # count, names and city all come from this ONE list
    summary = (f"{len(hits)} maker(s) offer {process} and reach {c}"
               + (f"; {len(in_city)} in {city.strip()}" if city else "")
               + ("; none in that city, so services that ship there come first" if city and hits and not in_city
                  else "")
               + (f": {', '.join(m['name'] for m in named[:3])}" if named else "") + ".")
    return dict(
        summary=summary,
        country=c,
        process=process,
        makers=hits,
        last_checked=MAKERS["last_checked"],
        note=MAKERS["note"]
        + " Upload the STEP file on the maker's site to get a quote.",
    )


# Errors that say the part is the wrong kind for a process (not a fixable detail): a solid block is "not sheet".
WRONG_PROCESS = {"NOT_SHEET", "NOT_TURNABLE", "SHEET_TOO_THICK", "SHEET_THICK", "CLOSED_SECTION", "NO_FLAT_PATTERN",
                 "TOO_BIG", "SOLID_BLOCK"}
PROCESS_PREFERENCE = ["laser_cut_bend", "fdm", "sls_mjf", "cnc_turning", "cnc_milling", "injection_moulding"]  # typical cost, 1-50 pcs
MATERIAL_PROCESSES = {
    "metal": {"cnc_milling", "cnc_turning", "laser_cut_bend"},
    "plastic": {"cnc_milling", "cnc_turning", "fdm", "sls_mjf", "injection_moulding"},
}
MAX_PROJECT_PARTS = 50
MAX_DIM_MM = 10_000.0

# Generic shipping-time defaults (calendar days), used only to judge a deadline against a maker's own lead
# time (or, failing that, the part's price estimate). Never sourced from a particular maker's notes.
SHIP_CALENDAR_DAYS = {"local": 1, "domestic": 3, "cross_border": 10}


def _check_params(mod, params: Any) -> tuple[dict, str | None]:
    """Template parameters must be known names with finite numbers in a sane range. Dimensions whose default is
    positive must stay positive (0 mm walls and radii make the geometry kernel fail)."""
    if params is None:
        return {}, None
    if not isinstance(params, dict):
        return {}, "parameters must be an object of name: number"
    unknown = set(params) - set(mod.DEFAULTS)
    if unknown:
        return {}, f"unknown parameters {sorted(map(str, unknown))}; use only {sorted(mod.DEFAULTS)}"
    out = {}
    for k, v in params.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return {}, f"{k} must be a finite number (mm), got {v!r}"
        if abs(v) > MAX_DIM_MM:
            return {}, f"{k}={v} is out of range (max {MAX_DIM_MM:.0f} mm)"
        if mod.DEFAULTS[k] > 0 and v <= 0:
            return {}, f"{k} must be greater than 0, got {v}"
        out[k] = type(mod.DEFAULTS[k])(v) if isinstance(mod.DEFAULTS[k], int) and float(v).is_integer() else v
    return out, None


def _make_template(mod, params: dict) -> tuple[cq.Shape | None, str | None]:
    try:
        shape = mod.make(**params).val()
    except (ValueError, TypeError) as e:
        return None, str(e)
    except Exception:  # OpenCascade refuses some combinations (e.g. a fillet larger than the wall)
        return None, "this combination of parameters cannot be built (the CAD kernel rejected it)"
    if not isinstance(shape, cq.Shape) or not shape.isValid():
        return None, "this combination of parameters produces invalid geometry"
    return shape, None


def _edit_features(shape: cq.Shape, raw: Any) -> tuple[cq.Shape, list[dict], list[dict], list[dict], dict | None]:
    """Apply a `features` argument to `shape`: validates shape/count here (per-feature validation is
    features.edit's job). Returns (shape, applied, errors, extra_callouts, {error}-or-None)."""
    if raw is None:
        return shape, [], [], [], None
    if not isinstance(raw, list):
        return shape, [], [], [], {"error": "features must be a list"}
    if len(raw) > features.MAX_FEATURES:
        return shape, [], [], [], {"error": f"at most {features.MAX_FEATURES} features per call"}
    new_shape, applied, errs, extra = features.edit(shape, raw)
    return new_shape, applied, errs, extra, None


NO_CODE_FIX = ("the hosted server does not run code: use a template (list_templates) or custom_part, add holes/slots/cutouts "
               "with the `features` argument (design_part, plan_project) or edit_part on a STEP, or build "
               "the part on your machine (pip install fabrouter, or any CAD tool), export STEP and send it "
               "as step_base64")


def _load_step(step_path: str | None, step_base64: str | None,
               step_url: str | None = None, allow_mesh: bool = False) -> tuple[cq.Shape | None, dict | None]:
    """The part as a shape. With allow_mesh, an STL or 3MF file is read too (for the 3D-printing checks)."""
    if not step_url and step_path and (github.is_github(step_path) or
                                       HOSTED["on"] and step_path.startswith(("http://", "https://"))):
        step_url = step_path  # agents often pass a URL as step_path
    if step_url and github.is_github(step_url):
        data, err = github.fetch(step_url, MAX_STEP_BYTES)
        if data is None:
            return None, err
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "github.step"
            p.write_bytes(data)
            return _import_step(str(p), allow_mesh)
    if step_url:
        return _load_step_url(step_url)
    if step_base64:
        try:
            data = base64.b64decode(step_base64, validate=True)
        except (binascii.Error, ValueError):
            return None, {"error": "step_base64 is not valid base64"}
        if len(data) > MAX_STEP_BYTES:
            return None, {"error": "STEP file too large (max 3 MB)"}
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "upload.step"
            p.write_bytes(data)
            return _import_step(str(p), allow_mesh)
    if step_path and not HOSTED["on"]:
        return _import_step(step_path, allow_mesh)
    if HOSTED["on"]:
        return None, {"error": "the hosted server cannot read local paths" if step_path else "no STEP file given",
                      "fix": "send the file as step_base64 (base64 of the .step bytes, max 3 MB), or step_url for a "
                             "STEP URL this server returned or a file in a public GitHub repository"}
    return None, {"error": "no STEP file given",
                  "fix": "pass step_path (a .step file on this machine) or step_base64"}


def _load_step_url(url: str) -> tuple[cq.Shape | None, dict | None]:
    """This server's own file URLs. Anything else is refused unread (GitHub links are handled before this)."""
    fix = "use files.step from an earlier result of this server, a public GitHub file link, or send step_base64"
    if not HOSTED["on"]:
        return None, {"error": "step_url takes a public GitHub file link here; this server's own file URLs work on "
                               "the hosted server only", "fix": "pass step_path"}
    base = HOSTED["public_url"].rstrip("/") + "/files/"
    if not isinstance(url, str) or not url.startswith(base):
        return None, {"error": "step_url must be a file URL returned by this server or a public GitHub file link", "fix": fix}
    file_id, _, name = url[len(base):].partition("/")
    if not (_FILE_ID.match(file_id) and _FILE_NAME.match(name) and name.endswith(".step")):
        return None, {"error": "step_url is not a STEP file from this server", "fix": fix}
    try:
        local = _local_file(url)
    except Exception:
        local = None
    if local is None or not local.is_file():
        return None, {"error": "that file has expired or does not exist",
                      "fix": "files are kept for 24 hours by default; build the part again"}
    return _import_step(str(local))


_SPEC_TEXT = ("name", "template", "step_path", "step_base64", "step_url", "code", "process", "material",
              "material_class", "finish")


PROJECT_FORMAT = 1
PROJECT_SCHEMA = "https://raw.githubusercontent.com/FabRouter/fabrouter/main/src/fabrouter/schemas/project-v1.json"


def load_project(source: str | dict) -> tuple[dict, dict | None]:
    """Read a FabRouter project file, from its path or its contents (JSON text or an object): (project, None) or
    ({}, {error, fix}). The parts themselves are checked by plan_project like any others; this checks the file and
    makes step_path entries absolute."""
    folder = None
    if isinstance(source, dict):
        data = source
    else:
        text = source.strip()
        if HOSTED["on"] and text.startswith((HOSTED["public_url"] or "").rstrip("/") + "/files/"):
            try:
                text = _local_file(text).read_text(encoding="utf-8").strip()
            except Exception:  # noqa: BLE001 - expired, or never existed
                return {}, {"error": "that project file has expired or does not exist",
                            "fix": "pass the contents of the copy the person saved"}
        elif not text.startswith("{"):
            if HOSTED["on"]:
                return {}, {"error": "the hosted server cannot read local files",
                            "fix": "pass the file's contents as project_file instead of its path"}
            p = pathlib.Path(source).expanduser()
            folder = p.parent
            try:
                text = p.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return {}, {"error": f"could not read {source}", "fix": "check the path"}
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            return {}, {"error": f"the project file is not valid JSON (line {e.lineno}, column {e.colno}): {e.msg}",
                        "fix": "fix the JSON; the format is described in docs/project-format.md"}
    if not isinstance(data, dict) or not isinstance(data.get("parts"), list):
        return {}, {"error": "a project file is an object with a parts list",
                    "fix": "see docs/project-format.md for the format"}
    if data.get("fabrouter") != PROJECT_FORMAT:
        return {}, {"error": f"unsupported project format {data.get('fabrouter')!r}",
                    "fix": f'set "fabrouter": {PROJECT_FORMAT}, or update FabRouter to read a newer format'}
    parts = []
    for part in data["parts"]:
        if folder is not None and isinstance(part, dict) and isinstance(part.get("step_path"), str):
            sp = pathlib.Path(part["step_path"]).expanduser()
            part = {**part, "step_path": str(sp if sp.is_absolute() else folder / sp)}
        parts.append(part)
    return {**data, "parts": parts}, None


def _project_part(name: str, given: dict, shape: cq.Shape | None, out: pathlib.Path) -> dict:
    """One part for a project file: what the caller gave, with a CAD source that still works later. `shape` is the
    part as read from its STEP, before `features`: embedded when hosted, since links expire and nothing is kept."""
    part = {"name": name} | {k: v for k, v in given.items() if k in _SPEC_FIELDS and v is not None and k != "name"}
    source = part.get("step_path")
    if shape is None or (source and not HOSTED["on"]):
        if source:
            part["step_path"] = str(pathlib.Path(source).expanduser().resolve())
        return part
    for k in ("step_path", "step_url", "step_base64"):
        part.pop(k, None)
    m = getattr(shape, "_fr_mesh", None)
    step = out / f"{name}_source.{'step' if m is None else 'stl'}"
    if m is None:
        cq.exporters.export(cq.Workplane().add(shape), str(step))
    else:  # the triangles as given: a STEP of a mesh is only a bigger copy of them
        m.write_stl(str(step))
    if HOSTED["on"]:
        part["step_base64"] = base64.b64encode(step.read_bytes()).decode()
        step.unlink()
    else:
        part["step_path"] = step.name
    return part


def _save_project(out: pathlib.Path, file_id: str | None, parts: list[dict], country: str | None,
                  **more: Any) -> dict[str, str]:
    """Write the project file that brings this design back: {"project_file": path or URL}. A budget is left out, as
    the person may pass the file on to a shop."""
    if sum(len(p.get("step_base64", "")) for p in parts) > MAX_STEP_BYTES * 4 // 3:
        return {"project_note": "no project file: the STEP files are over 3 MB together, so keep the STEP files"}
    doc = {"$schema": PROJECT_SCHEMA, "fabrouter": PROJECT_FORMAT, "country": (country or "US").strip().upper()[:2],
           **{k: v for k, v in more.items() if v}, "parts": parts}
    path = out / f"{_safe_name(more.get('name') or (parts[0]['name'] if len(parts) == 1 else 'project'))}.fabrouter.json"
    path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    if not HOSTED["on"]:
        return {"project_file": str(path)}
    if HOSTED["bucket"]:
        _s3().upload_file(str(path), HOSTED["bucket"], f"{file_id}/{path.name}")
    return {"project_file": f"{HOSTED['public_url'].rstrip('/')}/files/{file_id}/{path.name}"}


# "placement" belongs to check_assembly: allowed so the same parts list works in both tools
_SPEC_FIELDS = (*_SPEC_TEXT, "spec", "quantity", "tolerance_mm", "thickness_mm", "expects_hollow", "callouts", "parameters",
                "features", "placement")


def _check_spec(spec: Any) -> tuple[dict, str | None]:
    """Normalise one plan_project part. Every field an agent sends is checked for type before it is used."""
    if not isinstance(spec, dict):
        return {}, "each part must be an object"
    unknown = sorted(str(k) for k, v in spec.items() if k not in _SPEC_FIELDS and v is not None)
    if unknown:
        return {}, (f"unknown field(s) {', '.join(k[:40] for k in unknown[:10])}; a part takes only "
                    f"{', '.join(_SPEC_FIELDS)}." + _did_you_mean(unknown, list(_SPEC_FIELDS)))
    out: dict[str, Any] = {}
    for k in _SPEC_TEXT:
        v = spec.get(k)
        if v is not None and not isinstance(v, str):
            return {}, f"{k} must be a string"
        out[k] = v or None
    q = spec.get("quantity", 1)
    if isinstance(q, bool) or not isinstance(q, (int, float)) or not math.isfinite(q) or q < 1 or q != int(q) \
            or q > 1_000_000:
        return {}, f"quantity must be a whole number from 1 to 1000000, got {q!r}"
    out["quantity"] = int(q)
    for k in ("tolerance_mm", "thickness_mm"):
        v = spec.get(k)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                              or not 0 < v <= MAX_DIM_MM):
            return {}, f"{k} must be a positive number of mm, got {v!r}"
        out[k] = v
    h = spec.get("expects_hollow", False)
    if not isinstance(h, bool):
        return {}, "expects_hollow must be true or false"
    out["expects_hollow"] = h
    from fabrouter.callouts import normalize

    out["callouts"], cerr = normalize(spec.get("callouts"))
    if cerr:
        return {}, cerr
    out["process"] = out["process"] or "auto"
    if out["process"] != "auto" and out["process"] not in checker.PROCESS_RULES:
        return {}, f"process must be 'auto' or one of {sorted(checker.PROCESS_RULES)}"
    out["parameters"] = spec.get("parameters")
    feats = spec.get("features")
    if feats is not None:
        if not isinstance(feats, list):
            return {}, "features must be a list"
        if len(feats) > features.MAX_FEATURES:
            return {}, f"features: at most {features.MAX_FEATURES} per part"
    out["features"] = feats
    out["spec"] = spec.get("spec")
    if out["spec"] is not None and not isinstance(out["spec"], dict):
        return {}, "spec must be a custom_part spec (an object with base)"
    sources = [k for k in ("template", "step_path", "step_base64", "step_url", "code", "spec") if out[k] is not None]
    if len(sources) != 1:
        return {}, "give exactly one of template, step_path, step_base64, step_url, code or spec"
    return out, None


def _quantity(q: Any) -> tuple[int, dict | None]:
    if isinstance(q, bool) or not isinstance(q, (int, float)) or not math.isfinite(q) or q != int(q) \
            or not 1 <= q <= 1_000_000:
        return 0, {"error": f"quantity must be a whole number from 1 to 1000000, got {q!r}"}
    return int(q), None


MESH_TOOLS = "plan_project, check_part, compare_processes and estimate_cost"


def _solid_from_closed_shells(shapes: list[cq.Shape]) -> cq.Shape | None:
    """A solid from a STEP that holds only surfaces, when they are watertight. CadQuery's exporters write a part
    whose last step was .shell() this way, and so do some CAD programs. None if any surface is open."""
    from OCP.BRep import BRep_Tool
    from OCP.TopoDS import TopoDS

    from fabrouter import mesh

    shells = [TopoDS.Shell_s(sh.wrapped) for s in shapes for sh in s.Shells()]
    if not shells or not all(BRep_Tool.IsClosed_s(sh) for sh in shells):
        return None
    try:
        return mesh._solid_from_shells(shells)
    except Exception:  # noqa: BLE001
        return None


def _import_step(path: str, allow_mesh: bool = False) -> tuple[cq.Shape | None, dict | None]:
    from fabrouter import mesh

    try:
        kind = mesh.sniff(path)
    except OSError:
        return None, {"error": "could not read the file", "fix": "check the path and try again"}
    if kind in ("stl", "3mf"):
        if not allow_mesh:
            return None, {"error": f"this tool needs a STEP file, not a {kind.upper()} mesh",
                          "fix": "call stl_to_step first and use the STEP it returns, or export the part as STEP; for 3D "
                                 f"printing, {MESH_TOOLS} take the mesh as it is"}
        return mesh.load(path)
    try:
        shapes = [o for o in cq.importers.importStep(path).vals() if isinstance(o, cq.Shape)]
    except Exception:
        return None, {"error": "could not read the STEP data", "fix": "export the part again as STEP (AP214/AP242)"}
    if not any(sh.Solids() for sh in shapes):
        solid = _solid_from_closed_shells(shapes)
        if solid is None:
            return None, {"error": "the STEP file contains no solid", "fix": "export the part as a solid body"}
        return solid, None
    shapes = [sh for sh in map(_without_empty_groups, shapes) if sh is not None]
    return (shapes[0] if len(shapes) == 1 else cq.Compound.makeCompound(shapes)), None


def _without_empty_groups(shape: cq.Shape) -> cq.Shape | None:
    """The shape without the empty groups some CAD exports put beside the part (Autodesk ones do): measuring a group
    whose first child is empty fails. A shape without any is returned as it is."""
    if shape.ShapeType() != "Compound":
        return shape
    children = list(shape)
    kept = [k for k in map(_without_empty_groups, children) if k is not None]
    if len(kept) == len(children) and all(a is b for a, b in zip(kept, children)):
        return shape if children else None
    return None if not kept else kept[0] if len(kept) == 1 else cq.Compound.makeCompound(kept)


def _safe_name(name: str | None) -> str:
    """A name safe to use as a file name: keep the user's own spelling and case (so a part named
    `battery_tray_4S5000` is not quietly renamed to `battery_tray_4s5000`), and only replace
    characters that are unsafe in a file name."""
    return re.sub(r"[^A-Za-z0-9_]+", "_", name or "part").strip("_")[:40] or "part"


def _out_dir(out_dir: str | None) -> tuple[pathlib.Path, str | None]:
    if HOSTED["on"]:
        _cleanup_expired(HOSTED["files_dir"])
        file_id = uuid.uuid4().hex
        out = HOSTED["files_dir"] / file_id
    else:
        file_id = None
        out = pathlib.Path(out_dir) if out_dir else pathlib.Path(tempfile.mkdtemp(prefix="part_"))
    out.mkdir(parents=True, exist_ok=True)
    return out, file_id


def _s3() -> Any:
    import boto3  # only needed when hosted with FABROUTER_FILES_BUCKET

    return boto3.client("s3")


def _publish(files: dict[str, str], file_id: str | None) -> dict[str, str]:
    if not HOSTED["on"]:
        return files
    if HOSTED["bucket"] and file_id:
        # On a server with several instances (e.g. AWS Lambda) the download may reach another instance,
        # so every file of this call is copied to the bucket too; get_file falls back to it.
        for f in (HOSTED["files_dir"] / file_id).iterdir():
            if f.is_file():
                _s3().upload_file(str(f), HOSTED["bucket"], f"{file_id}/{f.name}")
    base = HOSTED["public_url"].rstrip("/")
    return {k: f"{base}/files/{file_id}/{pathlib.Path(v).name}" for k, v in files.items()}


def _material_kind(material: str | None) -> str | None:
    from fabrouter.pricing import material_for

    if not material:
        return None
    m, guessed = material_for(material, "cnc_milling")
    return None if guessed else m.kind


def _known_min_order(process: str, country: str, currency: str) -> dict | None:
    """The highest per-order minimum any maker that reaches `country` and offers `process` states for itself,
    in the buyer's own currency (so it is only ever compared like-for-like). None if no maker says one in that
    currency -- this is sourced strictly from makers.json's own capabilities.min_order_value, never invented."""
    best = None
    for m in _makers_for(process, country):
        mov = _min_order_value_for(m.get("capabilities") or {}, process)
        if mov and mov.get("currency") == currency and (best is None or mov["amount"] > best["amount"]):
            best = dict(amount=mov["amount"], maker=m["name"])
    return best


def _price(shape: cq.Shape, process: str, quantity: int, country: str | None, material: str | None,
           report: dict | None, thickness: float | None, material_class: str | None = None) -> dict | None:
    from fabrouter.pricing import estimate

    try:
        est = estimate(shape, process, quantity, country, material, report, thickness=thickness,
                       material_class=material_class)
    except Exception:
        return None
    if report is not None and not report.get("ok", True):
        blocking = sorted({i["code"] for i in report["issues"] if i["severity"] == "error"})
        est.setdefault("warnings", []).insert(
            0, f"The part fails the {process} check ({', '.join(blocking)}); this price assumes it is fixed.")
    # The model's own order_minimum is a generic, deliberately low floor (calibrated against the cheapest real
    # instant quotes seen); some makers state a much higher one of their own (e.g. Unique3D's Rs249 fdm
    # minimum vs this model's Rs50) -- say so instead of letting a low generic number read as universal.
    known = _known_min_order(process, country or "US", est["currency"])
    if known and known["amount"] > est["order_minimum"]:
        est.setdefault("warnings", []).append(
            f"{known['maker']} alone states a {SYMBOL.get(est['currency'], est['currency'] + ' ')}"
            f"{known['amount']:,.0f} minimum order for {process}; this estimate's own floor "
            f"({SYMBOL.get(est['currency'], est['currency'] + ' ')}{est['order_minimum']:,.0f}) is a "
            "model default, not every shop's minimum.")
    return est


SYMBOL = {"USD": "$", "EUR": "€", "INR": "₹"}


def _money(cur: str, lo: float, hi: float) -> str:
    sym = SYMBOL.get(cur, cur + " ")
    return f"{sym}{lo:,.0f}-{hi:,.0f}" if lo >= 100 else f"{sym}{lo:,.2f}-{hi:,.2f}"


_MATERIAL_MM = re.compile(r"(\d+(?:\.\d+)?)\s*mm\b")


def _template_material_override(mod, merged: dict) -> tuple[str | None, str | None]:
    """If this template exposes a MATERIALS table (material_id -> name/finish, e.g. shelf_bracket, l_bracket)
    and `merged` picked a material_id, the name/finish that material_id maps to -- else (None, None).
    material_id otherwise only changes the template's geometry rule (e.g. a thinner wall floor for steel): the
    drawing/finish/price must not silently keep reading the template's default material_id=0 label."""
    mat_table = getattr(mod, "MATERIALS", None)
    if mat_table and "material_id" in merged:
        mat_row = mat_table.get(int(merged["material_id"]))
        if mat_row:
            return mat_row["name"], mat_row["finish"]
    return None, None


def _material_label(material: str, process: str, thickness: float | None) -> str:
    """A template's META material string (e.g. "Mild steel CRCA 2 mm") bakes in its DEFAULT thickness.
    When the part overrides `thickness` for a laser_cut_bend part, swap that number for the real one so
    the drawing and RFQ never state a thickness the part was not built with."""
    if process == "laser_cut_bend" and thickness is not None and _MATERIAL_MM.search(material):
        return _MATERIAL_MM.sub(f"{thickness:g} mm", material, count=1)
    return material


def _material_conflict(material: str | None, process: str) -> dict | None:
    """{error, fix} when the named material is not made by the chosen process (e.g. ABS on SLS)."""
    from fabrouter.pricing import processes_for

    if not material or material == "unspecified" or process == "auto":
        return None
    allowed = processes_for(material)
    if allowed is not None and process not in allowed:
        return {"error": f"{material} is not made by {process}",
                "fix": f"use one of {sorted(allowed)}, a different material, or process 'auto'"}
    return None


def _summary(name: str, process: str | None, report: dict | None, est: dict | None) -> str:
    """One plain sentence an agent can pass straight to the user."""
    if not process or report is None:
        return f"{name}: could not be built."
    errs = [i["code"] for i in report["issues"] if i["severity"] == "error"]
    warns = [i["code"] for i in report["issues"] if i["severity"] == "warning"]
    out = f"{name}: " + (f"blocked for {process} ({', '.join(sorted(set(errs)))})" if errs else
                         f"no problem found for {process}, but not every check finished" if "CHECK_INCOMPLETE" in warns
                         else f"ready for {process}")
    if est:
        out += (f", about {_money(est['currency'], *est['unit_price'])} each, {_money(est['currency'], *est['total'])}"
                f" for {est['quantity']} ({est['material']})")
        if est.get("lead_time_business_days"):
            out += f", {est['lead_time_business_days'][0]}-{est['lead_time_business_days'][1]} business days"
    if warns:
        out += f"; warnings: {', '.join(sorted(set(warns)))}"
    if est and est.get("warnings"):
        out += ". Note: " + est["warnings"][0].rstrip(".")
    return out + "."


# Warnings that mean "this process can make it, but not well": prefer a process without them.
CAPABILITY = {"THIN_WALL", "HOLE_NEAR_EDGE", "UNDERCUT", "INTERNAL_VOID", "SHARP_BEND", "HOLE_NEAR_BEND",
              "FEATURE_TOO_SMALL", "FIT_NOT_HELD", "THREAD_IN_PRINT", "FEATURE_TOLERANCE_TIGHT",
              "SHEET_THICK", "FEATURE_TOO_NARROW", "INTERNAL_FLAT"}  # (off-axis features on a lathe are normal: priced as a second operation)

# ...unless avoiding it costs this many times more and the warning is only a spot somewhat under the guideline (much
# thinner is an error): nobody mills a 3D-printed robot arm because one wall is 0.96 mm instead of 1.
SPOT_WARNINGS, WORTH_A_SPOT = {"THIN_WALL", "HOLE_NEAR_EDGE"}, 3


def _tolerance_gap(process: str, tolerance_mm: float | None) -> float:
    """How many times tighter than the process's typical tolerance the request is (1 = fine)."""
    typical = checker.PROCESS_RULES[process]["min_tol"]
    return typical / tolerance_mm if tolerance_mm and tolerance_mm > 0 else 1.0


def _rank_processes(shape: cq.Shape, tolerance_mm: float | None, thickness_mm: float | None,
                    material_class: str | None, quantity: int = 1, country: str | None = None,
                    material: str | None = None, callouts: list[dict] | None = None) -> dict:
    """Check every allowed process; recommend the passing one with the lowest estimated unit price."""
    from fabrouter.pricing import processes_for

    kind = material_class or _material_kind(material)
    allowed = MATERIAL_PROCESSES.get(kind or "", set(checker.PROCESS_RULES))
    allowed = allowed & (processes_for(material) or allowed)  # e.g. PA12 is never FDM
    table, late = {}, []
    for proc in PROCESS_PREFERENCE:
        if proc not in allowed:
            continue
        passed = any(t["ok"] and not t["report"]["facts"].get("not_checked") for t in table.values())
        if passed and clock.gone(0.5):
            late.append(proc)
            continue
        th = thickness_mm if proc == "laser_cut_bend" else None
        r = checker.check(shape, proc, tolerance_mm, thickness=th, callouts=callouts, material=material)
        # better left out than compared on half a check; and until it is shown to be sheet, a part is not sheet metal
        if r["facts"].get("not_checked") and (passed or (proc == "laser_cut_bend" and len(allowed) > 1)):
            late.append(proc)
            continue
        est = _price(shape, proc, quantity, country, material, r, th, material_class=kind) if r["ok"] else None
        table[proc] = dict(
            ok=r["ok"],
            errors=[i["code"] for i in r["issues"] if i["severity"] == "error"],
            warnings=[i["code"] for i in r["issues"] if i["severity"] == "warning"],
            estimate=dict(currency=est["currency"], unit_price=est["unit_price"], total=est["total"],
                          lead_time_business_days=est["lead_time_business_days"]) if est else None,
            report=r,
        )
    viable = [p for p in table if table[p]["ok"]]

    def cost(p: str) -> float:
        e = table[p]["estimate"]
        return sum(e["unit_price"]) / 2 if e else float("inf")

    def misfit(p: str) -> list[str]:
        m = set(table[p]["warnings"]) & CAPABILITY
        if _tolerance_gap(p, tolerance_mm) > 2:  # far tighter than this process holds
            m.add("TOLERANCE_TIGHT")
        return sorted(m)

    clean = min((cost(p) for p in viable if not misfit(p)), default=float("inf"))

    def far_cheaper(p: str) -> bool:
        return set(misfit(p)) <= SPOT_WARNINGS and clean < float("inf") and cost(p) * WORTH_A_SPOT <= clean

    best = min(viable, key=lambda p: (bool(misfit(p)) and not far_cheaper(p), _tolerance_gap(p, tolerance_mm) > 1, cost(p),
                                      len(table[p]["warnings"]), PROCESS_PREFERENCE.index(p)), default=None)
    why = None
    if best:
        cheaper = [p for p in viable if cost(p) < cost(best)]
        why = f"{best}: the cheapest process the part passes"
        if misfit(best) and far_cheaper(best):
            tidy = min((p for p in viable if not misfit(p)), key=cost)
            why = (f"{best}: far cheaper than {tidy}, the cheapest process without a warning, but it warns "
                   f"{misfit(best)}: thicken those spots, or pick {tidy} if they carry load")
        elif cheaper:
            why = (f"{best}: the cheapest process the part passes without capability warnings "
                   f"({', '.join(f'{p} is cheaper but warns {misfit(p)}' for p in cheaper)})")
        if not material and not material_class and best in ("fdm", "sls_mjf"):
            why += ". No material was given, so plastic printing won; give material (e.g. 'aluminium 6061') if it must be metal"
    closest = best or min(table, key=lambda p: (bool(set(table[p]["errors"]) & WRONG_PROCESS),
                                                len(table[p]["errors"]), PROCESS_PREFERENCE.index(p)),
                          default="cnc_milling")
    if not best and table:
        why = (f"no process passes yet; {closest} is the closest (fewest errors, and the part's shape suits it): "
               "fix its errors, or see table for the others")
    if late and why:
        why += f". Not compared, because this part took too long to check: {', '.join(late)}"
    return dict(recommended=best, closest=closest, why=why, table=table, not_compared=late)


def _finish(shape: cq.Shape, name: str, process: str, out: pathlib.Path, *, material: str = "unspecified",
            quantity: int = 1, tolerance_mm: float | None = None, thickness_mm: float | None = None,
            expects_hollow: bool = False, finish: str = "-", report: dict | None = None,
            callouts: list[dict] | None = None) -> tuple[dict, dict]:
    """Export STEP/STL and a PDF drawing for any shape and run the check. Returns (files, check report). A mesh
    comes back as its STL and a preview: its triangles have no holes or edges to dimension, or a STEP to give."""
    files: dict[str, str] = {}
    mesh_part = getattr(shape, "_fr_mesh", None)
    for ext in ("step", "stl") if mesh_part is None else ("stl",):
        p = out / f"{name}.{ext}"
        if not p.exists():
            if mesh_part is None:
                exporters.export(shape, str(p))
            else:
                mesh_part.write_stl(str(p))
        files[ext] = str(p)
    if report is None:
        report = checker.check(shape, process, tolerance_mm, expects_hollow, thickness_mm, callouts=callouts,
                               material=material)
    from fabrouter.dfm import mass_grams

    m = mass_grams(report["facts"].get("volume_mm3", 0), material)
    if m:
        report["facts"]["mass_g"], report["facts"]["mass_density_from"] = m
    if any(i["code"] == "NO_SOLID" for i in report["issues"]):
        return files, report  # nothing to draw or unfold; the check already says why
    pdf = out / f"{name}.pdf"
    t = (thickness_mm or report["facts"].get("sheet_thickness_mm")) if process == "laser_cut_bend" else None
    late = []  # what there was no time for
    try:
        done, s = (True, {}) if mesh_part is not None else clock.attempt(0.8, lambda: make_pdf(
            shape, str(pdf), DrawingInfo(name, material, finish, quantity, tolerance_mm, process,
                                         callouts=callouts or [], thickness_mm=t)))
        if not done:
            late.append("drawing")
        elif mesh_part is None:
            files["drawing_pdf"] = str(pdf)
            if s.get("sheet"):
                report["facts"]["sheet"] = s["sheet"]
    except Exception as e:  # one bad part must not sink a whole plan; say so instead
        report["facts"]["drawing_error"] = f"{type(e).__name__}: {e}"
    png = out / f"{name}_preview.png"
    try:
        from fabrouter.preview import write_png

        if png.exists() or clock.attempt(0.9, lambda: write_png(shape, str(png)))[0]:
            files["preview_png"] = str(png)
        else:
            late.append("picture")
    except Exception as e:  # a preview is a convenience; never fail the part for it
        report["facts"]["preview_error"] = f"{type(e).__name__}: {e}"
    if process == "laser_cut_bend":
        path = out / f"{name}_flat.dxf"

        def flat() -> str | None:
            dxf = _flat_plate_dxf(shape, path, t)
            if not dxf and t and not any(i["code"] in ("NOT_SHEET", "CLOSED_SECTION") for i in report["issues"]):
                dxf, info = _unfolded_dxf(shape, path, t)
                report["facts"]["flat_pattern"] = info
            return dxf

        done, dxf = clock.attempt(0.95, flat)
        if not done:
            late.append("flat pattern")
        elif dxf:
            files["flat_dxf"] = dxf
    if late:
        report["facts"]["not_made"] = late
    return files, report


def _unfolded_dxf(shape: cq.Shape, path: pathlib.Path, t: float) -> tuple[str | None, dict]:
    """Flat pattern of a bent sheet part (K-factor 0.44) with bend lines on their own DXF layer."""
    from fabrouter import sheet

    try:
        face, info = sheet.unfold(shape, t)
        if face is None:
            return None, {"unfolded": False, **info}
        sheet.dxf_with_bend_lines(face, info["bends"], str(path))
        return str(path), {"unfolded": True, "flat_size_mm": info["flat_size_mm"], "bends": len(info["bends"]),
                           "k_factor": info["k_factor"]}
    except Exception as e:
        return None, {"unfolded": False, "reason": f"{type(e).__name__}: {e}"}


def _flat_plate_dxf(shape: cq.Shape, path: pathlib.Path, t: float | None) -> str | None:
    """Cutting outline for a flat (unbent) plate: its largest face, laid onto XY, as DXF. Bent parts go to
    _unfolded_dxf."""
    from fabrouter.pricing import _bends

    try:
        faces = [f for f in shape.Faces() if f.geomType() == "PLANE"]
        if not faces or not t or _bends(shape, t):
            return None
        f = max(faces, key=lambda x: x.Area())
        if abs(shape.Volume() - f.Area() * t) > 0.05 * shape.Volume():  # not a constant-thickness plate
            return None
        n = f.normalAt()
        x = cq.Vector(1, 0, 0) if abs(n.x) < 0.9 else cq.Vector(0, 1, 0)
        plane = cq.Plane(f.Center(), x.cross(n).cross(n) * -1, n)
        flat = f.transformShape(plane.fG)
        exporters.export(cq.Workplane().add(flat), str(path), exporters.ExportTypes.DXF)
        return str(path)
    except Exception:
        return None


def _city_match(entry_city: str | None, query_city: str | None) -> bool:
    """Exact match on a maker's primary city (the part before any parenthetical region, e.g. "Sonipat (Delhi
    NCR)" matches "Sonipat", not "Delhi" or "Delhi NCR") so a city filter never pulls in a different city."""
    if not entry_city or not query_city:
        return False
    primary = entry_city.split("(")[0].strip().lower()
    return primary == query_city.strip().lower()


# Free-text material -> the vocabulary used by makers.json's capability fields. Ordered most- to least-specific
# (checked like fabrouter.pricing.KEYWORDS: "stainless" before "steel" so "stainless steel" is not read as steel).
_MATERIAL_KEYWORDS = [
    ("stainless", "stainless steel"), ("304", "stainless steel"), ("316", "stainless steel"),
    ("alumin", "aluminium"), ("6061", "aluminium"), ("5052", "aluminium"), ("7075", "aluminium"),
    ("titan", "titanium"),
    ("brass", "brass"),
    ("copper", "copper"),
    ("acrylic", "acrylic"), ("perspex", "acrylic"),
    ("pa12", "nylon"), ("nylon", "nylon"),
    ("petg", "petg"),
    ("pla", "pla"),
    ("abs", "abs"), ("asa", "abs"),
    ("pom", "pom"), ("delrin", "pom"), ("acetal", "pom"),
    ("peek", "peek"),
    ("steel", "mild steel"),  # after stainless, so plain "steel"/"mild steel" lands here
]


def _canon_material(material: str | None) -> str | None:
    """Map free text (as used everywhere else in FabRouter) to makers.json's material vocabulary. None for
    unrecognised text, so an unknown material never triggers a capability exclusion it did not earn."""
    if not material or material == "unspecified":
        return None
    m = f"{material.lower()} "
    for kw, key in _MATERIAL_KEYWORDS:
        if kw in m:
            return key
    return None


def _min_order_value_for(capabilities: dict, process: str) -> dict | None:
    """A maker's stated minimum order charge for this process, e.g. {"amount": 5000, "currency": "INR"}.
    capabilities["min_order_value"] is either one value for every process, or a dict keyed by process."""
    v = capabilities.get("min_order_value")
    if not v:
        return None
    return v if "amount" in v else v.get(process)


def _maker_fit(m: dict, process: str, material: str | None, thickness_mm: float | None, quantity: int,
               needs_bending: bool | None) -> tuple[bool, str | None]:
    """Whether m's OWN STATED capabilities (sourced from its notes, never invented) rule it out for this job.
    (False, None): excluded. (True, None): nothing to say. (True, note): kept despite an unstated capability —
    note says which one, so the caller can pass that on instead of silently assuming it is fine."""
    cap = m.get("capabilities") or {}
    mat = _canon_material(material)
    if mat and cap.get("materials") and mat not in cap["materials"]:
        return False, None
    if needs_bending and cap.get("bending") is False:
        return False, None
    max_t = (cap.get("max_thickness_mm") or {}).get(mat) if mat else None
    if thickness_mm and max_t is not None and thickness_mm > max_t:
        return False, None
    if needs_bending and thickness_mm and cap.get("max_bend_thickness_mm") is not None \
            and thickness_mm > cap["max_bend_thickness_mm"]:
        return False, None
    minq = cap.get("min_quantity")
    if isinstance(minq, dict):
        minq = minq.get(mat) if mat else None
    if minq and quantity and quantity < minq:
        return False, None
    if needs_bending and "bending" not in cap:
        return True, f"{m['name']}'s notes don't say whether it can bend; confirm before ordering."
    return True, None


def _filter_capability(makers: list[dict], process: str, reqs: list[dict]) -> list[dict]:
    """Keep only makers whose own stated capabilities do not rule them out for ANY of `reqs` (one dict per part
    assigned to this process, each with material, thickness_mm, quantity, needs_bending). Attaches
    capability_note (why a maker is kept despite some uncertainty) and min_order_value (from its notes, so
    callers can add it to totals) to each kept maker."""
    out = []
    for m in makers:
        notes, ok = [], True
        for req in reqs:
            fit, note = _maker_fit(m, process, req.get("material"), req.get("thickness_mm"),
                                   req.get("quantity", 1), req.get("needs_bending"))
            if not fit:
                ok = False
                break
            if note and note not in notes:
                notes.append(note)
        if not ok:
            continue
        row = dict(m)
        if notes:
            row["capability_note"] = " ".join(notes)
        mov = _min_order_value_for(m.get("capabilities") or {}, process)
        if mov:
            row["min_order_value"] = mov
        out.append(row)
    return out


def _needs_bending(shape: cq.Shape, thickness_mm: float | None) -> bool:
    """True if a laser_cut_bend part actually has a bend (vs. a flat cut), so maker filtering only demands
    bending capability when the part needs it."""
    if not thickness_mm:
        return False
    try:
        from fabrouter.pricing import _bends

        return _bends(shape, thickness_mm) > 0
    except Exception:
        return False


def _cross_border(m: dict, country: str) -> bool:
    """True only when the maker is actually known to ship in from outside the buyer's own country. A maker
    with no "country" on file is not necessarily foreign: a shop whose ships_to already names a specific,
    non-worldwide list of countries (SendCutSend, OSH Cut) is domestic to every country in that list, and a
    marketplace with no single home base (ships_to ["*"]: Xometry, Protolabs Network/Hubs, Craftcloud) routes
    to whichever partner shop is closest, often a local one, so it is not known to cross a border for any
    given buyer either. A plain `maker.country != buyer.country` treated every maker with no country field
    as foreign for every buyer (seen as US-based/worldwide shops flagged cross_border, customs warning and
    all, for a US buyer) -- missing data must not default to "yes"."""
    mc = m.get("country")
    if mc is not None:
        return mc != country
    ships = m.get("ships_to") or []
    return "*" not in ships and country not in ships


def _makers_for(process: str, country: str, city: str | None = None) -> list[dict]:
    """Makers that offer the process and reach the buyer: ship to the country, or are a local shop in it.
    Same-city shops first, then the rest of the country, THEN services that ship in from abroad (cross_border) —
    a maker based in or shipping nationwide within the buyer's own country always outranks an overseas
    marketplace, however it reaches the buyer. Each maker gets a cross_border flag."""
    city_l = (city or "").strip().lower()

    def reaches(m: dict) -> bool:
        return "*" in m["ships_to"] or country in m["ships_to"] or m.get("country") == country

    def rank(m: dict) -> tuple:
        same_city = bool(city_l) and _city_match(m.get("city"), city)
        cross_border = _cross_border(m, country)
        ships_here = country in m["ships_to"] and "*" not in m["ships_to"]  # delivers nationwide
        return (not same_city, cross_border, not ships_here, m["kind"] != "local_shop", m["name"])

    hits = sorted((dict(m) for m in MAKERS["makers"] if process in m["processes"] and reaches(m)), key=rank)
    for m in hits:
        m["cross_border"] = _cross_border(m, country)
    return hits


def _calendar_days(business_days: float) -> int:
    """A business-day span (Mon-Fri) as calendar days, counting the weekends that fall inside it -- a
    declared, generic conversion (7 calendar days per 5 business days), never a maker-stated fact."""
    return math.ceil(business_days / 5 * 7)


def _ship_category(m: dict, country: str, city: str | None) -> str:
    """Which SHIP_CALENDAR_DAYS bucket shipping from `m` to the buyer falls into."""
    if city and _city_match(m.get("city"), city):
        return "local"
    return "cross_border" if _cross_border(m, country) else "domestic"


def _maker_process_lead_days(m: dict, process: str) -> tuple[float, float] | None:
    """m's OWN stated lead time for `process`, in business days, from makers.json (never invented; derived
    only from text already in a maker's notes). capabilities["lead_time_business_days"] is either one
    {min, max} for every process, or a dict keyed by process. None when m states nothing for this process."""
    lt = (m.get("capabilities") or {}).get("lead_time_business_days")
    if isinstance(lt, dict) and "min" not in lt:
        lt = lt.get(process)
    if isinstance(lt, dict) and "min" in lt and "max" in lt:
        return float(lt["min"]), float(lt["max"])
    return None


def _deadline_fit(m: dict, process: str, part_row: dict, country: str, city: str | None,
                  available_days: float) -> dict | None:
    """Whether `m` is likely to deliver `part_row` (already built and priced by plan_project) within
    `available_days` calendar days from today. Uses m's OWN stated lead time for `process` if it has one,
    otherwise the part's own FabRouter price estimate (the same number already shown to the user, never a
    silent assumption of "fine"). None when there is nothing to go on at all. The WORST end of the lead-time
    range decides `ok`: missing a deadline is worse than one false alarm."""
    lead = _maker_process_lead_days(m, process)
    source = "maker's stated lead time"
    if lead is None:
        est = (part_row.get("estimate") or {}).get("lead_time_business_days")
        if not est:
            return None
        lead, source = (est[0], est[1]), "FabRouter's price estimate"
    calendar_days = _calendar_days(lead[1]) + SHIP_CALENDAR_DAYS[_ship_category(m, country, city)]
    return dict(ok=calendar_days <= available_days, calendar_days=calendar_days, source=source)


@server.tool(title='Build a part from CadQuery/build123d code (local only)', annotations=_hints('Build a part from CadQuery/build123d code (local only)', read_only=False, idempotent=True))
@_guided
def build_part(
    code: Annotated[str, Field(description="CadQuery, build123d or CADbuildr foundation Python code that assigns "
                                           "the finished part to a variable named result; or OpenSCAD code "
                                           "with language=\"openscad\".")],
    name: PartName = "part",
    process: ProcessAuto = "auto",
    material: Annotated[str, Field(description='Material, e.g. "aluminium 6061", "PA12 nylon", "PETG"; '
                                               '"unspecified" lets process choice decide.')] = "unspecified",
    material_class: MaterialClass = None,
    quantity: Quantity = 1,
    tolerance_mm: Tolerance = None,
    thickness_mm: Thickness = None,
    expects_hollow: ExpectsHollow = False,
    country: Country = "US",
    out_dir: OutDir = None,
    callouts: Callouts = None,
    finish: Finish = None,
    language: Annotated[str, Field(description='"python" (CadQuery, build123d, CADbuildr) or "openscad". OpenSCAD '
                                               'makes a mesh, so it is checked and priced for fdm and sls_mjf only, '
                                               'and returns an STL (no STEP or PDF drawing).')] = "python",
) -> dict:
    """LOCAL SERVER ONLY (the hosted server refuses code: there, use a template, custom_part, or send a STEP file).
    Build a custom part from your own CadQuery or build123d Python code. The script must assign the finished
    part to a variable named `result`. A CADbuildr foundation Part also works when castiron is installed
    (pip install "fabrouter[cadbuildr]"); it compiles the part offline. Runs in a separate process (120 s limit), then exports STEP, STL and a
    PDF drawing, runs the full manufacturability check with located issues, and estimates the price for `quantity`
    shipped to `country`. Threads, fits and single-feature tolerances go in callouts, e.g.
    [{"hole_dia": 2.5, "thread": "M3x0.5"}, {"hole_dia": 22, "fit": "H7"}] (model tapped holes at tap-drill size).
    process="auto" picks the cheapest process the part passes (limit with material, or
    material_class "metal" / "plastic"). language="openscad" renders OpenSCAD code with the installed OpenSCAD
    and checks the mesh for 3D printing (fdm, sls_mjf)."""
    if HOSTED["on"]:
        return {"error": "the hosted server does not run code", "fix": NO_CODE_FIX.split(": ", 1)[1]}
    if process != "auto" and process not in checker.PROCESS_RULES:
        return {"error": f"process must be 'auto' or one of {sorted(checker.PROCESS_RULES)}"}
    conflict = _material_conflict(material, process)
    if conflict:
        return conflict
    quantity, qerr = _quantity(quantity)
    if qerr:
        return qerr
    from fabrouter.callouts import normalize

    callouts, cerr = normalize(callouts)
    if cerr:
        return {"error": cerr}
    if language not in ("python", "openscad"):
        return {"error": f"unknown language {language!r}", "fix": 'use "python" or "openscad"'}
    if language == "openscad":
        return _build_scad_part(code, name, process, material, material_class, quantity, expects_hollow,
                                country, out_dir)
    from fabrouter.codebuild import build_step

    n = _safe_name(name)
    out, file_id = _out_dir(out_dir)
    err = build_step(code, out / f"{n}.step")
    if err:
        return err
    (out / f"{n}.py").write_text(code)
    shape = cq.importers.importStep(str(out / f"{n}.step")).val()
    ranking, report = None, None
    if process == "auto":
        ranking = _rank_processes(shape, tolerance_mm, thickness_mm, material_class, quantity, country,
                                  material if material != "unspecified" else None, callouts)
        process = ranking["recommended"] or ranking["closest"]
        report = ranking["table"][process]["report"] if process in ranking["table"] else None
    files, report = _finish(shape, n, process, out, material=material, quantity=quantity,
                            tolerance_mm=tolerance_mm, thickness_mm=thickness_mm,
                            expects_hollow=expects_hollow, finish=finish or "-", report=report,
                            callouts=callouts)
    files["source_py"] = str(out / f"{n}.py")
    res = dict(name=n, process=process, files=_publish(files, file_id), check=report)
    est = _price(shape, process, quantity, country, material if material != "unspecified" else None, report,
                 thickness_mm if process == "laser_cut_bend" else None, material_class=material_class)
    if est:
        res["estimate"] = est
    if ranking:
        res["process_ranking"] = {p: {k: v for k, v in r.items() if k != "report"} for p, r in ranking["table"].items()}
        res["why"] = ranking["why"]
        if ranking["recommended"] is None:
            res["warning"] = "the part fails every process checked; fix the errors listed in check.issues"
    res = {"summary": _summary(n, process, report, est), **res}
    return res


def _build_scad_part(code: str, name: str, process: str, material: str, material_class: str | None, quantity: int,
                     expects_hollow: bool, country: str, out_dir: str | None) -> dict:
    """build_part for OpenSCAD: render to STL, read it as a mesh, check and price it for 3D printing."""
    from fabrouter import mesh
    from fabrouter.codebuild import build_scad

    if process != "auto" and process not in mesh.PRINT_PROCESSES:
        return {"error": f"OpenSCAD makes a mesh, which {process} shops can't use",
                "fix": "use process fdm, sls_mjf or auto, or model the part in CadQuery/build123d for a STEP file"}
    if material_class == "metal":
        return {"error": "OpenSCAD meshes are checked for plastic 3D printing only",
                "fix": "model the part in CadQuery/build123d for metal processes, or drop material_class"}
    n = _safe_name(name)
    out, file_id = _out_dir(out_dir)
    stl = out / f"{n}.stl"
    err = build_scad(code, stl)
    if err:
        return err
    (out / f"{n}.scad").write_text(code)
    shape, err = mesh.load(str(stl))
    if err:
        return err
    mat = material if material != "unspecified" else None
    if process == "auto":
        rows = {}
        for p in mesh.PRINT_PROCESSES:
            if _material_conflict(material, p):
                continue
            rep = checker.check(shape, p, None, expects_hollow, material=material)
            rows[p] = (rep, _price(shape, p, quantity, country, mat, rep, None))
        if not rows:
            return {"error": f"{material} is not 3D printed", "fix": "choose a printing material, or leave it out"}
        mid = lambda e: sum(e["unit_price"]) / 2 if e else float("inf")  # noqa: E731
        passing = [p for p, (rep, _) in rows.items() if rep["ok"]]
        process = min(passing or rows, key=lambda p: mid(rows[p][1]))
        report, est = rows[process]
        why = (f"{process} is the cheapest printing process the part passes" if passing
               else "no printing process passes; showing the closest")
    else:
        report = checker.check(shape, process, None, expects_hollow, material=material)
        est, why = _price(shape, process, quantity, country, mat, report, None), None
    files = {"stl": str(stl), "source_scad": str(out / f"{n}.scad")}
    try:
        from fabrouter.preview import write_png

        write_png(shape, str(out / f"{n}_preview.png"))
        files["preview_png"] = str(out / f"{n}_preview.png")
    except Exception as e:  # a preview is a convenience; never fail the part for it
        report["facts"]["preview_error"] = f"{type(e).__name__}: {e}"
    res = dict(name=n, process=process, files=_publish(files, file_id), check=report,
               note="OpenSCAD makes a mesh: printing shops take the STL; there is no STEP or PDF drawing.")
    if est:
        res["estimate"] = est
    if why:
        res["why"] = why
    if report["ok"]:  # a failed check gets the usual fix-and-rerun next_step
        res["next_step"] = (f"Send the STL to a {process} service: find_makers lists them, request_quotes prepares "
                            "the messages (sends nothing). For other quantities, call estimate_cost with the STL.")
    return {"summary": _summary(n, process, report, est), **res}


CustomSpec = Annotated[dict, Field(description=(
    'The part, as plain numbers in mm (no code). {"base": {"type": "extrude", "plane": "XY"|"XZ"|"YZ", '
    '"profile": PROFILE, "height_mm": 10} or {"type": "revolve", "points": [[r, z], ...]} (about Z, r >= 0), '
    '"add": [{"face": "top", "x": 0, "y": 0, "profile": PROFILE, "height_mm": 5}] (bosses, ribs, tabs on a '
    'face, same face/x/y convention as features), "edges": [{"type": "fillet"|"chamfer", "edges": '
    '"vertical"|"top"|"bottom"|"all", "size_mm": 1}]}. PROFILE: {"shape": "rect", "w_mm", "h_mm", '
    '"corner_radius_mm"?} | {"shape": "circle", "dia_mm"} | {"shape": "slot", "length_mm", "width_mm"} | '
    '{"shape": "polygon", "points": [[x, y], ...]}. The base is centred on X/Y with its bottom at Z=0. '
    'Example L-bracket: {"base": {"type": "extrude", "plane": "XZ", "profile": {"shape": "polygon", "points": '
    '[[0,0],[60,0],[60,5],[5,5],[5,40],[0,40]]}, "height_mm": 30}}.'))]


@server.tool(title='Make a custom part without code', annotations=_hints('Make a custom part without code', read_only=False, idempotent=True))
@_guided
def custom_part(
    spec: CustomSpec,
    features: Features = None,
    name: PartName = "part",
    process: ProcessAuto = "auto",
    material: Material = None,
    material_class: MaterialClass = None,
    quantity: Quantity = 1,
    country: Country = "US",
    tolerance_mm: Tolerance = None,
    thickness_mm: Thickness = None,
    callouts: Callouts = None,
    finish: Finish = None,
    out_dir: OutDir = None,
) -> dict:
    """Make a part no template covers, without code, on the hosted server too: a base from a 2D profile (rect,
    circle, slot or polygon) extruded on a plane, or a [radius, z] outline revolved about Z; bosses added on its
    faces; fillets or chamfers on edge groups; then holes, slots and pockets with `features` (tapped holes add their
    thread callout). Exports STEP, STL and a PDF drawing (and a flat DXF for a sheet part), runs the
    manufacturability check and estimates the price. process="auto" picks the cheapest process the part passes. A
    boss, edge or feature that cannot be built is skipped and reported in errors; the rest is still made."""
    from fabrouter import custom

    if process != "auto" and process not in checker.PROCESS_RULES:
        return {"error": f"process must be 'auto' or one of {sorted(checker.PROCESS_RULES)}"}
    conflict = _material_conflict(material, process) if process != "auto" else None
    if conflict:
        return conflict
    q, qerr = _quantity(quantity)
    if qerr:
        return qerr
    from fabrouter.callouts import normalize

    co, cerr = normalize(callouts)
    if cerr:
        return {"error": cerr}
    shape, report, build_errors, fatal = custom.build(spec)
    if fatal:
        return {"error": fatal, "fix": "see the spec description: base.type extrude (plane, profile, height_mm) or "
                                       f"revolve (points [[r, z], ...]), e.g. {custom.EXAMPLE}"}
    shape, feat_applied, feat_errors, extra_callouts, ferr = _edit_features(shape, features)
    if ferr:
        return ferr
    co = co + extra_callouts
    n = _safe_name(name)
    out, file_id = _out_dir(out_dir)
    ranking, check, asked_process = None, None, process
    if process == "auto":
        ranking = _rank_processes(shape, tolerance_mm, thickness_mm, material_class, q, country, material, co)
        process = ranking["recommended"] or ranking["closest"]
        check = ranking["table"][process]["report"] if process in ranking["table"] else None
    files, check = _finish(shape, n, process, out, material=material or "unspecified", quantity=q,
                           tolerance_mm=tolerance_mm, thickness_mm=thickness_mm, finish=finish or "-",
                           report=check, callouts=co)
    res = dict(name=n, process=process, files=_publish(files, file_id), check=check, geometry=report,
               features=dict(applied=feat_applied, errors=feat_errors))
    if build_errors:
        res["errors"] = build_errors
    est = _price(shape, process, q, country, material, check, thickness_mm if process == "laser_cut_bend" else None,
                 material_class=material_class)
    if est:
        res["estimate"] = est
    if ranking:
        res["process_ranking"] = {p: {k: v for k, v in r.items() if k != "report"} for p, r in ranking["table"].items()}
        res["why"] = ranking["why"]
        if ranking["recommended"] is None:
            res["warning"] = "the part fails every process checked; fix the errors listed in check.issues"
    skipped = len(build_errors) + len(feat_errors)
    if not skipped:
        given = dict(spec=spec, quantity=q, process=asked_process, material=material, material_class=material_class,
                     tolerance_mm=tolerance_mm, thickness_mm=thickness_mm, features=features, callouts=callouts,
                     finish=finish)
        res |= _save_project(out, file_id, [_project_part(n, given, None, out)], country)
    summary = _summary(n, process, check, est)
    if skipped:
        summary += f" {skipped} step(s) could not be applied; see errors and features.errors."
    return {"summary": summary, **res}


@server.tool(title='Compare manufacturing processes for a part', annotations=_hints('Compare manufacturing processes for a part', read_only=True, idempotent=True))
@_guided
def compare_processes(
    step_path: StepPath = None,
    step_base64: StepBase64 = None,
    step_url: StepUrl = None,
    material_class: MaterialClass = None,
    material: Material = None,
    quantity: Quantity = 1,
    country: Country = "US",
    tolerance_mm: Tolerance = None,
    thickness_mm: Thickness = None,
) -> dict:
    """Use for ONE part when the process is still open: which processes can make it and which is cheapest. Once
    the process is chosen, estimate_cost prices it; for several parts use plan_project.
    Check one STEP part against every process, estimate the price of each one it passes for this quantity and
    buyer country, and recommend the cheapest. material ("aluminium 6061", "PA12") or material_class ("metal",
    "plastic") limits the choice. Shows each process's errors and warnings, so you can see what would have to
    change for the others. Prices are rough estimates, not quotes."""
    shape, err = _load_step(step_path, step_base64, step_url, allow_mesh=True)
    if err:
        return err
    q, qerr = _quantity(quantity)
    if qerr:
        return qerr
    r = _rank_processes(shape, tolerance_mm, thickness_mm, material_class, q, country, material)
    table = {p: {k: v for k, v in t.items() if k != "report"} for p, t in r["table"].items()}
    best = r["recommended"]
    return dict(recommended=best, why=r["why"], quantity=q, processes=table,
                details=r["table"][best]["report"] if best else None,
                note="Recommended = the cheapest estimated process the part passes, preferring processes without "
                     "capability warnings (tolerance, off-axis, thin wall, edge distance). Estimates are a "
                     "cost model (+-50%), not quotes; call estimate_cost for the breakdown.")


@server.tool(title='Estimate the cost of a part', annotations=_hints('Estimate the cost of a part', read_only=True, idempotent=True))
@_guided
def estimate_cost(
    process: ProcessAuto = "auto",
    step_path: StepPath = None,
    step_base64: StepBase64 = None,
    step_url: StepUrl = None,
    material: Material = None,
    quantity: Quantity = 1,
    country: Country = "US",
    tolerance_mm: Tolerance = None,
    thickness_mm: Thickness = None,
    callouts: Callouts = None,
) -> dict:
    """Use for ONE part whose process you already know (or "auto"): the price of that one choice. To weigh several
    processes for a part use compare_processes; for several parts use plan_project.
    Instant rough price range for a STEP part: per part and for the order, in the buyer's currency (USD, EUR or
    INR by country), with a cost breakdown, the drivers that make it expensive (extra setups, tight tolerance, tiny
    radii, deep holes, undercuts), typical lead time and all assumptions. process="auto" prices the cheapest
    process the part passes. A cost model, not a quote: real prices commonly differ by +-50%."""
    shape, err = _load_step(step_path, step_base64, step_url, allow_mesh=True)
    if err:
        return err
    q, qerr = _quantity(quantity)
    if qerr:
        return qerr
    from fabrouter.callouts import normalize

    co, cerr = normalize(callouts)
    if cerr:
        return {"error": cerr}
    if process == "auto":
        r = _rank_processes(shape, tolerance_mm, thickness_mm, None, q, country, material, co)
        process = r["recommended"]
        if not process:
            return {"error": "the part fails every process", "processes": {
                p: t["errors"] for p, t in r["table"].items()}, "fix": "fix the errors (see check_part)"}
        report = r["table"][process]["report"]
    elif process in checker.PROCESS_RULES:
        from fabrouter.pricing import processes_for

        allowed = processes_for(material)
        if material and allowed is not None and process not in allowed:
            return {"error": f"{material} is not made by {process}",
                    "fix": f"use one of {sorted(allowed)}, a different material, or process 'auto'"}
        report = checker.check(shape, process, tolerance_mm, thickness=thickness_mm, callouts=co, material=material)
    else:
        return {"error": f"process must be 'auto' or one of {sorted(checker.PROCESS_RULES)}"}
    th = thickness_mm if process == "laser_cut_bend" else None
    est = _price(shape, process, q, country, material, report, th)
    if est is None:
        return {"error": "could not estimate this part"}
    breaks = {}
    for n in sorted({1, 10, 50, 100, 500, q}):
        e = _price(shape, process, n, country, material, report, th) if n != q else est
        if e:
            breaks[str(n)] = e["unit_price"]
    return dict(summary=_summary("part", process, report, est), process=process, **est,
                unit_price_by_quantity=breaks)


QUOTE_INCLUDES = ("shipping", "finish", "tax", "hardware", "inspection")
Quote = Annotated[dict, Field(description='The price a shop gave you: {"total": number, "currency": "INR"|"USD"|'
                                         '"EUR", "quantity"?: int (defaults to `quantity`), "lead_time_days"?: '
                                         'int, "includes"?: ["shipping", "finish", "tax", "hardware", '
                                         '"inspection"]}. Nothing about the shop is needed or kept.')]


@server.tool(title='Check whether a shop quote is fair',
             annotations=_hints('Check whether a shop quote is fair', read_only=True, idempotent=True))
def check_quote(
    quote: Quote,
    process: ProcessAuto = "auto",
    step_path: StepPath = None,
    step_base64: StepBase64 = None,
    step_url: StepUrl = None,
    material: Material = None,
    quantity: Quantity = 1,
    country: Country = "US",
    tolerance_mm: Tolerance = None,
    thickness_mm: Thickness = None,
    callouts: Callouts = None,
) -> dict:
    """Is this quote fair? Compares a price a shop already gave the user with FabRouter's cost model for the same
    part, process, material, quantity and country, and explains the gap: whether the price is low, in range, high
    or far above, what the estimate excludes that the quote includes (shipping, finishing, tax), how much of the
    price is set-up that a larger quantity would spread, the part's own cost drivers, and questions to ask the
    shop. Advice from a model, not a verdict on the shop: real prices commonly differ by +-50%, and a shop may
    know something the model does not (material stock, tolerances on the drawing, its own queue)."""
    if not isinstance(quote, dict):
        return {"error": "quote must be an object", "fix": 'e.g. {"total": 4500, "currency": "INR", "quantity": 10}'}
    unknown = set(quote) - {"total", "currency", "quantity", "lead_time_days", "includes"}
    if unknown:
        return {"error": f"unknown quote keys {sorted(unknown)}",
                "fix": "use total, currency, quantity, lead_time_days and includes"}
    try:
        total = float(quote.get("total"))
    except (TypeError, ValueError):
        return {"error": "quote.total must be a number", "fix": "the order total the shop quoted"}
    if not 0 < total < 1e9:
        return {"error": "quote.total must be above 0"}
    q, qerr = _quantity(quote.get("quantity", quantity))
    if qerr:
        return qerr
    includes = quote.get("includes") or []
    if not isinstance(includes, list) or any(i not in QUOTE_INCLUDES for i in includes):
        return {"error": f"quote.includes must be a list of {list(QUOTE_INCLUDES)}"}
    lead = quote.get("lead_time_days")
    if lead is not None and (not isinstance(lead, (int, float)) or not 0 < lead < 1000):
        return {"error": "quote.lead_time_days must be a number of days"}
    est = estimate_cost(process=process, step_path=step_path, step_base64=step_base64, step_url=step_url,
                        material=material, quantity=q, country=country, tolerance_mm=tolerance_mm,
                        thickness_mm=thickness_mm, callouts=callouts)
    if "error" in est:
        return est
    cur = str(quote.get("currency") or est["currency"]).upper()
    if cur != est["currency"]:
        return {"error": f"the quote is in {cur} but prices for {country} are estimated in {est['currency']}",
                "fix": f"convert the quote to {est['currency']}, or set `country` to where the shop ships"}
    unit = total / q
    lo, hi = est["unit_price"]
    if unit < lo * 0.8:
        verdict, word = "low", "below the estimated range"
    elif unit <= hi:
        verdict, word = "in_range", "inside the estimated range"
    elif unit <= hi * 1.5:
        verdict, word = "high", "above the estimated range"
    else:
        verdict, word = "far_above", "far above the estimated range"
    reasons: list[str] = []
    extra = [i for i in includes if i in ("shipping", "finish", "tax", "hardware")]
    if extra:
        reasons.append(f"the quote includes {', '.join(extra)}, which the estimate excludes: compare like for like")
    bd = est.get("breakdown_mid", {})
    setup = bd.get("setup_per_order") or 0
    per_part = sum(bd.get(k) or 0 for k in ("material_per_part", "machine_per_part", "extras_per_part"))
    if setup and q < 50:
        share = setup / max(setup + q * per_part, 1e-9)
        if share > 0.3:
            reasons.append(f"set-up (programming, fixturing) is typically about {share:.0%} of an order this size, "
                           "paid once per order: a larger quantity spreads it")
    breaks = est.get("unit_price_by_quantity", {})
    better = None
    for n in ("10", "50", "100"):
        if int(n) > q and n in breaks:
            better = (int(n), breaks[n])
            break
    drivers = [d for d in est.get("cost_drivers", []) if d != "no unusual cost drivers found"]
    questions: list[str] = []
    if verdict in ("high", "far_above"):
        questions += ["What tolerance did you price? If the drawing has no tolerances, ask them to quote general "
                      "tolerances (ISO 2768-m).",
                      "Which material grade and stock size did you assume?",
                      "Does the price include finishing, inspection reports or shipping?"]
        if drivers:
            questions.append("Which features cost the most? The model flags: " + "; ".join(drivers))
        if better:
            questions.append(f"What would {better[0]} pieces cost? The model's unit price falls to about "
                             f"{better[1][0]:g}-{better[1][1]:g} {cur}.")
    elif verdict == "low":
        questions += ["Confirm the material, quantity and tolerance match your drawing.",
                      "Confirm what is excluded (finishing, shipping, tax) and the lead time."]
    lead_note = None
    if lead is not None and est.get("lead_time_business_days"):
        llo, lhi = est["lead_time_business_days"]
        if lead > lhi * 1.5:
            lead_note = f"{lead:g} days is longer than the typical {llo}-{lhi} business days; ask if faster is possible"
        elif lead < llo:
            lead_note = f"{lead:g} days is faster than the typical {llo}-{lhi} business days"
    summary = (f"{unit:g} {cur} per part is {word} ({lo:g}-{hi:g} {cur} for {q} pcs by {est['process']}). "
               + ("Ask the shop the questions below before deciding." if questions
                  else "Looks reasonable for this part."))
    return dict(summary=summary, verdict=verdict, quote_unit_price=round(unit, 2), currency=cur, quantity=q,
                estimate_unit_price=est["unit_price"], estimate_total=est["total"], process=est["process"],
                material=est.get("material"), reasons=reasons, cost_drivers=drivers,
                cost_driver_savings=est.get("cost_driver_savings", []), questions_for_the_shop=questions,
                lead_time_note=lead_note, unit_price_by_quantity=breaks,
                note="A cost model, not a verdict on the shop: real prices commonly differ by +-50%.")


DESK_URL = os.environ.get("FABROUTER_DESK_URL", "https://cs3rintzos6vmv7cwgfinfvczq0wwobw.lambda-url.ap-southeast-2.on.aws")


def _desk(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(DESK_URL.rstrip("/") + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"content-type": "application/json", "user-agent": "fabrouter"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {"error": f"order desk answered HTTP {e.code}"}
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return 0, {"error": f"could not reach the order desk ({type(e).__name__})"}


def _local_file(ref: str) -> pathlib.Path | None:
    """The local path of a file this server just wrote, from its path or (hosted) its /files/ URL."""
    if HOSTED["on"]:
        m = re.search(r"/files/([0-9a-f]{32})/([^/]+)$", ref or "")
        return HOSTED["files_dir"] / m.group(1) / m.group(2) if m else None
    return pathlib.Path(ref)


@server.tool(title='Order the parts through FabRouter',
             annotations=_hints('Order the parts through FabRouter', read_only=False, idempotent=False,
                                open_world=True))
def request_order(
    parts: Parts,
    buyer_name: Annotated[str, Field(description="The person's name, for the quotes and the invoice.")],
    buyer_email: Annotated[str, Field(description="Where the confirmation link and the quotes go. Must be the "
                                                  "person's own address: nothing is sent to a shop until they "
                                                  "click the link in it.")],
    city: Annotated[str, Field(description="Delivery city in India.")],
    pin: Annotated[str, Field(description="6-digit Indian delivery pin code.")],
    consent: Annotated[bool, Field(description="True only when the person has agreed that FabRouter sends their "
                                               "files to partner shops for quotes. Ask them; never assume it.")],
    company: Annotated[str | None, Field(description="Company name for the invoice, if any.")] = None,
    gstin: Annotated[str | None, Field(description="GSTIN for a GST invoice, if any.")] = None,
    note: Annotated[str | None, Field(description="Anything the shops should know (finish, packing, "
                                                  "deadline).")] = None,
) -> dict:
    """India only, for now. Use when the person wants FabRouter to get real quotes and handle the order for them,
    instead of contacting shops themselves (that is request_quotes). Builds and checks the parts like
    request_quotes, then sends the quote pack to the FabRouter order desk. The person gets an email with a
    confirmation link; ONLY after they click it are the files sent to partner shops. Quotes come back to their
    email, each with a link to accept and pay. Returns order_id and token: keep both for order_status.
    Ask the person for consent and their own email first; never fill in an address they did not give."""
    if consent is not True:
        return {"error": "consent is required",
                "fix": "Ask the person whether FabRouter may send their part files to partner shops for quotes; "
                       "call again with consent=true only if they say yes."}
    q = request_quotes(parts, "IN", city=city, note=note)
    if not q.get("ready"):
        return dict(q, sent=False, summary="Not sent: fix the blocking issues first (see blocking).")
    zpath = _local_file(q["files"]["rfq_zip"])
    sheet = _local_file(q["files"]["rfq_sheet"])
    if not zpath or not zpath.is_file():
        return {"error": "the quote pack could not be found; call request_order again"}
    body = dict(consent=True, buyer=dict(name=buyer_name, email=buyer_email, company=company, gstin=gstin),
                delivery=dict(city=city, pin=pin, country="IN"),
                rfq=sheet.read_text(encoding="utf-8")[:20000] if sheet and sheet.is_file() else q["summary"],
                note=note,
                parts=[dict(name=r["name"], quantity=int(r.get("quantity") or 1), process=r.get("process") or "",
                            material=r.get("material") or "") for r in q["parts"] if r.get("status") != "error"],
                pack_zip_b64=base64.b64encode(zpath.read_bytes()).decode())
    code, r = _desk("POST", "/orders", {k: v for k, v in body.items() if v is not None})
    if code != 201:
        return dict(error=r.get("error") or f"the order desk refused the order (HTTP {code})", sent=False,
                    **({"order_id": r["order_id"]} if r.get("order_id") else {}))
    return dict(sent=True, order_id=r["order_id"], token=r["token"], status=r["status"],
                estimated_cost=q.get("estimated_cost"), files=q["files"],
                summary=r.get("summary", "") + " Quotes arrive by email, usually within 2 working days.",
                next_step="Tell the person to open the email from the FabRouter order desk and click the "
                          "confirmation link. Check progress with order_status(order_id, token).")


@server.tool(title='Check an order',
             annotations=_hints('Check an order', read_only=True, idempotent=True, open_world=True))
def order_status(
    order_id: Annotated[str, Field(description="order_id from request_order.")],
    token: Annotated[str, Field(description="token from request_order.")],
) -> dict:
    """Where an order placed with request_order stands: awaiting confirmation, sent to shops, quoted (with the
    quotes), paid, or with the shop."""
    if not re.fullmatch(r"[A-Za-z0-9]{4,16}", order_id or "") or not re.fullmatch(r"[A-Za-z0-9_\-]{8,64}", token or ""):
        return {"error": "order_id or token is not in the form request_order returned"}
    code, r = _desk("GET", f"/orders/{order_id.lower()}?token={token}")
    return r if code == 200 else {"error": r.get("error") or f"order desk answered HTTP {code}"}


@server.tool(title='Render views of a part',
             annotations=_hints('Render views of a part', read_only=False, idempotent=True))
def render_views(
    step_path: StepPath = None,
    step_base64: StepBase64 = None,
    step_url: StepUrl = None,
    section_axis: Annotated[str, Field(description="Axis the cross-section is normal to: 'x', 'y' or 'z'.")] = "y",
    section_at: Annotated[float, Field(description="Where to cut, as a fraction of the part's extent along "
                                                   "section_axis (0 to 1).")] = 0.5,
    name: Annotated[str, Field(description="File name stem.")] = "part",
    out_dir: OutDir = None,
) -> dict:
    """Look at a part before trusting it: one PNG with six views in a 3 x 2 grid (`layout`: iso, front, top /
    right, iso from the back, and a cross-section with the cut face in orange). If you can see images, open
    `files.views_png` and compare it with what was asked (hole count and placement, openings, wall thickness,
    which side features are on) before checking, pricing or ordering. A wrong shape is cheapest to catch here.
    Front looks along +Y, top looks down -Z, right looks along -X."""
    from fabrouter import preview

    if section_axis not in ("x", "y", "z"):
        return {"error": "section_axis must be 'x', 'y' or 'z'"}
    if isinstance(section_at, bool) or not isinstance(section_at, (int, float)) or not 0 < section_at < 1:
        return {"error": "section_at must be a number between 0 and 1 (not 0 or 1)"}
    shape, err = _load_step(step_path, step_base64, step_url)
    if err:
        return err
    stem = re.sub(r"[^A-Za-z0-9_]+", "_", name).strip("_")[:40] or "part"
    out, file_id = _out_dir(out_dir)
    path = out / f"{stem}_views.png"
    try:
        info = preview.write_views(shape, str(path), section_axis, float(section_at))
    except Exception as e:  # noqa: BLE001
        return {"error": f"could not render this part ({type(e).__name__})"}
    bb = shape.BoundingBox()
    return dict(files=_publish({"views_png": str(path)}, file_id), **info,
                bbox_mm=[round(bb.xlen, 2), round(bb.ylen, 2), round(bb.zlen, 2)],
                summary=f"6 views of a {bb.xlen:.1f} x {bb.ylen:.1f} x {bb.zlen:.1f} mm part; section normal to "
                        f"{section_axis} at {info.get('section_at_mm', '?')} mm.")


def _version_check(shape: cq.Shape, process: str, q: int, country: str, material: str | None,
                   tolerance_mm: float | None, thickness_mm: float | None, prn: Any) -> tuple[dict, dict | None]:
    report = checker.check(shape, process, tolerance_mm, thickness=thickness_mm, material=material, printer=prn)
    th = thickness_mm if process == "laser_cut_bend" else None
    return report, _price(shape, process, q, country, material, report, th)


@server.tool(title='Compare two versions of a part',
             annotations=_hints('Compare two versions of a part', read_only=False, idempotent=True))
@_guided
def compare_versions(
    before_step_path: StepPath = None,
    after_step_path: StepPath = None,
    before_step_base64: StepBase64 = None,
    after_step_base64: StepBase64 = None,
    before_step_url: StepUrl = None,
    after_step_url: StepUrl = None,
    process: ProcessAuto = "auto",
    material: Material = None,
    quantity: Quantity = 1,
    country: Country = "US",
    tolerance_mm: Tolerance = None,
    thickness_mm: Thickness = None,
    printer: Printer = None,
    name: PartName = "part",
    out_dir: OutDir = None,
) -> dict:
    """Use after changing a part: did the change fix it? Checks and prices the old and the new version the same way
    and returns only what moved: issues `fixed`, `new` and `remaining` (with fixes), the price change, and the shape
    change (size, volume, holes added, removed or resized). `files.changes_png` shows the new version with added
    material in green and removed material in red. Send both versions: FabRouter keeps no history of designs
    (hosted: about 4 MB for the two files together).
    process="auto" picks the process for the new version and uses it for both. STL and 3MF meshes work for fdm and
    sls_mjf, without the shape change. printer (fdm): the home printer to check against."""
    from fabrouter import compare, printers

    if process != "auto" and process not in checker.PROCESS_RULES:
        return {"error": f"process must be 'auto' or one of {sorted(checker.PROCESS_RULES)}"}
    prn, perr = printers.resolve(printer)
    if perr:
        return perr
    if prn and process == "auto":
        process = "fdm"
    if prn and process != "fdm":
        return {"error": "printer only applies to process fdm",
                "fix": "Use process=\"fdm\", or leave printer out for a print service's limits."}
    q, qerr = _quantity(quantity)
    if qerr:
        return qerr
    conflict = _material_conflict(material, process)
    if conflict:
        return conflict
    shapes = []
    for which, args in (("before", (before_step_path, before_step_base64, before_step_url)),
                        ("after", (after_step_path, after_step_base64, after_step_url))):
        shape, err = _load_step(*args, allow_mesh=True)
        if err:
            return {**err, "error": f"{which}: {err['error']}"}
        shapes.append(shape)
    old, new = shapes
    is_mesh = any(getattr(s, "_fr_mesh", None) is not None for s in shapes)
    why = None
    if process == "auto":
        ranked = _rank_processes(new, tolerance_mm, thickness_mm, None, q, country, material)
        process, why = ranked["closest"], ranked["why"]

    notes: list[str] = []
    shift = [0.0, 0.0, 0.0]
    shape_diff: dict | None = None
    files: dict[str, str] = {}
    file_id = None
    stem = _safe_name(name)
    if is_mesh:
        notes.append("The shape change needs STEP for both versions; a mesh is only checked and priced.")
    else:
        out, file_id = _out_dir(out_dir)
        shape_diff, shift, png, notes = compare.describe(old, new, str(out / f"{stem}_changes.png"))
        files = {"changes_png": png} if png else {}

    opts = (process, q, country, material, tolerance_mm, thickness_mm, prn)
    (r0, p0), (r1, p1) = _version_check(old, *opts), _version_check(new, *opts)
    issues = compare.issue_changes(r0["issues"], r1["issues"], shift)

    price = None
    if p0 and p1:
        m0, m1 = _mid(p0["unit_price"]), _mid(p1["unit_price"])
        price = dict(currency=p1["currency"], quantity=q, material=p1["material"],
                     unit_price_before=p0["unit_price"], unit_price_after=p1["unit_price"],
                     change_pct=round(100 * (m1 - m0) / m0, 1) if m0 else None)
    errs = [sum(i["severity"] == "error" for i in r["issues"]) for r in (r0, r1)]
    if r1["ok"] and not r0["ok"]:
        verdict = f"now passes the {process} check"
    elif r0["ok"] and not r1["ok"]:
        verdict = f"passed the {process} check before, and now fails it"
    elif r1["ok"]:
        verdict = f"still passes the {process} check"
    else:
        verdict = f"still fails the {process} check ({errs[0]} -> {errs[1]} error{'s' if errs[1] != 1 else ''})"

    def codes(rows: list[dict]) -> str:
        return ", ".join(sorted({i["code"] for i in rows}))

    summary = f"{stem}: {verdict}"
    if shape_diff and shape_diff["identical"]:
        summary += "; the two versions have the same shape"
    for label, rows in (("fixed", issues["fixed"]), ("new", issues["new"])):
        if rows:
            summary += f"; {label}: {codes(rows)}"
    if price and price["change_pct"] is not None:
        c = price["change_pct"]
        summary += "; estimated price " + ("unchanged" if abs(c) < 0.5 else f"{'up' if c > 0 else 'down'} {abs(c):g}%")
    return dict(summary=summary + ".", ok=r1["ok"], ok_before=r0["ok"], process=process,
                **({"why": why} if why else {}), errors=dict(before=errs[0], after=errs[1]), **issues,
                price=price, shape_change=shape_diff, files=_publish(files, file_id) if files else {},
                **({"notes": notes} if notes else {}))


@server.tool(title='List the hardware a part needs',
             annotations=_hints('List the hardware a part needs', read_only=True, idempotent=True))
def list_hardware(
    process: ProcessAuto = "auto",
    step_path: StepPath = None,
    step_base64: StepBase64 = None,
    step_url: StepUrl = None,
    quantity: Quantity = 1,
    callouts: Callouts = None,
) -> dict:
    """The bought hardware a part needs, read from its own holes: socket head cap screws for its clearance holes
    (with the shortest stock length for going into a tapped part and with a nut), screws for its tapped holes
    (length as a formula, since the mating part is unknown), heat-set inserts for insert callouts, and ball
    bearings for its bearing seats. Counts are for `quantity` parts. Use it to finish a bill of materials
    after designing or checking a part; screws for a printed part's tap-drill holes come with a note to use
    inserts instead."""
    from fabrouter import hardware
    from fabrouter.callouts import normalize

    shape, err = _load_step(step_path, step_base64, step_url)
    if err:
        return err
    co, cerr = normalize(callouts)
    if cerr:
        return {"error": cerr}
    q, qerr = _quantity(quantity)
    if qerr:
        return qerr
    if process == "auto":
        r = _rank_processes(shape, None, None, None, q, "US", None, co)
        process = r["recommended"] or r["closest"]
    elif process not in checker.PROCESS_RULES:
        return {"error": f"process must be 'auto' or one of {sorted(checker.PROCESS_RULES)}"}
    b = hardware.bill(shape, process, co)
    items = hardware.scale(b["items"], q)
    n = sum(i["count"] for i in items)
    summary = (f"{n} hardware item(s) of {len(items)} kind(s) for {q} part(s)." if items
               else "No screws, inserts or bearings detected from this part's holes.")
    return dict(summary=summary, process=process, quantity=q, items=items, notes=b["notes"])


@server.tool(title='Suggest tolerances for a part',
             annotations=_hints('Suggest tolerances for a part', read_only=True, idempotent=True))
def suggest_tolerances(
    process: ProcessAuto = "auto",
    step_path: StepPath = None,
    step_base64: StepBase64 = None,
    step_url: StepUrl = None,
    material: Material = None,
    quantity: Quantity = 1,
    country: Country = "US",
    tolerance_mm: Tolerance = None,
    callouts: Callouts = None,
) -> dict:
    """Which features of a part need a tight tolerance, and which a general one covers. Gives the general
    tolerance for the title block (ISO 2768 class by process), classifies every hole size (tapped thread,
    screw clearance, likely bearing seat, or a question when a shaft or dowel might go there), returns
    `callouts_to_add` ready to pass as `callouts` to the drawing and price tools, and, when `tolerance_mm` is a
    blanket value, says whether it is tighter than the part needs and what it adds to the estimated price.
    Tight tolerances on everything are a common reason quotes come back expensive. Advice only: nothing is
    changed, and unclear holes come back as `questions` rather than guesses."""
    from fabrouter import tolerances
    from fabrouter.callouts import normalize

    shape, err = _load_step(step_path, step_base64, step_url)
    if err:
        return err
    co, cerr = normalize(callouts)
    if cerr:
        return {"error": cerr}
    q, qerr = _quantity(quantity)
    if qerr:
        return qerr
    if process == "auto":
        r = _rank_processes(shape, None, None, None, q, country, material, co)
        process = r["recommended"] or r["closest"]
    elif process not in checker.PROCESS_RULES:
        return {"error": f"process must be 'auto' or one of {sorted(checker.PROCESS_RULES)}"}
    advice = tolerances.advise(shape, process, tolerance_mm, co)
    if tolerance_mm is not None and advice["blanket_tolerance"]:
        tight = _price(shape, process, q, country, material,
                       checker.check(shape, process, tolerance_mm, callouts=co, material=material), None)
        general = advice["general_tolerance"]["at_largest_size"]["plus_minus_mm"]
        loose = _price(shape, process, q, country, material,
                       checker.check(shape, process, general, callouts=co + advice["callouts_to_add"],
                                     material=material), None)
        if tight and loose:
            t_mid = (tight["total"][0] + tight["total"][1]) / 2
            l_mid = (loose["total"][0] + loose["total"][1]) / 2
            if t_mid > 0:
                advice["blanket_tolerance"]["price_effect"] = dict(
                    with_blanket_total=tight["total"], with_suggested_total=loose["total"],
                    currency=tight["currency"], saving_pct=round(100 * (t_mid - l_mid) / t_mid))
    tight_n = advice["tight_features"]
    summary = (f"{advice['general_tolerance']['standard']} for {process}; "
               f"{len(advice['holes'])} hole size(s) checked, {len(advice['callouts_to_add'])} callout(s) to add"
               + (f", {tight_n} needing a fit" if tight_n else "")
               + (f", {len(advice['questions'])} question(s) for the designer" if advice["questions"] else "")
               + ".")
    eff = (advice.get("blanket_tolerance") or {}).get("price_effect")
    if eff and eff["saving_pct"] > 0:
        summary += f" Dropping the blanket tolerance saves about {eff['saving_pct']}% on this estimate."
    return dict(summary=summary, process=process, **advice)


@server.tool(title='Split an assembly into parts',
             annotations=_hints('Split an assembly into parts', read_only=False, idempotent=True))
def split_assembly(
    step_path: StepPath = None,
    step_base64: StepBase64 = None,
    step_url: StepUrl = None,
    out_dir: OutDir = None,
) -> dict:
    """Use when a STEP holds a whole design (an assembly or several bodies), which the single-part tools refuse
    with SOLID_COUNT. Writes one STEP per distinct part, merges identical copies into a quantity (same volume,
    area and faces, in any position), keeps the part names from the STEP's assembly labels, and returns
    `plan_project_parts`: pass it straight to plan_project to check, draw and price every part in one call.
    Standard hardware in the assembly (screws, bearings, motors) comes back as parts too: drop those before
    planning, since they are bought, not made. Parts named like hardware (screw, nut, bearing, motor, PCB, ...)
    are marked `bought` and listed in `bought_parts` instead; check that list, since names can mislead."""
    from fabrouter import split

    link = step_url or step_path
    if github.is_github(link):  # the file as it is, so the assembly's part names survive
        data, err = github.fetch(str(link), MAX_STEP_BYTES)
        if data is None:
            return err or {"error": "could not read that file"}
        src = str(pathlib.Path(tempfile.mkdtemp()) / "assembly.step")
        pathlib.Path(src).write_bytes(data)
    elif step_url or (HOSTED["on"] and step_path and step_path.startswith(("http://", "https://"))):
        shape, err = _load_step(step_path, step_base64, step_url)
        if err:
            return err
        src_dir = tempfile.mkdtemp()
        src = str(pathlib.Path(src_dir) / "assembly.step")
        exporters.export(shape, src)
    elif step_base64:
        try:
            data = base64.b64decode(step_base64, validate=True)
        except (binascii.Error, ValueError):
            return {"error": "step_base64 is not valid base64"}
        if len(data) > MAX_STEP_BYTES:
            return {"error": "STEP file too large (max 3 MB)"}
        src_dir = tempfile.mkdtemp()
        src = str(pathlib.Path(src_dir) / "assembly.step")
        pathlib.Path(src).write_bytes(data)
    elif step_path and not HOSTED["on"]:
        if not pathlib.Path(step_path).is_file():
            return {"error": f"no such file: {step_path}"}
        src = step_path
    else:
        return _load_step(step_path, step_base64, step_url)[1] or {"error": "no STEP file given"}
    out, file_id = _out_dir(out_dir)
    try:
        r = split.split(src, out)
    except Exception as e:
        return {"error": f"could not read this STEP ({type(e).__name__})",
                "fix": "export it again from your CAD tool as STEP AP214 or AP242"}
    if "error" in r:
        return r
    urls = _publish({p["name"]: p["step"] for p in r["parts"]}, file_id)
    key = "step_url" if HOSTED["on"] else "step_path"
    for p in r["parts"]:
        p["step"] = urls[p["name"]]
    plan = [{"name": p["name"], "quantity": p["quantity"], key: p["step"]} for p in r["parts"] if not p["bought"]]
    bought = [dict(name=p["name"], quantity=p["quantity"]) for p in r["parts"] if p["bought"]]
    summary = (f"{r['solids']} solid(s) -> {len(r['parts'])} distinct part(s)"
               + (f", {len(bought)} of them bought hardware by name (left out of plan_project_parts)" if bought
                  else "")
               + ". Pass plan_project_parts to plan_project (multiply each quantity by the number of assemblies "
               "you are building).")
    return dict(summary=summary, parts=r["parts"], plan_project_parts=plan, bought_parts=bought)


@server.tool(title='Turn an STL into a STEP file', annotations=_hints('Turn an STL into a STEP file', read_only=False, idempotent=True))
@_guided
def stl_to_step(
    stl_path: Annotated[str | None, Field(description="Path to an STL or 3MF file on this machine (local server "
                                                      "only). Give this, stl_base64 or stl_url.")] = None,
    stl_base64: Annotated[str | None, Field(description="The STL or 3MF file's bytes, base64-encoded (max 3 MB).")] = None,
    stl_url: Annotated[str | None, Field(description="A link to an STL or 3MF file in a public GitHub repository "
                                                     "(github.com/owner/repo/blob/branch/part.stl, max 3 MB).")] = None,
    units: Annotated[str, Field(description="Units the mesh was saved in: mm (default), cm, m or inch. An STL file "
                                            "does not say.")] = "mm",
    name: PartName = "part",
    out_dir: OutDir = None,
) -> dict:
    """Use when the user only has a mesh (STL or 3MF) and needs CAD: to edit it, to machine it, or to get a drawing.
    Rebuilds a STEP solid with real flat faces, cylinders, cones and fillets instead of thousands of triangles, reads
    it back and measures it against the mesh; a result that does not match is refused, never handed over. Works best
    on meshes exported from CAD; scans and sculpted shapes usually can't be converted. Simple parts take seconds,
    free-form ones a minute or more. Not needed for 3D printing: check_part and plan_project take the STL as it is."""
    from fabrouter import stl_step

    n = _safe_name(name)
    with tempfile.TemporaryDirectory(prefix="fabrouter_stl_in_") as td:
        src = pathlib.Path(td) / "in.stl"
        if stl_url or (stl_path and github.is_github(stl_path)):
            link = str(stl_url or stl_path)
            if not github.is_github(link):
                return {"error": "stl_url must link to a file in a public GitHub repository",
                        "fix": "send the file itself as stl_base64 (max 3 MB)"}
            data, err = github.fetch(link, MAX_STEP_BYTES)
            if data is None:
                return err or {"error": "could not read that file"}
            src.write_bytes(data)
        elif stl_base64:
            try:
                data = base64.b64decode(stl_base64, validate=True)
            except (binascii.Error, ValueError):
                return {"error": "stl_base64 is not valid base64"}
            if len(data) > MAX_STEP_BYTES:
                return {"error": "STL file too large (max 3 MB)",
                        "fix": "run it on your own computer: pip install fabrouter, then `fabrouter stl-to-step part.stl`"}
            src.write_bytes(data)
        elif stl_path and not HOSTED["on"]:
            src = pathlib.Path(stl_path).expanduser()
            if not src.is_file():
                return {"error": f"no such file: {stl_path}"}
        else:
            return {"error": "the hosted server cannot read local paths" if stl_path else "no STL file given",
                    "fix": "send the file as stl_base64 (base64 of the .stl bytes, max 3 MB), or stl_url for a file in a "
                           "public GitHub repository"}
        shape, r = stl_step.convert(str(src), units, stl_step.HOSTED_SECONDS if HOSTED["on"] else stl_step.LOCAL_SECONDS)
    if shape is None:
        return r
    out, file_id = _out_dir(out_dir)
    step = out / f"{n}.step"
    exporters.export(cq.Workplane(obj=shape), str(step))
    r["summary"] = stl_step.summary(r)
    r["files"] = _publish({"step": str(step)}, file_id)
    notes = ["Rebuilt from the mesh, so it has the mesh's shape but not the original's sketches, threads or tolerances."]
    if r.get("maybe_round"):
        notes.append(f"{r['maybe_round']} narrow flat faces sit evenly round an axis: the mesh may have flattened what was "
                     "round. Compare them with the original part.")
    if r["bodies"] > 1:
        notes.append(f"The mesh holds {r['bodies']} separate bodies: split_assembly writes one STEP for each.")
    r["notes"] = notes
    return r


@server.tool(title='Make a PDF shop drawing', annotations=_hints('Make a PDF shop drawing', read_only=False, idempotent=True))
@_guided
def make_drawing(
    step_path: StepPath = None,
    step_base64: StepBase64 = None,
    step_url: StepUrl = None,
    name: PartName = "part",
    material: Annotated[str, Field(description='Material for the title block, e.g. "Al 6061-T6".')] = "unspecified",
    process: Annotated[str, Field(description='Process for the title block, e.g. cnc_milling; "-" to leave '
                                              "blank.")] = "-",
    quantity: Annotated[int, Field(description="Quantity for the title block.")] = 1,
    tolerance_mm: Annotated[float | None, Field(description="General tolerance in mm for the drawing notes, e.g. "
                                                            "0.1 for ±0.1 mm.")] = None,
    finish: Annotated[str, Field(description='Surface finish for the title block, e.g. "anodised black"; "-" '
                                             "to leave blank.")] = "-",
    out_dir: OutDir = None,
    callouts: Callouts = None,
    thickness_mm: Thickness = None,
) -> dict:
    """Make a dimensioned A3 PDF shop drawing for any STEP part: third-angle views, isometric, overall
    dimensions, hole table (THRU/blind depth, thread/fit SPEC), notes and title block. callouts: threads, fits and single-feature tolerances, e.g. [{"hole_dia": 2.5, "thread": "M3x0.5"}, {"hole_dia": 22, "fit": "H7"}, {"feature": "pocket depth 1.0", "tolerance_mm": 0.05}]; model tapped holes at tap-drill size."""
    from fabrouter.callouts import normalize

    co, cerr = normalize(callouts)
    if cerr:
        return {"error": cerr}
    shape, err = _load_step(step_path, step_base64, step_url)
    if err:
        return err
    n = _safe_name(name)
    out, file_id = _out_dir(out_dir)
    pdf = out / f"{n}.pdf"
    t = None
    if process == "laser_cut_bend":  # sheet thickness and bends go on the drawing; measure it if not given
        t = thickness_mm or checker.check(shape, process).get("facts", {}).get("sheet_thickness_mm")
    s = make_pdf(shape, str(pdf), DrawingInfo(n, material, finish, quantity, tolerance_mm, process, callouts=co,
                                              thickness_mm=t))
    res = dict(files=_publish({"drawing_pdf": str(pdf)}, file_id), sheets=s["sheets"], holes=s["holes"],
               scale=s["scale"], overall_mm=s["overall_mm"])
    if s.get("sheet"):
        res["sheet"] = s["sheet"]
    return res


def _mid(pair: list | tuple) -> float:
    return (pair[0] + pair[1]) / 2


def _process_switch_suggestion(ctx: dict, cur_process: str, cur_mid: float, country: str) -> dict | None:
    """The cheapest OTHER process this part's own check passes, re-priced at its own quantity (the same
    compare_processes-style ranking used elsewhere) -- never a process whose check it fails."""
    table = _rank_processes(ctx["shape"], ctx["tolerance_mm"], ctx["thickness_mm"], ctx["material_class"],
                            ctx["quantity"], country, ctx["material"], ctx["callouts"])["table"]
    best = None
    for p, t in table.items():
        if p == cur_process or not t["ok"] or not t["estimate"]:
            continue
        save = cur_mid - _mid(t["estimate"]["total"])
        if save > 0 and (best is None or save > best["est_savings_if_changed"]):
            best = dict(driver=f"switch process from {cur_process} to {p} (passes {p}'s check at this quantity)",
                        est_savings_if_changed=round(save, 2))
    return best


def _material_switch_suggestion(ctx: dict, cur_process: str, cur_material: str | None, cur_mid: float,
                                country: str) -> dict | None:
    """The cheapest OTHER material of the same class (metal/plastic) this part's own check still passes with,
    re-priced -- never a material the process can't use, and never a different class."""
    from fabrouter.pricing import MATERIALS, material_for, processes_for

    cur_mat, _guessed = material_for(cur_material, cur_process, ctx["material_class"])
    th_arg = ctx["thickness_mm"] if cur_process == "laser_cut_bend" else None
    candidates = sorted(
        (m for m in MATERIALS.values() if m.kind == cur_mat.kind and m.name != cur_mat.name
         and (processes_for(m.name) is None or cur_process in processes_for(m.name))
         and sum(m.usd_per_kg) < sum(cur_mat.usd_per_kg)),
        key=lambda m: sum(m.usd_per_kg),
    )[:4]  # cheapest few only -- each needs a fresh check + price
    for m in candidates:
        rep = checker.check(ctx["shape"], cur_process, ctx["tolerance_mm"], ctx["expects_hollow"], th_arg,
                            callouts=ctx["callouts"], material=m.name)
        if not rep["ok"]:
            continue
        est = _price(ctx["shape"], cur_process, ctx["quantity"], country, m.name, rep, th_arg,
                     material_class=ctx["material_class"])
        if not est:
            continue
        save = cur_mid - _mid(est["total"])
        if save > 0:  # candidates sorted cheapest-first: the first passing, saving one is the best found
            return dict(driver=f"switch material from {cur_mat.name} to {m.name} (same class, passes the "
                               f"{cur_process} check)", est_savings_if_changed=round(save, 2))
    return None


def _dominant_parts(priced: list[dict], mid_total: float) -> list[dict]:
    """The part(s) that make up the order: the smallest prefix of parts, highest cost first, whose combined
    share reaches half the order -- so "which part is actually driving this price" is explicit instead of
    left for the caller to add up `parts[*].estimate.total` themselves."""
    if mid_total <= 0:
        return []
    rows = sorted(((r["name"], _mid(r["estimate"]["total"])) for r in priced), key=lambda t: -t[1])
    out, cum = [], 0.0
    for name, m in rows:
        out.append(dict(part=name, mid_total=round(m, 2), share_pct=round(100 * m / mid_total, 1)))
        cum += m / mid_total
        if cum >= 0.5:
            break
    return out[:3]


def _budget_change_candidates(priced: list[dict], part_ctx: dict[str, dict], country: str
                              ) -> tuple[list[dict], dict[str, float]]:
    """Every concrete change found for each priced part (its own flagged cost drivers, a cheaper process it
    still passes, a cheaper same-class material it still passes), each tagged with the part and its own
    estimated saving -- plus, per part, the single BEST of those (changes to the SAME part are not reliably
    additive, so only one per part counts towards a summed, non-conflicting total)."""
    candidates: list[dict] = []
    best_per_part: dict[str, float] = {}
    for r in priced:
        est = r["estimate"]
        cur_mid = _mid(est["total"])
        part_cands = [dict(part=r["name"], driver=s["driver"], est_savings_if_changed=s["est_savings_if_changed"])
                     for s in est.get("cost_driver_savings", [])]
        ctx = part_ctx.get(r["name"])
        if ctx:
            ps = _process_switch_suggestion(ctx, r["process"], cur_mid, country)
            if ps:
                part_cands.append(dict(part=r["name"], **ps))
            ms = _material_switch_suggestion(ctx, r["process"], ctx["material"], cur_mid, country)
            if ms:
                part_cands.append(dict(part=r["name"], **ms))
        if part_cands:
            best_per_part[r["name"]] = max(d["est_savings_if_changed"] for d in part_cands)
        candidates.extend(part_cands)
    candidates.sort(key=lambda d: -d["est_savings_if_changed"])
    return candidates, best_per_part


@server.tool(title='Plan a multi-part build', annotations=_hints('Plan a multi-part build', read_only=False, idempotent=True))
@_guided
def plan_project(
    parts: Parts | None = None,
    country: Annotated[str | None, Field(description="Buyer's country as an ISO 3166 code, e.g. US, IN, DE. Sets "
                                                     "the currency and which makers ship there. Required unless "
                                                     "project_file gives it.")] = None,
    material_class: Annotated[str | None, Field(description='"metal" or "plastic" for every part that does not '
                                                            "set its own process or material.")] = None,
    out_dir: OutDir = None,
    city: City = None,
    budget: Annotated[dict | None, Field(description='Optional: {"amount": number, "currency": "INR"} to check '
                                                     "the order against. Stays private to this result -- never "
                                                     "sent to a maker or put on the RFQ (use request_quotes's "
                                                     "`note` for maker-facing text).")] = None,
    project_file: Annotated[str | dict | None, Field(description=(
        "A FabRouter project file (JSON, format version 1: fabrouter, country, parts, ...) to plan instead of "
        "passing parts: its contents, or its path (local server only). Every design comes back with one, so use "
        "this when the person returns with a saved .fabrouter.json. Arguments you pass override the file."))] = None,
) -> dict:
    """Use for TWO OR MORE parts (or one part from start to finish): build, check, price and find makers for the
    whole order in one call. It sends nothing and builds no quote pack; when the plan has no blockers, call
    request_quotes with the same parts to get the quote pack.
    Plan a multi-part build in one call. Each part is a dict with a name, quantity and ONE source:
    template (+ parameters), spec (a custom_part spec), step_path, step_base64, step_url, or code
    (CadQuery/build123d setting `result`, local only). An STL or 3MF works as a step source too: checked and
    priced for 3D printing, without a STEP or drawing.
    Optional per part: process (default: auto), material, material_class, tolerance_mm, thickness_mm.
    For every part: builds it, picks or checks the process, exports STEP/STL/PDF, and lists located issues.
    For the whole order: which parts block it, a rough price per part and in total (estimated_cost, in the
    buyer's currency), and makers that ship to `country` and can make every part (one_stop_makers) or each
    process (makers_by_process), already dropped when their own notes rule them out (wrong material, sheet too
    thick, no bending, quantity below their minimum). makers_detail has, per maker name, cross_border,
    capability_note (why it is kept despite some uncertainty) and min_order_value.
    Pass `budget` to also get an over/under check: `dominant_parts` (what is actually driving the price),
    `top_cost_drivers_to_change` (each change's own re-priced saving -- a flagged design driver, a cheaper
    process the part still passes, or a cheaper same-class material it still passes), and, if over budget,
    whether those changes (summed one per part) can close the gap or the best achievable total if not.
    A project file (`project_file`) holds the same parts, country, city, material_class and budget, so a build
    can be kept with its design and planned again; its step_path entries are relative to the file. The result's
    own project_file is this build saved for another day.
    Records one anonymous demand line per part."""
    proj: dict[str, Any] = {}
    if project_file is not None:
        proj, perr = load_project(project_file)
        if perr:
            return perr
        parts = parts if parts is not None else proj["parts"]
        country = country or proj.get("country")
        city = city if city is not None else proj.get("city")
        material_class = material_class or proj.get("material_class")
        budget = budget if budget is not None else proj.get("budget")
    if country is None:
        return {"error": "country is required", "fix": "pass country (e.g. IN or US), or set it in the project file"}
    if not isinstance(parts, list) or not parts:
        return {"error": "parts must be a non-empty list of part objects"}
    if budget is not None and (not isinstance(budget, dict) or not isinstance(budget.get("amount"), (int, float))
                               or isinstance(budget.get("amount"), bool) or budget["amount"] <= 0
                               or not isinstance(budget.get("currency"), str)):
        return {"error": 'budget must be {"amount": positive number, "currency": "INR"}'}
    if not isinstance(country, str) or not re.fullmatch(r"\s*[A-Za-z]{2}\s*", country):
        return {"error": "country must be a 2-letter ISO code such as IN or US"}
    if city is not None and (not isinstance(city, str) or len(city) > 40):
        return {"error": "city must be text of at most 40 characters"}
    if len(parts) > MAX_PROJECT_PARTS:
        return {"error": f"at most {MAX_PROJECT_PARTS} parts per call"}
    c = country.strip().upper()[:2]
    out, file_id = _out_dir(out_dir)
    from fabrouter import custom
    from fabrouter.codebuild import build_step

    results, used, to_save = [], set(), []
    mfg_reqs: dict[str, list[dict]] = {}
    hw_total: dict[tuple, dict] = {}
    part_ctx: dict[str, dict] = {}  # per-part shape + pricing inputs, kept only to re-price budget-loop suggestions
    for i, spec in enumerate(clock.each(parts)):
        raw_name = spec.get("name") if isinstance(spec, dict) else None
        n = _safe_name(raw_name if isinstance(raw_name, str) else f"part_{i + 1}")
        base, k = n, 2
        while n in used:
            n, k = f"{base[:36]}_{k}", k + 1
        used.add(n)
        given, from_step = spec, None
        spec, serr = _check_spec(spec)
        if serr:
            results.append(dict(name=n, quantity=1, status="error", error=serr))
            continue
        qty = spec["quantity"]
        if i and clock.left() == 0:
            results.append(dict(name=n, quantity=qty, status="error", error=OUT_OF_TIME))
            continue
        proc = spec["process"]
        tol, th = spec["tolerance_mm"], spec["thickness_mm"]
        mclass = spec["material_class"] or material_class
        material = spec["material"] or "unspecified"
        finish = spec["finish"] or "-"
        hollow = spec["expects_hollow"]
        row: dict[str, Any] = dict(name=n, quantity=qty)
        try:
            if spec.get("template"):
                mod = TEMPLATES.get(spec["template"])
                if not mod:
                    raise ValueError(f"unknown template {spec['template']!r}; choose one of {sorted(TEMPLATES)}")
                params, perr = _check_params(mod, spec.get("parameters"))
                if perr:
                    raise ValueError(f"{spec['template']}: {perr}")
                shape, perr = _make_template(mod, params)
                if perr:
                    raise ValueError(f"{spec['template']}: {perr}")
                M = dict(mod.META)  # copy: material_id below may override it, must not mutate the template
                merged_params = {**mod.DEFAULTS, **params}
                mat_name, mat_finish = _template_material_override(mod, merged_params)
                if mat_name:
                    M["material"], M["finish"] = mat_name, mat_finish
                proc = spec["process"] if spec["process"] != "auto" else M["process"]
                tol = tol if tol is not None else M.get("tolerance_mm")
                th = th if th is not None else merged_params.get("thickness")
                # the template's META material string bakes in a default thickness (e.g. "Mild steel
                # CRCA 2 mm"); relabel it when the part overrides thickness
                material = spec["material"] or _material_label(M["material"], proc, th)
                finish = spec["finish"] or M.get("finish") or "-"
                hollow = hollow or bool(M.get("hollow"))
                row["template"] = spec["template"]
            elif spec.get("code"):
                if HOSTED["on"]:
                    raise ValueError(NO_CODE_FIX)
                err = build_step(spec["code"], out / f"{n}.step")
                if err:
                    raise ValueError(f"{err['error']}: {err.get('detail', '')[-400:]}")
                (out / f"{n}.py").write_text(spec["code"])
                shape = cq.importers.importStep(str(out / f"{n}.step")).val()
            elif spec.get("spec") is not None:
                shape, _, skipped_steps, fatal = custom.build(spec["spec"])
                if fatal:
                    raise ValueError(fatal)
                if skipped_steps:  # a part missing a boss must not be priced as if it were whole
                    raise ValueError("spec step(s) could not be built: " + "; ".join(
                        f"{e['where']}: {e['reason']}" for e in skipped_steps[:5]))
            else:
                shape, err = _load_step(spec.get("step_path"), spec.get("step_base64"), spec.get("step_url"),
                                        allow_mesh=True)
                if err:
                    raise ValueError(f"{err['error']}; {err['fix']}" if err.get("fix") else err["error"])
                if getattr(shape, "_fr_mesh", None) is not None and spec.get("features"):
                    raise ValueError("features need exact geometry, and this is a mesh; export the part as STEP")
                from_step = shape
            conflict = _material_conflict(spec["material"], proc)
            if conflict:
                raise ValueError(f"{conflict['error']}: {conflict['fix']}")
        except (ValueError, TypeError) as e:
            row.update(status="error", error=str(e))
            results.append(row)
            continue
        to_save.append(_project_part(n, given, from_step, out))
        feat_applied, feat_errors = [], []
        if spec.get("features"):
            shape, feat_applied, feat_errors, extra_callouts = features.edit(shape, spec["features"])
            if extra_callouts:
                spec["callouts"] = spec["callouts"] + extra_callouts
        if feat_applied or feat_errors:
            row["features"] = dict(applied=feat_applied, errors=feat_errors)
        report = None
        if proc == "auto":
            rk = _rank_processes(shape, tol, th, mclass, qty, c, material if material != "unspecified" else None,
                                 spec["callouts"])
            proc = rk["recommended"] or rk["closest"]
            report = rk["table"][proc]["report"]
            row["process_ranking"] = {p: dict(ok=t["ok"], errors=t["errors"]) for p, t in rk["table"].items()}
        elif proc not in checker.PROCESS_RULES:
            row.update(status="error", error=f"unknown process {proc!r}")
            results.append(row)
            continue
        files, report = _finish(shape, n, proc, out, material=material, quantity=qty, tolerance_mm=tol,
                                thickness_mm=th, expects_hollow=hollow, finish=finish, report=report,
                                callouts=spec["callouts"])
        bb = report["facts"].get("bbox_mm")
        _demand_log(dict(process=proc, country=c, quantity=qty, material=material, bbox_mm=bb,
                         template=spec.get("template")))
        th_sheet = th or report["facts"].get("sheet_thickness_mm") if proc == "laser_cut_bend" else None
        mfg_reqs.setdefault(proc, []).append(dict(
            material=material if material != "unspecified" else None,
            thickness_mm=th_sheet,
            quantity=qty,
            needs_bending=proc == "laser_cut_bend" and (clock.attempt(0.95, lambda: _needs_bending(shape, th_sheet))[1]
                                                        or False),
        ))
        row.update(status="ok" if report["ok"] else "blocked", process=proc, material=material,
                   finish=finish, files=_publish(files, file_id), check=report)
        late = report["facts"].pop("not_made", [])
        try:
            from fabrouter import hardware

            done, bill = clock.attempt(1.05, lambda: hardware.bill(shape, proc, spec["callouts"]))
            if not done:
                late.append("hardware list")
            for it in hardware.scale(bill["items"], qty) if done else []:
                k = (it["item"], it["size"], it.get("length_mm"))
                agg = hw_total.setdefault(k, {kk: v for kk, v in it.items() if kk not in ("count", "per_part")}
                                          | dict(count=0, used_by=[]))
                agg["count"] += it["count"]
                agg["used_by"].append(n)
        except Exception:
            pass
        # quick, and worth more than the drawing before it: it may run a little over
        done, est = clock.attempt(1.1, lambda: _price(
            shape, proc, qty, c, material if material != "unspecified" else None, report,
            th if proc == "laser_cut_bend" else None, material_class=mclass))
        if not done:
            late.append("price")
        if late:
            row["not_made"] = late
            row["not_made_note"] = f"No time left on this server for: {', '.join(late)}. The rest of the answer stands."
        if est:
            row["estimate"] = est
            if est.get("material_source") != "given":  # e.g. "unspecified" priced as an assumed default
                row["material"] = f"{est['material']} (assumed)"
            mat_arg = material if material != "unspecified" else None
            th_arg = th if proc == "laser_cut_bend" else None
            breaks = {}
            for bq in sorted({1, 10, qty}):
                e = est if bq == qty else clock.attempt(1.1, lambda: _price(
                    shape, proc, bq, c, mat_arg, report, th_arg, material_class=mclass))[1]
                if e:
                    breaks[str(bq)] = e["unit_price"]
            est["unit_price_by_quantity"] = breaks
            if budget is not None:
                part_ctx[n] = dict(shape=shape, process=proc, material=mat_arg, material_class=mclass,
                                   tolerance_mm=tol, thickness_mm=th, expects_hollow=hollow,
                                   callouts=spec["callouts"], quantity=qty)
        results.append(row)

    for r in results:  # same keys on every row, so agent code never hits a missing key
        for k in ("process", "material", "finish", "estimate", "check"):
            r.setdefault(k, None)
        r.setdefault("files", {})
        r["summary"] = _summary(r["name"], r["process"], r["check"], r["estimate"]) if r["status"] != "error" \
            else f"{r['name']}: could not be built ({str(r.get('error'))[:120]})."
    processes = sorted({r["process"] for r in results if r.get("process")})
    per_process_detail = {p: _filter_capability(_makers_for(p, c, city), p,
                                                mfg_reqs.get(p) or [dict(quantity=1)]) for p in processes}
    per_process = {p: [m["name"] for m in ms] for p, ms in per_process_detail.items()}
    common = set.intersection(*(set(per_process[p]) for p in processes)) if processes else set()
    one_stop = [n for n in (per_process[processes[0]] if processes else []) if n in common]
    makers_detail = {m["name"]: dict(cross_border=m["cross_border"], capability_note=m.get("capability_note"),
                                     min_order_value=m.get("min_order_value"))
                     for ms in per_process_detail.values() for m in ms}
    blocking = [dict(part=r["name"], code=i["code"], message=i["message"], fix=i["fix"],
                     location_mm=i.get("location_mm"))
                for r in results if r.get("check") for i in r["check"]["issues"] if i["severity"] == "error"]
    blocking += [dict(part=r["name"], code="BUILD_FAILED", message=r["error"], fix=_build_fix(r["error"]))
                 for r in results if r.get("status") == "error"]
    priced = [r for r in results if r.get("estimate")]
    cost = None
    if priced:
        cur = priced[0]["estimate"]["currency"]
        leads = [r["estimate"]["lead_time_business_days"] for r in priced if r["estimate"]["lead_time_business_days"]]
        cost = dict(
            currency=cur,
            total=[round(sum(r["estimate"]["total"][0] for r in priced), 2),
                   round(sum(r["estimate"]["total"][1] for r in priced), 2)],
            parts_priced=len(priced),
            parts_not_priced=[r["name"] for r in results if not r.get("estimate")],
            warning=("The total EXCLUDES parts that could not be built or priced: "
                     + ", ".join(r["name"] for r in results if not r.get("estimate")))
            if any(not r.get("estimate") for r in results) else None,
            lead_time_business_days=[max(x[0] for x in leads), max(x[1] for x in leads)] if leads else None,
            note="Sum of per-part rough estimates if each part is ordered separately; one shop making the whole "
                 "order usually costs less (shared setup and shipping). Not a quote.",
            minimum_order_note="Each part's own price already floors at that process's typical per-order minimum "
                               "(see that part's estimate.order_minimum); this total does NOT add a further "
                               "combined minimum for the whole order, and most shops charge one minimum (or "
                               "setup) per distinct part design, not per order, so summing is usually closer to "
                               "real than one shared floor would be.",
        )
    budget_check = None
    if budget is not None:
        amt, bcur = float(budget["amount"]), budget["currency"].strip().upper()
        if not cost:
            budget_check = dict(error="no part could be priced; nothing to check against the budget")
        elif bcur != cost["currency"]:
            budget_check = dict(error=f"budget currency {bcur} does not match the estimate's currency "
                                     f"{cost['currency']}; pass budget in {cost['currency']} to check it")
        else:
            mid_total = (cost["total"][0] + cost["total"][1]) / 2
            over = mid_total - amt
            # A blocked part (ready:false -- NO_FLAT_PATTERN, etc.) is not actually buildable at this price:
            # "within budget" on a part that cannot be made as drawn is actively misleading (the eval caught
            # exactly this: a blocked part still got "within budget"). Blocked status overrides over/under.
            status = "over budget" if over > 0 else "within budget"
            if blocking:
                status = "not valid: blocked part(s) must be fixed first"
            candidates, best_per_part = _budget_change_candidates(priced, part_ctx, c)
            achievable_savings = round(sum(best_per_part.values()), 2)
            best_achievable_mid_total = round(mid_total - achievable_savings, 2)
            reachable = over <= 0 or best_achievable_mid_total <= amt + 1e-6
            sym = SYMBOL.get(bcur, bcur + " ")
            if status.startswith("not valid"):
                verdict = "fix the blocking part(s) first -- this price assumes those errors away."
            elif over <= 0:
                verdict = "within budget; no changes needed."
            elif reachable:
                verdict = (f"reachable: the listed changes (one per part, summed) could save about "
                          f"{sym}{achievable_savings:,.0f}, bringing the mid total to about "
                          f"{sym}{best_achievable_mid_total:,.0f}, within the {sym}{amt:,.0f} budget.")
            else:
                verdict = (f"unreachable with these changes -- the minimum is about "
                          f"{sym}{best_achievable_mid_total:,.0f} even after every listed change (one per "
                          f"part), still {sym}{(best_achievable_mid_total - amt):,.0f} over budget.")
            budget_check = dict(
                currency=bcur,
                budget=amt,
                estimated_mid_total=round(mid_total, 2),
                status=status,
                over_by=round(over, 2) if over > 0 else 0,
                under_by=round(-over, 2) if over < 0 else 0,
                dominant_parts=_dominant_parts(priced, mid_total),
                top_cost_drivers_to_change=candidates[:6] or [
                    dict(part=None, est_savings_if_changed=0,
                        driver="no flagged cost driver, cheaper process or cheaper same-class material found; "
                               "the price is ordinary material/machine time")],
                reachable_with_these_changes=reachable if status == "over budget" else None,
                best_achievable_mid_total=best_achievable_mid_total if status == "over budget" else None,
                savings_if_all_listed_changes_applied=achievable_savings if status == "over budget" else None,
                verdict=verdict,
                note=("This price is NOT valid until the blocking part(s) listed in `blocking` are fixed -- a "
                      "blocked part's estimate assumes the error away, so the real cost once it is fixed may "
                      "differ. " if blocking else "")
                   + "Checked against the MID of the estimate's range, which is itself a rough model, not a "
                     "quote; each listed change's saving is that ONE change alone (process/material switches "
                     "are fully re-priced, so stack across DIFFERENT parts; design-change savings from the "
                     "same part's own cost_driver_savings are approximate and may not add up if several are "
                     "applied to that one part together). `best_achievable_mid_total` takes at most one change "
                     "per part.",
            )
    # A saved design must come back whole, so nothing is saved while a part could not be built.
    saved = _save_project(out, file_id, to_save, c, name=_text_or_none(proj.get("name")),
                          description=_text_or_none(proj.get("description")), city=city,
                          material_class=material_class) if len(to_save) == len(results) else {}
    return dict(
        ready=not blocking and not any(r["check"]["facts"].get("not_checked") for r in results if r.get("check")),
        country=c,
        estimated_cost=cost,
        parts=results,
        blocking=blocking,
        makers_by_process=per_process,
        one_stop_makers=one_stop,
        makers_detail=makers_detail,
        hardware=sorted(hw_total.values(), key=lambda x: (x["item"], x["size"])),
        summary=f"{sum(r.get('status') == 'ok' for r in results)}/{len(results)} parts ready; "
                f"{len(blocking)} blocking issue(s); {len(one_stop)} maker(s) can make everything and ship to {c}.",
        note=MAKERS["note"] + " Upload each STEP (and PDF) on the maker's site to get quotes.",
        **saved,
        **({"budget_check": budget_check} if budget is not None else {}),
    )


def _text_or_none(v: Any) -> str | None:
    return v.strip()[:200] or None if isinstance(v, str) else None


OUT_OF_TIME = "out of time before this part: the parts before it took too long to check"


def _build_fix(error: str) -> str:
    """A concrete next step for a part plan_project could not build."""
    e = str(error)
    if e == OUT_OF_TIME:
        return "send this part again by itself, or fewer parts per call"
    if "hosted server" in e:
        return NO_CODE_FIX
    if "unknown template" in e:
        return f"use one of {sorted(TEMPLATES)} (list_templates shows their parameters)"
    if "give exactly one of" in e:
        return 'give the part exactly one source: "template", "step_path", "step_base64", "step_url", "spec" or "code"'
    if "spec keys" in e or "base." in e or "spec must" in e:
        return "correct the part's spec as the message says; custom_part describes it"
    if "GitHub" in e:
        return "check the link: it must be one file in a public repository (github.com/owner/repo/blob/branch/part.step)"
    if "STEP" in e or "solid" in e or "base64" in e or "step_url" in e:
        return "export the part again as a solid STEP (AP214/AP242) and resend it as step_base64"
    if "Traceback" in e or "result" in e or "timed out" in e or "Error" in e:
        return "fix the CadQuery/build123d script (it must assign the part to `result` and finish in 120 s), then re-run"
    if any(w in e for w in ("parameter", "must be", "between", "at least", "at most", "too ")):
        return "change the value named in the message; list_templates shows each template's parameters and defaults"
    return "correct the part's definition as the message says, then re-run plan_project"


@server.custom_route("/files/{file_id}/{name}", methods=["GET"])
async def get_file(request: Request) -> Response:
    file_id, name = request.path_params["file_id"], request.path_params["name"]
    if not HOSTED["on"] or not _FILE_ID.match(file_id) or not _FILE_NAME.match(name):
        return Response(status_code=404)
    path = HOSTED["files_dir"] / file_id / name
    if path.is_file():
        return FileResponse(path, filename=name)
    if HOSTED["bucket"]:
        s3, key = _s3(), f"{file_id}/{name}"
        try:
            s3.head_object(Bucket=HOSTED["bucket"], Key=key)
        except Exception:  # noqa: BLE001 - missing or expired
            return Response(status_code=404)
        url = s3.generate_presigned_url(
            "get_object", ExpiresIn=900,
            Params={"Bucket": HOSTED["bucket"], "Key": key,
                    "ResponseContentDisposition": f'attachment; filename="{name}"'})
        return Response(status_code=302, headers={"location": url})
    return Response(status_code=404)


@server.custom_route("/healthz", methods=["GET"])
async def healthz(request: Request) -> Response:
    return JSONResponse({"ok": True, "version": __version__})


_WEB_APP = pathlib.Path(__file__).with_name("web") / "app.html"


# /stl-to-step is the same page, opening on the converter
_STL_PAGE = (
    ("<title>FabRouter: check, draw and price a part for free</title>",
     "<title>STL to STEP converter: free, no sign-up | FabRouter</title>"),
    ('<meta name="description" content="Drop a STEP, STL or 3MF file and get',
     '<meta name="description" content="Turn an STL or 3MF into a STEP file with real flat faces, holes and fillets, '
     'measured against your mesh before you get it. Then get'),
    ('content="FabRouter: will your part get made?"', 'content="STL to STEP converter: free, no sign-up"'),
    ('content="Drop a STEP, STL or 3MF file: ', 'content="A STEP file with real faces, measured against your mesh. Plus '),
    ("<h1>Will your part <em>get made?</em></h1>", "<h1>STL in, <em>real CAD out.</em></h1>"),
    ("Drop a STEP file from any CAD tool, or the STL of a 3D print. In about a minute you get what a shop would tell you "
     "after a week of emails, before you send anything to anyone.",
     "Drop an STL or 3MF. You get a STEP file with real flat faces, holes and fillets that any CAD program can edit, "
     "measured against your mesh before you download it. If it doesn't match, we say so instead."),
    ("<strong>Drop a STEP, STL or 3MF file here</strong>", "<strong>Drop an STL or 3MF file here</strong>"),
    ("up to 3 MB · STEP can be a single part or a whole assembly · or a saved project file",
     "up to 3 MB · meshes exported from CAD work best, scans usually don't"),
    # here converting is the main button and checking the other one
    ('class="alt" id="to-step" hidden>', 'id="to-step" hidden style="order:2">'),
    ('<button type="submit" id="go" disabled>', '<button type="submit" class="alt" id="go" disabled>'),
)


@server.custom_route("/stl-to-step", methods=["GET"])
@server.custom_route("/app", methods=["GET"])
async def web_app(request: Request) -> Response:
    """The free web app: a page that calls this server's own tools over /mcp, for people without an MCP client."""
    page = _WEB_APP.read_text(encoding="utf-8")
    if request.scope.get("path") == "/stl-to-step":
        for old, new in _STL_PAGE:
            page = page.replace(old, new, 1)
    if HOSTED.get("orders"):
        page = page.replace("const ORDERS = false;", "const ORDERS = true;", 1)
    return Response(page, media_type="text/html; charset=utf-8",
                    headers={"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff",
                             "Referrer-Policy": "strict-origin-when-cross-origin"})


_HIT_KINDS = {"view", "build", "share", "order", "useful", "compare", "keep", "convert"}
# why a result was not useful: a fixed list, never free text, so nothing a visitor writes reaches the log
_HIT_WHY = {"price", "check", "missing", "confusing", "other"}
_HIT_SOURCES = {"file", "sample", "make", "project", "github"}
_HIT_WORD = re.compile(r"[a-z0-9_]{1,24}")
_HIT_REF = re.compile(r"[A-Za-z0-9_.-]{1,40}")
_HIT_HOST = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")


def _hit_line(data: Any) -> dict[str, Any] | None:
    """The one anonymous line a web-app event may log: what happened, never who. Unknown or malformed values
    are dropped, so nothing a visitor typed (names, emails, part sizes) can reach the log."""
    if not isinstance(data, dict) or data.get("kind") not in _HIT_KINDS:
        return None
    line: dict[str, Any] = {"event": "web", "kind": data["kind"]}
    if data.get("src") in _HIT_SOURCES:
        line["src"] = data["src"]
    for key, pattern in (("part", _HIT_WORD), ("ref", _HIT_REF)):
        value = data.get(key)
        if isinstance(value, str) and pattern.fullmatch(value):
            line[key] = value
    host = data.get("from")
    if isinstance(host, str) and len(host) <= 80 and _HIT_HOST.fullmatch(host.lower()):
        line["from"] = host.lower().removeprefix("www.")
    for key in ("ok", "saved"):  # saved: this browser already holds parts from an earlier visit
        if isinstance(data.get(key), bool):
            line[key] = data[key]
    if data["kind"] == "useful" and data.get("why") in _HIT_WHY:
        line["why"] = data["why"]
    return line


@server.custom_route("/hit", methods=["POST"])
async def web_hit(request: Request) -> Response:
    """Anonymous web-app counts (page views, builds, shared links, orders, "was this useful?" answers) for the
    hosted server's log. The line
    it writes carries no IP address, cookie, ID or form content."""
    body = await request.body()
    if HOSTED["on"] and len(body) <= 2000:
        try:
            line = _hit_line(json.loads(body))
        except ValueError:
            line = None
        if line:
            print(json.dumps(line), flush=True)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@server.custom_route("/feedback", methods=["POST"])
async def web_feedback(request: Request) -> Response:
    """The web app's "Was this useful?" answer, sent only when the visitor clicks one. Logs the same anonymous
    line as /hit (yes/no, or a reason from a fixed list), never free text, an IP address or anything about the
    part."""
    body = await request.body()
    if HOSTED["on"] and len(body) <= 500:
        try:
            data = json.loads(body)
        except ValueError:
            data = None
        line = _hit_line(dict(data, kind="useful")) if isinstance(data, dict) else None
        if line and ("ok" in line or "why" in line):
            print(json.dumps(line), flush=True)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


REPO_URL = "https://github.com/FabRouter/fabrouter"
_CRAWLER_FILES: dict[str, tuple[str, str]] = {
    # Glama checks this file on the server itself to link the connector to its maintainers.
    "/.well-known/glama.json": ("application/json", json.dumps(
        {"$schema": "https://glama.ai/mcp/schemas/server.json", "maintainers": ["viratkota316"]})),
    "/robots.txt": ("text/plain", "User-agent: *\nAllow: /\nDisallow: /files/\n\n"
                    "Sitemap: https://fabrouter.vbottechnologies.com/sitemap.xml\n"),
    "/llms.txt": ("text/plain", (
        "# FabRouter\n\n> MCP server that makes AI-designed parts shop-ready: manufacturability checks, STEP/STL, "
        "PDF shop drawings, price estimates, assembly fit, makers and quote packs.\n\n"
        "- MCP endpoint (streamable HTTP, POST): /mcp\n"
        f"- Tool and template reference: {REPO_URL}/blob/main/llms.txt\n"
        f"- Source and local install (pip install fabrouter): {REPO_URL}\n")),
    "/.well-known/security.txt": ("text/plain", (
        f"Contact: {REPO_URL}/security/advisories/new\n"
        "Expires: 2027-12-31T00:00:00Z\n"
        "Preferred-Languages: en\n"
        f"Canonical: https://fabrouter.vbottechnologies.com/.well-known/security.txt\n")),
}


async def _crawler_file(request: Request) -> Response:
    media_type, body = _CRAWLER_FILES[request.url.path]
    return Response(body, media_type=media_type, headers={"Cache-Control": "public, max-age=3600"})


for _path in _CRAWLER_FILES:
    server.custom_route(_path, methods=["GET"])(_crawler_file)


@server.tool(title='Check how parts fit together', annotations=_hints('Check how parts fit together', read_only=False, idempotent=True))
@_guided
def check_assembly(
    parts: Annotated[list[dict], Field(description='The parts in assembled position. Each has "name", ONE source '
                                                   '("template" + "parameters", "spec", "step_path", '
                                                   '"step_base64" or "code", local only) and an optional "placement": '
                                                   '{"rotate_deg": [rx, ry, rz], "translate": [x, y, z]} in mm.')],
    min_clearance_mm: Annotated[float, Field(description="Gaps smaller than this (mm) are reported as "
                                                         "TIGHT_CLEARANCE.")] = 0.1,
    allow_press: Annotated[list[list[str]] | None, Field(description='Pairs of part names meant to be press '
                                                                     'fits, e.g. [["pin", "bracket"]]; their '
                                                                     "overlap is not a collision.")] = None,
    name: Annotated[str, Field(description="Name for the assembled STEP file.")] = "assembly",
    out_dir: OutDir = None,
) -> dict:
    """Do the parts fit together? Give each part in its assembled position: a name and ONE of template (+ parameters),
    step_path, step_base64 or code (local only), plus an optional placement {"rotate_deg": [rx, ry, rz],
    "translate": [x, y, z]} in mm. Reports COLLISION (overlapping material, with location and volume),
    TIGHT_CLEARANCE (gaps under min_clearance_mm that tolerances can close) and FLOATING_PART (touches nothing),
    every touching pair with its gap, and writes the assembled STEP. List deliberate press fits in allow_press, e.g.
    [["pin", "bracket"]]."""
    from fabrouter import assembly, custom
    from fabrouter.codebuild import build_step

    if not isinstance(parts, list) or not 2 <= len(parts) <= 30:
        return {"error": "parts must be a list of 2 to 30 parts"}
    if isinstance(min_clearance_mm, bool) or not isinstance(min_clearance_mm, (int, float)) \
            or not 0 <= min_clearance_mm <= 10:
        return {"error": "min_clearance_mm must be a number from 0 to 10"}
    press = []
    for pr in allow_press or []:
        if not isinstance(pr, (list, tuple)) or len(pr) != 2 or not all(isinstance(x, str) for x in pr):
            return {"error": "allow_press must be pairs of part names, e.g. [[\"pin\", \"bracket\"]]"}
        press.append((_safe_name(pr[0]), _safe_name(pr[1])))
    out, file_id = _out_dir(out_dir)
    shapes: dict[str, cq.Shape] = {}
    for i, spec in enumerate(parts):
        if not isinstance(spec, dict):
            return {"error": f"part {i} must be an object"}
        n = _safe_name(spec.get("name") or f"part{i + 1}")
        while n in shapes:
            n = _safe_name(f"{n}_{i + 1}")
        try:
            if spec.get("template"):
                mod = TEMPLATES.get(spec["template"])
                if not mod:
                    return {"error": f"part {n}: unknown template {spec['template']!r}"}
                params, perr = _check_params(mod, spec.get("parameters"))
                shape, perr = (None, perr) if perr else _make_template(mod, params)
                if perr:
                    return {"error": f"part {n}: {perr}"}
            elif spec.get("code"):
                if HOSTED["on"]:
                    return {"error": f"part {n}: {NO_CODE_FIX}"}
                if not isinstance(spec["code"], str):
                    return {"error": f"part {n}: code must be text"}
                err = build_step(spec["code"], out / f"{n}.step")
                if err:
                    return {"error": f"part {n}: {err['error']}", "detail": err.get("detail", "")[-400:]}
                shape = cq.importers.importStep(str(out / f"{n}.step")).val()
            elif spec.get("spec") is not None:
                shape, _, skipped_steps, fatal = custom.build(spec["spec"])
                if fatal or skipped_steps:
                    return {"error": f"part {n}: " + (fatal or "; ".join(
                        f"{e['where']}: {e['reason']}" for e in skipped_steps[:5]))}
            else:
                shape, err = _load_step(spec.get("step_path"), spec.get("step_base64"), spec.get("step_url"))
                if err:
                    return {"error": f"part {n}: {err['error']}"}
            pl = spec.get("placement")
            if pl is not None:
                if not isinstance(pl, dict):
                    return {"error": f"part {n}: placement must be an object"}
                for k in ("rotate_deg", "translate"):
                    v = pl.get(k)
                    if v is not None and (not isinstance(v, (list, tuple)) or len(v) != 3 or not all(
                            isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
                            and abs(x) <= 1e5 for x in v)):
                        return {"error": f"part {n}: placement.{k} must be three numbers"}
                shape = assembly.place(shape, pl)
        except (ValueError, TypeError) as e:
            return {"error": f"part {n}: {e}"}
        if not isinstance(shape, cq.Shape) or shape.Volume() <= 0:
            return {"error": f"part {n}: no solid geometry"}
        shapes[n] = shape
    r = assembly.check(shapes, float(min_clearance_mm), allow_press=press)
    step = out / f"{_safe_name(name)}.step"
    cq.exporters.export(r.pop("compound"), str(step))
    errs = [i for i in r["issues"] if i["severity"] == "error"]
    collisions = [i for i in errs if i["code"] == "COLLISION"]
    misaligned = [i for i in errs if i["code"] == "MISALIGNED_HOLES"]
    other_errs = [i for i in errs if i["code"] not in ("COLLISION", "MISALIGNED_HOLES")]
    err_bits = []
    if collisions:
        err_bits.append(f"{len(collisions)} collision(s)")
    if misaligned:
        err_bits.append(f"{len(misaligned)} misaligned hole pair(s)")
    if other_errs:
        err_bits.append(f"{len(other_errs)} other error(s) ({', '.join(sorted({e['code'] for e in other_errs}))})")
    warns = [i for i in r["issues"] if i["severity"] == "warning"]
    touching = [i for i in r["issues"] if i["code"] == "ZERO_CLEARANCE"]
    r["summary"] = (f"{len(shapes)} parts: " + ("fit together" if not errs else ", ".join(err_bits))
                    + (f", {len(warns)} warning(s) ({', '.join(sorted({w['code'] for w in warns}))})" if warns else "")
                    + (f", {len(touching)} pair(s) touching with zero clearance" if touching else "")
                    + f"; overall {' x '.join(f'{v:g}' for v in r['overall_mm'])} mm.")
    r["files"] = _publish({"assembly_step": str(step)}, file_id)
    return {"summary": r.pop("summary"), **r}


def _local_file(path_or_url: str) -> pathlib.Path:
    """A file a tool returned, as a local path (hosted results are URLs into files_dir)."""
    if HOSTED["on"] and "/files/" in path_or_url:
        file_id, name = path_or_url.rsplit("/", 2)[-2:]
        local = HOSTED["files_dir"] / file_id / name
        ok = bool(_FILE_ID.match(file_id) and _FILE_NAME.match(name))
        if ok and not local.is_file() and HOSTED["bucket"]:
            local.parent.mkdir(parents=True, exist_ok=True)
            _s3().download_file(HOSTED["bucket"], f"{file_id}/{name}", str(local))
        return local
    return pathlib.Path(path_or_url)


_BUDGET_RE = re.compile(r"(?i)\bbudget\b|[₹$€£]\s?\d|\b(?:rs\.?|inr|usd|eur|gbp)\s?\d")


def _strip_budget(note: str | None) -> tuple[str | None, bool]:
    """Drop any sentence of `note` that states a budget or a money figure. `note` is extra requirements
    (finish, packing) that go straight onto the maker-facing RFQ text; a buyer's budget should never be
    disclosed there (it only weakens any negotiation) and belongs in plan_project's own `budget` parameter,
    which stays private to the buyer's own cost-vs-budget check."""
    if not note:
        return note, False
    pieces = re.split(r"(?<=[.;\n])\s*", note)
    kept = [p for p in pieces if p.strip() and not _BUDGET_RE.search(p)]
    cleaned = " ".join(kept).strip()
    return (cleaned or None), len(kept) != len([p for p in pieces if p.strip()])


def _rfq_text(plan: dict, country: str, deadline: str | None, note: str | None, city: str | None = None) -> str:
    rows = [r for r in plan["parts"] if r.get("status") != "error"]
    lines = ["# Request for quotation", "",
             f"Delivery to: {(city + ', ') if city else ''}{country}"
             + (f". Needed: {deadline}" if deadline else ""), "",
             "| Part | Qty | Process | Material | Thickness (mm) | Finish | Overall (mm) | Files |",
             "|---|---|---|---|---|---|---|---|"]
    any_finish = any((r.get("finish") or "-") != "-" for r in rows)
    for r in rows:
        f = r.get("files") or {}
        files = ", ".join(_local_file(v).name for v in f.values() if not str(v).endswith(".py"))
        facts = (r.get("check") or {}).get("facts", {})
        ov = facts.get("bbox_mm")
        sh = facts.get("sheet") if r.get("process") == "laser_cut_bend" else None
        th = f"{sh['thickness_mm']:g}" if sh else "-"
        if sh and sh["bends"]:
            th += " (" + "; ".join(f"{b['count']} x {b['angle_deg']:g}° bend, inside R{b['inner_radius_mm']:g}"
                                   + (f", flange {b['flange_length_mm']:g}" if b.get("flange_length_mm") else "")
                                   for b in sh["bends"]) + ")"
        lines.append(f"| {r['name']} | {r['quantity']} | {r.get('process')} | {r.get('material') or '-'} | {th} | "
                     f"{r.get('finish') or '-'} | "
                     f"{' x '.join(f'{v:g}' for v in ov) if ov else '-'} | {files} |")
    lines += ["", "Each part has a STEP file (master geometry) and a PDF drawing with tolerances, hole table, threads,"
              " fits and notes. Sheet parts state thickness and bends; flat parts also have a DXF.", ""]
    if any_finish:
        lines += ["Finish is not priced by FabRouter's estimate (ask the maker to quote it separately).", ""]
    if note:
        lines += [note.strip(), ""]
    lines += ["Please quote unit price, tooling or setup charges, shipping, tax, and lead time. "
              "Tell us about any change you recommend for manufacturability.", ""]
    return "\n".join(lines)


@server.tool(title='Prepare a quote pack (sends nothing)', annotations=_hints('Prepare a quote pack (sends nothing)', read_only=False, idempotent=True))
def request_quotes(
    parts: Parts,
    country: Country,
    city: City = None,
    deadline: Annotated[str | None, Field(description='When the parts are needed, free text, e.g. "by 15 Jan". '
                                                      "Goes on the RFQ sheet and messages.")] = None,
    needed_by: Annotated[str | None, Field(description='When the parts are needed, as an ISO date "YYYY-MM-DD". '
                                                       "Checks it against each maker's OWN stated lead time for "
                                                       "the process (or, failing that, the part's own price "
                                                       "estimate) plus a generic shipping allowance: flags a "
                                                       "maker that is likely to miss it, and drops cross-border "
                                                       "makers outright when the deadline is too short for "
                                                       "international shipping. Give this or deadline_days, not "
                                                       "both; shown on the RFQ and in maker messages even if "
                                                       "`deadline` is omitted.")] = None,
    deadline_days: Annotated[int | None, Field(description="Alternative to needed_by: calendar days from today "
                                                           "the parts are needed in.")] = None,
    note: Annotated[str | None, Field(description="Extra requirements for the RFQ sheet, e.g. finish or packing "
                                                  "needs.")] = None,
    max_makers: Annotated[int, Field(description="How many makers to list and draft messages for (1 to 15).")] = 5,
    out_dir: OutDir = None,
) -> dict:
    """Use LAST, once the parts pass (plan_project shows no blockers) and the person wants real prices from shops.
    For a price estimate use estimate_cost, compare_processes or plan_project instead.
    Prepare everything needed to get real quotes, WITHOUT sending anything. Takes the same parts as plan_project,
    builds and checks them, and returns: a zip (STEPs, PDF drawings, DXFs and an RFQ sheet listing every part's
    quantity, process, material and tolerance), a routing plan (which maker gets which parts and why: the top
    local/domestic maker(s) for each process first, so every part reaches at least 2 makers where the directory
    has that many, PLUS any one-stop service that can make the whole order), each maker's upload page, how it
    takes orders, and a ready-to-paste message covering only its own parts. The person uploads the zip or pastes
    the message on the maker's site; FabRouter never contacts a maker.
    deadline is free text (e.g. "by 15 Jan") for the RFQ only; needed_by/deadline_days additionally check makers'
    own lead times (or the part's price estimate) plus a generic shipping allowance against that date, flag any
    maker likely to miss it, and drop cross-border makers when the deadline is too short for international
    shipping. note is added to the RFQ (e.g. finish or packing needs)."""
    import zipfile

    for k, v, cap in (("deadline", deadline, 40), ("note", note, 600), ("city", city, 40)):
        if v is not None and (not isinstance(v, str) or len(v) > cap):
            return {"error": f"{k} must be text of at most {cap} characters"}
    if isinstance(max_makers, bool) or not isinstance(max_makers, int) or not 1 <= max_makers <= 15:
        return {"error": "max_makers must be a whole number from 1 to 15"}
    if needed_by is not None and deadline_days is not None:
        return {"error": "give needed_by or deadline_days, not both"}
    deadline_date = None
    if needed_by is not None:
        if not isinstance(needed_by, str):
            return {"error": "needed_by must be an ISO date string, e.g. 2027-01-15"}
        try:
            deadline_date = datetime.date.fromisoformat(needed_by.strip())
        except ValueError:
            return {"error": "needed_by must be an ISO date, e.g. 2027-01-15"}
    elif deadline_days is not None:
        if isinstance(deadline_days, bool) or not isinstance(deadline_days, int) or not 0 <= deadline_days <= 3650:
            return {"error": "deadline_days must be a whole number of days from 0 to 3650"}
        deadline_date = datetime.date.today() + datetime.timedelta(days=deadline_days)
    if deadline_date is not None and deadline_date < datetime.date.today():
        return {"error": "needed_by must not be in the past"}
    available_days = (deadline_date - datetime.date.today()).days if deadline_date else None
    deadline_display = deadline or (f"by {deadline_date.isoformat()}" if deadline_date else None)
    plan = plan_project(parts, country, out_dir=out_dir, city=city)
    if "error" in plan:
        return plan
    c = plan["country"]
    if plan["blocking"]:
        return dict(ready=False, blocking=plan["blocking"], parts=plan["parts"],
                    summary=f"Not ready to quote: {len(plan['blocking'])} blocking issue(s). Fix them, then call "
                            "request_quotes again.")
    out, file_id = _out_dir(out_dir)
    note, budget_stripped = _strip_budget(note)
    rfq = _rfq_text(plan, c, deadline_display, note, city)
    (out / "rfq.md").write_text(rfq)
    zpath = out / "rfq_pack.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(out / "rfq.md", "RFQ.md")
        for r in plan["parts"]:
            for k, v in (r.get("files") or {}).items():
                lp = _local_file(v)
                if lp.is_file() and lp.suffix != ".py":
                    z.write(lp, f"{r['name']}/{lp.name}")
    processes = sorted({r["process"] for r in plan["parts"] if r.get("process")})
    by_name = {m["name"]: m for m in MAKERS["makers"]}
    parts_by_process: dict[str, list[dict]] = {}
    for r in plan["parts"]:
        if r.get("process"):
            parts_by_process.setdefault(r["process"], []).append(r)

    # Routing: for EACH process, ask the top-ranked makers for it (plan["makers_by_process"] is already
    # sorted same-city, then rest of the buyer's country, then cross-border -- see _makers_for), so a local
    # laser shop or turner is never crowded out just because some other, non-local service also makes the
    # whole order. One-stop makers are then layered on top of that split, for every process, as the
    # easier-but-not-only option: this is "prefer one-stop, but also propose a split" from both directions
    # at once, rather than one excluding the other.
    PER_PROCESS_TARGET = 2  # at least this many makers asked per process, where the directory has that many
    covers: dict[str, list[str]] = {}  # maker name -> processes it is asked to quote
    why: dict[str, dict[str, str]] = {}  # maker name -> {process: reason it was picked}

    def assign(n: str, proc: str, reason: str) -> None:
        covers.setdefault(n, [])
        if proc not in covers[n]:
            covers[n].append(proc)
        why.setdefault(n, {}).setdefault(proc, reason)

    city_l = (city or "").strip().lower()
    no_local: list[str] = []
    for proc in processes:  # phase 1: every LOCAL shop first, across ALL processes, before any non-local fill
        cands = plan["makers_by_process"].get(proc, [])
        local = [n for n in cands if city_l and _city_match(by_name[n].get("city"), city)]
        if city_l and not local:
            no_local.append(proc)
        for n in local[:PER_PROCESS_TARGET]:
            assign(n, proc, f"local {city.strip()} shop")
    for proc in processes:  # phase 2: split the rest across specialists so every process reaches the target
        cands = plan["makers_by_process"].get(proc, [])
        have = [n for n in covers if proc in covers[n]]
        for n in cands:
            if len(have) >= PER_PROCESS_TARGET:
                break
            if n in have:
                continue
            reason = ("marketplace quote for this process" if by_name[n].get("kind") == "marketplace"
                      else "specialist for this process")
            assign(n, proc, reason)
            have.append(n)
    for n in plan["one_stop_makers"]:  # also offer the one-stop option: one shop, one shipment, for everything
        for proc in processes:
            assign(n, proc, "makes the whole order")

    dropped_cross_border: list[str] = []
    if available_days is not None and available_days < SHIP_CALENDAR_DAYS["cross_border"]:
        # Not even enough calendar days for the fastest-case international-shipping default: keeping a
        # cross-border maker on the list would be misleading. Exception: it is the only maker left for one
        # of its processes -- a maker who may be late beats no maker at all, so it stays (and shows up in
        # deadline_risk below).
        for n in list(covers):
            if not _cross_border(by_name[n], c):
                continue
            sole_for = [proc for proc in covers[n] if not any(x != n and proc in covers[x] for x in covers)]
            if sole_for:
                continue
            dropped_cross_border.append(n)
            del covers[n]
            why.pop(n, None)

    pick = list(covers)[:max_makers]
    total = plan["estimated_cost"]
    names = ", ".join(f"{r['quantity']} x {r['name']}" for r in plan["parts"])
    detail = plan.get("makers_detail", {})
    makers = []
    at_risk: list[str] = []
    for n in pick:
        m = by_name[n]
        d = detail.get(n, {})
        mine = [r for r in plan["parts"] if r.get("process") in covers[n]]
        risk = []
        if available_days is not None:
            for r in mine:
                fit = _deadline_fit(m, r["process"], r, c, city, available_days)
                if fit and not fit["ok"]:
                    risk.append(f"{r['name']}: needs ~{fit['calendar_days']}d incl. shipping (from its "
                               f"{fit['source']}), {available_days}d available")
        if risk:
            at_risk.append(n)
        msg = (f"Hello {n} team, please quote the attached parts: "
               + ", ".join(f"{r['quantity']} x {r['name']} ({r['process']}, {r.get('material') or 'material open'})"
                           for r in mine)
               + f", delivered to {city + ', ' if city else ''}{c}"
               + (f", needed {deadline_display}" if deadline_display else "")
               + ". STEP files, PDF drawings and an RFQ sheet are in the zip. Please include setup, shipping, "
                 "tax and lead time, and any manufacturability suggestions. Thank you.")
        makers.append(dict(name=n, url=m["url"], kind=m["kind"], city=m.get("city"),
                           cross_border=d.get("cross_border", _cross_border(m, c)),
                           capability_note=d.get("capability_note"), min_order_value=d.get("min_order_value"),
                           parts=[r["name"] for r in mine],
                           why={proc: why.get(n, {}).get(proc) for proc in covers[n]},
                           **({"deadline_risk": risk} if risk else {}),
                           how_to_order=m.get("notes", ""), message=msg))
    routing = [dict(process=proc, parts=[r["name"] for r in parts_by_process.get(proc, [])],
                    makers=[dict(name=n, reason=why.get(n, {}).get(proc, "")) for n in pick
                           if proc in covers.get(n, [])])
               for proc in processes]
    files = _publish({"rfq_zip": str(zpath), "rfq_sheet": str(out / "rfq.md")}, file_id)
    est = (f"; FabRouter estimate {total['currency']} {total['total'][0]:,.0f}-{total['total'][1]:,.0f}"
           if total else "")
    cross_border_picked = [m["name"] for m in makers if m["cross_border"]]
    warnings = []
    if budget_stripped:
        warnings.append("Removed a sentence from `note` that looked like it stated a budget or money figure: "
                        "that text is not on the RFQ or in the maker messages. Use plan_project's `budget` "
                        "parameter to check cost against a budget privately; don't put it in `note`.")
    if dropped_cross_border:
        warnings.append(f"Dropped {', '.join(dropped_cross_border)} (cross-border) from the makers to ask: a "
                        f"{available_days}-day deadline is shorter than the {SHIP_CALENDAR_DAYS['cross_border']}"
                        "-day default for international shipping alone.")
    if at_risk:
        warnings.append(f"{', '.join(at_risk)} may miss the deadline on some part(s) -- see deadline_risk on "
                        "each; ask them to confirm lead time before ordering.")
    return dict(
        ready=True,
        sent=False,
        summary=f"Quote pack ready for {names}{est}. {len(makers)} maker(s) to ask"
                + (f", starting with {makers[0]['name']}" if makers else "")
                + (f". No shop in {city} on file for {', '.join(no_local)}: those go to the services listed"
                   if no_local else "")
                + (f". {', '.join(cross_border_picked)} ship{'s' if len(cross_border_picked) == 1 else ''} from "
                   "abroad: customs/duties and a longer transit usually apply"
                   + (f' and may miss "{deadline_display}"' if deadline_display else "")
                   if cross_border_picked else "")
                + (f". Dropped {', '.join(dropped_cross_border)}: too far to ship by the deadline"
                   if dropped_cross_border else "")
                + (f". {', '.join(at_risk)} may miss the deadline on some part(s)" if at_risk else "")
                + ". Nothing has been sent.",
        no_local_maker_for=no_local,
        routing=routing,
        files=files,
        makers=makers,
        estimated_cost=total,
        parts=plan["parts"],
        next_step="Open each maker's url, upload the zip (or the STEP and PDF per part) or paste the message. "
                  "Compare the replies with estimated_cost; a quote far outside it usually means a misread drawing.",
        **({"deadline": dict(needed_by=deadline_date.isoformat(), available_days=available_days,
                             dropped_cross_border=dropped_cross_border, at_risk=at_risk)}
           if deadline_date else {}),
        **({"warnings": warnings} if warnings else {}),
    )



LIVE_SERVICES = ("kineticad", "makepartsnow")


@server.tool(
    title="Get live prices from named services (sends the file)",
    annotations=_hints(
        "Get live prices from named services (sends the file)",
        read_only=False,
        idempotent=False,
        open_world=True,
    ),
)
def live_quotes(
    process: Process,
    material: Annotated[
        str,
        Field(
            description='The material to price, e.g. "aluminium 6061", "PETG", "PA12 nylon". '
            "A service that does not offer exactly this material is skipped, "
            "never priced in a substitute."
        ),
    ],
    services: Annotated[
        list[str],
        Field(
            description=f"Which services to ask, chosen by the person: any of "
            f"{list(LIVE_SERVICES)}. kineticad: CNC milling/turning, US, "
            "no account. makepartsnow: fdm, sls_mjf, cnc_milling, US, "
            "needs the person's own key in MAKEPARTSNOW_API_KEY."
        ),
    ],
    no_controlled_data: Annotated[
        bool,
        Field(
            description="The person confirms the part is not controlled "
            "(no CUI, ITAR or export-controlled data). Required: "
            "every service is told so."
        ),
    ],
    step_path: StepPath = None,
    step_base64: StepBase64 = None,
    quantity: Quantity = 1,
    country: Country = "US",
    name: Annotated[
        str | None, Field(description="Short part name shown to the services.")
    ] = None,
) -> dict:
    """Live prices for ONE part from the manufacturing services the person names, side by side. Unlike every other
    tool, this SENDS THE PART FILE to each named service, so ask the person first and say which services will
    receive it. Local server only. Runs FabRouter's check first and sends nothing if the part fails it.
    Nothing is ordered: each offer has a link to the service's own page, where the person reviews and orders.
    Prices are the services' own (kineticad: an estimate from a machining plan, not an offer; makepartsnow: a
    quote held until expires_at, tax and shipping extra). Takes up to about two minutes. For a FabRouter
    estimate without sending anything, use estimate_cost; for shops that quote by email, use request_quotes."""
    from fabrouter import mesh, vendors

    if HOSTED["on"]:
        return {
            "error": "live_quotes runs on a local FabRouter only: it sends the person's file to other "
            "services from their own machine",
            "fix": "install FabRouter locally (pip install fabrouter; see docs/agent-setup.md), or use "
            "estimate_cost and request_quotes here",
        }
    proc = _canonical_process(process)
    if proc is None:
        return _unknown_process_error(process)
    if not no_controlled_data:
        return {
            "error": "the person must confirm the part has no controlled data (CUI, ITAR, export-controlled)",
            "fix": "ask them; if they confirm, call again with no_controlled_data=true",
        }
    if (
        not isinstance(services, list)
        or not services
        or not all(isinstance(s, str) for s in services)
    ):
        return {"error": f"services must name at least one of {list(LIVE_SERVICES)}"}
    if not isinstance(material, str) or not material.strip() or len(material) > 60:
        return {"error": "material must be a short name, e.g. aluminium 6061"}
    if (
        isinstance(quantity, bool)
        or not isinstance(quantity, int)
        or not 1 <= quantity <= 100000
    ):
        return {"error": "quantity must be a whole number from 1 to 100000"}
    if not isinstance(country, str) or not re.fullmatch(
        r"[A-Za-z]{2}", country.strip()
    ):
        return {"error": "country must be a 2-letter ISO code, e.g. US"}
    if name is not None and (not isinstance(name, str) or len(name) > 80):
        return {"error": "name must be text of at most 80 characters"}
    if step_base64:
        try:
            data = base64.b64decode(step_base64, validate=True)
        except (binascii.Error, ValueError):
            return {"error": "step_base64 is not valid base64"}
        if len(data) > MAX_STEP_BYTES:
            return {
                "error": "file too large (max 3 MB as step_base64); pass step_path instead"
            }
        label = name or "part"
    elif step_path:
        p = pathlib.Path(step_path).expanduser()
        if not p.is_file():
            return {"error": f"no file at {step_path}"}
        if p.stat().st_size > 95 * 1024 * 1024:
            return {"error": "file too large for these services"}
        data, label = p.read_bytes(), name or p.stem
    else:
        return {
            "error": "no part file given",
            "fix": "pass step_path (STEP, or STL/3MF for printing) or step_base64",
        }
    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td) / "part"
        tmp.write_bytes(data)
        kind = mesh.sniff(str(tmp))
        if kind == "unknown":
            return {"error": "the file is not a STEP, STL or 3MF file"}
        check = check_part(proc, step_path=str(tmp))
    if "error" in check:
        return check
    if not check.get("ok", True):
        return {
            "sent": [],
            "check": check,
            "summary": "Not sent: the part fails FabRouter's check for "
            + proc
            + ". Fix the issues, then ask "
            "again. No service received the file.",
        }
    label = re.sub(r"[^A-Za-z0-9 _.-]", "", label).strip() or "part"
    offers = vendors.gather(
        services,
        data,
        kind,
        label,
        proc,
        material.strip(),
        quantity,
        country.strip().upper(),
    )
    sent = [
        o["vendor"]
        for o in offers
        if o.get("status") not in ("skipped",) and o["vendor"] in vendors.ADAPTERS
    ]
    priced = [o for o in offers if o.get("status") == "priced"]
    if priced:
        best = priced[0]
        summary = (
            f"{len(priced)} live price(s). Lowest: {best['vendor']} {best.get('total')} USD for "
            f"{quantity} ({best.get('unit_price')} each)."
        )
    else:
        summary = "No firm price yet; see each service's status and reason."
    return dict(
        summary=summary + " Nothing has been ordered.",
        offers=offers,
        sent=sent,
        privacy={v: vendors.PRIVACY[v] for v in sent if v in vendors.PRIVACY},
        check=dict(ok=check.get("ok"), issues=check.get("issues", [])),
        next_step="Show the person each offer with its link and terms. They order on the service's own page; "
        "FabRouter does not order. Compare with estimate_cost if a price looks far off.",
    )


def _remove_order_tools() -> None:
    """Ordering is off on an HTTP server unless FABROUTER_ORDERS=on: no partner shop takes orders yet, so a request
    would collect someone's name and email and reach no shop."""
    for name in ("request_order", "order_status"):
        server.remove_tool(name)


def main() -> None:
    ap = argparse.ArgumentParser(
        prog="fabrouter",
        description="FabRouter MCP server",
        epilog="Connect an agent: fabrouter add --client <id> (fabrouter add --list shows the ids).",
    )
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
    ap.add_argument(
        "--files-bucket",
        default=os.environ.get("FABROUTER_FILES_BUCKET"),
        help="S3 bucket that also holds generated files, for servers with several instances (needs boto3)",
    )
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
        bucket=a.files_bucket,
        orders=os.environ.get("FABROUTER_ORDERS") == "on",
    )
    if not HOSTED["orders"]:
        _remove_order_tools()
    server._lowlevel_server.instructions = HOSTED_INSTRUCTIONS
    import uvicorn

    uvicorn.run(http_app(a.host), host=a.host, port=a.port, log_level="info")


LOOPBACK = ("127.0.0.1", "localhost", "::1")


_UA_TOKEN = re.compile(r"[A-Za-z0-9._-]{1,40}")


def _client_name(context: Any) -> str | None:
    """The product token of the caller's User-Agent ("Claude-User", "python-httpx"), never the whole header."""
    try:
        ua = context.request_context.request.headers.get("user-agent", "")
    except AttributeError:
        return None
    m = _UA_TOKEN.match(ua.strip())
    return m.group(0) if m else None


_CODE = re.compile(r"[A-Z][A-Z0-9_]{1,39}")
_ASKED_WORD = re.compile(r"[A-Za-z0-9 ._+/-]{1,40}")
# arguments whose value says what a caller wanted (a catalogue name, not their design), logged only when the
# tool refused the call, so the log shows which templates, printers and materials people asked for that we lack
_ASKED_ARGS = ("template", "process", "printer", "material", "country")


def _result_dict(result: Any) -> dict | None:
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        inner = structured.get("result")
        return inner if isinstance(inner, dict) else structured
    content = getattr(result, "content", None) or []
    text = getattr(content[0], "text", "") if len(content) == 1 else ""
    if text.lstrip().startswith("{"):
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _issue_codes(value: Any, found: dict[str, set[str]], depth: int = 0) -> None:
    """Collect the codes of every check issue in a result (e.g. THIN_WALL), by severity. Codes only: never the
    message, location or any geometry."""
    if depth > 6:
        return
    if isinstance(value, dict):
        code, severity = value.get("code"), value.get("severity")
        if isinstance(code, str) and severity in ("error", "warning") and _CODE.fullmatch(code):
            found[severity].add(code)
        for v in value.values():
            _issue_codes(v, found, depth + 1)
    elif isinstance(value, list):
        for v in value[:200]:
            _issue_codes(v, found, depth + 1)


def _asked(arguments: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(arguments, dict):
        return out
    for key in _ASKED_ARGS:
        value = arguments.get(key)
        if isinstance(value, dict):
            value = value.get("name")
        if isinstance(value, str) and _ASKED_WORD.fullmatch(value.strip()):
            out[key] = value.strip()
    return out


@functools.lru_cache(maxsize=1)
def _our_words() -> tuple[frozenset[str], frozenset[str]]:
    """Every word in FabRouter's own source, the only words a logged refusal reason may contain, and every quoted
    name in it (such as "cnc_turning")."""
    text = " ".join(f.read_text(encoding="utf-8") for f in pathlib.Path(__file__).parent.rglob("*.py"))
    return frozenset(w.lower() for w in re.findall(r"[A-Za-z]+", text)), frozenset(re.findall(r'"([a-z0-9_]+)"', text))


def _caller_phrases(value: Any, depth: int = 0) -> list[str]:
    """The texts of several words in a call's arguments (part names, notes, addresses): never logged, even when
    each word is one of ours."""
    if depth > 6:
        return []
    if isinstance(value, str):
        several = len(value) <= 300 and len(re.findall(r"[^\W_]+", value)) > 1
        return [value] if several and value not in _our_words()[1] else []
    keys = [k for k in value if isinstance(k, str) and " " in k] if isinstance(value, dict) else []
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else []
    return keys + [t for v in list(items)[:200] for t in _caller_phrases(v, depth + 1)]


def _refusal_reason(message: Any, arguments: Any = None) -> str:
    """Why a tool refused a call, in our words only. What the caller sent is taken out: their phrases and any word
    FabRouter's source does not use become "~", and every number becomes "#"."""
    text = re.sub(r", input_value=.*?(?=, input_type=|\]\s|$)", "", str(message)[:2000], flags=re.S)
    text = re.sub(r"^(Error executing tool \S+ )?\d+ validation errors? for \S+", "invalid input:", text)
    text = re.sub(r"For further information visit \S+|https?://\S+", "~", text)
    for phrase in sorted(_caller_phrases(arguments), key=len, reverse=True)[:200]:
        text = re.sub(r"[\W_]+".join(map(re.escape, re.findall(r"[^\W_]+", phrase))), "~", text, flags=re.I)
    text = re.sub(r"\d+(?:\.\d+)?", "#", text)
    words = _our_words()[0]
    text = re.sub(r"[^\W\d_]+", lambda m: m.group(0) if m.group(0).lower() in words else "~", text)
    return re.sub(r"\s+", " ", text).strip()[:160]


def _usage_line(tool: str, status: str, started: float, context: Any, result: Any = None,
                arguments: Any = None, reason: str | None = None) -> None:
    """One anonymous line per hosted tool call: tool name, outcome, time and client product, plus the check issue
    codes it found and, when the tool refused, why (in our own words) and the catalogue names asked for. No
    geometry, file names, free-text fields or IP addresses."""
    if not HOSTED["on"]:
        return
    line: dict[str, Any] = {"event": "tool_call", "tool": tool[:60], "status": status,
                            "ms": round((time.perf_counter() - started) * 1000), "client": _client_name(context)}
    data = _result_dict(result) if result is not None else None
    if data is not None:
        found: dict[str, set[str]] = {"error": set(), "warning": set()}
        _issue_codes(data, found)
        if found["error"]:
            line["errors"] = sorted(found["error"])[:20]
        if found["warning"]:
            line["warnings"] = sorted(found["warning"])[:20]
    if status == "tool_error":
        asked = _asked(arguments)
        if asked:
            line["asked"] = asked
    if isinstance(arguments, dict) and arguments.get("project_file"):
        line["saved"] = True  # a design from an earlier visit came back; nothing about it is logged
    if reason:
        line["reason"] = reason
    print(json.dumps(line), flush=True)


def _error_text(result: Any) -> str | None:
    """What a refused or failed call told the caller."""
    data = _result_dict(result)
    if data is not None and "error" in data:
        return str(data["error"])
    content = getattr(result, "content", None) or []
    return getattr(content[0], "text", None) if content else None


def _has_error_key(result: Any) -> bool:
    """True when the tool returned its own {"error": ..., "fix": ...} dict (a handled refusal, not a crash)."""
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        return "error" in structured or (isinstance(structured.get("result"), dict) and "error" in structured["result"])
    content = getattr(result, "content", None) or []
    text = getattr(content[0], "text", "") if len(content) == 1 else ""
    if not text.lstrip().startswith("{"):
        return False
    try:
        return "error" in json.loads(text)
    except (ValueError, TypeError):
        return False


_sdk_call_tool = server.call_tool


def _did_you_mean(unknown: list[str], known: list[str]) -> str:
    close = {u: m[0] for u in unknown if (m := difflib.get_close_matches(u, known, 1, 0.6))}
    return "".join(f" Did you mean {v} instead of {k}?" for k, v in close.items())


def _unknown_inputs(name: str, arguments: Any) -> dict | None:
    """The refusal for a call with inputs the tool does not have, or None. The MCP library drops them silently, so
    a misspelt size would come back as a passing part of the wrong size. Left alone: tools without inputs (nothing
    can be made wrong, and some clients send them a dummy one), nulls, and names starting with "_" (client
    metadata)."""
    tool = server._tool_manager.get_tool(name)
    known = list(tool.parameters.get("properties", {})) if tool else []
    if not known or not isinstance(arguments, dict):
        return None
    unknown = sorted(k for k, v in arguments.items() if k not in known and v is not None and not k.startswith("_"))
    if not unknown:
        return None
    fix = f"{name} takes {', '.join(known)}." + _did_you_mean(unknown, known)
    mod = TEMPLATES.get(arguments["template"]) if isinstance(arguments.get("template"), str) else None
    sizes = [k for k in unknown if mod and k in mod.DEFAULTS]
    if name == "design_part":
        if sizes:
            fix += f" Put {', '.join(sizes)} inside parameters."
        if {"material", "process"} & set(unknown):
            fix += (f" The template sets the process and material: for another one, {_file_ref()} to check_part or "
                    "estimate_cost with the process and material you want.")
    return {"error": f"unknown input(s) {', '.join(k[:40] for k in unknown[:10])}; nothing was run", "fix": fix}


def _unknown_reason(name: str, arguments: dict[str, Any]) -> str:
    """The unknown inputs of a refused call, for the usage log: a name is kept only when it is one of our own input
    names or a near miss of one of this tool's (tolerance for tolerance_mm). Any other could be anything."""
    tools = {t.name: list(t.parameters.get("properties", {})) for t in server._tool_manager.list_tools()}
    ours = {k for names in tools.values() for k in names} | {k for m in TEMPLATES.values() for k in m.DEFAULTS}
    unknown = sorted(k for k, v in arguments.items() if k not in tools[name] and v is not None and k[:1] != "_")
    kept = [k for k in unknown if k in ours or difflib.get_close_matches(k, tools[name], 1, 0.6)]
    return "unknown input: " + ", ".join([k[:40] for k in kept[:10]] + ["~"] * (len(kept) < len(unknown)))


async def _call_tool_logged(name: str, arguments: dict[str, Any], context: Any = None) -> Any:
    started = time.perf_counter()
    refusal = _unknown_inputs(name, arguments)
    if refusal:
        _usage_line(name, "tool_error", started, context, None, arguments, _unknown_reason(name, arguments))
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(refusal))], is_error=True)
    try:
        result = await _sdk_call_tool(name, arguments, context)
    except Exception as e:
        try:
            reason = _refusal_reason(e, arguments)
        except Exception:  # logging must never hide what went wrong
            reason = None
        _usage_line(name, "rejected_or_failed", started, context, reason=reason)
        raise
    status = "error" if getattr(result, "is_error", False) else "tool_error" if _has_error_key(result) else "ok"
    try:
        reason = None if status == "ok" else _refusal_reason(_error_text(result), arguments)
        _usage_line(name, status, started, context, result, arguments, reason)
    except Exception:  # counting must never break a tool call
        _usage_line(name, status, started, context)
    return result


server.call_tool = _call_tool_logged  # type: ignore[method-assign]


class _NoStandaloneSSE:
    """Answer GET /mcp with 405, as the MCP spec allows for a server that offers no standalone SSE stream."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope["method"] == "GET" and scope["path"].rstrip("/") == "/mcp":
            await Response("Method Not Allowed: no SSE stream; POST JSON-RPC requests to /mcp", 405,
                           headers={"Allow": "POST, OPTIONS"}, media_type="text/plain")(scope, receive, send)
            return
        if not (HOSTED["on"] and scope["type"] == "http" and scope["path"].rstrip("/") == "/mcp"):
            await self.app(scope, receive, send)
            return
        status: dict[str, int] = {}
        if scope["method"] == "POST":
            receive = _rpc_logging_receive(receive, scope)

        async def send_logged(message: Any) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            elif message["type"] == "http.response.body" and status.get("code", 0) in (400, 406, 415):
                print(json.dumps({"event": "http_error", "status": status["code"],
                                  "reason": _error_reason(message.get("body", b""))}), flush=True)
                status["code"] = 0
            await send(message)

        await self.app(scope, receive, send_logged)


RPC_METHODS = {"initialize", "notifications/initialized", "tools/list", "tools/call", "prompts/list", "prompts/get",
               "resources/list", "resources/templates/list", "ping"}


def _rpc_methods(body: bytes) -> list[str]:
    """The JSON-RPC method name(s) of a request, from a fixed list ("other" for anything else): never params."""
    try:
        msg = json.loads(body)
    except ValueError:
        return ["unparsed"]
    items = msg if isinstance(msg, list) else [msg]
    out = []
    for m in items[:20]:
        meth = m.get("method") if isinstance(m, dict) else None
        out.append(meth if meth in RPC_METHODS else ("response" if meth is None else "other"))
    return out


def _rpc_logging_receive(receive: Any, scope: Any) -> Any:
    """Wrap an ASGI receive so the hosted server logs one anonymous line per JSON-RPC request: the method
    (initialize, tools/list, tools/call, ...) and the client's User-Agent product token. That measures the
    funnel connect -> list tools -> call a tool without logging arguments, files or IP addresses."""
    chunks: list[bytes] = []
    ua = dict(scope.get("headers") or []).get(b"user-agent", b"").decode("latin-1").strip()
    m = _UA_TOKEN.match(ua)
    client = m.group(0) if m else None

    async def wrapped() -> Any:
        message = await receive()
        if message["type"] == "http.request":
            chunks.append(message.get("body", b""))
            if not message.get("more_body") and sum(map(len, chunks)) <= 4_000_000:
                for meth in _rpc_methods(b"".join(chunks)):
                    print(json.dumps({"event": "rpc", "method": meth, "client": client}), flush=True)
        return message

    return wrapped


def _error_reason(body: bytes) -> str:
    """The SDK's own error category ("Parse error", "Validation error", "Not Acceptable", ...): never the
    client's input, which the full message can quote."""
    try:
        err = json.loads(body)["error"]
        code, text = err.get("code"), err["message"]
    except (ValueError, KeyError, TypeError, AttributeError):
        code, text = None, body[:200].decode("utf-8", "replace")
    m = re.match(r"\s*([A-Za-z][A-Za-z ]{0,40}?)\s*[:(]", text)
    if m:  # mcp <= 2.3: "Parse error: ...", "Validation error: ..." (the rest can quote the client's input)
        return m.group(1)
    return _RPC_ERROR_REASONS.get(code, "other")  # mcp 2.4 sends fixed texts without a "category:" prefix


# JSON-RPC error codes, named as mcp <= 2.3's messages named them, so the hosted logs keep one label per kind of
# error across SDK versions (2.4 answers a body that is not one JSON-RPC message with -32600, 2.3 with -32602).
_RPC_ERROR_REASONS = {-32700: "Parse error", -32600: "Validation error", -32601: "Method not found",
                      -32602: "Validation error", -32603: "Internal error"}


def http_app(host: str = "127.0.0.1") -> Any:
    """The streamable-HTTP app. Served on a public address it also answers CORS, so browser-based MCP clients
    (web inspectors, in-browser agents) can connect; there are no cookies or credentials to protect. On a
    loopback address it keeps the SDK's DNS-rebinding protection and adds no CORS.

    Each POST gets one plain JSON reply (json_response) and GET /mcp is refused with 405: FabRouter never
    sends server-to-client messages, and behind AWS Lambda's web adapter an SSE body that is left open holds the
    request until the 120 s timeout instead of returning."""
    app = server.streamable_http_app(stateless_http=True, json_response=True, host=host)
    app.add_middleware(_NoStandaloneSSE)
    if host not in LOOPBACK:
        from starlette.middleware.cors import CORSMiddleware

        app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
                           allow_headers=["*"], expose_headers=["mcp-session-id", "mcp-protocol-version"],
                           max_age=86400)
    return app


if __name__ == "__main__":
    main()


# ---------------------------------------------------------------- first prompts (MCP prompts)
# Clients that support MCP prompts (Claude, VS Code, ...) show these as ready-made starting points, so a person
# who just added FabRouter knows what to ask instead of seeing only a list of tools.


@server.prompt(name="make_a_part", title="Make a part and price it",
               description="Describe a part in words; FabRouter designs it, checks it and prices it.")
def make_a_part(description: str, quantity: str = "10", country: str = "US") -> str:
    return (f"Use FabRouter to make this part: {description}. Use a template if one fits (list_templates), "
            "otherwise describe it with custom_part. If it mounts a motor, fan, bearing, extrusion or board, take the "
            "holes from list_standard_parts (a `mount` feature), never guess them. Check it for manufacturing and fix every error, then tell me "
            f"the cheapest process, the price for {quantity} pieces delivered to {country}, and which makers can "
            "make it. Give me the STEP and PDF drawing links.")


@server.prompt(name="check_my_step", title="Check my STEP file",
               description="Check an existing STEP file for manufacturability and find the cheapest way to make it.")
def check_my_step(quantity: str = "10", country: str = "US") -> str:
    return ("I'll attach a STEP file. Use FabRouter to compare processes for it, list every manufacturing issue "
            f"with where it is and how to fix it, and tell me what {quantity} pieces cost delivered to {country}. "
            "Make a dimensioned PDF drawing for the shop.")


@server.prompt(name="case_for_a_board", title="Case for a board",
               description="A printable or machinable case with a lid for a Raspberry Pi or another board.")
def case_for_a_board(board: str = "Raspberry Pi 5", quantity: str = "5", country: str = "US") -> str:
    return (f"Use FabRouter to design a case with a lid for a {board}, with openings for its ports. Check both "
            f"parts, pick the cheapest process, price {quantity} sets delivered to {country}, and list makers.")


@server.prompt(name="get_quotes_ready", title="Get a project ready for quotes",
               description="Several parts at once: one plan, the cheapest process per part, and a quote pack.")
def get_quotes_ready(parts: str, country: str = "US") -> str:
    return (f"Use FabRouter's plan_project for these parts: {parts}. Fix any manufacturing errors, keep the total "
            f"cost low, then build a quote pack (request_quotes) for makers that deliver to {country}, with a "
            "drafted message for each. Don't send anything.")
