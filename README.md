<!-- mcp-name: io.github.FabRouter/fabrouter -->
# FabRouter

**Your agent designs it. FabRouter gets it made.**

FabRouter gives AI agents (Claude Code, Cursor, Codex, ChatGPT and others) what they need to turn a prompt into a real part:

- **Build from your agent's own code**: CadQuery or build123d scripts become STEP, STL and a PDF drawing in one call.
- **A real manufacturability check for any part**: thin walls, sheet parts of uneven thickness, sharp internal corners a mill can't cut, tiny radii, deep holes, non-lathe geometry, FDM overhangs and the best print orientation. Every issue says where it is (x, y, z) and how to fix it.
- **Process choice**: checks a part against every process and recommends the cheapest one it passes.
- **Whole projects in one call**: give it every part of a build (templates, STEP files or code); it checks each, makes the drawings, says what blocks the order, and lists makers that can make all of it and ship to you.
- **Part templates** that encode manufacturing rules, so agents design parts a shop can actually make.
- **Dimensioned PDF shop drawings**: third-angle views, overall dimensions, a hole table with depths, notes and a title block.
- **A makers directory** of services that make that process and ship to your country.

It's open source (Apache-2.0) and free, and it runs locally as an MCP server.

> Status: alpha. Works on any part your agent designs, plus six ready-made templates. Contributions welcome.

## Quick start

```bash
pip install fabrouter
claude mcp add fabrouter -- fabrouter        # Claude Code
```

For other MCP clients, run `fabrouter` (stdio) or `fabrouter --http` (streamable HTTP on :8000).

Then ask your agent:

> "Design a mount for a NEMA 23 motor, a 10 mm drive shaft and a PETG cover for my 70×50 mm PCB. Check everything, fix any problems, and tell me who can make 5 sets in India."

## Tools

| Tool | What it does |
|---|---|
| `build_part` | Runs your CadQuery/build123d code (it sets `result`), exports STEP, STL and a PDF drawing, picks the process (`auto`) and runs the full check. Local server only |
| `plan_project` | Every part of a build in one call (templates, STEP or code): per-part process, files and located issues; what blocks the order; makers that can make everything and ship to your country |
| `check_part` | Full located check of any STEP file for `cnc_milling`, `cnc_turning`, `laser_cut_bend`, `sls_mjf` or `fdm` |
| `compare_processes` | Checks a STEP against every process and recommends the cheapest it passes (`material_class` metal/plastic) |
| `make_drawing` | Dimensioned PDF shop drawing for any STEP |
| `list_templates` | Templates with their process, material and adjustable parameters |
| `design_part` | Builds a part from a template, exports STEP, STL, a PDF drawing (plus a flat DXF for sheet metal), and runs the checker |
| `find_makers` | Services offering that process that ship to your country, with links to upload and quote |

Checks are advice. FabRouter never changes your geometry, and the design stays your responsibility.

## Templates

| Template | Process | Rules enforced |
|---|---|---|
| `l_bracket` | CNC, 6061 aluminium | Inner radius ≥ 3 mm, wall ≥ 1.5 mm, hole-to-edge distance |
| `sheet_flange_plate` | Laser cut and bend, 2 mm steel | Bend radius ≥ thickness, flange ≥ 4× thickness, hole clearance from bend, K-factor flat pattern |
| `enclosure` | SLS/MJF nylon | Wall ≥ 1 mm, boss ≥ 2× hole size; built with an explicit cut, not `shell()` |
| `motor_plate` | Laser cut, 3 mm aluminium | NEMA 17/23 pilot and screw pattern, holes ≥ thickness, edge distance |
| `standoff` | CNC turning | Wall ≥ 0.8 mm, length ≤ 8× diameter, chamfer ≤ half the wall |
| `pcb_enclosure` | FDM (PETG) | Sized around your PCB: wall ≥ 1.2 mm, M3 bosses, connector cutout that must fit the end wall |

## Command line

```bash
fabrouter-check part.step --process sls_mjf --expects-hollow
fabrouter-drawing part.step part.pdf --name bracket --material "Al 6061-T6" --qty 5 --tolerance 0.1
```

## Hosting

`fabrouter --http` serves streamable HTTP at `/mcp`, generated files at `/files/<id>/<name>` (expire after `FABROUTER_FILE_TTL_HOURS`, default 24) and a health check at `/healthz`. In hosted mode the server ignores caller-supplied paths: STEP files to check are sent as `step_base64` (max 3 MB). A `Dockerfile` is included; set `FABROUTER_PUBLIC_URL` to the address clients use.

## Demand log (privacy)

Each `find_makers` call writes **one anonymous line** to `demand.jsonl` in the working directory: the process, material, bounding box, quantity and country. It never records files, names or contact details. Set `FABROUTER_DEMAND_LOG=off` to turn it off, or point it at another path.

## Contributing

New templates, checker rules and makers are the most useful contributions. See [CONTRIBUTING.md](CONTRIBUTING.md). Commits need a DCO sign-off (`git commit -s`).

## Licence

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
