"""FabRouter's replacement for Refit's deps.py: nothing is downloaded or installed, the packages FabRouter came
with are used. One BLAS thread per process, as upstream: set before numpy is imported."""
from __future__ import annotations

import os

for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")
