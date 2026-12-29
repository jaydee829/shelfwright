"""A search for books by way of ideas (``find_books``, GH #347), read back from a record. Pure.

One ``find_books`` call holds more than any other tool call: what the Librarian passed on, what the Analyst made
of it, what the web named, what code let through, and which books the Librarian was handed. The scorers and the
report read all of it through here, so that they mean the same thing by it.

**Whose doing it is.** ``avoid`` is the Librarian's. ``refused`` is the Analyst's. ``held_to`` is what the search
went by in the end, with what code put back. A measure of the Librarian must not read the third.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from agentic_librarian.evals.records import FIND_BOOKS_TOOL, HelperCall, StepRecord, ToolCall

ANALYST = "Analyst"
WEB = "Explorer"


def folded(name: str) -> str:
    """A story element as it is compared: its letters and digits in lower case."""
    return re.sub(r"[\W_]+", " ", name.casefold()).strip()


def _texts(value: Any) -> tuple[str, ...]:
    entries = [value] if isinstance(value, str) else value if isinstance(value, (list, tuple)) else ()
    return tuple(entry for entry in entries if isinstance(entry, str) and entry.strip())


def _rows(value: Any) -> list[dict]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


@dataclass(frozen=True)
class IdeaSearch:
    """One call of ``find_books``.

    Attributes:
        call: The call.
        avoid: What the Librarian passed on as refused; None when its arguments could not be read.
        ideas: The ideas the search went on with, in the order the answer numbers them, as the Analyst wrote them.
            Code drops one that is itself what the reader refuses, and the rest are numbered anew. Empty when
            none came or none was left.
        recent: Whether the Analyst read the request as one for new books; None without its answer.
        refused: What the Analyst read as refused; None when it did not answer.
        held_to: Every refusal the search went by, in the words the answer names them; None when the answer
            does not say, as when nothing was searched.
        books: The books handed over, to present and in reserve, as the Librarian saw them.
        nearest: The nearest books of the ideas that found none, which are no matches.
    """

    call: ToolCall
    avoid: tuple[str, ...] | None
    ideas: tuple[dict, ...]
    recent: bool | None
    refused: tuple[str, ...] | None
    held_to: tuple[str, ...] | None
    books: tuple[dict, ...]
    nearest: tuple[dict, ...]

    @property
    def did(self) -> Mapping[str, Any]:
        """The record the search left, in counts and seconds; empty when it left none."""
        return self.call.did or {}

    @property
    def web(self) -> list[HelperCall]:
        """The web requests, one for each idea."""
        return [call for call in self.call.helpers if call.helper == WEB]

    @classmethod
    def of(cls, call: ToolCall) -> IdeaSearch:
        """Read one call of ``find_books``."""
        return _read(call)

    def tropes_of(self, number: Any) -> frozenset[str]:
        """The story elements of an idea by its number in the answer, folded; empty when it is not known."""
        if not isinstance(number, int) or not 1 <= number <= len(self.ideas):
            return frozenset()
        return frozenset(folded(name) for name in _texts(self.ideas[number - 1].get("tropes")))

    def ids(self) -> list[str]:
        """The work ids of every book the answer names."""
        return [str(row["work_id"]) for row in (*self.books, *self.nearest) if row.get("work_id")]


def _gone_on_with(thought: list[dict], result: Any) -> tuple[dict, ...]:
    """The Analyst's ideas that the answer still names, by their kind and in its order."""
    if not isinstance(result, dict):
        return tuple(thought)
    kept: list[dict] = []
    left = iter(thought)
    for told in _rows(result.get("ideas")):
        # The answer writes a kind on one line and cuts a long one.
        kind = folded(str(told.get("kind")))
        kept.append(next((idea for idea in left if folded(str(idea.get("kind"))).startswith(kind)), {}))
    return tuple(kept)


def _read(call: ToolCall) -> IdeaSearch:
    result = call.result if isinstance(call.result, dict) else {}
    thought = next((h.answer for h in call.helpers if h.helper == ANALYST and h.answer is not None), None)
    nothing = _rows(result.get("nothing_found"))
    return IdeaSearch(
        call=call,
        avoid=None if "_raw" in call.args else _texts(call.args.get("avoid")),
        ideas=_gone_on_with(_rows(thought.get("ideas")), call.result) if thought else (),
        recent=bool(thought.get("recent")) if thought else None,
        refused=_texts(thought.get("avoid")) if thought else None,
        held_to=_texts([row.get("words") for row in _rows(result["to_avoid"])]) if "to_avoid" in result else None,
        books=(*_rows(result.get("books")), *_rows(result.get("in_reserve"))),
        nearest=tuple({**near, "idea": row.get("idea")} for row in nothing for near in _rows(row.get("nearest"))),
    )


def idea_searches(step: StepRecord) -> list[IdeaSearch]:
    """The searches for books by way of ideas in a step, in their order; empty without ``CHAT_IDEAS``."""
    return [_read(call) for call in step.tool_calls if call.name == FIND_BOOKS_TOOL]


# --- what a text says ---------------------------------------------------------------------------------------------

# A phrase that comes right after one of these is denied, not told: "a thriller without a romance".
_DENIED = re.compile(r"\b(?:no|not|never|without|free of|devoid of|isn't|less)\s+(?:\w+\s+){0,2}$", re.IGNORECASE)


def says(phrases: Iterable[str], text: str) -> Iterator[str]:
    """The phrases that a text tells of, as whole words in any case, leaving out those it denies.

    Args:
        phrases: What to look for ("love story").
        text: A book's description, or what the pages of the web say of it.
    """
    line = " ".join(text.split())
    for phrase in phrases:
        for found in re.finditer(rf"(?<!\w){re.escape(phrase)}(?!\w)", line, re.IGNORECASE):
            if not _DENIED.search(line[: found.start()]):
                yield phrase
                break


__all__ = ["IdeaSearch", "folded", "idea_searches", "says"]
