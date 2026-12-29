"""Hardcover's requests counted for one search for books, by who sent them (GH #360, ADR-131).

The finding scouts and the look-ups of their finds share one Hardcover key with everything else: 60 requests a minute and
a burst of 10. Whether they get in each other's way is a question for the record, so the search counts what it sent:
by the scouts and by the look-ups, and how many of those were refused (429) or failed otherwise.

A search sets a `Tally` for its own context (`counting`); the threads it starts copy that context
(`core.background.start`), so their requests count too. The scouts mark theirs (`as_role`). Outside a search nothing is
counted. One count is one call of the client: the retries of its session (a 429 tried again) are not seen here.
"""

from __future__ import annotations

import contextvars
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

ROLES = ("look_ups", "scouts")
OUTCOMES = ("sent", "refused", "failed")
Outcome = Literal["refused", "failed"]


class Tally:
    """What one search sent to Hardcover."""

    def __init__(self) -> None:
        self._counts: Counter[tuple[str, str]] = Counter()
        self._lock = threading.Lock()

    def note(self, role: str, outcome: str) -> None:
        """Count one."""
        with self._lock:
            self._counts[(role, outcome)] += 1

    def counts(self) -> dict[str, dict[str, int]]:
        """For each role, how many were sent, refused and failed."""
        with self._lock:
            return {role: {outcome: self._counts[(role, outcome)] for outcome in OUTCOMES} for role in ROLES}


_tally: contextvars.ContextVar[Tally | None] = contextvars.ContextVar("hardcover_tally", default=None)
_role: contextvars.ContextVar[str] = contextvars.ContextVar("hardcover_role", default="look_ups")


@contextmanager
def counting(tally: Tally) -> Iterator[Tally]:
    """Count Hardcover's requests of this context, and of the threads it starts, in ``tally``."""
    token = _tally.set(tally)
    try:
        yield tally
    finally:
        _tally.reset(token)


@contextmanager
def as_role(role: str) -> Iterator[None]:
    """Count the requests of this block for ``role`` (``scouts``; the rest are the look-ups')."""
    token = _role.set(role)
    try:
        yield
    finally:
        _role.reset(token)


def sent(trouble: Outcome | None = None) -> None:
    """Count one Hardcover request of the running search as it is sent, and its trouble if that is known already.
    Nothing outside a search."""
    tally = _tally.get()
    if tally is None:
        return
    tally.note(_role.get(), "sent")
    if trouble is not None:
        went_wrong(trouble)


def went_wrong(trouble: Outcome) -> None:
    """Count how a request that was counted as sent went wrong. Nothing outside a search."""
    tally = _tally.get()
    if tally is not None:
        tally.note(_role.get(), trouble)
