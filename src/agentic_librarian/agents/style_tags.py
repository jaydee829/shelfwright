"""The approved style tags the chat agents are told about, read from the database (GH #220).

The enrichment scouts read the vocabulary per subject (``style_vocab.service.load_vocabulary``,
ADR-085). The chat agents are rebuilt on every turn, on the request path, so they read it
through a per-process cache instead (ADR-094): ``loaded_cache`` says how it loads, how long a
turn waits for it and what stands in when the database does not answer. The app starts the
first load at start-up (``prime``), so the first turn usually finds it cached.

``awarm`` / ``refresh`` load when the cache is stale; ``current`` / ``analyst_instruction`` read
whatever is cached, and the agent constructors use those. A vocabulary with no approved book
tag counts as a failed load.

An accepted or removed tag reaches each instance within about the lifetime plus one load:
owner and discriminator edits run in other processes, and nothing invalidates this cache.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence

from agentic_librarian.agents import loaded_cache, prompts
from agentic_librarian.agents.loaded_cache import (
    LOAD_LOCK_TIMEOUT_MS,
    LOAD_STATEMENT_TIMEOUT_MS,
    WARM_WAIT_SECONDS,
    LoadedCache,
    bound_load,
    database_manager,
)
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, Vocabulary

__all__ = [
    "LOAD_LOCK_TIMEOUT_MS",
    "LOAD_STATEMENT_TIMEOUT_MS",
    "STYLE_TAGS_TTL_SECONDS",
    "WARM_WAIT_SECONDS",
    "ApprovedVocabularyCache",
    "analyst_instruction",
    "awarm",
    "current",
    "database_manager",
    "load_from_database",
    "load_strict",
    "prime",
    "refresh",
    "require_approved_book_tag",
    "reset",
]

logger = logging.getLogger(__name__)

STYLE_TAGS_TTL_SECONDS = loaded_cache.TTL_SECONDS

_WHAT = "approved style tags"


def require_approved_book_tag(vocabulary: Vocabulary) -> Vocabulary:
    """``vocabulary``, or ValueError when no book field has an approved tag.

    The cache treats such a vocabulary as a failed load; so does the eval, which must record
    the text the agents were given.
    """
    if not any(f.approved_names for f in vocabulary.fields_for(Entity.WORK)):
        raise ValueError("the database holds no approved book style tag")
    return vocabulary


def _listed(vocabulary: Vocabulary) -> int:
    # The same fields and names prompts.style_tag_list renders into the Analyst's prompt.
    return sum(len(f.approved_names) for f in vocabulary.fields_for(Entity.WORK))


class ApprovedVocabularyCache(LoadedCache[Vocabulary]):
    """The ``LoadedCache`` of a vocabulary: the seed vocabulary stands in, and one with no
    approved book tag counts as a failed load.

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
        super().__init__(
            loader,
            seed=seed,
            check=require_approved_book_tag,
            what=_WHAT,
            size=_listed,
            log=logger,
            ttl=ttl,
            clock=clock,
            source=source,
        )


def load_from_database() -> Vocabulary:
    """The vocabulary as the app's database holds it, in a session closed before returning.

    On Postgres the query and any wait for a lock are bounded (``LOAD_STATEMENT_TIMEOUT_MS``,
    ``LOAD_LOCK_TIMEOUT_MS``), for this transaction only; past them this raises.
    """
    from agentic_librarian.style_vocab import service

    with database_manager().get_session() as session:
        bound_load(session)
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


def analyst_instruction(*, reader_profile: bool = False, genre_tags: Sequence[str] | None = None) -> str:
    """The Analyst's instruction with the cached approved book tags. Never loads.

    Args:
        reader_profile: The text for an Analyst that holds ``get_reader_profile``
            (``CHAT_READER_PROFILE`` on, GH #258) instead of today's.
        genre_tags: With ``reader_profile``, the genres an Analyst that names genres may
            choose from (``CHAT_GENRE_SEARCH`` on, GH #334).
    """
    return prompts.analyst_instruction(current(), reader_profile=reader_profile, genre_tags=genre_tags)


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
    loaded_cache.prime(cache or _CACHE, what=_WHAT, log=logger)


async def awarm(cache: ApprovedVocabularyCache | None = None, timeout: float = WARM_WAIT_SECONDS) -> None:
    """Make sure a turn's agents get a usable vocabulary (``loaded_cache.awarm``). Never raises.

    Args:
        cache: The cache to warm; the process cache by default.
        timeout: Longest wait when nothing is cached, in seconds.
    """
    await loaded_cache.awarm(cache or _CACHE, timeout, what=_WHAT, log=logger)
