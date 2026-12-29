"""What the catalog calls things: its story elements, genres and moods (GH #347, ADR-122).

The Analyst is given the trope names to copy from, and the search reads the Analyst's words against all
three. They are kept per process, as the style tags and the genre list are (`agents/loaded_cache.py`), so a
turn pays no statement for them, and the text the Analyst is given stays the same from call to call, which is
what lets the provider cache it.

A turn calls `for_turn`. Only the first of a process waits for the load, two seconds at most, unless `prime` ran at
start-up. While the database has never answered it gets `NO_NAMES`, with which no idea can be thought up or looked
for.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from agentic_librarian.agents import loaded_cache
from agentic_librarian.agents.loaded_cache import WARM_WAIT_SECONDS, LoadedCache, bound_load, database_manager
from agentic_librarian.db.models import TROPE_APPROVED, Trope, Work, WorkTrope
from agentic_librarian.ideas.phrases import Dictionary, fold, says_little

logger = logging.getLogger(__name__)

# The names go into an instruction, which must not grow with the catalog without end. The catalog of
# 2026-12-15 lists 798; past the limit the names on the most books are kept.
MAX_LISTED_TROPES = 1000
# The longest of them has 73 characters. The names were written by a model from web pages: one that is
# much longer, or runs over a line, is no name and could pass for an instruction.
MAX_TROPE_NAME_CHARS = 80


@dataclass(frozen=True)
class CatalogNames:
    """The catalog's names.

    Attributes:
        tropes: Each approved trope's name with its id.
        trope_books: How many books carry each of them. A name that is absent is on none.
        genres: Each genre tag with the number of books that carry it.
        moods: Each mood tag with the number of books that carry it.
        books: How many books the catalog holds.
    """

    tropes: Mapping[str, UUID]
    trope_books: Mapping[str, int]
    genres: Mapping[str, int]
    moods: Mapping[str, int]
    books: int

    @cached_property
    def listed(self) -> tuple[str, ...]:
        """The trope names the Analyst may copy, in name order: at most `MAX_LISTED_TROPES`.

        A name that some book carries as a genre or a mood is left out ("Funny", "Lighthearted"). The
        fast pass once stored those as tropes too, so the tropes of that name say nothing about the books
        that really are funny.
        """
        tags = {fold(tag) for tag in (*self.genres, *self.moods)}
        names = [name for name in self.tropes if fold(name) not in tags and _reads_as_a_name(name)]
        kept = sorted(names, key=lambda name: (-self.trope_books.get(name, 0), name))[:MAX_LISTED_TROPES]
        return tuple(sorted(kept))

    @cached_property
    def dictionary(self) -> Dictionary:
        """All of the names by the words they say, for reading what a request asks for."""
        return Dictionary(self.genres, self.moods, self.tropes, self.books)

    @cached_property
    def _by_fold(self) -> Mapping[str, tuple[str, UUID]]:
        return {fold(name): (name, trope_id) for name, trope_id in sorted(self.tropes.items(), reverse=True)}

    def trope(self, phrase: str) -> tuple[str, UUID] | None:
        """The approved trope a phrase names, as (stored name, id), or None.

        Only case, spaces and punctuation may differ. A name that is merely near is not taken: distance
        says little here (90% of all pairs lie between 0.20 and 0.29 apart), and in the trial the model
        copied 692 of 702 names.
        """
        return self._by_fold.get(fold(phrase)) if fold(phrase) else None

    def says_little(self, trope: str) -> bool:
        """Whether a story element, by its stored name, is on so many books that sharing it says little."""
        return says_little(self.trope_books.get(trope, 0), self.books)


NO_NAMES = CatalogNames({}, {}, {}, {}, 0)


def _reads_as_a_name(name: str) -> bool:
    return 0 < len(name) <= MAX_TROPE_NAME_CHARS and name == " ".join(name.split()) and bool(fold(name))


def tropes_select() -> Select:
    """(name, id, books) of every approved trope. Only a justified link counts: one without a
    justification can be a genre or a mood that landed on a real trope (#70, #125)."""
    return (
        select(Trope.name, Trope.id, func.count(WorkTrope.work_id))
        .outerjoin(WorkTrope, (WorkTrope.trope_id == Trope.id) & WorkTrope.justification.is_not(None))
        .where(Trope.status == TROPE_APPROVED)
        .group_by(Trope.name, Trope.id)
    )


def tags_select(tags: object) -> Select:
    """(tag, books) of every genre or mood.

    Args:
        tags: `Work.genres` or `Work.moods`.
    """
    tag = func.unnest(tags).column_valued("tag", joins_implicitly=True)
    # `works` first in FROM: `unnest(works.genres)` can only refer to a table before it.
    return select(tag, func.count(Work.id.distinct())).select_from(Work).group_by(tag)


def read_names(session: Session) -> CatalogNames:
    """The names as the catalog in ``session``'s database holds them; four statements."""
    tropes = [tuple(row) for row in session.execute(tropes_select())]
    return CatalogNames(
        tropes={name: trope_id for name, trope_id, _books in tropes},
        trope_books={name: books for name, _trope_id, books in tropes if books},
        genres=_counted(session.execute(tags_select(Work.genres))),
        moods=_counted(session.execute(tags_select(Work.moods))),
        books=session.execute(select(func.count(Work.id))).scalar_one(),
    )


def _counted(rows: Iterable) -> dict[str, int]:
    return {tag: books for tag, books in rows if isinstance(tag, str) and tag.strip()}


def load_from_database() -> CatalogNames:
    """The names as the app's catalog holds them, in a session closed before returning."""
    with database_manager().get_session() as session:
        bound_load(session)
        return read_names(session)


def require_tropes(names: CatalogNames) -> CatalogNames:
    """``names``, or ValueError when they hold no trope to list: no idea could then be looked for.

    What is worked out from them is worked out here, where they are loaded, and not in a turn (the dictionary
    takes about 0.2 s).
    """
    if not names.listed:
        raise ValueError("the catalog holds no approved trope")
    names.dictionary  # noqa: B018 - a cached property
    return names


_WHAT = "names of the catalog"

# Without the names there are no ideas and the web is not asked, so a load that failed is tried again soon, and
# not in five minutes like the lists that have a seed to go on with.
_RETRY_SECONDS = 10.0

_CACHE: LoadedCache[CatalogNames] = LoadedCache(
    load_from_database,
    seed=NO_NAMES,
    check=require_tropes,
    what=_WHAT,
    size=lambda names: len(names.listed),
    log=logger,
    retry=_RETRY_SECONDS,
    source=database_manager,
)


def for_turn() -> CatalogNames:
    """The names for a chat turn. Never raises. It may block, so call it off the event loop.

    What is cached is returned at once, a stale one while a new load runs in the background. Only without any names
    does it wait for the load, as long as the other lists do (`loaded_cache.awarm`): past that this turn has none, and
    the load goes on for a later one. After a load that failed the turns of the next ten seconds go without.
    """
    if not _CACHE.is_cached() or (_CACHE.current() is NO_NAMES and not _CACHE.is_fresh()):
        try:
            return _CACHE.start_refresh().result(timeout=WARM_WAIT_SECONDS)
        except TimeoutError:
            logger.warning("%s still loading after %.1f s; this turn goes without", _WHAT, WARM_WAIT_SECONDS)
            return NO_NAMES
    names = _CACHE.current()
    if not _CACHE.is_fresh():
        _CACHE.start_refresh()
    return names


def install(names: CatalogNames) -> None:
    """Go by these names, as if they had just been loaded: for a measurement (the eval), which loads them strictly and
    whose turns must all have the ones it recorded."""
    _CACHE.install(names)


def prime() -> None:
    """Start loading in the background, for app start-up. Never raises."""
    loaded_cache.prime(_CACHE, what=_WHAT, log=logger)
