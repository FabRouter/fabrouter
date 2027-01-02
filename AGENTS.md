# AGENTS.md

Guidance for AI agents working on this repository. To *use* FabRouter (not change it), see
[docs/agent-setup.md](docs/agent-setup.md).

## What this is

FabRouter is an MCP server (Python, CadQuery) that turns an AI agent's part design into files a
manufacturer can quote: manufacturability checks, STEP/STL, PDF drawings, price estimates,
assembly fit, makers and quote packs. The same repository is also a plugin marketplace that
bundles FabRouter's agent skills with the hosted server.

## Layout

```
src/fabrouter/
  server.py        MCP tools (FastMCP); `main()` serves stdio or --http
  cli.py           the `fabrouter` command: add/remove -> install.py, ci -> ci.py, stl-to-step -> stl_step, anything else -> server.main
  ci.py            `fabrouter ci`: what a change did to a repository's parts, as a report
  install.py       `fabrouter add/remove --client X`: writes agents' MCP configs (no heavy imports)
  checker.py       per-process rules (PROCESS_RULES) and the full check
  dfm.py           geometric checks: walls, corners, holes, overhangs, tool access, webs, voids
  sheet.py         bends, flanges, flat patterns (DXF)
  pricing.py       cost model (estimates, not quotes)
  drawing.py       A3 PDF shop drawings
  assembly.py      collisions and clearances
  callouts.py      threads, fits, single-feature tolerances
  circles.py       full circles and hole walls, whole or split into pieces (holes from other CAD kernels)
  mesh.py          STL/3MF meshes as solids for the 3D-printing checks (numpy wall rays)
  stl_step/        STL/3MF to STEP: repair.py (faces an export left out), surfaces.py + ruled.py (lofts) + swept.py (walls along an outline) + patches.py (smooth areas) + solid.py (exact), then vendored Refit; fit.py measures every result
  _vendor/         third-party code, unchanged except where its README says so (Refit, MIT)
  parts/           templates: DEFAULTS, META, make(), rule checks
  makers.json      makers directory (public, sourced info only)
tests/             pytest; tests/test_docs.py keeps README/llms.txt/server.json in step with the code
llms.txt           tool and template reference for agents
server.json        MCP Registry entry
.claude-plugin/marketplace.json    Claude Code / skills.sh marketplace
.agents/plugins/marketplace.json   Codex marketplace
.cursor-plugin/marketplace.json    Grok Build (formerly Cursor) marketplace
llms-install.md                    install steps for Cline and other agents
gemini-extension.json              Gemini CLI extension (hosted server + context)
plugins/fabrouter/                 the plugin: manifests, .mcp.json, skills/, assets/
docs/agent-setup.md                setup guide written for agents
scripts/directory/                 the public project directory: projects.json -> measure.py -> pages.py -> gh-pages/projects
action.yml, scripts/action/        GitHub Action: runs `fabrouter ci` on pull requests (docs/github-action.md)
```

## Working on it

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q
```

- Checks are advice: never change the user's geometry, and every issue needs `code`, `severity`,
  `message` and `fix` (plus `location_mm` where there is one).
- Every new tool must appear in `llms.txt` as `` `name(`` and in the README tools table;
  every template in both, with all its parameters in `llms.txt`. `tests/test_docs.py` enforces it.
- Skills in `plugins/fabrouter/skills/` quote limits from `checker.py`, `dfm.py` and `sheet.py`.
  If you change a limit, change the skill too.
- The hosted server never runs user code (`build_part` refuses when `HOSTED["on"]`).
- Commits are signed off (`git commit -s`, see CONTRIBUTING.md). Work on a branch; never push to `main`.

## Versions and releases

The version must match everywhere it appears: `pyproject.toml`, `src/fabrouter/__init__.py`,
`server.json` (twice), and the plugin manifests (`.claude-plugin/marketplace.json`,
`plugins/fabrouter/.claude-plugin/plugin.json`, `plugins/fabrouter/.codex-plugin/plugin.json`,
`.cursor-plugin/marketplace.json`, `plugins/fabrouter/.cursor-plugin/plugin.json`,
`gemini-extension.json`, and the skills' `metadata.version`). `tests/test_docs.py` checks them.

A GitHub release publishes to PyPI (`publish.yml`); once PyPI has it, `mcp-registry.yml`
registers the same version in the MCP Registry. The hosted server is deployed separately.
