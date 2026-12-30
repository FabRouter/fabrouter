# Refit (vendored)

Rebuilds a STEP solid from an STL mesh. FabRouter uses it as the second converter behind `stl_to_step`, in a
separate process, and checks every result against the mesh before handing it over.

- Source: https://github.com/boromyr/STL2STEP, commit `b43ccd6b2aef04ee8a2a194e39b4d3d65557c115`
- Licence: MIT, copyright (c) 2026 boromyr (see `LICENSE`)

Changes made here:

- `refit/deps.py` is replaced. Upstream downloads Python, OpenCascade and packages when they are missing; this copy
  never downloads or installs anything.
- `from __future__ import annotations` added to every module, so it runs on Python 3.10 and later (upstream needs 3.14).
- Only the parts a conversion needs are kept: the `refit` package and `tools/stl_order.*`, `tools/edge_model.*`, `tools/align.py`, `tools/icp.py`. The
  viewer, tests, documents and other tools are left out.
- `run.py` is new: the command FabRouter starts.

To update: copy the same files from a newer commit, keep this folder's `deps.py` and `run.py`, add the import line, change
the commit above and run `tests/test_stl_step.py`.
