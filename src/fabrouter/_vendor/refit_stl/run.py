"""Run Refit in its own process: python run.py in.stl out.step [Refit's options]."""
from __future__ import annotations

from refit.cli import run

if __name__ == "__main__":
    raise SystemExit(run())
