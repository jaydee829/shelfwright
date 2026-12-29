"""A load that failed is tried again soon where the seed is no substitute (GH #347, ADR-124).

Without the catalog's names there are no ideas and the web is not asked. The other lists have a seed to go on with, and
keep a failed load for as long as a loaded one, so that an outage is not retried on every turn.
"""

from __future__ import annotations

import logging

import pytest

from agentic_librarian.agents.loaded_cache import TTL_SECONDS, LoadedCache
from agentic_librarian.ideas import names

NAMES = object()


@pytest.fixture
def cache():
    """``cache(outcomes, retry)`` loads these in turn; an exception fails. ``cache.now`` is the clock."""

    class Make:
        now = 0.0
        loads = 0

        def __call__(self, outcomes: list, retry: float | None) -> LoadedCache:
            def load() -> object:
                self.loads += 1
                outcome = outcomes.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome

            return LoadedCache(
                load,
                seed=names.NO_NAMES,
                check=lambda value: value,
                what="names",
                size=lambda _value: 0,
                log=logging.getLogger(__name__),
                clock=lambda: self.now,
                retry=retry,
            )

    return Make()


def test_a_failed_load_of_the_names_costs_seconds_and_not_five_minutes(monkeypatch, cache) -> None:
    assert names._CACHE._retry == 10.0
    monkeypatch.setattr(names, "_CACHE", cache([RuntimeError("statement timeout"), NAMES], names._RETRY_SECONDS))

    got = []
    for cache.now in (0.0, 5.0, 11.0, 200.0):
        got.append(names.for_turn())

    assert got == [names.NO_NAMES, names.NO_NAMES, NAMES, NAMES] and cache.loads == 2


def test_names_that_were_loaded_are_served_while_a_later_load_fails(monkeypatch, cache) -> None:
    """Old names are far better than none, and the turn does not wait."""
    held = cache([NAMES, RuntimeError("down"), NAMES], names._RETRY_SECONDS)
    monkeypatch.setattr(names, "_CACHE", held)
    assert names.for_turn() is NAMES

    cache.now = TTL_SECONDS + 1
    assert names.for_turn() is NAMES
    held.start_refresh().result(timeout=10)
    assert held.current() is NAMES


def test_every_other_list_keeps_a_failed_load_as_long_as_before(cache) -> None:
    other = cache([RuntimeError("down"), NAMES], None)
    for cache.now, loads in ((0.0, 1), (TTL_SECONDS - 1, 1), (TTL_SECONDS + 1, 2)):
        other.refresh()
        assert cache.loads == loads
