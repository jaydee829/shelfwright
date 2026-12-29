"""A list the chat agents are told about, loaded from the database and cached per process.

The chat agents are rebuilt on every turn, on the request path, so what their prompts list from
the database is read through a cache: one query per instance every ``TTL_SECONDS``. Two lists use
it: the approved style tags (``style_tags``, GH #220, ADR-094) and the genre list
(``genre_list``, GH #334, ADR-112).

Two ways in, so building the mesh never does I/O:

* ``awarm`` / ``LoadedCache.refresh`` load when the cache is stale. The async turn paths await
  ``awarm`` before building the agents. When a value is cached, fresh or stale, ``awarm``
  returns at once: a stale one starts a reload in one shared background thread and the turn uses
  the stale value. Only a turn with nothing cached (the process's first, or the first after the
  database manager was swapped) waits for the load, at most ``WARM_WAIT_SECONDS``, and past
  that goes ahead with the seed. The event loop is never blocked. A loader opens and closes its
  own session before returning, so no session is open while a model is called.
* ``LoadedCache.current`` reads whatever is cached (the seed before the first load). The agent
  constructors use this.

Failing safe: if the load raises (database unreachable, table missing on a pre-migration
schema, or a timeout of ``bound_load`` firing) or its value fails the check, the cache keeps the
last value the database gave, or the seed if it never answered, logs one warning per outage of
each database, and treats that outcome like a load: it is used for the lifetime and the load is
retried on the first turn after it. The timeouts bound the query, not the connect, the wait for
a pooled connection or the pool's pre-ping on checkout (it runs before the ``SET LOCAL``);
until those give up, the stale value keeps being served and no new load starts. A chat turn
never fails because of this module.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import weakref
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Generic, TypeVar

from sqlalchemy import text
from sqlalchemy.orm import Session

T = TypeVar("T")


# Five minutes: what the lists hold changes rarely (an owner's or discriminator's decision on a
# tag; a fifth book of a genre), so a few minutes before chats see it costs nothing, while one
# query per instance per five minutes (rather than per turn) is invisible to the database. A
# failed load is cached just as long, so an outage is not retried on every turn.
TTL_SECONDS = 300.0

# The longest a turn with nothing cached waits for a load. The query is one small SELECT (well
# under 100 ms on a healthy database); two seconds covers a cold connection, and past it the
# turn goes ahead with the seed list while the load finishes in its thread for the next turn.
WARM_WAIT_SECONDS = 2.0

# Postgres gives up on a load's query, or on waiting for a lock on the table it reads
# (a migration holding it, say), after this long. Without them a stuck load would never
# finish, and since loads are single-flight no later turn would start another.
LOAD_STATEMENT_TIMEOUT_MS = 2000
LOAD_LOCK_TIMEOUT_MS = 2000


@dataclass(frozen=True)
class _Entry(Generic[T]):
    value: T
    loaded_at: float
    # What the entry was loaded from, held weakly so a swapped-out database manager (and its
    # connection pool) is not kept alive by the cache. Called, it gives the source or None.
    source: Callable[[], object | None]


def _unkeyed() -> None:
    return None


def _ref(source: object | None) -> Callable[[], object | None]:
    if source is None:
        return _unkeyed
    try:
        return weakref.ref(source)
    except TypeError:  # a source that cannot be weakly referenced is held strongly
        return lambda: source


class LoadedCache(Generic[T]):
    """A value loaded at most once per lifetime, shared by every thread and task.

    The cached state is one immutable ``_Entry`` swapped by a single assignment, so a reader
    sees either the old entry or the new one, never half of each. Loads are single-flight: one
    caller loads while the others either serve the stale entry (when there is one) or wait for
    that load (when there is none), so concurrent turns never stampede the database.

    An entry belongs to the source it was loaded from. When ``source`` names another object
    (the eval harness and tests swap the database manager), the entry is treated as absent, not
    as stale: a turn never reads another database's value.

    Args:
        loader: Returns the database's value; may raise.
        seed: What to use when the database has never answered.
        check: Returns the loaded value, or raises when it is no use to a turn; the load then
            counts as failed.
        what: What the value is, for the log ("approved style tags").
        size: How many entries the Analyst's prompt lists from the value, for the log.
        log: Where to log; the owning module's logger, so an operator sees whose load it was.
        ttl: Seconds a loaded value is used before the next ``refresh`` reloads it.
        retry: Seconds after which a FAILED load is tried again; None for as long as a loaded value is
            used. For a cache whose seed is no substitute (the names of the catalog, GH #347).
        clock: Monotonic seconds; injectable for tests.
        source: Returns what the loader currently reads from (compared by identity); ``None``
            for a cache whose loader always reads the same place.
    """

    def __init__(
        self,
        loader: Callable[[], T],
        *,
        seed: T,
        check: Callable[[T], T],
        what: str,
        size: Callable[[T], int],
        log: logging.Logger,
        ttl: float = TTL_SECONDS,
        retry: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        source: Callable[[], object] | None = None,
    ) -> None:
        self._loader = loader
        self._ttl = ttl
        self._retry = ttl if retry is None else retry
        self._clock = clock
        self._seed = seed
        self._check = check
        self._what = what
        self._size = size
        self._log = log
        self._source = source
        self._entry: _Entry[T] | None = None
        self._lock = threading.Lock()
        # The source of the outage being reported, or None when loads are succeeding. Kept per
        # source so a swapped-in database's outage is warned about, and a recovery line never
        # refers to another database's outage.
        self._failing_on: Callable[[], object | None] | None = None
        self._inflight_lock = threading.Lock()
        self._inflight: Future[T] | None = None

    def _current_source(self) -> object | None:
        return self._source() if self._source is not None else None

    def _usable(self, source: object | None) -> _Entry[T] | None:
        entry = self._entry
        if entry is None or entry.source() is not source:
            return None
        return entry

    def _is_fresh(self, entry: _Entry[T] | None) -> bool:
        return entry is not None and self._clock() - entry.loaded_at < self._ttl

    def current(self) -> T:
        """The cached value, or the seed before the first load. Never loads."""
        entry = self._usable(self._current_source())
        return entry.value if entry is not None else self._seed

    def is_fresh(self) -> bool:
        """Whether a value for the current source is cached and younger than the lifetime."""
        return self._is_fresh(self._usable(self._current_source()))

    def is_cached(self) -> bool:
        """Whether anything for the current source is cached, fresh or stale.

        A failed load counts: it caches the value it fell back to (the last loaded one,
        or the seed), so after it turns no longer wait for loads.
        """
        return self._usable(self._current_source()) is not None

    def refresh(self) -> T:
        """Load if stale, then return the value to use. Blocking; never raises.

        Returns:
            The fresh value, or the stale one while another caller reloads it.
        """
        source = self._current_source()
        entry = self._usable(source)
        if self._is_fresh(entry):
            return entry.value
        # With something to serve, do not queue behind a load already in progress.
        if not self._lock.acquire(blocking=entry is None):
            return entry.value
        try:
            entry = self._usable(source)
            if self._is_fresh(entry):
                return entry.value
            value, loaded = self._load(entry.value if entry is not None else self._seed, source)
            # A failed load counts as one that is older already, so that it runs out sooner.
            age = 0.0 if loaded else self._ttl - self._retry
            self._entry = _Entry(value, self._clock() - age, _ref(source))
            return value
        finally:
            self._lock.release()

    def start_refresh(self) -> Future[T]:
        """``refresh`` in a background thread, shared: while one is running, callers get it.

        The turn path uses this rather than ``asyncio.to_thread``: that pool also runs every
        tool call, and during a hung first load each waiting turn would park one of its threads
        on the lock. Here a hung load ties up one daemon thread however many turns wait on it.
        Once a load has finished, successfully or not, the next call starts a new one.

        Returns:
            A future that resolves to ``refresh``'s result; it never holds an exception.
        """
        with self._inflight_lock:
            if self._inflight is not None and not self._inflight.done():
                return self._inflight
            future: Future[T] = Future()
            self._inflight = future

        def run() -> None:
            try:
                future.set_result(self.refresh())
            except BaseException as error:  # noqa: BLE001 - refresh never raises; never strand a waiter
                future.set_exception(error)

        threading.Thread(target=run, name=f"{self._log.name}-refresh", daemon=True).start()
        return future

    def install(self, value: T) -> None:
        """Cache ``value`` as loaded from the current source, as if a load had returned it."""
        self._entry = _Entry(value, self._clock(), _ref(self._current_source()))

    def reset(self) -> None:
        """Forget the cached value, so the next ``refresh`` loads."""
        self._entry = None

    def _load(self, fallback: T, source: object | None) -> tuple[T, bool]:
        """The value to use, and whether the load gave it."""
        failing = self._failing_on is not None and self._failing_on() is source
        try:
            value = self._check(self._loader())
        except Exception as error:  # noqa: BLE001 - see the module docstring: never fail a turn
            if not failing:
                self._failing_on = _ref(source)
                self._log.warning(
                    "chat agents could not load the %s (%s: %s); using the %s until it recovers",
                    self._what,
                    type(error).__name__,
                    error,
                    "seed list" if fallback is self._seed else "last loaded list",
                )
            return fallback, False
        if failing:
            self._log.info("chat agents loaded the %s again", self._what)
        self._failing_on = None
        self._log.info("chat agents loaded %d %s for the Analyst's prompt", self._size(value), self._what)
        return value, True


def database_manager() -> object:
    """The database manager the loaders read through, as it is right now."""
    # Imported here, not at module level: the MCP server module is heavy, and resolving
    # ``server.db_manager`` at call time honours ``set_db_manager`` overrides.
    from agentic_librarian.mcp import server

    return server.db_manager


def bound_load(session: Session) -> None:
    """On Postgres, bound this transaction's queries and lock waits (``LOAD_STATEMENT_TIMEOUT_MS``,
    ``LOAD_LOCK_TIMEOUT_MS``); past them a statement raises."""
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text(f"SET LOCAL statement_timeout = {int(LOAD_STATEMENT_TIMEOUT_MS)}"))
        session.execute(text(f"SET LOCAL lock_timeout = {int(LOAD_LOCK_TIMEOUT_MS)}"))


def prime(cache: LoadedCache, *, what: str, log: logging.Logger) -> None:
    """Start loading in the background and return at once; for app start-up. Never raises.

    Args:
        cache: The cache to load.
        what: What the value is, for the log.
        log: Where to log.
    """
    try:
        cache.start_refresh()
    except Exception:  # noqa: BLE001 - start-up must not fail on this; the turn path falls back
        log.warning("could not start loading the %s", what, exc_info=True)


async def awarm(cache: LoadedCache, timeout: float = WARM_WAIT_SECONDS, *, what: str, log: logging.Logger) -> None:
    """Make sure a turn's agents get a usable value, without blocking the event loop.

    A fresh value: returns at once. A stale one: starts a reload in the background and returns
    at once, so the turn uses the stale value. Nothing cached: waits for the load at most
    ``timeout`` seconds; past that the turn uses the seed and the load finishes in its thread
    for a later turn. Never raises.

    Args:
        cache: The cache to warm.
        timeout: Longest wait when nothing is cached, in seconds.
        what: What the value is, for the log.
        log: Where to log.
    """
    try:
        if cache.is_fresh():
            return
        if cache.is_cached():
            cache.start_refresh()
            return
        # shield: a timed-out wait must not cancel the shared load other turns are waiting on.
        await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(cache.start_refresh())), timeout)
    except TimeoutError:
        log.warning(
            "%s still loading after %.1fs with nothing cached; this turn's Analyst uses the seed list", what, timeout
        )
    except Exception:  # noqa: BLE001 - refresh never raises; this guards the turn regardless
        log.warning("could not refresh the %s", what, exc_info=True)
