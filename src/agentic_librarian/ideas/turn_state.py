"""What the search for books keeps in one turn of the chat (GH #347, ADR-124).

`chat/turn.py` makes one for each turn with `CHAT_IDEAS` on and puts it in the turn's context
(`core.turn_context.search_state`), where `find_books` finds it from its own thread and from those it starts. The
model may call the tool twice at the same moment, and three ideas are looked up side by side, so everything that is
counted here is counted under one lock.

The limits of a TURN are kept here, since one call knows nothing of the other: how often books are looked for, how
many new books enter the catalog, and which books have been handed over or tried already.

So are the reader's own limits, what they do not want. Every one that a search held to counts in the next as well,
whoever read it, the Librarian or the Analyst: the reader has said nothing in between. The exception is one that the
Librarian was asked about (`TurnState.doubt`): there its next call decides. One that a wish named and that was held for
the whole reply (`TurnState.hold_firmly`, ADR-143) is never given up in the turn.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple
from uuid import UUID

from agentic_librarian.core import turn_context
from agentic_librarian.enrichment.two_phase import _author_key, _same_title, _title_keys, _TitleKeys
from agentic_librarian.ideas.phrases import refused_thing

logger = logging.getLogger(__name__)

MAX_CALLS = 2
# Each new book starts a paid analysis, whoever ends up reading it.
MAX_NEW_BOOKS = 3


def _nothing(_step: str) -> None:
    """Outside a chat nobody watches the steps."""


@dataclass(frozen=True)
class BookName:
    """A book by its title and authors, told from another as the catalog's look-up tells them (GH #285)."""

    title: _TitleKeys
    authors: frozenset[str]

    @classmethod
    def of(cls, title: str, authors: Iterable[str]) -> BookName:
        return cls(_title_keys(title), frozenset(map(_author_key, authors)))

    def same_as(self, other: BookName) -> bool:
        """Whether both name one book: a shared author, and titles that differ in no more than a label."""
        return bool(self.authors & other.authors) and _same_title(self.title, other.title)


class Given(NamedTuple):
    """A book that the Librarian has been given."""

    work_id: UUID
    title: str
    authors: tuple[str, ...]

    @property
    def name(self) -> BookName:
        """The book by name."""
        return BookName.of(self.title, self.authors)

    def same_as(self, other: Given) -> bool:
        """Whether both are one book, stored once or twice."""
        return self.work_id == other.work_id or self.name.same_as(other.name)


