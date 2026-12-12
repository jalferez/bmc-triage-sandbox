"""Sim clock. Everything gets the time from here so tests can freeze it."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

_now_fn: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731


def now() -> datetime:
    return _now_fn()


def set_clock(fn: Callable[[], datetime]) -> None:
    global _now_fn
    _now_fn = fn


def reset_clock() -> None:
    global _now_fn
    _now_fn = lambda: datetime.now(UTC)  # noqa: E731
