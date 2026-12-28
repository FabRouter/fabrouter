# FabRouter project file (format 1)

A project file is a JSON file that says what to make: the parts of a build, how many of each, and how
each is made. It is everything `plan_project` needs, so a build can live next to its design in git,
be reviewed like code, and be planned again with one call:

```
plan_project(project_file="motor-mount.fabrouter.json")
```

You rarely write one by hand: `design_part`, `custom_part` and `plan_project` return a `project_file` that
holds the design, and the [web app](https://fabrouter.vbottechnologies.com/app) has a "Save project file"
button. Bring it back any day: drop it on the web app, keep it in a repository for the
[GitHub Action](github-action.md), or give it to an agent, which passes its contents:

```
plan_project(project_file={"fabrouter": 1, "country": "IN", "parts": [...]})
```

The format is open (Apache-2.0, like the rest of FabRouter) and described by a JSON Schema:
[`src/fabrouter/schemas/project-v1.json`](../src/fabrouter/schemas/project-v1.json). Point `$schema` at
it and editors such as VS Code check the file as you type. Name files `*.fabrouter.json`.

## Example

[`docs/examples/motor-mount.fabrouter.json`](examples/motor-mount.fabrouter.json):

```json
{
  "$schema": "https://raw.githubusercontent.com/FabRouter/fabrouter/main/src/fabrouter/schemas/project-v1.json",
  "fabrouter": 1,
  "name": "Motor mount",
  "country": "IN",
  "city": "Hyderabad",
  "parts": [
    {"name": "motor_plate", "template": "motor_plate", "quantity": 10,
     "material": "aluminium 5052", "finish": "anodise black"},
    {"name": "bracket", "template": "l_bracket", "parameters": {"thickness": 3}, "quantity": 20}
  ]
}
```

## Top level

| Key | Required | Meaning |
|---|---|---|
| `fabrouter` | yes | Format version: `1`. A newer FabRouter keeps reading version 1. |
| `country` | yes | Buyer's country, ISO 3166 (`IN`, `US`, `DE`): sets the currency and which makers ship there. |
| `parts` | yes | 1 to 50 parts (below). |
| `city` | no | Buyer's city, so shops there are listed first. |
| `material_class` | no | `"metal"` or `"plastic"`, for parts that set neither process nor material. |
| `budget` | no | `{"amount": 50000, "currency": "INR"}`: adds a budget check to the plan. Never sent to a maker. |
| `name`, `description` | no | For people; FabRouter ignores them. |

## Parts

Each part has a `name` and exactly one source:

| Source | Meaning |
|---|---|
| `template` (+ `parameters`) | A FabRouter template (`list_templates`); parameters not given take their defaults. |
| `spec` | A [`custom_part`](../llms.txt) spec: a profile extruded or revolved, plus bosses, fillets and chamfers, as plain numbers. |
| `step_path` | A STEP file, relative to the project file. Local server only. |
| `code` | CadQuery/build123d code that sets `result`. Local server only. |
| `step_url` | A link to a STEP file in a public GitHub repository, or a STEP URL the hosted server returned (those expire, so don't keep them in a file). |
| `step_base64` | A STEP file's bytes (at most 3 MB). Works, but makes the file hard to read and review. |

And optionally:

| Key | Meaning |
|---|---|
| `quantity` | Whole number, 1 to 1,000,000 (default 1). |
| `process` | `auto` (default), `cnc_milling`, `cnc_turning`, `laser_cut_bend`, `sls_mjf`, `fdm` or `injection_moulding`. |
| `material` | e.g. `"aluminium 6061"`, `"PETG"`, `"Mild steel CRCA"`. |
| `material_class` | `"metal"` or `"plastic"`, when the material is open. |
| `tolerance_mm`, `thickness_mm` | Tightest general tolerance; sheet thickness for laser-cut parts. |
| `expects_hollow` | `true` if the part should be hollow (catches a shell that failed silently). |
| `finish` | For the drawing and RFQ, e.g. `"anodise black"`; not priced. |
| `features` | Holes, slots, cutouts and standard-part mounts added without code (see `llms.txt`). |
| `callouts` | Threads, fits, inserts and single-feature tolerances (see `llms.txt`). |
| `placement` | Where the part sits in the assembly (`rotate_deg`, `translate`), for `check_assembly`. |

## Rules

- Millimetres throughout.
- Unknown keys are schema errors, so a typo such as `quantitiy` is caught in the editor rather than
  silently ignored.
- Arguments passed to `plan_project` with `project_file` override the file's values (for example a
  different `country`).
- The hosted server cannot read local files: an agent there passes the file's contents as `project_file`.
- A file the hosted server saves has its STEP parts embedded (`step_base64`), up to 3 MB together, because
  links expire after 24 hours. A budget is left out of it, so the file is safe to pass on to a shop.
