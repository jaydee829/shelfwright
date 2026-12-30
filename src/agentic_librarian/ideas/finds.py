"""What the web named for an idea, looked up (GH #347, ADR-124).

A title from the web is a claim. It counts once the book sources know it (`mcp.server.look_up_book`, today's fast
look-up), and it is offered only if the reader may be offered it (`search.check_find`). The finds of an idea are
tried in their order: the first that passes is kept and the others are never looked up, because each new book starts
a paid analysis.

- **An idea that the catalog does not meet keeps two** (`MOST_KEPT_WITHOUT_CATALOG`, GH #414). Its look-ups then run in
  two lanes side by side under the idea's one time limit, not one after the other: each lane takes the next find that
  nobody has taken and stops when it keeps one. So the finds looked up are those that one lane would have looked up for
  two, and no more. The lanes of a search hold at most `LANE_SESSIONS` database sessions at once. Once the idea has its
  first book and the other ideas are settled, the second lane has `SECOND_FIND_GRACE` more.
- **At most three new books a turn** come into the catalog, counted right before each is stored. The rules of places
  and of being settled (`_OneIdea.take_place`, `second_lane`, `ended`):
  1. While an idea has kept nothing and holds no place, its place goes to the find the web named first among those
     still under way.
  2. Any other place of it is a further one: taken only when no other idea may still need a place for its first find
     and no idea before it may still want one for its second.
  3. An idea is settled when it has kept a find, or when its look-ups end: a lane that waits for anything but a source
     gives up as soon as the idea has no find left to take, so they end then.
  4. Every wait ends when the idea is closed or its time is up; a place given back wakes every wait.
  So the same finds give the same places; what is still a matter of timing is only lateness against a limit, as
  everywhere else in the search. What the sources
  say of a new book is held against the request and against the reader's place in its series first
  (`series.place.places_of_new_book`), so that a book that would fall is not stored at all.
- **A look-up that comes too late stores nothing.** It stops before the write when its time is up or the reader has
  gone, and asks no further source (`core.background.within`). Residuals: a request that is under way ends by its own
  limit, ten seconds a try; a write that has begun when the idea's TIME is up is finished, and its book is then in the
  catalog without being offered. (When only the grace ends, a find being written or checked is waited for.)
- **No web search for a title the sources do not know** (`two_phase.enrich_fast`): it is dropped.
- No session is open while a source is asked (`enrich_fast` keeps that rule); the check has a short one of its own.

It blocks, and is meant for a thread of its own per idea; it starts the second lane itself.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from typing import Any, Literal
from uuid import UUID

from agentic_librarian.agents.loaded_cache import bound_load
from agentic_librarian.core import background
from agentic_librarian.core.background import TimeLeft
from agentic_librarian.db.session import sessions_within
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

# The owner, 30 Dec 2026 (GH #414): an idea with no good match in the catalog keeps two finds, so that the Critic and the
# reserve have a choice where there would be one book or none. It costs one more look-up for such an idea and never a
# web search more: the web names three anyway. An idea the catalog meets keeps one, whose analysis is already a cost
# for a book that stands beside ours. Not a setting: it is the owner's decision, and the eval measures this number.
MOST_KEPT_WITHOUT_CATALOG = 2


# The look-up lanes of one search hold at most this many database sessions at once (`db.session.sessions_within`): the
# pool's 5 + 2 (`db/session.py`) less one each for the catalog's search and the Critic's reading of the reader's record,
# which may be open beside them. A share is held only while a session is open, never across a source or a wait.
LANE_SESSIONS = 5

# Once an idea has its first book and every other idea of the search is settled, the reply waits this long more for its
# second: about the tail of a look-up after its sources have answered (the write and the check, 1 to 1.5 s in #386's
# table). A second find whose sources have not answered by then is dropped as late; one already past its last
# ``may_store`` (being written or checked) is waited for, within the idea's limit. Not a setting.
SECOND_FIND_GRACE = 1.5


@dataclass
class Seeking:
    """What the ideas of one search, by their place in it from 0, may still need from each other.

    Attributes:
        unsettled: The ideas that have kept no find and may still keep one: the reply waits for them.
        seeking: Those of them that hold no place for a new book either, so that they may still need one.
        ideas: Each idea's look-ups once they have begun, for the order of further places (`_OneIdea.take_place`).
        sessions: The sessions the lanes may hold at once (`LANE_SESSIONS`).
        changed: Every change of these, and of each idea's places and look-ups under way, is told here.
    """

    unsettled: set[int]
    seeking: set[int]
    ideas: dict[int, _OneIdea] = field(default_factory=dict, repr=False, compare=False)
    sessions: threading.Semaphore = field(
        default_factory=lambda: threading.BoundedSemaphore(LANE_SESSIONS), repr=False, compare=False
    )
    changed: threading.Condition = field(default_factory=threading.Condition, repr=False, compare=False)

    @classmethod
    def all_of(cls, ideas: int) -> Seeking:
        """Every idea of a search, before anything is looked up."""
        return cls(set(range(ideas)), set(range(ideas)))

    def holds_place(self, number: int) -> None:
        """The idea holds a place for a new book."""
        with self.changed:
            self.seeking.discard(number)
            self.changed.notify_all()

    def lost_place(self, number: int) -> None:
        """The idea gave its only place back, and has kept nothing yet."""
        with self.changed:
            if number in self.unsettled:
                self.seeking.add(number)
            self.changed.notify_all()

    def settled(self, number: int) -> None:
        """The idea has kept a find, or will not keep one any more."""
        with self.changed:
            self.unsettled.discard(number)
            self.seeking.discard(number)
            self.changed.notify_all()

    def others_unsettled(self, number: int) -> bool:
        """Whether the reply still waits for another idea's first find."""
        with self.changed:
            return bool(self.unsettled - {number})

    def may_take_further(self, number: int) -> bool:
        """Whether an idea may take a further place: no other idea may still need one for its first find, and no idea
        before it in the search may still want one for its second, so that the same finds give the same places."""
        with self.changed:
            earlier = any(one.may_want_more() for other, one in self.ideas.items() if other < number)
            return not (self.seeking - {number}) and not earlier


