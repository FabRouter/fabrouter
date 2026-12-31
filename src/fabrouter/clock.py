"""A time limit on one answer, so a big part gets part of an answer instead of none.

The hosted server is cut off after two minutes, and then the caller gets nothing. So the work is split into steps, each
allowed to start and run only until its share of the time is gone. What did not fit is named in the answer; a check
that did not finish is never reported as passed. Without a limit (the local server) every step simply runs.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from typing import Any, TypeVar

HOSTED_SECONDS = 90.0  # of the 120 the hosted server has: the rest is for reading the file and sending the answer
LATER_PART = 4.0  # seconds kept back for each part still to come

T = TypeVar("T")
_window: ContextVar[tuple[float, float] | None] = ContextVar("fabrouter_window", default=None)
_stop: ContextVar[float | None] = ContextVar("fabrouter_stop", default=None)


class _TimeUp(BaseException):
    """Not an Exception, so no `except Exception` on the way out takes it for a failed check. Only raised inside
    attempt(), which always catches it."""


@contextlib.contextmanager
def limit(seconds: float | None) -> Iterator[None]:
    """Everything inside has this long. None means no limit; a limit already set can only get shorter."""
    now, outer = time.monotonic(), _window.get()
    end = outer[1] if outer else None
    if seconds is not None:
        end = now + seconds if end is None else min(end, now + seconds)
    token = _window.set(None if end is None else (now, end))
    try:
        yield
    finally:
        _window.reset(token)


def each(parts: list[T]) -> Iterator[T]:
    """The parts one by one, each with its share of the time left. Time a quick part leaves goes to the next ones."""
    for i, part in enumerate(parts):
        later, have = len(parts) - i - 1, left()
        with limit(None if have is None else max(have / (later + 1), have - LATER_PART * later)):
            yield part


def left() -> float | None:
    """Seconds left, or None when there is no limit."""
    w = _window.get()
    return None if w is None else max(0.0, w[1] - time.monotonic())


def gone(share: float) -> bool:
    """Whether this share (0 to 1) of the time has passed."""
    w = _window.get()
    return w is not None and time.monotonic() >= w[0] + share * (w[1] - w[0])


def attempt(share: float, fn: Callable[[], Any]) -> tuple[bool, Any]:
    """(True, fn()) when it finished before this share of the time was gone, else (False, None).
    A share over 1 lets a quick step that matters run a little past the end."""
    w = _window.get()
    if w is None:
        return True, fn()
    if gone(share):
        return False, None
    at, outer = w[0] + share * (w[1] - w[0]), _stop.get()
    token = _stop.set(at if outer is None else min(at, outer))
    try:
        return True, fn()
    except _TimeUp:
        return False, None
    finally:
        _stop.reset(token)


def tick() -> None:
    """Called from the long loops: leave the step when its time is up. One geometry-kernel call can't be left."""
    at = _stop.get()
    if at is not None and time.monotonic() > at:
        raise _TimeUp
