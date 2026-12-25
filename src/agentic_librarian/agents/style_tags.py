"""The approved style tags the chat agents are told about, read from the database (GH #220).

The enrichment scouts read the vocabulary per subject (``style_vocab.service.load_vocabulary``,
ADR-085). The chat agents are rebuilt on every turn, on the request path, so they read it
through a per-process cache instead: one query per instance every ``STYLE_TAGS_TTL_SECONDS``
(ADR-094). The app starts the first load at start-up (``prime``), so the first turn usually
finds it cached.

Two ways in, so building the mesh never does I/O:

* ``awarm`` / ``refresh`` load when the cache is stale. The async turn paths await ``awarm``
  before building the agents. When a list is cached, fresh or stale, ``awarm`` returns at once:
  a stale list starts a reload in one shared background thread and the turn uses the stale
  list. Only a turn with nothing cached (the process's first, or the first after the database
  manager was swapped) waits for the load, at most ``WARM_WAIT_SECONDS``, and past that goes
  ahead with the seed list. The event loop is never blocked. The load opens and closes its own
  session before returning, so no session is open while a model is called.
* ``current`` / ``analyst_instruction`` read whatever is cached (the seed before the first
  load). The agent constructors use these.

Failing safe: if the load raises (database unreachable, table missing on a pre-migration
schema, or the Postgres statement or lock timeout below firing) or returns no approved book
tag, the cache keeps the last vocabulary the database gave, or the seed if it never answered,
logs one warning per outage of each database, and treats that outcome like a load: it is used
for the lifetime and the load is retried on the first turn after it. The timeouts bound the
query, not the connect, the wait for a pooled connection or the pool's pre-ping on checkout
(it runs before the ``SET LOCAL``); until those give up, the stale list keeps being served
and no new load starts. A chat turn never fails because of this module.

An accepted or removed tag reaches each instance within about the lifetime plus one load:
owner and discriminator edits run in other processes, and nothing invalidates this cache.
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

from sqlalchemy import text

from agentic_librarian.agents import prompts
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, Vocabulary

logger = logging.getLogger(__name__)

# Five minutes: an accepted or removed tag is a rare owner/discriminator decision, so a few
# minutes before chats see it costs nothing, while one query per instance per five minutes
# (rather than per turn) is invisible to the database. A failed load is cached just as long,
# so an outage is not retried on every turn.
STYLE_TAGS_TTL_SECONDS = 300.0

# The longest a turn with nothing cached waits for a load. The query is one small SELECT (well
# under 100 ms on a healthy database); two seconds covers a cold connection, and past it the
# turn goes ahead with the seed list while the load finishes in its thread for the next turn.
WARM_WAIT_SECONDS = 2.0

# Postgres gives up on the load's query, or on waiting for a lock on the vocabulary table
# (a migration holding it, say), after this long. Without them a stuck load would never
# finish, and since loads are single-flight no later turn would start another.
LOAD_STATEMENT_TIMEOUT_MS = 2000
LOAD_LOCK_TIMEOUT_MS = 2000


@dataclass(frozen=True)
class _Entry:
    vocabulary: Vocabulary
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


class ApprovedVocabularyCache:
    """A vocabulary loaded at most once per lifetime, shared by every thread and task.

    The cached state is one immutable ``_Entry`` swapped by a single assignment, so a reader
    sees either the old entry or the new one, never half of each. Loads are single-flight: one
    caller loads while the others either serve the stale entry (when there is one) or wait for
    that load (when there is none), so concurrent turns never stampede the database.

    An entry belongs to the source it was loaded from. When ``source`` names another object
    (the eval harness and tests swap the database manager), the entry is treated as absent, not
    as stale: a turn never reads another database's vocabulary.

    Args:
        loader: Returns the database's vocabulary; may raise.
        ttl: Seconds a loaded vocabulary is used before the next ``refresh`` reloads it.
        clock: Monotonic seconds; injectable for tests.
        seed: What to use when the database has never answered.
        source: Returns what the loader currently reads from (compared by identity); ``None``
            for a cache whose loader always reads the same place.
    """

    def __init__(
        self,
        loader: Callable[[], Vocabulary],
        *,
        ttl: float = STYLE_TAGS_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        seed: Vocabulary = SEED_VOCABULARY,
        source: Callable[[], object] | None = None,
    ) -> None:
        self._loader = loader
        self._ttl = ttl
        self._clock = clock
        self._seed = seed
        self._source = source
        self._entry: _Entry | None = None
        self._lock = threading.Lock()
        # The source of the outage being reported, or None when loads are succeeding. Kept per
        # source so a swapped-in database's outage is warned about, and a recovery line never
        # refers to another database's outage.
        self._failing_on: Callable[[], object | None] | None = None
        self._inflight_lock = threading.Lock()
        self._inflight: Future[Vocabulary] | None = None

    def _current_source(self) -> object | None:
        return self._source() if self._source is not None else None

    def _usable(self, source: object | None) -> _Entry | None:
        entry = self._entry
        if entry is None or entry.source() is not source:
            return None
        return entry

    def _is_fresh(self, entry: _Entry | None) -> bool:
        return entry is not None and self._clock() - entry.loaded_at < self._ttl

    def current(self) -> Vocabulary:
        """The cached vocabulary, or the seed before the first load. Never loads."""
        entry = self._usable(self._current_source())
        return entry.vocabulary if entry is not None else self._seed

    def is_fresh(self) -> bool:
        """Whether a vocabulary for the current source is cached and younger than the lifetime."""
        return self._is_fresh(self._usable(self._current_source()))

    def is_cached(self) -> bool:
        """Whether anything for the current source is cached, fresh or stale.

        A failed load counts: it caches the vocabulary it fell back to (the last loaded list,
        or the seed), so after it turns no longer wait for loads.
        """
        return self._usable(self._current_source()) is not None

    def refresh(self) -> Vocabulary:
        """Load if stale, then return the vocabulary to use. Blocking; never raises.

        Returns:
            The fresh vocabulary, or the stale one while another caller reloads it.
        """
        source = self._current_source()
        entry = self._usable(source)
        if self._is_fresh(entry):
            return entry.vocabulary
        # With something to serve, do not queue behind a load already in progress.
        if not self._lock.acquire(blocking=entry is None):
            return entry.vocabulary
        try:
            entry = self._usable(source)
            if self._is_fresh(entry):
                return entry.vocabulary
            vocabulary = self._load(entry.vocabulary if entry is not None else self._seed, source)
            self._entry = _Entry(vocabulary, self._clock(), _ref(source))
            return vocabulary
        finally:
            self._lock.release()

    def start_refresh(self) -> Future[Vocabulary]:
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
            future: Future[Vocabulary] = Future()
            self._inflight = future

        def run() -> None:
            try:
                future.set_result(self.refresh())
            except BaseException as error:  # noqa: BLE001 - refresh never raises; never strand a waiter
                future.set_exception(error)

        threading.Thread(target=run, name="style-tags-refresh", daemon=True).start()
        return future

    def install(self, vocabulary: Vocabulary) -> None:
        """Cache ``vocabulary`` as loaded from the current source, as if a load had returned it."""
        self._entry = _Entry(vocabulary, self._clock(), _ref(self._current_source()))

    def reset(self) -> None:
        """Forget the cached vocabulary, so the next ``refresh`` loads."""
        self._entry = None

    def _load(self, fallback: Vocabulary, source: object | None) -> Vocabulary:
        failing = self._failing_on is not None and self._failing_on() is source
        try:
            vocabulary = require_approved_book_tag(self._loader())
        except Exception as error:  # noqa: BLE001 - see the module docstring: never fail a turn
            if not failing:
                self._failing_on = _ref(source)
                logger.warning(
                    "chat agents could not load the approved style tags (%s: %s); using the %s until it recovers",
                    type(error).__name__,
                    error,
                    "seed list" if fallback is self._seed else "last loaded list",
                )
            return fallback
        if failing:
            logger.info("chat agents loaded the approved style tags again")
        self._failing_on = None
        # The same fields and names prompts.style_tag_list renders into the Analyst's prompt.
        logger.info(
            "chat agents loaded %d approved style tags for the Analyst's prompt",
            sum(len(f.approved_names) for f in vocabulary.fields_for(Entity.WORK)),
        )
        return vocabulary


def require_approved_book_tag(vocabulary: Vocabulary) -> Vocabulary:
    """``vocabulary``, or ValueError when no book field has an approved tag.

    The cache treats such a vocabulary as a failed load; so does the eval, which must record
    the text the agents were given.
    """
    if not any(f.approved_names for f in vocabulary.fields_for(Entity.WORK)):
        raise ValueError("the database holds no approved book style tag")
    return vocabulary


def database_manager() -> object:
    """The database manager ``load_from_database`` reads through, as it is right now."""
    # Imported here, not at module level: the MCP server module is heavy, and resolving
    # ``server.db_manager`` at call time honours ``set_db_manager`` overrides.
    from agentic_librarian.mcp import server

    return server.db_manager


def load_from_database() -> Vocabulary:
    """The vocabulary as the app's database holds it, in a session closed before returning.

    On Postgres the query and any wait for a lock are bounded (``LOAD_STATEMENT_TIMEOUT_MS``,
    ``LOAD_LOCK_TIMEOUT_MS``), for this transaction only; past them this raises.
    """
    from agentic_librarian.style_vocab import service

    with database_manager().get_session() as session:
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text(f"SET LOCAL statement_timeout = {int(LOAD_STATEMENT_TIMEOUT_MS)}"))
            session.execute(text(f"SET LOCAL lock_timeout = {int(LOAD_LOCK_TIMEOUT_MS)}"))
        return service.load_vocabulary(session)


_CACHE = ApprovedVocabularyCache(load_from_database, source=database_manager)


def current() -> Vocabulary:
    """The process cache's vocabulary. Never loads."""
    return _CACHE.current()


