# MCP for Blender -> FabRouter

[ahujasid/mcp-for-blender](https://github.com/ahujasid/mcp-for-blender) (formerly `blender-mcp`,
~40k GitHub stars, GPL-3.0) puts thirteen tools in front of a running Blender: `execute_blender_code`
runs Python in the live scene, `look` and `get_scene_info` let the agent see and query it,
`generate_3d`/`generate_gaussian_world`/`generate_image`/`generate_video`/`render_cloud` call paid
generators and renderers, and `search_assets`/`import_asset` pull from Poly Haven, Sketchfab and
Poly Pizza. **There is no export tool.** STL and 3MF come out through `execute_blender_code`
calling Blender's own export operators.

This recipe is for a 3D-printed part (`fdm` or `sls_mjf`). Blender meshes have no exact geometry,
so `cnc_milling`, `cnc_turning`, `laser_cut_bend` and `injection_moulding` need a STEP file instead
(see [freecad.md](freecad.md) or a template/`custom_part`/`edit_part` on the FabRouter side) --
FabRouter's `check_part` rejects a mesh for those processes with `MESH_NEEDS_STEP`.

## Connect both servers

MCP for Blender (its own config, alongside FabRouter below):

```json
{
  "mcpServers": {
    "blender": { "command": "uvx", "args": ["mcp-for-blender"] }
  }
}
```

FabRouter, local or hosted (exact shapes from [docs/agent-setup.md](../agent-setup.md) /
[README.md](../../README.md)):

```json
// Local -- adds build_part; everything else works either way
{
  "mcpServers": {
    "fabrouter": { "command": "uvx", "args": ["fabrouter"] }
  }
}
```

```json
// Hosted -- https://fabrouter.vbottechnologies.com/mcp, no install, no account
{
  "mcpServers": {
    "fabrouter": { "type": "http", "url": "https://fabrouter.vbottechnologies.com/mcp" }
  }
}
```

Either FabRouter transport works with this recipe: nothing here calls `build_part`.

## The chain

1. **Model or import in Blender**, driven by `execute_blender_code`. A generated or Poly Haven/Poly
   Pizza model usually needs cleanup before it prints: non-manifold edges, inverted normals, and
   units (Blender's are metres by default; FabRouter expects millimetres).
2. **Export STL**, via `execute_blender_code` (there is no dedicated export tool):
   ```python
   import bpy
   bpy.ops.object.select_all(action='SELECT')
   try:
       bpy.ops.wm.stl_export(filepath="/tmp/part.stl", export_selected_objects=True,
                              global_scale=1000.0)  # m -> mm
   except AttributeError:
       bpy.ops.export_mesh.stl(filepath="/tmp/part.stl", use_selection=True,
                                global_scale=1000.0)  # Blender < 4.1
   ```
   `wm.stl_export` replaced `export_mesh.stl` around Blender 4.1; the `try`/`except` covers both.
   3MF export is not built into Blender -- it needs a community add-on -- so STL is the safer
   default for FabRouter, which reads both formats identically.
   Running under `BLENDER_MCP_SAFE_MODE=1` still allows this: the addon's safe mode blocks raw
   file I/O (`open()`, etc.), not Blender's own import/export operators.
3. **Read the STL back** as base64 and hand it to FabRouter (`step_base64` on the hosted server
   takes any of STEP/STL/3MF bytes despite the name; locally, pass `step_path` directly):
   ```python
   check_part(process="fdm", step_path="/tmp/part.stl")
   # or: check_part(process="sls_mjf", step_base64="<base64 of part.stl>")
   ```
4. **Fix what `check_part` flags** by going back to step 1 in Blender -- FabRouter never edits the
   mesh. Re-export and re-check until nothing is `"severity": "error"`.
5. **Price and route it**: `estimate_cost(process="fdm", step_path="/tmp/part.stl", quantity=..., country=...)`,
   then `find_makers(process="fdm", country=...)`.

## FabRouter's mesh limits (from `src/fabrouter/mesh.py` and `checker.py`)

- STL or 3MF only, at most 300,000 triangles (`mesh.MAX_TRIANGLES`).
- Must be a closed mesh (every edge borders exactly two triangles) or `check_part` returns
  `MESH_NOT_CLOSED` -- fix the mesh in Blender (`Select All by Trait -> Non Manifold`, then
  `Mesh -> Clean Up -> Fill Holes` or re-sculpt) and export again.
- Only `fdm` and `sls_mjf` read a mesh at all; every other process returns `MESH_NEEDS_STEP`.
- `make_drawing` and `check_assembly` need STEP too. For a mechanical shape, `stl_to_step` can rebuild one from the
  mesh; sculpted shapes usually can't be converted.
- Process envelopes and wall-thickness limits are the same ones any part is checked against:
  see the table in the `fabrouter-dfm` skill (`plugins/fabrouter/skills/fabrouter-dfm/SKILL.md`),
  sourced from `checker.PROCESS_RULES` and `dfm.WALL_LIMITS`.

## Worked example

> "Model a 60 mm cable clip with two M3 screw tabs in Blender, export it, and check it for FDM
> printing in PETG. Fix anything that's an error, then price 20 of them shipped to Pune."

The agent models in Blender, exports STL as in step 2, calls `check_part(process="fdm", ...)`,
fixes any `THIN_WALL` or unsupported-overhang issues back in Blender, re-exports, then
`estimate_cost(process="fdm", material="PETG", quantity=20, country="IN")` and
`find_makers(process="fdm", country="IN", city="Pune")`.

## What fails and why

- **`check_part` on a mesh for `cnc_milling`/`laser_cut_bend`/`injection_moulding`** ->
  `MESH_NEEDS_STEP`. Blender has no exact-geometry (BRep) kernel, so it cannot write STEP; model
  the part in FreeCAD instead, or rebuild it in FabRouter with `custom_part`/a template.
- **`MESH_NOT_CLOSED`** -> the export left holes or loose geometry. Common with generated or
  downloaded meshes; run Blender's non-manifold check before exporting.
- **Units wrong by 1000x** -> Blender's default unit is metres; forgetting `global_scale=1000.0`
  (or setting the scene's unit scale to millimetres first) makes FabRouter price and check a part
  that is a kilometre across or a millimetre across.
- **A huge or subdivided mesh** -> over 300,000 triangles raises `mesh has N triangles; the limit
  is 300000` before any check runs. Decimate or re-export at a lower subdivision level.
- **`build_part` on the hosted server** -> refused; it never runs code. This recipe doesn't need
  it, since the hosted server reads the STL fine via `step_base64`.
- **`step_base64` over 3 MB** -> rejected before the mesh is even read (`_load_step`'s
  `MAX_STEP_BYTES` applies to any upload, STL and 3MF included). Decimate the mesh or use a local
  server with `step_path` instead.
