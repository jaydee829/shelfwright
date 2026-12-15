"""The approved style tags the chat agents are told about, read from the database (GH #220).

The enrichment scouts read the vocabulary per subject (``style_vocab.service.load_vocabulary``,
ADR-085). The chat agents are rebuilt on every turn, on the request path, so they read it
through a per-process cache instead: one query per instance every ``STYLE_TAGS_TTL_SECONDS``.

Two ways in, so building the mesh never does I/O:

* ``refresh`` / ``awarm`` load when the cache is stale. The async turn paths await ``awarm``
  before building the agents; it runs the load in one shared background thread and waits at most
  ``WARM_WAIT_SECONDS``, so the event loop is never blocked and a slow database delays a turn
  by that bound at most. The load opens and closes its own session before returning, so no
  session is open while a model is called.
* ``current`` / ``analyst_instruction`` read whatever is cached (the seed before the first
  load). The agent constructors use these.

Failing safe: if the load raises (database unreachable, table missing on a pre-migration
schema) or returns no approved book tag, the cache keeps the last vocabulary the database gave,
or the seed if it never answered, logs one warning per outage, and retries after the lifetime.
A chat turn never fails because of this module.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass

from agentic_librarian.agents import prompts
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, Vocabulary

logger = logging.getLogger(__name__)

# Five minutes: an accepted or removed tag is a rare owner/discriminator decision, so a few
# minutes before chats see it costs nothing, while one query per instance per five minutes
# (rather than per turn) is invisible to the database. A failed load is cached just as long,
# so an outage is not retried on every turn.
STYLE_TAGS_TTL_SECONDS = 300.0

# The longest a turn waits for a load. The query is one small SELECT (well under 100 ms on a
# healthy database); two seconds covers a cold connection, and past it the turn goes ahead
# with what is cached while the load finishes in its thread.
WARM_WAIT_SECONDS = 2.0


@dataclass(frozen=True)
class _Entry:
    vocabulary: Vocabulary
    loaded_at: float


class ApprovedVocabularyCache:
    """A vocabulary loaded at most once per lifetime, shared by every thread and task.

    The cached state is one immutable ``_Entry`` swapped by a single assignment, so a reader
    sees either the old entry or the new one, never half of each. Loads are single-flight: one
    caller loads while the others either serve the stale entry (when there is one) or wait for
    that load (on the very first), so concurrent turns never stampede the database.

    Args:
        loader: Returns the database's vocabulary; may raise.
        ttl: Seconds a loaded vocabulary is used before the next ``refresh`` reloads it.
        clock: Monotonic seconds; injectable for tests.
        seed: What to use when the database has never answered.
    """

    def __init__(
        self,
        loader: Callable[[], Vocabulary],
        *,
        ttl: float = STYLE_TAGS_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        seed: Vocabulary = SEED_VOCABULARY,
    ) -> None:
        self._loader = loader
        self._ttl = ttl
        self._clock = clock
        self._seed = seed
        self._entry: _Entry | None = None
        self._lock = threading.Lock()
        self._failing = False
        self._inflight_lock = threading.Lock()
        self._inflight: Future[Vocabulary] | None = None

    def current(self) -> Vocabulary:
        """The cached vocabulary, or the seed before the first load. Never loads."""
        entry = self._entry
        return entry.vocabulary if entry is not None else self._seed

    def is_fresh(self) -> bool:
        """Whether a loaded vocabulary is cached and younger than the lifetime."""
        entry = self._entry
        return entry is not None and self._clock() - entry.loaded_at < self._ttl

    def refresh(self) -> Vocabulary:
        """Load if stale, then return the vocabulary to use. Blocking; never raises.

        Returns:
            The fresh vocabulary, or the stale one while another caller reloads it.
        """
        entry = self._entry
        if entry is not None and self._clock() - entry.loaded_at < self._ttl:
            return entry.vocabulary
        # With something to serve, do not queue behind a load already in progress.
        if not self._lock.acquire(blocking=entry is None):
            return entry.vocabulary
        try:
            entry = self._entry
            if entry is not None and self._clock() - entry.loaded_at < self._ttl:
                return entry.vocabulary
            vocabulary = self._load(fallback=self.current())
            self._entry = _Entry(vocabulary, self._clock())
            return vocabulary
        finally:
            self._lock.release()

    def start_refresh(self) -> Future[Vocabulary]:
        """``refresh`` in a background thread, shared: while one is running, callers get it.

        The turn path uses this rather than ``asyncio.to_thread``: that pool also runs every
        tool call, and during a hung first load each waiting turn would park one of its threads
        on the lock. Here a hung load ties up one daemon thread however many turns wait on it.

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

    def reset(self) -> None:
        """Forget the cached vocabulary, so the next ``refresh`` loads."""
        self._entry = None

    def _load(self, fallback: Vocabulary) -> Vocabulary:
        try:
            vocabulary = self._loader()
            if not any(f.approved_names for f in vocabulary.fields_for(Entity.WORK)):
                raise ValueError("the database holds no approved book style tag")
        except Exception as error:  # noqa: BLE001 - see the module docstring: never fail a turn
            if not self._failing:
                self._failing = True
                logger.warning(
                    "chat agents could not load the approved style tags (%s: %s); using the %s until it recovers",
                    type(error).__name__,
                    error,
                    "seed list" if fallback is self._seed else "last loaded list",
                )
            return fallback
        if self._failing:
            self._failing = False
            logger.info("chat agents loaded the approved style tags again")
        return vocabulary


def load_from_database() -> Vocabulary:
    """The vocabulary as the app's database holds it, in a session closed before returning."""
    # Imported here, not at module level: the MCP server module is heavy, and resolving
    # ``server.db_manager`` at call time honours ``set_db_manager`` overrides.
    from agentic_librarian.mcp import server
    from agentic_librarian.style_vocab import service

    with server.db_manager.get_session() as session:
        return service.load_vocabulary(session)


_CACHE = ApprovedVocabularyCache(load_from_database)


def current() -> Vocabulary:
    """The process cache's vocabulary. Never loads."""
    return _CACHE.current()


def analyst_instruction() -> str:
    """The Analyst's instruction with the cached approved book tags. Never loads."""
    return prompts.analyst_instruction(current())


def refresh() -> Vocabulary:
    """Load the process cache if stale (blocking). For sync entry points with no event loop."""
    return _CACHE.refresh()


def reset() -> None:
    """Forget the process cache's vocabulary (tests, or after an owner edit)."""
    _CACHE.reset()


async def awarm(cache: ApprovedVocabularyCache | None = None, timeout: float = WARM_WAIT_SECONDS) -> None:
    """Bring the cache up to date before a turn builds its agents, off the event loop.

    Waits at most ``timeout`` seconds; past that the turn uses what is cached and the load
    finishes in its worker thread for the next turn. Never raises.

    Args:
        cache: The cache to warm; the process cache by default.
        timeout: Longest wait, in seconds.
    """
    cache = cache or _CACHE
    if cache.is_fresh():
        return
    try:
        # shield: a timed-out wait must not cancel the shared load other turns are waiting on.
        await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(cache.start_refresh())), timeout)
    except TimeoutError:
        logger.info("approved style tags still loading after %.1fs; this turn uses the cached list", timeout)
    except Exception:  # noqa: BLE001 - refresh never raises; this guards the turn regardless
        logger.warning("could not refresh the approved style tags", exc_info=True)
