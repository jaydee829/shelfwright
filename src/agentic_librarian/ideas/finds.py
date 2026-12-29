"""What the web named for an idea, looked up (GH #347, ADR-124).

A title from the web is a claim. It counts once the book sources know it (`mcp.server.look_up_book`, today's fast
look-up), and it is offered only if the reader may be offered it (`search.check_find`). The finds of an idea are
tried in their order and one at a time: the first that passes is kept and the others are never looked up, because
each new book starts a paid analysis.

- **At most three new books a turn** come into the catalog, counted right before each is stored. What the sources
  say of a new book is held against the request and against the reader's place in its series first
  (`series.place.places_of_new_book`), so that a book that would fall is not stored at all.
- **A look-up that comes too late stores nothing.** It stops before the write when its time is up or the reader has
  gone, and asks no further source (`core.background.within`). Residuals: a request that is under way ends by its own
  limit, ten seconds a try; a write that has begun is finished, and its book is then in the catalog without being
  offered.
- **No web search for a title the sources do not know** (`two_phase.enrich_fast`): it is dropped.
- No session is open while a source is asked (`enrich_fast` keeps that rule); the check has a short one of its own.

It blocks, and is meant for a thread of its own per idea.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from typing import Any, Literal
from uuid import UUID

from agentic_librarian.agents.loaded_cache import bound_load
from agentic_librarian.core import background
from agentic_librarian.core.background import TimeLeft
from agentic_librarian.ideas.answer import Brainstorm, Idea
from agentic_librarian.ideas.names import CatalogNames
from agentic_librarian.ideas.phrases import read_request
from agentic_librarian.ideas.scouts import Find, ScoutBook
from agentic_librarian.ideas.search import FoundBook, WhyNot, check_find, unsuitable
from agentic_librarian.ideas.turn_state import BookName, TurnState
from agentic_librarian.mcp import server
from agentic_librarian.series.names import SeriesLink
from agentic_librarian.series.place import places_of_new_book, refusing

logger = logging.getLogger(__name__)

# The step the reader's screen shows for it: today's tool for the same thing.
STEP = "enrich_and_persist_work"

# not_found: no source knows it. same_book: another idea of the search came first. given_before: an earlier search of
# the turn gave it to the Librarian. no_room: the turn has brought in as many new books as it may. failed: the look-up
# broke off. late: its time was up.
Dropped = WhyNot | Literal["not_found", "same_book", "given_before", "no_room", "failed", "late"]

# Why a title would fall again in the same turn, whatever the next search asks for. Not "to_avoid": a refusal can be
# taken back in between.
_FALLS_AGAIN = frozenset({"not_found", "held_back", "already_read", "later_volume"})


@dataclass(frozen=True)
class Reader:
    """Who is looked for, and what they want: the same for every find of a search."""

    user_id: UUID
    today: date
    brainstorm: Brainstorm = field(repr=False)
    names: CatalogNames = field(repr=False)
    state: TurnState = field(repr=False)
    search: int = 1

    @cached_property
    def wants_standalone(self) -> bool:
        """Whether a book must be in no series."""
        return read_request(self.brainstorm.asked_for, self.brainstorm.avoid, self.names.dictionary).standalone


@dataclass(frozen=True)
class Kept:
    """A find that may be offered.

    Attributes:
        book: The book in the catalog.
        find: What the web, or a book source, said of it.
        new: Whether it came into the catalog in this turn.
    """

    book: FoundBook
    find: Find = field(repr=False)
    new: bool


@dataclass
class LookedUp:
    """What has come of an idea's finds so far: the one that is kept, how many were looked up, and why the others
    fell. It is filled in while the look-ups run, so that something is known of them when they are late.

    ``each`` has an entry for every look-up that ended: its seconds, what came of it, and how many genres the sources
    gave a book that was stored. A rate limit of a source shows there, as a late look-up or a new book without any.
    With the finding scouts, it also says which sources had named the book (``from``), and ``not_looked_up`` counts
    the finds left when the most an idea may look up was reached.
    """

    kept: Kept | None = None
    looked_up: int = 0
    dropped: Counter[Dropped] = field(default_factory=Counter)
    each: list[dict[str, Any]] = field(default_factory=list)
    not_looked_up: int = 0

    def so_far(self) -> LookedUp:
        """A copy that no thread is still writing to."""
        return LookedUp(self.kept, self.looked_up, Counter(dict(self.dropped)), list(self.each), self.not_looked_up)


def look_up_the_first(
    finds: Sequence[Find],
    idea: Idea,
    reader: Reader,
    time_left: TimeLeft,
    result: LookedUp,
    *,
    most: int | None = None,
) -> None:
    """Look up an idea's finds until one may be offered. Never raises.

    Args:
        finds: What the web, and with the finding scouts the book sources, named: best first.
        idea: The idea they were found for.
        reader: Who they are for.
        time_left: How long this may take. No look-up starts once it is up, and none that is running stores a book.
        result: Filled in as it goes.
        most: How many may be looked up; None: all of them (the web names three at most).
    """
    for place, find in enumerate(finds):
        if most is not None and result.looked_up >= most:
            result.not_looked_up = len(finds) - place
            return
        if time_left.is_up():
            result.dropped["late"] += 1
            return
        name = BookName.of(find.title, [find.author])
        if reason := reader.state.why_not_try(reader.search, name):
            result.dropped[reason] += 1
            continue
        result.looked_up += 1
        reader.state.at_step(STEP)
        started = time.monotonic()
        came = _look_up(find, idea, reader, time_left)
        seconds = round(time.monotonic() - started, 2)
        named_by = {"from": list(find.sources)} if isinstance(find, ScoutBook) else {}
        if isinstance(came, Kept):
            what = {"came_to": "new", "genres": len(came.book.genres)} if came.new else {"came_to": "known"}
            result.each.append({"seconds": seconds, **what, **named_by})
            result.kept = came
            return
        result.each.append({"seconds": seconds, "came_to": came, **named_by})
        result.dropped[came] += 1
        if came in _FALLS_AGAIN:
            reader.state.fell(name, came)


def _look_up(find: Find, idea: Idea, reader: Reader, time_left: TimeLeft) -> Kept | Dropped:
    if not server._valid_name(find.title) or not server._valid_name(find.author):
        return "not_found"
    newcomer = _Newcomer(find, reader, time_left)
    try:
        with background.within(time_left):
            # The sources at the same time: a reader waits for this, under its time limit (GH #347).
            resolved = server.look_up_book(find.title, find.author, "ebook", newcomer.may_store, sources_at_once=True)
    except Exception as error:  # noqa: BLE001 - one book that cannot be looked up is not worth the search
        logger.warning("a book from the web could not be looked up (%s)", type(error).__name__)
        newcomer.leaves()
        return "failed"
    if resolved is None:
        newcomer.leaves()
        # A source that had no time left to be asked says nothing about the book.
        return newcomer.why_not or ("late" if time_left.is_up() else "not_found")
    work_id, is_new = resolved
    if is_new:
        reader.state.note_new(work_id)
    else:
        newcomer.leaves()
    try:
        with server.db_manager.get_session() as session:
            bound_load(session)
            book = check_find(
                session,
                user_id=reader.user_id,
                work_id=work_id,
                idea=idea,
                brainstorm=reader.brainstorm,
                names=reader.names,
                today=reader.today,
                year=find.year,
            )
    except Exception as error:  # noqa: BLE001 - unchecked is not offered: it may be one they refused
        logger.warning("a book from the web could not be checked (%s)", type(error).__name__)
        return "failed"
    if book is None:
        return "not_found"
    return Kept(book, find, reader.state.is_new(work_id)) if isinstance(book, FoundBook) else book


class _Newcomer:
    """Decides whether a new book may come into the catalog (`enrich_fast`'s ``may_store``). It is asked twice for
    one book, and takes one place."""

    def __init__(self, find: Find, reader: Reader, time_left: TimeLeft) -> None:
        self.why_not: Dropped | None = None
        self._find = find
        self._reader = reader
        self._time_left = time_left
        self._has_place = False

    def may_store(self, row: Mapping[str, Any]) -> bool:
        """Whether the book that the sources describe in ``row`` may be stored."""
        self.why_not = self._objection(row)
        return self.why_not is None

    def _objection(self, row: Mapping[str, Any]) -> Dropped | None:
        if self._time_left.is_up():
            return "late"
        reason = unsuitable(
            self._reader.brainstorm,
            self._reader.names,
            today=self._reader.today,
            genres=row.get("genres"),
            moods=row.get("moods"),
            year=_year(row.get("original_publication_year")) or self._find.year,
        )
        if reason is None and row.get("work_series"):
            reason = self._out_of_order(row["work_series"])
        if reason is not None:
            return reason
        self._has_place = self._has_place or self._reader.state.room_for_new_book()
        return None if self._has_place else "no_room"

    def _out_of_order(self, links: Sequence[SeriesLink]) -> Dropped | None:
        """What the series of the book say, whose links are known before it is stored: a later volume, or any
        volume when the reader wants a book that stands alone."""
        try:
            with server.db_manager.get_session() as session:
                bound_load(session)
                places = places_of_new_book(
                    session, user_id=self._reader.user_id, links=links, author=self._find.author
                )
        except Exception as error:  # noqa: BLE001 - it is checked again once it is stored
            logger.warning("the series of a new book could not be read (%s)", type(error).__name__)
            return None
        if places and self._reader.wants_standalone:
            return "not_as_asked"
        return "later_volume" if refusing(places) else None

    def leaves(self) -> None:
        """The book was not stored: its place is free again."""
        if self._has_place:
            self._has_place = False
            self._reader.state.give_room_back()


def _year(value: object) -> int | None:
    """A year as the sources give it: a number, or text of one."""
    text = str(value or "").strip()
    return int(text) if text.isdigit() else None
