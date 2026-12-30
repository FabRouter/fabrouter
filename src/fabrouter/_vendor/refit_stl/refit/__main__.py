"""`python -m refit ...`: the same as `python refit.py ...`."""
from __future__ import annotations
from refit.cli import run

if __name__ == "__main__":  # (the worker processes import this file too)
    raise SystemExit(run())
