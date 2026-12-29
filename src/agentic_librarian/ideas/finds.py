"""What the web named for an idea, looked up (GH #347, ADR-124).

A title from the web is a claim. It counts once the book sources know it (`mcp.server.look_up_book`, today's fast
look-up), and it is offered only if the reader may be offered it (`search.check_find`). The finds of an idea are
tried in their order and one at a time: the first that passes is kept and the others are never looked up, because
each new book starts a paid analysis.

- **At most three new books a turn** come into the catalog, counted right before each is stored. What the sources
  say of a new book is held against the request first, so that a book the reader refuses is not stored at all.
- **A look-up that comes too late stores nothing.** It stops before the write when its time is up or the reader has
  gone. Residual: a write that has begun is finished, and its book is then in the catalog without being offered.
- **No web search for a title the sources do not know** (`two_phase.enrich_fast`): it is dropped.
- No session is open while a source is asked (`enrich_fast` keeps that rule); the check has a short one of its own.

It blocks, and is meant for a thread of its own per idea.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal
from uuid import UUID

from agentic_librarian.agents.loaded_cache import bound_load
from agentic_librarian.core.background import TimeLeft
from agentic_librarian.ideas.answer import Brainstorm, Idea
from agentic_librarian.ideas.names import CatalogNames
from agentic_librarian.ideas.search import FoundBook, WhyNot, check_find, unsuitable
from agentic_librarian.ideas.turn_state import BookName, TurnState
from agentic_librarian.ideas.web import WebBook
from agentic_librarian.mcp import server

logger = logging.getLogger(__name__)

# The step the reader's screen shows for it: today's tool for the same thing.
STEP = "enrich_and_persist_work"

# not_found: no source knows it. same_book: another idea of the turn came first. no_room: the turn has brought in as
# many new books as it may. failed: the look-up broke off. late: its time was up.
Dropped = WhyNot | Literal["not_found", "same_book", "no_room", "failed", "late"]


@dataclass(frozen=True)
class Reader:
    """Who is looked for, and what they want: the same for every find of a search."""

    user_id: UUID
    today: date
    brainstorm: Brainstorm = field(repr=False)
    names: CatalogNames = field(repr=False)
    state: TurnState = field(repr=False)


@dataclass(frozen=True)
class Kept:
    """A find that may be offered.

    Attributes:
        book: The book in the catalog.
        find: What the web said of it.
        new: Whether it came into the catalog just now.
    """

    book: FoundBook
    find: WebBook = field(repr=False)
    new: bool


@dataclass(frozen=True)
class LookedUp:
    """What came of an idea's finds: the one that is kept, how many were looked up, and why the others fell."""

    kept: Kept | None = None
    looked_up: int = 0
    dropped: Mapping[Dropped, int] = field(default_factory=dict)


def first_to_offer(finds: Sequence[WebBook], idea: Idea, reader: Reader, time_left: TimeLeft) -> LookedUp:
    """The first of an idea's finds that may be offered. Never raises.

    Args:
        finds: What the web named, best first.
        idea: The idea they were found for.
        reader: Who they are for.
        time_left: How long this may take. No look-up starts once it is up, and none that is running stores a book.
    """
    dropped: Counter[Dropped] = Counter()
    looked_up = 0
    for find in finds:
        if time_left.is_up():
            dropped["late"] += 1
            break
        if not reader.state.first_to_try(BookName.of(find.title, [find.author])):
            dropped["same_book"] += 1
            continue
        looked_up += 1
        reader.state.at_step(STEP)
        result = _look_up(find, idea, reader, time_left)
        if isinstance(result, Kept):
            return LookedUp(result, looked_up, dropped)
        dropped[result] += 1
    return LookedUp(None, looked_up, dropped)


def _look_up(find: WebBook, idea: Idea, reader: Reader, time_left: TimeLeft) -> Kept | Dropped:
    if not server._valid_name(find.title) or not server._valid_name(find.author):
        return "not_found"
    newcomer = _Newcomer(find, reader, time_left)
    try:
        resolved = server.look_up_book(find.title, find.author, "ebook", newcomer.may_store)
    except Exception as error:  # noqa: BLE001 - one book that cannot be looked up is not worth the search
        logger.warning("a book from the web could not be looked up (%s)", type(error).__name__)
        newcomer.leaves()
        return "failed"
    if resolved is None:
        newcomer.leaves()
        return newcomer.why_not or "not_found"
    work_id, is_new = resolved
    if not is_new:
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
    return Kept(book, find, is_new) if isinstance(book, FoundBook) else book


class _Newcomer:
    """Decides whether a new book may come into the catalog (`enrich_fast`'s ``may_store``). It is asked twice for
    one book, and takes one place."""

    def __init__(self, find: WebBook, reader: Reader, time_left: TimeLeft) -> None:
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
        if reason is not None:
            return reason
        self._has_place = self._has_place or self._reader.state.room_for_new_book()
        return None if self._has_place else "no_room"

    def leaves(self) -> None:
        """The book was not stored: its place is free again."""
        if self._has_place:
            self._has_place = False
            self._reader.state.give_room_back()


def _year(value: object) -> int | None:
    """A year as the sources give it: a number, or text of one."""
    text = str(value or "").strip()
    return int(text) if text.isdigit() else None
