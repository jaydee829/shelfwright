"""Work beside a tool's own thread, and a time limit that also ends with the turn (GH #347, ADR-124).

A tool that asks several slow sources at once starts each with `start` and waits with a `TimeLeft`. Nothing can
stop a thread from outside, so whatever takes long asks `TimeLeft.is_up` between its steps and stops by itself: when
its time is up, or when the reader has gone and the turn is over. Code far below that knows nothing of the search
(a book source, its retries) asks `seconds_left_here`, inside a `within`.
"""

from __future__ import annotations

import contextvars
import threading
import time
from collections.abc import Callable, Collection, Iterator
from concurrent.futures import FIRST_COMPLETED, Future
from concurrent.futures import wait as wait_for_any
from contextlib import contextmanager
from typing import TypeVar

from agentic_librarian.core import turn_context

T = TypeVar("T")


def start(work: Callable[[], T], name: str) -> Future[T]:
    """Run ``work`` in a thread of its own, in the caller's context (the reader, the turn, the trace).

    A daemon thread and not a pool: work that nobody waits for any more must not hold up the end of the process.
    """
    came: Future[T] = Future()

    def run() -> None:
        try:
            came.set_result(work())
        except BaseException as error:  # noqa: BLE001 - raised again where the result is asked for
            came.set_exception(error)

    threading.Thread(target=contextvars.copy_context().run, args=(run,), name=name, daemon=True).start()
    return came


class TimeLeft:
    """The time a piece of work has. Made inside another, it never lasts longer than that one."""

    def __init__(self, seconds: float, within: TimeLeft | None = None) -> None:
        self._end = time.monotonic() + seconds
        if within is not None:
            self._end = min(self._end, within._end)

    def seconds(self) -> float:
        """What is left; 0 once it is up or the turn is over."""
        return 0.0 if turn_context.is_turn_over() else max(0.0, self._end - time.monotonic())

    def is_up(self) -> bool:
        """Whether to stop: the time has run out, or the turn is over."""
        return self.seconds() <= 0

    def wait(self, *results: Future) -> bool:
        """Wait until all of these have come, or the time is up.

        Returns:
            Whether all have come.
        """
        missing: Collection[Future] = {result for result in results if not result.done()}
        over = turn_context.turn_over()
        while missing and not self.is_up():
            watched = {*missing, over} if over is not None else missing
            wait_for_any(watched, timeout=self.seconds(), return_when=FIRST_COMPLETED)
            missing = {result for result in missing if not result.done()}
        return not missing


_here: contextvars.ContextVar[TimeLeft | None] = contextvars.ContextVar("time_left_here", default=None)


@contextmanager
def within(time_left: TimeLeft) -> Iterator[None]:
    """Run a block, and whatever it calls in this context, under a time limit that it may ask for."""
    token = _here.set(time_left)
    try:
        yield
    finally:
        _here.reset(token)


def time_left_here() -> TimeLeft | None:
    """The time limit this code runs under, to wait by; None without one."""
    return _here.get()


def seconds_left_here() -> float | None:
    """What is left of the time limit this code runs under; None without one, which is so everywhere but in a search
    that a reader waits for."""
    time_left = _here.get()
    return None if time_left is None else time_left.seconds()
