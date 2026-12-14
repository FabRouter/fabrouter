# FabRouter

**Your agent designs it. FabRouter gets it made.**

FabRouter gives AI agents (Claude Code, Cursor, Codex, ChatGPT and others) what they need to turn a prompt into a real part:

- **Part templates** that encode manufacturing rules, so agents design parts a shop can actually make.
- **A manufacturability checker** that catches the silent failures, such as a "hollow" enclosure that exported as a solid block, wrong units, or holes too small for the process.
- **A makers directory** of services that make that process and ship to your country.

It's open source (Apache-2.0) and free, and it runs locally as an MCP server.

> Status: early alpha. Three templates, four processes, seven makers. Contributions welcome.

## Quick start

```bash
pip install fabrouter
claude mcp add fabrouter -- fabrouter        # Claude Code
```

For other MCP clients, run `fabrouter` (stdio) or `fabrouter --http` (streamable HTTP on :8000).

Then ask your agent:

> "Design a 2 mm steel mounting plate, 120 mm long with a 20 mm flange, check it, and tell me who can make 10 in India."

## Tools

| Tool | What it does |
|---|---|
| `list_templates` | Templates with their process, material and adjustable parameters |
| `design_part` | Builds a part from a template, exports STEP/STL (plus a flat DXF for sheet metal), and runs the checker |
| `check_part` | Advisory check of any STEP file for `cnc_milling`, `laser_cut_bend`, `sls_mjf` or `fdm` |
| `find_makers` | Services offering that process that ship to your country, with links to upload and quote |

Checks are advice. FabRouter never changes your geometry, and the design stays your responsibility.

## Templates

| Template | Process | Rules enforced |
|---|---|---|
| `l_bracket` | CNC, 6061 aluminium | Inner radius ≥ 3 mm, wall ≥ 1.5 mm, hole-to-edge distance |
| `sheet_flange_plate` | Laser cut and bend, 2 mm steel | Bend radius ≥ thickness, flange ≥ 4× thickness, hole clearance from bend, K-factor flat pattern |
| `enclosure` | SLS/MJF nylon | Wall ≥ 1 mm, boss ≥ 2× hole size; built with an explicit cut, not `shell()` |

## Checker from the command line

```bash
fabrouter-check part.step --process sls_mjf --expects-hollow
```

## Demand log (privacy)

Each `find_makers` call writes **one anonymous line** to `demand.jsonl` in the working directory: the process, material, bounding box, quantity and country. It never records files, names or contact details. Set `FABROUTER_DEMAND_LOG=off` to turn it off, or point it at another path.

## Contributing

New templates, checker rules and makers are the most useful contributions. See [CONTRIBUTING.md](CONTRIBUTING.md). Commits need a DCO sign-off (`git commit -s`).

## Licence

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