@dataclass(frozen=True)
class Reader:
    """Who is looked for, and what they want: the same for every find of a search."""

    user_id: UUID
    today: date
    brainstorm: Brainstorm = field(repr=False)
    names: CatalogNames = field(repr=False)
    state: TurnState = field(repr=False)
    seeking: Seeking = field(repr=False, compare=False)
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
    """What has come of an idea's finds so far: the ones that are kept, how many were looked up, and why the others
    fell. It is filled in while the look-ups run, so that something is known of them when they are late.

    ``kept`` is the kept find that the web named first, ``also`` those after it (`MOST_KEPT_WITHOUT_CATALOG`).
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
    also: list[Kept] = field(default_factory=list)
    _found: list[tuple[int, Kept]] = field(default_factory=list, repr=False)
    # Two lanes write here (`look_up_finds`).
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)

    def so_far(self) -> LookedUp:
        """A copy that no thread is still writing to."""
        with self._lock:
            return LookedUp(
                self.kept,
                self.looked_up,
                Counter(dict(self.dropped)),
                list(self.each),
                self.not_looked_up,
                list(self.also),
                list(self._found),
            )

    def holds(self, kept: Kept) -> bool:
        """Whether that book is kept already."""
        with self._lock:
            return any(came.book.work_id == kept.book.work_id for _, came in self._found)

    def keep(self, place: int, kept: Kept) -> None:
        """A find that may be offered, by its place among the finds: they stay in the web's order, whichever lane was
        quicker."""
        with self._lock:
            self._found = sorted([*self._found, (place, kept)], key=lambda found: found[0])
            self.kept, *self.also = (came for _, came in self._found)


def look_up_finds(
    finds: Sequence[Find],
    idea: Idea,
    reader: Reader,
    time_left: TimeLeft,
    result: LookedUp,
    *,
    number: int,
    most: int | None = None,
    second: Callable[[], bool | None] | None = None,
) -> None:
    """Look up an idea's finds in their order until one may be offered, or two when ``second`` says so. Never raises.

    The second lane starts beside the first once ``second`` says yes; it takes the next find that the first has not
    taken. Each lane stops when it keeps a find.

    Args:
        finds: What the web, and with the finding scouts the book sources, named: best first.
        idea: The idea they were found for.
        reader: Who they are for.
        time_left: How long this may take. No look-up starts once it is up, and none that is running stores a book.
        result: Filled in as it goes.
        number: The idea's place in the search, from 0.
        most: How many may be looked up; None: all of them (the web names three at most).
        second: Whether a second find may be kept, for an idea the catalog does not meet: None while not known yet, and
            it waits a little each time it is asked. None for the argument: one.
    """
    one = _OneIdea(list(finds), number, reader, result, most, time_left, deciding=second is not None)
    try:
        # Both lanes in threads of their own, so that this one can end the wait for a second find (`_OneIdea.wait_for`).
        lanes = [background.start(lambda: one.in_lane(lambda: one.lane(idea)), "find-books-look-up-first")]
        if second is not None:
            lanes.append(
                background.start(
                    lambda: one.in_lane(lambda: one.second_lane(idea, second)), "find-books-look-up-second"
                )
            )
        one.wait_for(lanes)
        for lane in lanes:
            if lane.done() and lane.exception() is not None:
                logger.warning("a look-up lane failed (%s)", type(lane.exception()).__name__)
    finally:
        one.ended()


class _OneIdea:
    """What the lanes of one idea share: the finds still to take, the record, the places for new books it holds and the
    look-ups under way. The record's fields change under its lock; places, look-ups under way and the rest under the
    search's ``Seeking.changed``, which is never held while the record's lock is taken."""

    def __init__(
        self,
        finds: list[Find],
        number: int,
        reader: Reader,
        result: LookedUp,
        most: int | None,
        time_left: TimeLeft,
        *,
        deciding: bool,
    ) -> None:
        self.number = number
        self.reader = reader
        self.result = result
        self.time_left = time_left
        self.closed = False
        self._finds = finds
        self._most = most
        self._next = 0
        self._over = False
        self._places = 0
        self._under_way: set[int] = set()
        self._writing: set[int] = set()
        self._late: set[int] = set()
        self._deciding = deciding
        self._most_kept = 1
        with self._changed:
            reader.seeking.ideas[number] = self

    @property
    def _changed(self) -> threading.Condition:
        return self.reader.seeking.changed

    def in_lane(self, work: Callable[[], None]) -> None:
        """Run a lane with the search's share of the pool held for each session it opens."""
        with sessions_within(self.reader.seeking.sessions):
            work()

    def second_lane(self, idea: Idea, second: Callable[[], bool | None]) -> None:
        """The second lane, once ``second`` says yes; it gives up when the idea has nothing left to take, is closed, or
        its time is up."""
        while (yes := second()) is None:
            if self._nothing_left() or self.closed or self.time_left.is_up():
                yes = False
                break
        with self._changed:
            self._deciding = False
            self._most_kept = MOST_KEPT_WITHOUT_CATALOG if yes else 1
            self._changed.notify_all()
        if yes:
            self.lane(idea)

    def lane(self, idea: Idea) -> None:
        """Take the next find and look it up, until one is kept or none is left."""
        reader, time_left = self.reader, self.time_left
        while (taken := self._take(time_left)) is not None:
            place, find, name = taken
            reader.state.at_step(STEP)
            started = time.monotonic()
            try:
                came = _look_up(find, idea, reader, time_left, self, place)
                outcome = self._record(place, find, came, round(time.monotonic() - started, 2))
            finally:  # on an exception; `_record` has done it otherwise
                with self._changed:
                    self._under_way.discard(place)
                    self._writing.discard(place)
                    self._changed.notify_all()
            if outcome in ("kept", "late"):
                return
            if outcome == "fell" and came in _FALLS_AGAIN:
                reader.state.fell(name, came)

    def _record(self, place: int, find: Find, came: Kept | Dropped, seconds: float) -> str:
        """What came of one look-up, in the record, and the find no longer under way, in one step: a lane waiting for a
        place never sees the find gone and its book not kept yet (Codex, PR #424), and the idea's wait never counts a
        recorded find as late. Returns "late" (counted when the idea's wait ended), "kept", "same_book" (two spellings
        of one book, one per lane: the catalog's creation lock gave both one work) or "fell"."""
        result = self.result
        named_by = {"from": list(find.sources)} if isinstance(find, ScoutBook) else {}
        with result._lock, self._changed:  # the house order: the record's lock, then `changed`
            self._under_way.discard(place)
            self._writing.discard(place)
            self._changed.notify_all()
            if place in self._late:
                return "late"  # the reply has gone without it
            if not isinstance(came, Kept):
                result.each.append({"seconds": seconds, "came_to": came, **named_by})
                result.dropped[came] += 1
                return "fell"
            what = {"came_to": "new", "genres": len(came.book.genres)} if came.new else {"came_to": "known"}
            result.each.append({"seconds": seconds, **what, **named_by})
            if result.holds(came):
                result.dropped["same_book"] += 1
                return "same_book"
            result.keep(place, came)
            self.reader.seeking.settled(self.number)
            return "kept"

    def _take(self, time_left: TimeLeft) -> tuple[int, Find, BookName] | None:
        """The next find to look up, claimed for the turn; None when there is none, the most is reached, the time is up
        or the idea's wait is over. The most and the time are noted once for the idea, whichever lane comes to them."""
        result = self.result
        with result._lock:
            while not self._over and not self.closed and self._next < len(self._finds):
                place, find = self._next, self._finds[self._next]
                if self._most is not None and result.looked_up >= self._most:
                    result.not_looked_up = len(self._finds) - place
                    self._over = True
                    break
                if time_left.is_up():
                    result.dropped["late"] += 1
                    self._over = True
                    break
                self._next += 1
                name = BookName.of(find.title, [find.author])
                if reason := self.reader.state.why_not_try(self.reader.search, name):
                    result.dropped[reason] += 1
                    continue
                result.looked_up += 1
                with self._changed:
                    self._under_way.add(place)
                return place, find, name
        return None

    def _nothing_left(self) -> bool:
        """Whether no find is left to take."""
        return self._over or self.closed or self._next >= len(self._finds)

    def may_want_more(self) -> bool:
        """Under ``changed``: whether the idea has its first book and may still want a place for its second."""
        kept = 0 if self.result.kept is None else 1 + len(self.result.also)
        unfinished = not self.closed and (not self._nothing_left() or bool(self._under_way))
        return (kept > 0 or self._places > 0) and unfinished and (self._deciding or kept < self._most_kept)

    def writing(self, place: int) -> None:
        """The find at ``place`` is past its last ``may_store``: it is being written, then checked."""
        with self._changed:
            self._writing.add(place)

    def take_place(self, place: int) -> bool:
        """Take the place of a new book in the turn for the find at ``place``, if there is one. No session is open
        (`enrich_fast` asks ``may_store`` with none), and the wait is bounded by the idea's time.

        While the idea has kept nothing and holds no place, the place goes to its find that the web named first: a
        later one waits while an earlier one is under way. Any other place is a further one (`Seeking.may_take_further`).
        A place given back is taken at once by a find that waits.
        """
        changed = self._changed
        with changed:
            while not (self.closed or self.time_left.is_up()):
                if self.result.kept is None and not self._places:
                    may = not any(earlier < place for earlier in self._under_way)
                else:
                    may = self.reader.seeking.may_take_further(self.number)
                if may:
                    if not self.reader.state.room_for_new_book():
                        return False
                    self._places += 1
                    self.reader.seeking.holds_place(self.number)
                    return True
                # In short waits, so that a reader who leaves ends it at once (`TimeLeft.seconds` is 0 then).
                changed.wait(timeout=min(self.time_left.seconds(), 0.25))
            return False

    def give_place_back(self) -> None:
        """A book that took a place was not stored after all."""
        with self._changed:
            self._places -= 1
            self.reader.state.give_room_back()
            if not self._places and self.result.kept is None:
                self.reader.seeking.lost_place(self.number)
            self._changed.notify_all()

    def wait_for(self, lanes: Sequence[Future[None]]) -> bool:
        """Wait for the lanes: within the idea's time, and once the idea has its first book and no other idea is
        unsettled, `SECOND_FIND_GRACE` more, longer only for a find being written. Then the idea's look-ups are closed:
        nothing more is taken or stored, and each look-up still under way is late once. Returns whether all ended."""
        grace_ends: float | None = None
        done = True
        while not TimeLeft(0.05, within=self.time_left).wait(*lanes):
            if self.time_left.is_up():
                done = False
                break
            if (
                grace_ends is None
                and self.result.kept is not None
                and not self.reader.seeking.others_unsettled(self.number)
            ):
                grace_ends = time.monotonic() + SECOND_FIND_GRACE
            if grace_ends is not None and time.monotonic() >= grace_ends:
                with self._changed:
                    if not self._writing:
                        done = False
                        break
        if not done:
            with self.result._lock, self._changed:
                self.closed = True
                # Each look-up still under way is late once, here: it records nothing when it ends (`lane`).
                self._late = set(self._under_way)
                self.result.dropped["late"] += len(self._late)
                self._changed.notify_all()
        return done

    def ended(self) -> None:
        """No lane of this idea takes a find any more."""
        with self._changed:
            self.closed = True
            self._changed.notify_all()
        self.reader.seeking.settled(self.number)


