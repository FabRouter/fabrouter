<!-- mcp-name: io.github.FabRouter/fabrouter -->
# FabRouter

[![FabRouter MCP server](https://glama.ai/mcp/servers/FabRouter/fabrouter/badges/score.svg)](https://glama.ai/mcp/servers/FabRouter/fabrouter)

**Your agent designs it. FabRouter makes it shop-ready.** Find out if a part can be CNC machined, 3D printed or cut from sheet metal, what to fix, roughly what it costs and who can make it.

![You ask your AI agent for 10 motor plates and 40 standoffs; FabRouter designs the plate, checks it for laser cutting, and prices the whole order](https://raw.githubusercontent.com/FabRouter/fabrouter/main/docs/images/demo.gif)

**No agent? Try it in your browser:** [fabrouter.vbottechnologies.com/app](https://fabrouter.vbottechnologies.com/app). Drop a STEP file (or a whole assembly) and get checks, a shop drawing, a price range, tolerances, the hardware list and shops that ship to you. No CAD file? Pick a part there (Raspberry Pi case, electronics box, motor plate, brackets, spacers, knobs), set the sizes and share the link. Free, no sign-up.

FabRouter gives AI agents (Claude Code, Grok Build (formerly Cursor), Codex, ChatGPT and others) what they need to turn a prompt into a real part:

- **Build from your agent's own code**: CadQuery or build123d scripts become STEP, STL and a PDF drawing in one call.
- **Turn an STL into real CAD**: a STEP file with flat faces, holes and fillets instead of triangles, measured against the mesh before you get it. [In the browser](https://fabrouter.vbottechnologies.com/stl-to-step), from an agent, or `fabrouter stl-to-step part.stl`.
- **Check a quote you already have**: paste a shop's price and FabRouter says whether it is low, in range or high for that part, what explains it, and what to ask the shop.
- **Stop paying for tolerances you don't need**: FabRouter says which holes need a fit or thread class and which a general ISO 2768 tolerance covers, and what a blanket tight tolerance adds to the price.
- **Send the whole design**: an assembly STEP from any CAD tool is split into its parts (identical copies counted), then every part is checked and priced in one plan.
- **See what was built**: every part also comes back with a shaded preview image (`preview_png`), so the agent and you can catch a wrong shape before paying for it.
- **Real hole patterns for real parts**: a `mount` feature places the holes of a NEMA motor, fan, bearing seat, aluminium extrusion or Raspberry Pi from their standards, instead of guessed dimensions.
- **Sheet metal that unfolds**: bent sheet parts come with a flat-pattern DXF (bend lines on their own layer) and bend checks: sharp bends, flanges too short to bend, holes too close to a bend.
- **Threads, fits and critical features**: say `M3x0.5` or `H7` on a hole, or ±0.02 on one pocket; it goes on the drawing, is checked against the process, and is priced. Holes at tap-drill size get a nudge to say whether they are threaded.
- **A real manufacturability check for any part**: thin walls, sheet parts of uneven thickness, sharp internal corners a mill can't cut, tiny radii, deep holes, holes too close to an edge, undercuts and the number of machining setups, sealed internal cavities, non-lathe geometry, FDM overhangs and the best print orientation, plus a mass estimate. Every issue says where it is (x, y, z) and how to fix it.
- **Instant price estimates**: a rough price range per part and per order in your currency, price breaks from 1 to 500 pieces, what drives the cost (extra setups, tight tolerances, tiny radii), so an agent can redesign for cost before asking for quotes. It is a transparent cost model, not a quote: checked against 29 real instant quotes from 7 sites (Dec 2026), 26 fell inside its range.
- **Process choice**: checks a part against every process and recommends the cheapest one it passes cleanly and can hold your tolerance, and says why the others lost.
- **Assembly fit check**: collisions, gaps too tight to assemble and parts that touch nothing, each located.
- **Whole projects in one call**: give it every part of a build (templates, STEP files or code); it checks and prices each, makes the drawings, says what blocks the order, and lists makers that can make all of it and ship to you.
- **Part templates** that encode manufacturing rules, so agents design parts a shop can actually make.
- **Dimensioned PDF shop drawings**: third-angle views, overall dimensions, a hole table with depths, notes and a title block.
- **A makers directory**: global services plus 29 Indian shops checked on their own websites (Hyderabad, Mumbai, Bengaluru, Pune, Delhi NCR, Chennai, Ahmedabad, Vadodara and online), your city first.
- **Quote packs**: one zip with every STEP, drawing and an RFQ sheet, plus a ready-to-paste message for each maker. Nothing is ever sent for you.

It's open source (Apache-2.0) and free, and it runs locally as an MCP server.

> Status: alpha. Works on any part your agent designs, plus eight ready-made templates. Contributions welcome.

## What to ask

Once FabRouter is connected, ask your agent in plain words, for example:

- "Design a mounting bracket for a NEMA 17 motor, check it and tell me what 10 cost delivered to Germany."
- "Here's my STEP file. What's wrong with it for CNC, and what's the cheapest way to make 20?"
- "Make a case with a lid for my Raspberry Pi 5 and find someone who can print 5 in the US."
- "A 100 x 60 x 3 mm aluminium plate with four M4 holes in the corners and a 40 mm slot: drawing and price."
- "I need these three parts for a robot arm. Plan them, keep the cost down and get a quote pack ready."

Clients that show MCP prompts (Claude, VS Code and others) also list these as FabRouter's prompts: `make_a_part`, `check_my_step`, `case_for_a_board` and `get_quotes_ready`.

## Quick start

```bash
pip install fabrouter
fabrouter add --client claude-code --local   # or cursor (Grok Build), vscode, windsurf, codex, gemini, opencode, claude-desktop
```

`fabrouter add --list` shows the clients it can set up; `--dry-run` shows the change without making it, and `fabrouter remove --client X` undoes it. It keeps your other servers and backs up the config file first.

[![Install in Grok Build (formerly Cursor)](https://img.shields.io/badge/Grok_Build_%28formerly_Cursor%29-Install_MCP-black)](https://cursor.com/en/install-mcp?name=fabrouter&config=eyJjb21tYW5kIjogInV2eCIsICJhcmdzIjogWyJmYWJyb3V0ZXIiXX0=) [![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_MCP-0098FF)](https://insiders.vscode.dev/redirect/mcp/install?name=fabrouter&config=%7B%22command%22%3A%20%22uvx%22%2C%20%22args%22%3A%20%5B%22fabrouter%22%5D%7D)

For other MCP clients, run `fabrouter` (stdio) or `fabrouter --http` (streamable HTTP on :8000). For clients that take a JSON config:

```json
{
  "mcpServers": {
    "fabrouter": {
      "command": "uvx",
      "args": [
        "fabrouter"
      ]
    }
  }
}
```

**No install:** add the hosted server as a remote MCP server (in claude.ai: Settings → Connectors → Add custom connector):

```
https://fabrouter.vbottechnologies.com/mcp
```

It has every tool except running your CadQuery/build123d code: on the hosted server, build parts from templates or send a STEP file (`step_base64`). To re-check, price or draw a file the server just made, pass its URL as `step_url`; a link to a STEP file in a public GitHub repository works there too. Run FabRouter locally for code-built parts and for more than 60 requests a minute.

Docs and a worked example (a six-part desk model, designed, checked, priced and packed for quotes): [fabrouter.github.io/fabrouter](https://fabrouter.github.io/fabrouter/).

Then ask your agent:

> "Design a mount for a NEMA 23 motor, a 10 mm drive shaft and a PETG cover for my 70×50 mm PCB. Check everything, fix any problems, and tell me who can make 5 sets in India."

## Connect your agent

**AI agents:** follow [docs/agent-setup.md](docs/agent-setup.md) to set FabRouter up yourself.

**Plugin with skills** (the hosted server plus skills that teach your agent the workflow, DFM rules and quote packs):

```bash
claude plugin marketplace add FabRouter/fabrouter && claude plugin install fabrouter@fabrouter   # Claude Code
codex plugin marketplace add https://github.com/FabRouter/fabrouter.git && codex plugin add fabrouter@fabrouter \
  && pip install fabrouter && fabrouter add --client codex --local                     # Codex (local server, see below)
gemini extensions install https://github.com/FabRouter/fabrouter                                # Gemini CLI
npx skills add FabRouter/fabrouter                                                              # skills only, any agent (skills.sh)
```

For Codex, use the local server as above: Codex writes its own CadQuery/build123d code, and only the local server runs it (`build_part`). The hosted server suits chat apps that can't install anything.

The hosted server works with any MCP client that speaks streamable HTTP. It needs no account or key. The URL is:

```
https://fabrouter.vbottechnologies.com/mcp
```

| Client | How |
|---|---|
| Claude Code | `claude mcp add --transport http fabrouter https://fabrouter.vbottechnologies.com/mcp` |
| claude.ai and Claude Desktop | Settings → Connectors → Add custom connector, paste the URL, no sign-in |
| ChatGPT | chatgpt.com/plugins → + → Add custom MCP server, paste the URL, authentication: none. Works with FabRouter's tools as they are (no `search`/`fetch` needed) |
| Grok Build (formerly Cursor) | [![Install hosted in Grok Build (formerly Cursor)](https://img.shields.io/badge/Grok_Build_%28formerly_Cursor%29-Add_hosted_server-black)](https://cursor.com/en/install-mcp?name=fabrouter-hosted&config=eyJ1cmwiOiAiaHR0cHM6Ly9mYWJyb3V0ZXIudmJvdHRlY2hub2xvZ2llcy5jb20vbWNwIn0%3D), or `{"url": "https://fabrouter.vbottechnologies.com/mcp"}` under `mcpServers` in `.cursor/mcp.json` |
| VS Code | `.vscode/mcp.json`: `{"servers": {"fabrouter": {"type": "http", "url": "https://fabrouter.vbottechnologies.com/mcp"}}}` |
| Codex CLI | `codex mcp add fabrouter --url https://fabrouter.vbottechnologies.com/mcp` |
| Gemini CLI | `gemini mcp add --transport http fabrouter https://fabrouter.vbottechnologies.com/mcp` (or `"httpUrl"` in `settings.json`) |
| Windsurf | `"fabrouter": {"serverUrl": "https://fabrouter.vbottechnologies.com/mcp"}` under `mcpServers` in Windsurf's `mcp_config.json` |
| JetBrains AI Assistant | Settings → Tools → AI Assistant → Model Context Protocol → Add → HTTP: `{"mcpServers": {"fabrouter": {"url": "https://fabrouter.vbottechnologies.com/mcp"}}}` |
| Goose | `goose run --with-streamable-http-extension https://fabrouter.vbottechnologies.com/mcp`, or add it as a Streamable HTTP extension in `goose configure` |
| opencode | `fabrouter add --client opencode`, or `"fabrouter": {"type": "remote", "url": "https://fabrouter.vbottechnologies.com/mcp"}` under `mcp` in `opencode.json` |
| Grok Build in the terminal | `grok mcp add --transport http fabrouter https://fabrouter.vbottechnologies.com/mcp` |
| Pi | `pi mcp add fabrouter --url https://fabrouter.vbottechnologies.com/mcp` |
| Hermes | `hermes config set mcp_servers.fabrouter.url https://fabrouter.vbottechnologies.com/mcp` |
| Browser-based clients | The server answers CORS, so web MCP inspectors and in-browser agents can connect directly |

From your own code:

```python
# Anthropic Messages API (MCP connector)
client.beta.messages.create(
    model="claude-sonnet-5-5", max_tokens=4000, betas=["mcp-client-2025-11-20"],
    mcp_servers=[{"type": "url", "url": "https://fabrouter.vbottechnologies.com/mcp", "name": "fabrouter"}],
    tools=[{"type": "mcp_toolset", "mcp_server_name": "fabrouter"}],
    messages=[{"role": "user", "content": "Design a NEMA 17 motor plate and find who can make 10 in Pune."}],
)

# OpenAI Responses API
client.responses.create(
    model="<a current model>",
    tools=[{"type": "mcp", "server_label": "fabrouter", "server_url": "https://fabrouter.vbottechnologies.com/mcp", "require_approval": "never"}],
    input="Design a NEMA 17 motor plate and find who can make 10 in Pune.",
)
```

The hosted server does not run code. It makes new parts from the templates, or from a no-code `custom_part` spec (a profile extruded or revolved, bosses on its faces, fillets and chamfers). To add a hole, slot or rectangular pocket/cutout a template doesn't have, use `design_part`'s/`plan_project`'s `features` argument or call `edit_part` on a STEP -- no code runs either way. For anything `features` can't cover, run FabRouter locally (Quick start above) and build it from CadQuery/build123d code.

## Tools

| Tool | What it does |
|---|---|
| `start_here` | Where to begin: what FabRouter does, which tool to call for each situation, example requests and this server's limits. The main tools' results end with a `next_step` |
| `build_part` | Runs your CadQuery/build123d code (it imports `cadquery as cq` and sets `result`; CADbuildr foundation parts work with `pip install "fabrouter[cadbuildr]"`; OpenSCAD code with `language="openscad"` is rendered to an STL and checked for 3D printing), exports STEP, STL and a PDF drawing, picks the process (`auto`) and runs the full check. Local server only |
| `plan_project` | Every part of a build in one call (templates, custom parts, STEP, STL/3MF for 3D printing, or code, or a [project file](docs/project-format.md) saved from an earlier visit): per-part process, files and located issues; what blocks the order; makers that can make everything and ship to your country. Optional `budget` checks the order total against it, names the dominant part(s), ranks concrete changes (cheaper process or material, design-change drivers) by their own re-priced saving, and says plainly whether those changes (summed one per part) can close the gap, or the best achievable total if not |
| `estimate_cost` | Instant rough price range for any STEP part (per part and order, USD/EUR/INR by country) with the cost breakdown, cost drivers and lead time. A cost model, not a quote |
| `check_part` | Full located check of any STEP file for `cnc_milling`, `cnc_turning`, `laser_cut_bend`, `sls_mjf`, `fdm` or `injection_moulding` (pull direction, undercuts and side actions, draft, thick or uneven walls). STL and 3MF meshes work for `fdm` and `sls_mjf` (also in `estimate_cost` and `compare_processes`). For home printing, pass `printer` (e.g. `"Bambu Lab A1"`) to check `fdm` against that printer's build volume and nozzle |
| `compare_processes` | Checks a STEP against every process, estimates each one it passes and recommends the cheapest for your quantity and country |
| `compare_versions` | Changed a part? Checks and prices the old and new version the same way: issues fixed, new and still there, the price change, and a picture with added material in green and removed in red |
| `make_drawing` | Dimensioned PDF shop drawing for any STEP |
| `check_quote` | Is a shop's quote fair? Compares it with the cost model for the same part and explains the gap, with questions to ask the shop |
| `suggest_tolerances` | Which features need a tight tolerance and which a general one covers: ISO 2768 class, thread and fit callouts per hole, and what a blanket tight tolerance adds to the price |
| `stl_to_step` | Only have an STL or 3MF? Rebuilds a STEP solid with real flat faces, holes and fillets, measured against the mesh before you get it. Also `fabrouter stl-to-step part.stl` in a terminal, or [in the browser](https://fabrouter.vbottechnologies.com/stl-to-step). Works best on meshes exported from CAD, not scans |
| `split_assembly` | One STEP per distinct part from an assembly or multi-body export, identical copies merged into a quantity, ready for `plan_project` |
| `request_order` | Not on the hosted server yet. India only: send the quote pack to the FabRouter order desk. The buyer confirms by email before any shop sees it; quotes come back by email with a link to accept and pay |
| `order_status` | Not on the hosted server yet. Where a `request_order` order stands, with any quotes received |
| `render_views` | Six views of a part in one image (iso, front, top, right, back, and a cross-section), so a vision-capable agent can see whether it matches the request |
| `list_hardware` | The screws, inserts and bearings a part needs, with stock screw lengths, counted for your quantity |
| `list_standard_parts` | Mounting patterns of motors, fans, bearings, extrusion and boards, placed with a `mount` feature |
| `list_templates` | Templates with their process, material and adjustable parameters |
| `design_part` | Builds a part from a template, exports STEP, STL, a PDF drawing (plus a flat DXF for sheet metal), and runs the checker. Optional `features` adds no-code holes, slots and pockets |
| `custom_part` | A part no template covers, without code: a rectangle, circle, slot or polygon profile extruded (or a radius/height outline revolved), bosses on its faces, fillets/chamfers, then holes, slots and pockets. Exports STEP/STL/PDF, checks and prices it. Works on the hosted server |
| `edit_part` | No-code edits to a STEP part: add holes, slots and rectangular pockets/cutouts on one of its six bounding-box faces, then export STEP/STL/PDF and run the checker. Works on the hosted server -- it never runs code |
| `find_makers` | Services offering that process that reach your country (shops in your `city` first, local before cross-border), filtered by their own stated material/thickness/bending/quantity limits, with links to upload and how each takes orders |
| `check_assembly` | Parts in assembled position: collisions, tight clearances, floating parts, and the assembled STEP |
| `request_quotes` | Quote pack (zip of STEPs, drawings, RFQ sheet), a routing plan (which maker gets which parts and why -- local/domestic specialists split across processes, plus any one-stop service) and a drafted message per maker. Optional `needed_by`/`deadline_days` flags makers likely to miss the date and drops cross-border makers when it is too short for international shipping. Never sends anything |
| `live_quotes` | Local server only. Live prices for one part from services the person names (`kineticad`: CNC, US, no account; `makepartsnow`: FDM/SLS/CNC, US, the person's own key), side by side with each service's link and terms. **Sends the part file** to those services, only after FabRouter's check passes and the person confirms the part has no controlled data. Orders nothing |

Checks are advice. FabRouter never changes your geometry, and the design stays your responsibility.

## Templates

| Template | Process | Rules enforced |
|---|---|---|
| `l_bracket` | CNC, 6061 aluminium by default (`material_id`: steel/stainless) | Inner radius ≥ 3 mm, wall ≥ 1.5 mm aluminium / 1.0 mm steel/stainless, hole-to-edge distance |
| `sheet_flange_plate` | Laser cut and bend, 2 mm steel | Bend radius ≥ thickness, flange ≥ 4× thickness, hole clearance from bend, K-factor flat pattern |
| `enclosure` | SLS/MJF nylon | Wall ≥ 1 mm, boss ≥ 2× hole size; built with an explicit cut, not `shell()` |
| `motor_plate` | Laser cut, 3 mm aluminium | NEMA 17/23 pilot and screw pattern, or `frame=1` for no motor pattern; holes ≥ thickness × material ratio, edge distance |
| `standoff` | CNC turning | Wall ≥ 0.8 mm, length ≤ 8× diameter, chamfer ≤ half the wall |
| `pcb_enclosure` | FDM (PETG) | Sized around your PCB, or around a known `board_id` (Raspberry Pi 5, Pi 4 B, Pi Zero 2 W: real mounting-hole pitch and connector cutouts, sourced in `src/fabrouter/boards.json`): wall ≥ 1.2 mm, M3 bosses, up to 4 connector cutouts (any wall each) that must fit, optional `lid=1` corner bosses for the matching `pcb_enclosure_lid` |
| `pcb_enclosure_lid` | FDM (PETG) | Flat lid for `pcb_enclosure` (lid=1): same outer footprint, 4 clearance holes over its corner bosses |
| `shelf_bracket` | CNC, 6061 aluminium by default (`material_id`: steel/stainless) | L bracket with a gusset for shelves and wall mounts: legs ≥ 3 mm aluminium / 2 mm steel/stainless, rounded joints, screw holes clear of edges and gusset |
| `d_shaft_knob` | FDM (PETG) | Knob for a D-cut shaft: bore printed oversize, wall ≥ 1.6 mm round the bore, floor ≥ 1.2 mm, grip ribs |

Each template also lists its `limitations` (in `list_templates` and every `design_part` result), so an agent can tell when a template is the wrong tool rather than reporting a part that passes the checks but not the request.

## Works with

FabRouter reads whatever STEP, STL or 3MF another CAD tool's MCP server exports -- it never
reaches into that tool or edits its geometry. Recipes for chaining a popular one into FabRouter,
with the exact tool calls and what fails and why:

- [MCP for Blender](docs/recipes/blender.md) -- model or import in Blender, export STL via its
  code-execution tool (it has none dedicated), check and price for `fdm`/`sls_mjf`.
- [FreeCAD MCP](docs/recipes/freecad.md) -- model in FreeCAD, export STEP the same way, check and
  price for any process, including CNC and laser cut and bend.
- [Autodesk Fusion's MCP](docs/recipes/fusion.md) -- a short note: Autodesk's local server's tools
  and export support aren't documented yet.

See the `fabrouter-cad-handoff` skill for the general pattern (pick the format, export, hand off,
never edit the model) when the other server isn't one of these two.

## A "Get this made" button for your project

Publish STEP files on GitHub? Put a button in your README, and people who want the part get it checked, priced for
their country and matched with shops that ship to them:

[![Get this made](https://img.shields.io/badge/Get_this_made-FabRouter-C2410C)](https://fabrouter.vbottechnologies.com/app)

Paste your project's link into the [web app](https://fabrouter.vbottechnologies.com/app), pick a part, and copy the
button from under the result. Or write it yourself:

```markdown
[![Get this made](https://img.shields.io/badge/Get_this_made-FabRouter-C2410C)](https://fabrouter.vbottechnologies.com/app?ref=readme#github/OWNER/REPO/blob/main/path/to/part.step)
```

Leave out everything after `OWNER/REPO` to list every STEP file in the project. Files up to 3 MB, public
repositories only. The visitor's browser reads the file from GitHub, so there is nothing to upload or keep in step.

Some projects already have a page with their parts checked and priced:
[fabrouter.vbottechnologies.com/projects](https://fabrouter.vbottechnologies.com/projects/). Any other public project
works there too: put `owner/repo` after `/projects/`. To add yours to the list, add it to
[projects.json](scripts/directory/projects.json).

## Check parts on every pull request

Keep your designs on GitHub? Add the FabRouter action, and every pull request that changes a part gets a comment:
can it still be made, what does it cost now, and what to fix. It runs inside your own GitHub job, so the design goes
nowhere else.

```yaml
- uses: actions/checkout@v7
- uses: FabRouter/fabrouter@main
```

Setup and options: [docs/github-action.md](docs/github-action.md).

## Command line

```bash
fabrouter-check part.step --process sls_mjf --expects-hollow
fabrouter-drawing part.step part.pdf --name bracket --material "Al 6061-T6" --qty 5 --tolerance 0.1
```

## Try it on Glama

FabRouter is listed on [Glama](https://glama.ai/mcp/servers/FabRouter/fabrouter). There you can browse its tools, check its quality score and try it in the browser with the [MCP Inspector](https://glama.ai/mcp/inspector) before installing it.

## Hosting

`fabrouter --http` serves streamable HTTP at `/mcp`, generated files at `/files/<id>/<name>` (expire after `FABROUTER_FILE_TTL_HOURS`, default 24) and a health check at `/healthz`. In hosted mode the server ignores caller-supplied paths: STEP files to check are sent as `step_base64` (max 3 MB). A STEP URL the server returned can be passed back as `step_url`; only the server's own file URLs are accepted, nothing is fetched from elsewhere. On a public address the server answers CORS, so browser-based MCP clients can connect. A `Dockerfile` is included; set `FABROUTER_PUBLIC_URL` to the address clients use. On a server with several instances (such as AWS Lambda), also set `FABROUTER_FILES_BUCKET` to an S3 bucket and install `fabrouter[hosted]`: generated files are then copied there, so a download or a later call that lands on another instance still finds them.

## Demand log (privacy)

Each `find_makers` call writes **one anonymous line** to `demand.jsonl` in the working directory: the process, material, bounding box, quantity and country. It never records files, names or contact details. Set `FABROUTER_DEMAND_LOG=off` to turn it off, or point it at another path.

The hosted server also logs one anonymous line per tool call: the tool name, whether it worked, how long it took, the first word of the client's User-Agent (e.g. `Claude-User`) and the codes of any check issues found (e.g. `THIN_WALL`). When a tool refuses a call, the line also keeps the catalogue names asked for (`template`, `process`, `printer`, `material`, `country`), so we can see which ones people want that FabRouter lacks. It does not log other arguments, part geometry, file names, issue messages or IP addresses in that line. The web app's optional "Was this useful?" answer is logged the same way: yes or no, and a reason picked from a fixed list. Each request to the hosted server also logs its JSON-RPC method name only (`initialize`, `tools/list`, `tools/call` and so on) and the same User-Agent word, to count how many connections go on to use a tool. A local install logs no tool calls.

## Contributing

New templates, checker rules and makers are the most useful contributions. See [CONTRIBUTING.md](CONTRIBUTING.md). Commits need a DCO sign-off (`git commit -s`).

## Licence

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

## How it is tested

- **Example tests** for every check, each on a deliberately bad part, plus the templates as known-good parts.
- **Property-based tests** ([Hypothesis](https://hypothesis.readthedocs.io)): thousands of generated parts per rule. Examples: a plate of any thickness measures that thickness; moving or rotating a part never changes the verdict; a pocket is flagged exactly when its corner radius is under 1 mm; a hole is flagged deep exactly past 6x/10x its diameter; any revolved profile passes as a lathe part; a T-slot is an undercut exactly when its ends are closed; random solids never crash the checker.
- **Fuzzing of every input** an agent or a hosted caller controls: template parameters, STEP uploads (random bytes and broken STEP), base64 strings, part names, file routes and whole project lists.
- **Symbolic checks** ([CrossHair](https://github.com/pschanely/CrossHair)) on the small pure rules: file names can't escape the output folder, the thin-wall and deep-hole rules, parameter and quantity validation. CrossHair found no counterexample but did not exhaustively prove them (the input spaces are floats and strings).

`pytest` runs the fast version (about 3 minutes). `FABROUTER_HYPOTHESIS=deep pytest tests/test_properties.py tests/test_fuzz_inputs.py` runs 400 examples per property; CI runs it weekly with CrossHair.

Price estimates are checked for consistency (more parts cost more in total and less each; bigger parts and harder materials never cost less; moving a part never changes its price), against a few published online prices as sanity anchors, and against real instant quotes (`proof/quote_check`: 26 of 29 logged quotes across 8 parts, 5 processes and Xometry/JLCCNC/JLC3DP/Craftcloud/Makenica/TensorCut/Thingbits fall inside the estimated range).

The geometry kernel itself (OpenCascade, C++) is not verified by any of this, and the checks sample the surface, so a defect far smaller than the sampling density can still be missed.

