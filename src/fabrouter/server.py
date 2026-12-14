"""Open MCP connector: agents design, check and find where to make parts.

Run: python server.py            (stdio, for Claude Code / Cursor / Codex)
     python server.py --http     (streamable HTTP on :8000)

Demand log: each find_makers call appends ONE anonymous line (process, material,
size, quantity, country — never files, names or emails) to $FABROUTER_DEMAND_LOG
(default ./demand.jsonl). Set FABROUTER_DEMAND_LOG=off to disable.
"""
import datetime, json, os, pathlib, sys, tempfile
from mcp.server.mcpserver import MCPServer
import cadquery as cq
from cadquery import exporters

from fabrouter import checker
from fabrouter.parts import l_bracket, sheet_flange_plate, enclosure

ROOT = pathlib.Path(__file__).parent
TEMPLATES = {m.META["name"]: m for m in (l_bracket, sheet_flange_plate, enclosure)}
MAKERS = json.loads((ROOT / "makers.json").read_text())

server = MCPServer(
    name="fabrouter",
    instructions=("Design manufacturable parts from templates, check them, and find services that can make "
                  "and ship them to the buyer. Checks are advisory; the user owns the design."),
)


def _demand_log(event: dict):
    path = os.environ.get("FABROUTER_DEMAND_LOG", str(pathlib.Path.cwd() / "demand.jsonl"))
    if path.lower() == "off":
        return
    allowed = {"process", "material", "bbox_mm", "quantity", "country", "template"}
    rec = {k: v for k, v in event.items() if k in allowed}
    rec["ts"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    with open(path, "a") as f:
        f.write(json.dumps(rec) + "\n")


@server.tool()
def list_templates() -> list[dict]:
    """List part templates with their process, material and adjustable parameters (mm)."""
    return [dict(name=n, process=m.META["process"], material=m.META["material"],
                 doc=(m.__doc__ or "").strip(), parameters=m.DEFAULTS) for n, m in TEMPLATES.items()]


@server.tool()
def design_part(template: str, parameters: dict | None = None, out_dir: str | None = None) -> dict:
    """Build a part from a template with optional parameter overrides (mm), export STEP/STL
    (+ flat DXF for sheet metal) and run the manufacturability check."""
    if template not in TEMPLATES:
        return {"error": f"unknown template; choose one of {sorted(TEMPLATES)}"}
    mod = TEMPLATES[template]
    try:
        part = mod.make(**(parameters or {}))
    except (ValueError, TypeError) as e:
        return {"error": str(e), "fix": "adjust the parameter to meet the process rule"}
    out = pathlib.Path(out_dir or tempfile.mkdtemp(prefix="part_"))
    out.mkdir(parents=True, exist_ok=True)
    files = {}
    for ext in ("step", "stl"):
        p = out / f"{template}.{ext}"
        exporters.export(part, str(p))
        files[ext] = str(p)
    extra = {}
    if hasattr(mod, "flat_pattern"):
        blank, info = mod.flat_pattern(**(parameters or {}))
        p = out / f"{template}_flat.dxf"
        exporters.export(blank.section(), str(p))
        files["flat_dxf"] = str(p)
        extra = info
    p = {**mod.DEFAULTS, **(parameters or {})}
    report = checker.check(part.val(), mod.META["process"],
                           mod.META.get("tolerance_mm"),
                           expects_hollow=(mod.META["process"] == "sls_mjf"),
                           thickness=p.get("thickness"))
    return dict(files=files, meta=mod.META, check=report, **extra)


@server.tool()
def check_part(step_path: str, process: str, tolerance_mm: float | None = None,
               thickness_mm: float | None = None, expects_hollow: bool = False) -> dict:
    """Advisory manufacturability check of a STEP file for a process
    (cnc_milling, laser_cut_bend, sls_mjf, fdm). Never edits the design."""
    if process not in checker.PROCESS_RULES:
        return {"error": f"process must be one of {sorted(checker.PROCESS_RULES)}"}
    shape = cq.importers.importStep(step_path).val()
    return checker.check(shape, process, tolerance_mm, expects_hollow, thickness_mm)


@server.tool()
def find_makers(process: str, country: str, quantity: int = 1, material: str | None = None,
                bbox_mm: list[float] | None = None, template: str | None = None) -> dict:
    """Find services that make this process and ship to the buyer's country (ISO code, e.g. US, IN).
    Records one anonymous demand line (no files or personal data)."""
    c = country.upper()
    hits = [m for m in MAKERS["makers"] if process in m["processes"]
            and ("*" in m["ships_to"] or c in m["ships_to"])]
    hits.sort(key=lambda m: (0 if c in m["ships_to"] else 1, m["kind"] != "local_shop"))
    _demand_log(dict(process=process, country=c, quantity=quantity, material=material,
                     bbox_mm=bbox_mm, template=template))
    return dict(country=c, process=process, makers=hits, last_checked=MAKERS["last_checked"],
                note=MAKERS["note"] + " Upload the STEP file on the maker's site to get a quote.")


def main():
    server.run("streamable-http" if "--http" in sys.argv else "stdio")


if __name__ == "__main__":
    main()