def _look_up(find: Find, idea: Idea, reader: Reader, time_left: TimeLeft, one: _OneIdea, place: int) -> Kept | Dropped:
    if not server._valid_name(find.title) or not server._valid_name(find.author):
        return "not_found"
    newcomer = _Newcomer(find, reader, time_left, one, place)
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

    def __init__(self, find: Find, reader: Reader, time_left: TimeLeft, one: _OneIdea, place: int) -> None:
        self.why_not: Dropped | None = None
        self._find = find
        self._reader = reader
        self._time_left = time_left
        self._one = one
        self._place = place
        self._has_place = False
        self._asked = 0

    def may_store(self, row: Mapping[str, Any]) -> bool:
        """Whether the book that the sources describe in ``row`` may be stored."""
        self.why_not = self._objection(row)
        self._asked += 1
        if self.why_not is None and self._asked == 2:  # `enrich_fast` writes right after the second
            self._one.writing(self._place)
        return self.why_not is None

    def _objection(self, row: Mapping[str, Any]) -> Dropped | None:
        if self._time_left.is_up() or self._one.closed:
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
        self._has_place = self._has_place or self._one.take_place(self._place)
        if self._has_place:
            return None
        return "late" if self._time_left.is_up() or self._one.closed else "no_room"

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
            self._one.give_place_back()


def _year(value: object) -> int | None:
    """A year as the sources give it: a number, or text of one."""
    text = str(value or "").strip()
    return int(text) if text.isdigit() else None
