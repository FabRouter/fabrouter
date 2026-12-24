---
name: fabrouter-dfm
description: >-
  Design-for-manufacturing rules for writing CadQuery or build123d parts that FabRouter's
  build_part will pass: wall thickness, internal corner radii, hole depth, hole-to-edge webs,
  sheet-metal bends and flanges, FDM overhangs and machine envelopes for CNC milling, CNC
  turning, laser cut and bend, SLS/MJF and FDM. Use it before writing CAD code for a part
  that is meant to be made, and when fixing issues a FabRouter check reported.
license: Apache-2.0
metadata:
  author: VBOT Technologies
  version: "0.3.27"
---

# Designing parts that pass FabRouter's checks

`build_part` runs on a **local** FabRouter install only (`pip install fabrouter`). The hosted
server refuses code: there, use a template (`design_part`), describe the part with `custom_part`
(profile extruded or revolved, bosses, fillets, chamfers: plain numbers), add a hole/slot/pocket to a
template or a STEP with the no-code `features` argument or `edit_part`, or send a STEP file.

## The loop

1. Write CadQuery or build123d code that assigns the finished solid to `result`. Units are mm.
2. Call `build_part` with `process="auto"` (or the process the person asked for), `material`,
   `quantity`, `country`, and any `callouts` (threads, fits, single-feature tolerances).
3. Read `issues`. Each has `code`, `severity`, `location_mm` and a `fix`. Change the code at
   that location, then build again. Stop when no issue has `"severity": "error"`.
4. Model tapped holes at tap-drill size and put the thread in `callouts`, e.g.
   `[{"hole_dia": 2.5, "thread": "M3x0.5"}, {"hole_dia": 22, "fit": "H7"}]`.
   A thread callout on a hole at or above the screw size is read as a clearance hole, not a tap.
   Give tapped holes at least 1x the screw diameter of thread in steel, 1.5x in aluminium and 2x in
   plastic, or use a through bolt or an insert (`{"hole_dia": 4.0, "insert": "M3"}`).

## The limits FabRouter checks

These numbers are the ones in FabRouter's checker (`checker.py`, `dfm.py`, `sheet.py`). Design
inside them rather than to them.

**Machine envelope and smallest hole** (part must fit; holes below the minimum are flagged):

| Process | Envelope (mm) | Smallest hole (mm) | Tightest tolerance (mm) |
|---|---|---|---|
| `cnc_milling` | 1000 x 500 x 300 | 1.0 | 0.025 |
| `cnc_turning` | 500 x 300 x 300 | 1.0 | 0.025 |
| `laser_cut_bend` | 3000 x 1500 x 300 | sheet thickness | 0.1 |
| `sls_mjf` | 380 x 284 x 380 | 1.5 | 0.2 |
| `fdm` | 256 x 256 x 256 | 2.0 | 0.2 |
| `injection_moulding` | 750 x 480 x 200 | 1.0 | 0.1 |

**Wall thickness** (below "warn" is a warning, below "error" an error):

| Process | Warn below | Error below |
|---|---|---|
| CNC milling / turning | 0.8 | 0.5 |
| SLS/MJF | 1.0 | 0.6 |
| FDM (print service) | 1.2 | 0.8 |
| FDM on your own printer (`printer`) | 2 x nozzle | 1 x nozzle |
| Injection moulding | 0.8 | 0.5 |

Hole-to-wall webs are checked against the same "warn" value (sheet thickness for laser parts).

**CNC milling**
- Vertical internal corners cannot be sharp: an end mill leaves a radius. Fillet them to at
  least 1/3 of the pocket depth and never under 1 mm, or add a dog-bone relief.
- Internal radii under 1 mm need a tiny end mill: slow and expensive.
- Holes deeper than 10x their diameter (through) or 6x (blind) are hard to drill.
- Pockets deeper than 4x their narrowest width need a long, slender end mill that deflects and
  chatters: widen the pocket, step the depth, or accept a long-reach/stepped tool.
- Features no side can reach (undercuts) and extra setups (part flips) are reported and cost more.
- A D-shaped bore's flat needs broaching or wire EDM: print it, or use a round bore and a set screw.
- A radial set-screw hole (a `thread` callout) must break into any wider cross-axis bore/shaft hole
  it is aimed at: offset from the bore's axis or too shallow to reach it is an error, with a fix.
- FLATNESS under 0.05 mm over the whole part needs grinding or lapping, not just milling/turning.

**CNC turning**: keep the part a body of revolution about one axis; features off the turned
diameter need milling as well.

**Laser cut and bend (sheet metal)**
- Keep one uniform thickness; plate up to 25 mm.
- Inside bend radius at least 0.5x thickness (about 1x is safe).
- Each flange at least 3x thickness + bend radius long.
- Holes at least 2x thickness + bend radius from a bend.
- Cut-out islands (insides of O, A, B, D, P, R) fall out: bridge them or make separate parts.
- Bent parts get a flat-pattern DXF automatically.

**SLS/MJF and FDM**
- Sealed internal cavities: fine in FDM if intended, a warning in SLS/MJF (unsintered powder
  stays trapped: add escape holes), and an error for CNC and laser, which cannot reach them.
- FDM: surfaces facing down steeper than 45 degrees from vertical need support. The check
  reports the orientation with the least support; chamfer overhangs to 45 degrees or less.
- FDM at home: pass `printer` to `check_part` (a name such as "Bambu Lab A1", or the bed size and
  nozzle). Size is then checked against that build volume and walls against the nozzle: with a
  0.4 mm nozzle, 0.8 mm walls (two lines) are fine even though a print service asks for 1.2 mm.

**Injection moulding**
- The check picks the pull direction (X, Y or Z) that leaves the least undercut. Anything the two
  mould halves cannot release needs a side action or lifter (`UNDERCUT`, a warning: it adds 15-30%
  to the mould each); anything no side action reaches is `NOT_MOULDABLE`.
- Faces along the pull with under 0.5 degrees of draft are `NO_DRAFT`: give them at least 1 degree
  (1.5-2 is safer, more for textured faces).
- Keep walls even, about 1.5-3 mm: sections over 4 mm are `THICK_SECTION`, and walls varying by
  more than 2x are `UNEVEN_WALLS`. Core out thick areas and add ribs instead.
- The mould is most of the price, so moulding pays off from a few hundred to a few thousand parts.

When a check flags something these rules do not cover, follow the `fix` it gives.
