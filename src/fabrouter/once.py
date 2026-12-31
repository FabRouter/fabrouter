"""Work a fact about a part out once.

One upload is checked for every process, drawn, priced at several quantities and pictured, and each of those asks
the same questions (where are the holes, does it unfold). On a part with a thousand faces each answer takes seconds.
"""

from __future__ import annotations

import copy
import functools
from collections.abc import Callable
from typing import Any


def per_shape(fn: Callable) -> Callable:
    """Keep fn(shape, *numbers)'s answer on the shape itself, so it goes when the shape does. A shape that was moved
    in place asks again. Callers get their own list or dict, and share what is in it."""

    @functools.wraps(fn)
    def ask(shape: Any, *args: Any, **kwargs: Any) -> Any:
        now = hash(shape.wrapped)
        kept = getattr(shape, "_fr_once", None)
        if kept is None or kept[0] != now:
            kept = (now, {})
            shape._fr_once = kept
        key = (fn.__module__, fn.__qualname__, args, tuple(sorted(kwargs.items())))
        if key not in kept[1]:
            kept[1][key] = fn(shape, *args, **kwargs)
        return _own(kept[1][key])

    return ask


@per_shape
def volume(shape: Any) -> float:
    return shape.Volume()


@per_shape
def valid(shape: Any) -> bool:
    return shape.isValid()


def _own(x: Any) -> Any:
    if isinstance(x, tuple) and type(x) is tuple:
        return tuple(_own(v) for v in x)
    if isinstance(x, dict):
        return {k: _own(v) for k, v in x.items()}
    return copy.copy(x) if type(x) is list else x