def load_strict() -> Vocabulary:
    """Load the current database's vocabulary into the process cache, or raise.

    For a measurement (the eval harness), where the web path's fallback to the seed after a
    failed or slow load would make the agents run on text other than the one recorded. No
    time bound beyond the query's own timeouts; any failure propagates and nothing is cached.
    Blocking: call it off the event loop.
    """
    vocabulary = require_approved_book_tag(load_from_database())
    _CACHE.install(vocabulary)
    return vocabulary


def analyst_instruction(*, reader_profile: bool = False) -> str:
    """The Analyst's instruction with the cached approved book tags. Never loads.

    Args:
        reader_profile: The text for an Analyst that holds ``get_reader_profile``
            (``CHAT_READER_PROFILE`` on, GH #258) instead of today's.
    """
    return prompts.analyst_instruction(current(), reader_profile=reader_profile)


def refresh() -> Vocabulary:
    """Load the process cache if stale (blocking). For sync entry points with no event loop."""
    return _CACHE.refresh()


def reset() -> None:
    """Forget the process cache's vocabulary, so the next turn loads it.

    Process-local, and nothing in the app calls it: owner and discriminator edits run in other
    processes, so a change reaches each instance by the lifetime running out, not by this.
    """
    _CACHE.reset()


def prime(cache: ApprovedVocabularyCache | None = None) -> None:
    """Start loading in the background and return at once; for app start-up. Never raises.

    Args:
        cache: The cache to load; the process cache by default.
    """
    try:
        (cache or _CACHE).start_refresh()
    except Exception:  # noqa: BLE001 - start-up must not fail on this; the turn path falls back
        logger.warning("could not start loading the approved style tags", exc_info=True)


async def awarm(cache: ApprovedVocabularyCache | None = None, timeout: float = WARM_WAIT_SECONDS) -> None:
    """Make sure a turn's agents get a usable vocabulary, without blocking the event loop.

    A fresh list: returns at once. A stale list: starts a reload in the background and returns
    at once, so the turn uses the stale list. Nothing cached: waits for the load at most
    ``timeout`` seconds; past that the turn uses the seed list and the load finishes in its
    thread for a later turn. Never raises.

    Args:
        cache: The cache to warm; the process cache by default.
        timeout: Longest wait when nothing is cached, in seconds.
    """
    cache = cache or _CACHE
    try:
        if cache.is_fresh():
            return
        if cache.is_cached():
            cache.start_refresh()
            return
        # shield: a timed-out wait must not cancel the shared load other turns are waiting on.
        await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(cache.start_refresh())), timeout)
    except TimeoutError:
        logger.warning(
            "approved style tags still loading after %.1fs with nothing cached; this turn's Analyst uses the seed list",
            timeout,
        )
    except Exception:  # noqa: BLE001 - refresh never raises; this guards the turn regardless
        logger.warning("could not refresh the approved style tags", exc_info=True)
