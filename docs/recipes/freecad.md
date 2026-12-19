# FreeCAD MCP -> FabRouter

[neka-nat/freecad-mcp](https://github.com/neka-nat/freecad-mcp) (~3.8k GitHub stars, MIT) controls
a running FreeCAD through an addon + RPC server: `create_document`, `create_object`, `edit_object`,
`get_objects`/`get_object`, `get_view` (screenshot), `run_fem_analysis`, and three ways to run
Python (`execute_code` on the GUI thread, `execute_code_async` in the background, or
`execute_code_headless` in a separate `freecadcmd` process). **There is no export tool** --
STEP comes out the same way everything else does in this server: a Python call.

FreeCAD has an exact-geometry (BRep) kernel, so this is the path to use when the part needs
`cnc_milling`, `cnc_turning`, `laser_cut_bend` or `injection_moulding`, or a `make_drawing`/
`check_assembly` call -- all of which need STEP, not a mesh.

## Connect both servers

FreeCAD MCP (its own config, alongside FabRouter below):

```json
{
  "mcpServers": {
    "freecad": { "command": "uvx", "args": ["freecad-mcp"] }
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

## The chain

1. **Model in FreeCAD** with `create_document`/`create_object`/`edit_object`, or `execute_code`
   for anything the typed tools don't cover (sketches, Part Design features, Part primitives and
   booleans). Work in millimetres -- FreeCAD's own default document unit.
2. **Export STEP**, via `execute_code` (no dedicated export tool exists):
   ```python
   import FreeCAD as App
   import Part
   doc = App.getDocument("Unnamed")
   # one object:
   Part.export([doc.getObject("Body")], "/tmp/part.step")
   # or the active document's full shape:
   # doc.getObject("Body").Shape.exportStep("/tmp/part.step")
   ```
   `execute_code_headless` works the same way without the GUI, which is useful for a batch of
   parts or a CI run.
3. **Hand the STEP to FabRouter**:
   ```python
   check_part(process="cnc_milling", step_path="/tmp/part.step")
   # hosted server: check_part(process="cnc_milling", step_base64="<base64 of part.step>")
   ```
4. **Fix what `check_part` flags** back in FreeCAD -- FabRouter never edits the model. Re-export
   and re-check until nothing is `"severity": "error"`.
5. **Compare processes, price and route it**: `compare_processes(step_path=..., quantity=...,
   country=...)` if the process is still open, else `estimate_cost`; then `find_makers` or, for a
   full build, `plan_project`/`request_quotes`.

## FabRouter's STEP-path limits (from `src/fabrouter/checker.py` and `dfm.py`)

| Process | Envelope (mm) | Smallest hole (mm) | Tightest tolerance (mm) |
|---|---|---|---|
| `cnc_milling` | 1000 x 500 x 300 | 1.0 | 0.025 |
| `cnc_turning` | 500 x 300 x 300 | 1.0 | 0.025 |
| `laser_cut_bend` | 3000 x 1500 x 300 | sheet thickness | 0.1 |
| `injection_moulding` | 750 x 480 x 200 | 1.0 | 0.1 |

Wall thickness (`dfm.WALL_LIMITS`, warn / error, mm): CNC milling and turning 0.8 / 0.5,
injection moulding 0.8 / 0.5. CNC milling also needs internal radii >= `dfm.MIN_MILL_RADIUS`
(1 mm) and keeps plate under `dfm.MAX_SHEET` (25 mm) for `laser_cut_bend`. The full set, including
`fdm`/`sls_mjf` for a part FreeCAD exports as a mesh instead, is in the `fabrouter-dfm` skill.

## Worked example

> "Model an L-shaped mounting bracket in FreeCAD, 60x40x5 mm, with two M4 clearance holes on the
> long leg. Export it, check it for CNC milling in 6061 aluminium, fix any errors, and compare it
> against laser cut and bend."

The agent models and exports STEP as above, runs `check_part(process="cnc_milling", ...)`, fixes
any `SHARP_CORNER`/`THIN_WALL` issue by editing the FreeCAD model and re-exporting, then calls
`compare_processes(step_path="/tmp/part.step", material="aluminium 6061", quantity=..., country=...)`
to see milling against laser cut and bend side by side.

## What fails and why

- **A sketch that didn't close, or a Pad/Pocket that failed to recompute** -> FreeCAD returns the
  object but its `Shape` is empty or invalid; `Part.export` either errors or writes a STEP with no
  solid, and FabRouter's `_import_step` then reports "the STEP file contains no solid." Check
  `get_object`'s `isValid`/recompute status in FreeCAD before exporting.
- **An assembly saved as several disconnected solids in one STEP** -> `check_part`/`estimate_cost`
  see a compound, not one part; use `split_assembly` on the FabRouter side to split it into one
  STEP per part, or `check_assembly` to check them together in position.
- **Non-metric or scaled geometry** -> FreeCAD documents can be set to inch or another unit;
  FabRouter assumes millimetres throughout, so a part modelled in the wrong unit system checks and
  prices as if it were 25x too big or small.
- **`execute_code` timing out on a slow recompute or a long FEM solve** -> use
  `execute_code_async` (poll `get_async_status`) or `execute_code_headless` instead of retrying the
  same blocking call.
- **`build_part` on the hosted server** -> refused; it never runs code. This recipe never needs
  it: FreeCAD already produced the STEP, which the hosted server reads via `step_base64`.
