# FabRouter setup: AI agents start here

You are an AI agent and someone asked you to set up FabRouter. Do it yourself with the steps
below, then report the result in one line. Ask the person only if a step needs something you
cannot do (installing an app, signing in, restarting their editor).

FabRouter needs no account, no API key and no sign-in.

## 1. Decide hosted or local

- **Hosted (default):** `https://fabrouter.vbottechnologies.com/mcp`, streamable HTTP. Every tool
  works except `build_part`: it does not run code, so new parts come from templates, a no-code `custom_part` spec,
  or STEP files.
  A template or STEP missing a hole, slot or rectangular pocket/cutout does not need code either:
  `design_part`'s/`plan_project`'s `features` argument, or `edit_part` on a STEP, work hosted too.
  Up to 60 requests a minute.
- **Local:** needs Python 3.10+ and `pip install fabrouter`. Adds `build_part`, which turns
  CadQuery/build123d code into a checked part. Choose it if the person wants custom geometry
  from code, or wants nothing to leave their machine.

## 2. Connect the server

Find your client below and run its command. If Python is available, `fabrouter add` does it for
most clients and keeps their other settings:

```bash
pip install fabrouter
fabrouter add --list                  # client ids, and which are installed here
fabrouter add --client <id>           # hosted server
fabrouter add --client <id> --local   # local server
fabrouter add --client <id> --dry-run # show the change, make none
```

| Client | Hosted | Notes |
|---|---|---|
| Claude Code | `claude mcp add --transport http -s user fabrouter https://fabrouter.vbottechnologies.com/mcp` | Or the plugin, which adds skills too: `claude plugin marketplace add FabRouter/fabrouter` then `claude plugin install fabrouter@fabrouter` |
| Codex | `codex mcp add fabrouter --url https://fabrouter.vbottechnologies.com/mcp` | **Prefer the local server:** `pip install fabrouter && fabrouter add --client codex --local`. Codex writes its own CadQuery/build123d code and only the local server runs it (`build_part`). Plugin: `codex plugin marketplace add https://github.com/FabRouter/fabrouter.git`, `codex plugin add fabrouter@fabrouter` |
| Gemini CLI | `gemini mcp add -s user -t http fabrouter https://fabrouter.vbottechnologies.com/mcp` | Or the extension: `gemini extensions install https://github.com/FabRouter/fabrouter` |
| Grok Build (formerly Cursor) | `fabrouter add --client cursor` | Writes `~/.cursor/mcp.json` (`--project .` for `.cursor/mcp.json`) |
| VS Code (Copilot) | `fabrouter add --client vscode` | Or Command Palette → "MCP: Add Server" → HTTP → the URL |
| Windsurf | `fabrouter add --client windsurf` | Writes `~/.codeium/windsurf/mcp_config.json` |
| opencode | `fabrouter add --client opencode` | Writes `~/.config/opencode/opencode.json` |
| Grok Build in the terminal | `grok mcp add --transport http fabrouter https://fabrouter.vbottechnologies.com/mcp` | grok.com: Connectors → New connector → Custom → the URL |
| Pi | `pi mcp add fabrouter --url https://fabrouter.vbottechnologies.com/mcp` | |
| Hermes | `hermes config set mcp_servers.fabrouter.url https://fabrouter.vbottechnologies.com/mcp` | |
| claude.ai, Claude Desktop | The person adds it: [FabRouter in the connector directory](https://claude.ai/directory/connectors/fabrouter), or Settings → Connectors → Add custom connector → the URL | `fabrouter add --client claude-desktop --local` adds the local server |
| ChatGPT | The person adds it: chatgpt.com/plugins → + → Add custom MCP server → the URL, authentication none | |
| Anything else | Use the URL as a streamable-HTTP MCP server, or run `fabrouter` (stdio) | |

Skills for agents without a plugin system (Grok Build (formerly Cursor), Copilot, Windsurf, Cline, Goose, Zed and
others), from [skills.sh](https://skills.sh):

```bash
npx skills add FabRouter/fabrouter --agent <agent-id>
```

Most clients load new servers only after a restart or reload. Say so if yours does.

## 3. Verify

Call `list_templates`. It should return eight templates (`l_bracket`, `motor_plate`, ...). If the
tool is missing, the client has not loaded the server yet: reload it, or check the config file
the step above wrote.

## 4. Report

One line, for example:

- `✓ FabRouter connected (hosted). Try: "Design a NEMA 17 motor plate in 3 mm aluminium and price 10."`
- `⚠ FabRouter added to Grok Build (formerly Cursor)'s config; restart it to load it.`
- `✗ Could not connect: <the error>. Next: <what the person should do>.`

## Using it

Load the `fabrouter` skill if you have it, or read https://fabrouter.github.io/fabrouter/llms.txt.
In short: `list_templates` → `design_part`, or `check_part` for a STEP; `compare_processes` /
`estimate_cost`; `plan_project` for several parts; `edit_part` (or `features` on `design_part`/
`plan_project`) to add a hole, slot or pocket without code; `request_quotes` for a quote pack. Fix
every issue with severity `error`. Prices are estimates. FabRouter never sends anything to a maker.

If the part was modelled or imported with another CAD tool's MCP server (Blender, FreeCAD,
Fusion, ...), export the right format there first and load the `fabrouter-cad-handoff` skill, or
read [docs/recipes/](recipes/) for the exact chain: [MCP for Blender](recipes/blender.md) (STL/3MF
for `fdm`/`sls_mjf`), [FreeCAD MCP](recipes/freecad.md) (STEP, any process), and
[Autodesk Fusion's MCP](recipes/fusion.md) (a short note -- not documented yet).
