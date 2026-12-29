"""What the search for books keeps in one turn of the chat (GH #347, ADR-124).

`chat/turn.py` makes one for each turn with `CHAT_IDEAS` on and puts it in the turn's context
(`core.turn_context.search_state`), where `find_books` finds it from its own thread and from those it starts. The
model may call the tool twice at the same moment, and three ideas are looked up side by side, so everything that is
counted here is counted under one lock.

The limits of a TURN are kept here, since one call knows nothing of the other: how often books are looked for, how
many new books enter the catalog, and which books have been handed over or tried already.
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
    name: BookName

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
    _tried: list[BookName] = field(default_factory=list)
    _given: list[Given] = field(default_factory=list)
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def begin(self, limits: Iterable[str]) -> tuple[int, list[str]] | None:
        """Start one more search, or None when the turn has had them all.

        Args:
            limits: What the reader does not want, as the Librarian passed it on in this call.

        Returns:
            The number of this search, and every limit of the turn: what an earlier call of it held to counts
            still, since the reader has said nothing in between.
        """
        with self._lock:
            if self._calls >= MAX_CALLS:
                return None
            self._calls += 1
            self._limits.update(dict.fromkeys(limits))
            return self._calls, list(self._limits)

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

    def first_to_try(self, name: BookName) -> bool:
        """Claim a title that the web named, so that two ideas do not both look it up, nor a later search again."""
        with self._lock:
            if any(name.same_as(other) for other in self._tried):
                return False
            self._tried.append(name)
            return True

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
