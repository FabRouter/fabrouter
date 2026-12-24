---
name: fabrouter-cad-handoff
description: >-
  Use when a part was modelled or imported with another CAD MCP server (MCP for Blender,
  FreeCAD MCP, Fusion's MCP, or any other) and now needs to go through FabRouter: which file
  format the process needs, how to export it from that server (most have no export tool --
  it is a code-execution call), and the mesh/STEP limits FabRouter checks against before you
  call check_part, estimate_cost, compare_processes or plan_project. Load it after modelling
  is done and before the first FabRouter tool call on that model.
license: Apache-2.0
metadata:
  author: VBOT Technologies
  version: "0.3.26"
---

# Handing a model from another CAD MCP to FabRouter

FabRouter only ever reads the file you export; it never reaches back into the other server and
never edits the geometry it's given. Every issue it finds is a fix to make **in the CAD tool**,
then re-export -- not something FabRouter does for you.

## 1. Pick the export format for the target process

| Target process | File FabRouter needs | Source has an exact (BRep) kernel? |
|---|---|---|
| `cnc_milling`, `cnc_turning`, `laser_cut_bend`, `injection_moulding` | STEP | Required. A mesh-only tool (e.g. Blender) cannot produce this -- model in a BRep tool (FreeCAD, Fusion) instead. |
| `fdm`, `sls_mjf` | STL or 3MF (STEP also works) | Either. A mesh is fine because these two processes don't need exact geometry. |
| `make_drawing`, `check_assembly` | STEP only | Required, regardless of process -- these never accept a mesh. |

Picking the wrong one is the single most common failure: a Blender mesh sent at a `cnc_milling`
part, or any mesh sent to `make_drawing`, fails before any real check runs.

## 2. Export it -- most CAD MCP servers have no export tool

Check the connected server's own tool list first; if there is no `export_*`/`save_as_*` tool,
export is a code-execution call:

- **MCP for Blender** (`execute_blender_code`): no export tool. Run Blender's own export
  operator, e.g. `bpy.ops.wm.stl_export(filepath=..., global_scale=1000.0)` (or
  `export_mesh.stl` on Blender < 4.1) -- STL only, since Blender has no STEP writer. See
  `docs/recipes/blender.md`.
- **FreeCAD MCP** (`execute_code` / `execute_code_headless`): no export tool. Run
  `Part.export([doc.getObject("Body")], "/path/part.step")`. See `docs/recipes/freecad.md`.
- **Any other CAD MCP**: look for its own export/save tool first; if it only exposes code
  execution, the pattern is the same -- call that CAD application's own export API for STEP
  (BRep tools) or STL/3MF (mesh tools).
- **Autodesk Fusion's MCP**: as of this writing, Autodesk's own docs for the local Fusion MCP
  server don't list its tools or document an export tool. Don't invent a tool name -- check the
  connected session's tool list; see `docs/recipes/fusion.md`.

Units: FabRouter works in millimetres throughout. Blender's default unit is metres -- scale on
export (`global_scale=1000.0` for STL) or the part checks and prices 1000x too large or too small.

## 3. Hand the file to FabRouter -- never the other way around

Local server: pass the exported file's path as `step_path` (the name is historical; FabRouter
sniffs the file's bytes, not its extension or the parameter name, so a `.stl`/`.3mf` path works
there too). Hosted server: base64-encode it and pass `step_base64` (max 3 MB either way).

```
check_part(process="fdm", step_path="/tmp/part.stl")                 # local, mesh
check_part(process="cnc_milling", step_base64="<base64 of part.step>")  # hosted, STEP
```

Then `estimate_cost` / `compare_processes` / `plan_project` the same way. If `check_part` reports
anything with `"severity": "error"`, go back to the CAD tool, fix it there, re-export, and check
again -- FabRouter's result is advice located in `location_mm`, not a repair.

## The limits a hand-off most often hits

From `src/fabrouter/checker.py` (`PROCESS_RULES`) and `src/fabrouter/dfm.py`:

| Process | Envelope (mm) | Smallest hole (mm) | Tightest tolerance (mm) | Wall warn / error (mm) |
|---|---|---|---|---|
| `cnc_milling` | 1000 x 500 x 300 | 1.0 | 0.025 | 0.8 / 0.5 |
| `cnc_turning` | 500 x 300 x 300 | 1.0 | 0.025 | 0.8 / 0.5 |
| `laser_cut_bend` | 3000 x 1500 x 300 | sheet thickness | 0.1 | sheet thickness (warn) |
| `sls_mjf` | 380 x 284 x 380 | 1.5 | 0.2 | 1.0 / 0.6 |
| `fdm` | 256 x 256 x 256 | 2.0 | 0.2 | 1.2 / 0.8 |
| `injection_moulding` | 750 x 480 x 200 | 1.0 | 0.1 | 0.8 / 0.5 |

CNC milling also needs internal radii >= `dfm.MIN_MILL_RADIUS` (1 mm) and flags a pocket deeper
than `dfm.MAX_POCKET_DEPTH_RATIO` (4x) its narrowest width. `laser_cut_bend` caps plate thickness
at `dfm.MAX_SHEET` (25 mm). The full rule set (corners, overhangs, bends, draft, undercuts) is in
the `fabrouter-dfm` skill -- read it before writing CAD code yourself; this skill is about the
file you get from *someone else's* CAD tool.

From `src/fabrouter/mesh.py`, for an STL/3MF export specifically:

- At most `mesh.MAX_TRIANGLES` (300,000) triangles, or the file is rejected before any geometry
  check runs. Decimate in the source tool first.
- Must be a **closed** mesh (every edge borders exactly two triangles): an open edge returns
  `MESH_NOT_CLOSED`. Run a non-manifold/hole check in the source tool before exporting.
- Only `fdm` and `sls_mjf` (`mesh.PRINT_PROCESSES`) read a mesh at all. Any other process returns
  `MESH_NEEDS_STEP` -- the fix is a different export, in a tool that has exact geometry, not a
  better mesh.

## Rules

1. Never edit the geometry FabRouter is handed, and never tell the person FabRouter "fixed" a
   part -- it only locates problems with a `fix` for *them* to apply in the CAD tool.
2. Re-export after every fix, and keep the old file: `compare_versions` shows what the fix changed. A `check_part` result describes the file you sent, not the model as
   it now stands in the other server.
3. If the source tool has no export tool, say so and use its code-execution tool -- don't guess
   at an export tool name that isn't in the connected session's tool list.
4. Quote FabRouter's numeric limits from `checker.py`/`dfm.py`/`mesh.py` (or the tables above,
   which mirror them) -- never from memory, and never restate a number here without checking it
   still matches the source when this skill is updated.
