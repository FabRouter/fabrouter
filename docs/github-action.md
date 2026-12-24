# Check parts on every pull request

The FabRouter GitHub Action comments on a pull request that changes a part: can it still be made, what does it
cost now, what changed in its shape, and what to fix. One comment, updated on every push.

Everything runs inside your own GitHub job. Your designs are not sent to FabRouter or to anyone else, and there is
no account or key.

## Set it up

Add `.github/workflows/parts.yml`:

```yaml
name: Parts
on: pull_request

permissions:
  contents: read
  pull-requests: write   # for the comment

jobs:
  parts:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: FabRouter/fabrouter@main
```

`@main` follows the newest version. To stay on one version, put a commit's full SHA there instead.

## What it checks

- **STEP files** (`.step`, `.stp`) that the pull request adds or changes. Nothing to configure.
- **Project files** (`*.fabrouter.json`): the parts of a build, with quantity, material and process for each, so the
  prices mean something. See [project-format.md](project-format.md). A STEP file that a project names is checked as
  part of that project.

The comment lists only the parts that changed. The STEP, STL and PDF drawings, and a picture of each change (added
material green, removed red), are in the job's `fabrouter-parts` files, linked from the comment.

On other events (a push, a manual run) there is nothing to compare with: it checks every project file and puts the
report in the job summary.

## Options

| Option | Default | Meaning |
|---|---|---|
| `fail-on` | `never` | `never`: only comment. `new`: fail when this change breaks a part. `any`: fail when any part can't be made. |
| `country` | `US` | For STEP files outside a project: where the parts are needed. Sets the currency. |
| `quantity` | `1` | For STEP files outside a project. |
| `process` | `auto` | For STEP files outside a project: `auto`, `cnc_milling`, `cnc_turning`, `laser_cut_bend`, `sls_mjf`, `fdm` or `injection_moulding`. |
| `material` | | For STEP files outside a project, e.g. `aluminium 6061`. |
| `comment` | `true` | `false` keeps the report in the job summary only. |

Outputs: `changed`, `failing` and `new-failures` (numbers).

## Good to know

- **Checks are advice and prices are rough estimates, not quotes.**
- **Pull requests from forks:** GitHub gives those jobs a read-only token, so there is no comment; the report is in
  the job summary. Do not switch to `pull_request_target` to get around it: a project file can hold CAD code, and
  that would run a stranger's code with your repository's permissions.
- **Git LFS:** if your STEP files are in LFS, set `lfs: true` on `actions/checkout`.
- **Native CAD files** (FreeCAD, Fusion, SolidWorks) are not read. Export a STEP next to them.
- **CadQuery or build123d scripts** are checked when their code is in a project file's `code`. A script in its own
  `.py` file is not run: commit the STEP it makes.
- Linux and macOS runners only.

## Without GitHub

The same check runs anywhere, on two copies of a folder (needs a FabRouter newer than 0.3.27):

```bash
fabrouter ci --root . --base ../before-the-change
```

It prints the report and saves it, with the files, in `fabrouter-ci/`.