@dataclass(repr=False)
class TurnState:
    """One turn's searches for books. It has no readable `repr`: it holds the reader's words.

    Attributes:
        offered: The books offered earlier in this chat (`chat.transcript.thread_items`), newest first.
        provider: Who runs the helpers: the provider of the conversation.
        tell: Tells the reader's screen which step is running, by the name of the helper or tool it stands for.
        spent: Seconds that the turn's searches have taken.
    """

    offered: Sequence[Mapping[str, Any]] = ()
    provider: str = "gemini"
    tell: Callable[[str], None] = _nothing
    spent: float = 0.0
    _calls: int = 0
    _new_books: int = 0
    _limits: dict[str, None] = field(default_factory=dict)
    _in_doubt: set[frozenset[str]] = field(default_factory=set)
    _collided: set[frozenset[str]] = field(default_factory=set)
    _held_firmly: set[frozenset[str]] = field(default_factory=set)
    _brought_in: set[UUID] = field(default_factory=set)
    _tried: list[tuple[int, BookName]] = field(default_factory=list)
    _fell: list[tuple[BookName, str]] = field(default_factory=list)
    _given: list[Given] = field(default_factory=list)
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def begin(self, limits: Iterable[str]) -> tuple[int, list[str]] | None:
        """Start one more search, or None when the turn has had them all.

        Args:
            limits: What the reader does not want, as the Librarian passed it on in this call.

        Returns:
            The number of this search, and every limit of the turn: what an earlier call of it held to counts
            still. Not one that was in doubt (`doubt`) when the Librarian, who was told so, does not pass it on
            again.
        """
        limits = list(limits)
        passed = set(map(refused_thing, limits))
        with self._lock:
            if self._calls >= MAX_CALLS:
                return None
            self._calls += 1
            gone = self._in_doubt - passed
            self._limits = {limit: None for limit in (*self._limits, *limits) if refused_thing(limit) not in gone}
            return self._calls, list(self._limits)

    def hold_to(self, limits: Iterable[str]) -> None:
        """Hold the rest of the turn to these as well: what the Analyst read out of the reader's message."""
        with self._lock:
            self._limits.update(dict.fromkeys(limits))

    def doubt(self, limit: str) -> None:
        """The reader may have taken this limit back, and the Librarian is told so with the answer."""
        with self._lock:
            self._in_doubt.add(refused_thing(limit))

    def hold_firmly(self, limit: str) -> None:
        """A wish named this refusal and it was held for the whole reply (ADR-143): no later search of the turn may give
        it up, at once or by the Librarian's silence."""
        with self._lock:
            self._held_firmly.add(refused_thing(limit))

    def held_firmly(self) -> frozenset[frozenset[str]]:
        """The things of the refusals held so (`hold_firmly`)."""
        with self._lock:
            return frozenset(self._held_firmly)

    def first_collision(self, limit: str) -> bool:
        """Whether this is the turn's first search in which a wish named this refusal: it is counted once a turn."""
        thing = refused_thing(limit)
        with self._lock:
            first = thing not in self._collided
            self._collided.add(thing)
            return first

    def in_doubt(self) -> frozenset[frozenset[str]]:
        """What the Librarian has been told to decide so far: the things that those limits name."""
        with self._lock:
            return frozenset(self._in_doubt)

    def offered_so_far(self) -> list[Mapping[str, Any]]:
        """The books that the helpers must not come up with again: those that an earlier search of this turn gave
        the Librarian, whom the reader has not heard yet, then those offered in this chat."""
        with self._lock:
            given = [
                {"title": book.title, "authors": list(book.authors), "outcome": "found just now, for this message"}
                for book in self._given
            ]
        return [*given, *self.offered]

    def add_time(self, seconds: float) -> None:
        """Count what a search took."""
        with self._lock:
            self.spent += seconds

    def room_for_new_book(self) -> bool:
        """Take the place of one new book, if the turn has one left."""
        with self._lock:
            if self._new_books >= MAX_NEW_BOOKS:
                return False
            self._new_books += 1
            return True

    def give_room_back(self) -> None:
        """The book did not come into the catalog after all."""
        with self._lock:
            self._new_books -= 1

    @property
    def new_books(self) -> int:
        """How many new books the turn has brought into the catalog, or is bringing in."""
        return self._new_books

    def why_not_try(self, search: int, name: BookName) -> str | None:
        """Claim a title that the web named, or say why it is not looked up (again).

        Args:
            search: The search it was named in.
            name: The title.

        Returns:
            None when it may be looked up now: also when an earlier search kept it and never handed it over. Else
            ``given_before``, ``same_book`` (another idea of this search has it), or why it fell before (`fell`).
        """
        with self._lock:
            if any(name.same_as(book.name) for book in self._given):
                return "given_before"
            for other, reason in self._fell:
                if name.same_as(other):
                    return reason
            if any(search == another and name.same_as(other) for another, other in self._tried):
                return "same_book"
            self._tried.append((search, name))
            return None

    def fell(self, name: BookName, reason: str) -> None:
        """Remember why a title fell, when it would fall again in this turn: it is not looked up a second time."""
        with self._lock:
            self._fell.append((name, reason))

    def note_new(self, work_id: UUID) -> None:
        """This turn brought the book into the catalog."""
        with self._lock:
            self._brought_in.add(work_id)

    def is_new(self, work_id: UUID) -> bool:
        """Whether this turn brought the book into the catalog, in this search or in an earlier one."""
        with self._lock:
            return work_id in self._brought_in

    def given(self) -> tuple[Given, ...]:
        """The books that the Librarian has been given so far."""
        with self._lock:
            return tuple(self._given)

    def hand_over(self, choose: Callable[[Sequence[Given]], Sequence[Given]]) -> None:
        """Let ``choose`` pick books among those the turn has not given yet, and remember its choice.

        Args:
            choose: Is told which books were given before, and returns those it gives now. Two searches at the
                same moment choose one after the other.
        """
        with self._lock:
            self._given.extend(choose(tuple(self._given)))

    def at_step(self, step: str) -> None:
        """Show the reader what is being done now. Never raises, and says nothing once the turn is over."""
        if turn_context.is_turn_over():
            return
        try:
            self.tell(step)
        except Exception as error:  # noqa: BLE001 - a progress line is not worth a search
            logger.warning("could not report the step %s (%s)", step, type(error).__name__)
