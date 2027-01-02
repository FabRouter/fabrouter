---
name: fabrouter
description: >-
  Use FabRouter when someone wants a physical part made: designing a bracket, plate,
  enclosure, standoff, knob or sheet-metal part, checking whether a STEP file can be CNC
  machined, laser cut and bent, SLS/MJF or FDM printed, choosing the cheapest process,
  estimating a price, making a shop drawing, checking that parts fit together, or finding
  makers and preparing a request for quotes. Load it before the first FabRouter tool call:
  it connects the server if it is missing, gives the order to call the tools in, and the
  rules for what to tell the person.
license: Apache-2.0
metadata:
  author: VBOT Technologies
  version: "0.3.33"
---

# FabRouter

FabRouter turns a part idea into files a manufacturer can quote: STEP and STL, a dimensioned
PDF drawing, a manufacturability check with every issue located in x, y, z and a fix, a price
estimate, and the makers who can build it.

## Connect it if the tools are missing

If no `fabrouter` tools (`list_templates`, `design_part`, `check_part`, ...) are available,
connect the hosted server. It needs no account or key:

- URL: `https://fabrouter.vbottechnologies.com/mcp` (streamable HTTP)
- Claude Code: `claude mcp add --transport http fabrouter https://fabrouter.vbottechnologies.com/mcp`
- Any client: `pip install fabrouter && fabrouter add --client <name>` (`fabrouter add --list` shows the names)

The hosted server does everything except run the person's own CAD code. A template or a STEP
that is only missing a hole, slot or rectangular pocket/cutout does not need code: use
`design_part`'s/`plan_project`'s `features` argument, or `edit_part` on a STEP -- both work
hosted. To build custom geometry from CadQuery or build123d code, they need a local install
(`pip install fabrouter`, then `fabrouter add --client <name> --local`). Full guide:
https://github.com/FabRouter/fabrouter/blob/main/docs/agent-setup.md

## Pick the starting tool

| The person has | Start with |
|---|---|
| An idea for a common part | `list_templates`, then `design_part` with the closest template |
| A template/STEP missing a hole, slot or pocket | `design_part`'s/`plan_project`'s `features`, or `edit_part` on a STEP -- no code needed, works hosted |
| Their own STEP file | `check_part` (send `step_base64`; pass a STEP link FabRouter returned, or a public GitHub file link, as `step_url`) |
| Only an STL or 3MF, and they need CAD (to edit, machine or draw it) | `stl_to_step` (for 3D printing the mesh is fine as it is) |
| Custom geometry and a local install | `build_part` with CadQuery/build123d code that assigns `result` (see the `fabrouter-dfm` skill) |
| Two or more parts, or a whole build | `plan_project` once with every part, not `check_part` on each |
| A `.fabrouter.json` file from an earlier visit | `plan_project` with the file's contents as `project_file` |
| Parts that pass and a wish for real prices | `request_quotes` (see the `fabrouter-quote-pack` skill) |

Then, as needed:
- `compare_processes`: checks and prices one part on every process and recommends one.
- `compare_versions`: after a change, what it fixed, what it broke and how the price moved. Send the
  old and the new file.
- `estimate_cost`: price for one process, with price breaks and what drives the cost.
- `make_drawing`: an A3 PDF shop drawing for any STEP.
- `check_assembly`: collisions, too-tight gaps and floating parts across several STEPs.
- `find_makers`: shops for a process that reach the buyer's country, their city first.

Hosted links stop working after 24 hours. When a design is done, give the person the result's
`project_file`: one small file that brings the whole design back another day.

## Rules

1. Read a template's `limitations` before using it, and say so if the request goes beyond them.
2. Dimensions are in millimetres.
3. Fix every issue with `"severity": "error"` before you suggest ordering. Warnings cost money
   or accuracy; mention them and apply the fix if it is cheap.
4. Show each result's `summary` line as is; it is written for people.
5. Prices are estimates from a cost model, not quotes. Say "estimate".
6. FabRouter never sends anything to a maker. Quote packs and drafted messages are for the
   person to send.
7. Checks are advice. The design stays the person's responsibility.
8. Download links from the hosted server expire within about a day; tell the person to save
   the files they want to keep.
