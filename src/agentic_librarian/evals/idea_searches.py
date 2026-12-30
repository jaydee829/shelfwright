"""A search for books by way of ideas (``find_books``, GH #347), read back from a record. Pure.

One ``find_books`` call holds more than any other tool call: what the Librarian passed on, what the Analyst made
of it, what the web named, what code let through, and which books the Librarian was handed. The scorers and the
report read all of it through here, so that they mean the same thing by it.

**Whose doing it is.** ``avoid`` is the Librarian's. ``refused`` is the Analyst's. ``went_by`` is what the search
left out in the end, with what code put back. A measure of the Librarian must not read the third.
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
        held_to: What the answer lists as refused, in its words; None when it does not say, as when nothing was
            searched.
        wishes: What it lists as asked for.
        books: The books handed over, to present and in reserve, as the Librarian saw them.
        nearest: The nearest books of the ideas that found none, which are no matches.
    """

    call: ToolCall
    avoid: tuple[str, ...] | None
    ideas: tuple[dict, ...]
    recent: bool | None
    refused: tuple[str, ...] | None
    held_to: tuple[str, ...] | None
    wishes: tuple[str, ...]
    books: tuple[dict, ...]
    nearest: tuple[dict, ...]

    @property
    def did(self) -> Mapping[str, Any]:
        """The record the search left, in counts and seconds; empty when it left none."""
        return self.call.did or {}

    @property
    def went_by(self) -> tuple[str, ...] | None:
        """Every refusal the search kept to: those it lists, and those the Analyst wrote among the wishes ("no
        romance"), which the search leaves out all the same. None when nothing was searched."""
        if self.held_to is None:
            return None
        return (*self.held_to, *(wish for wish in self.wishes if _REFUSES_ONE_THING.match(wish)))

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


# A wish that refuses one thing and does nothing else, as the search reads it (ideas/phrases.plain_refusals; a test
# holds the two together over the review table of PR #388: what this calls held, the search holds). "Nothing but
# romance" and "no book without a romance" ask for romance. A "non-" refuses only by the catalog's names, which the
# record does not hold, so it is never counted here: the strict side.
_REFUSES_ONE_THING = re.compile(
    r"\W*(?:no|not|without|nothing|never|avoid|break from|away from)\b"
    r"(?!.*\b(?:but|except|other than|without|unless|and)\b)[^,;]+$",
    re.IGNORECASE,
)


def _gone_on_with(thought: list[dict], result: Any) -> tuple[dict, ...]:
    """The Analyst's ideas that the answer still names, in its order: by their kind and their sentence, since two
    can be of one kind."""
    if not isinstance(result, dict):
        return tuple(thought)
    kept: list[dict] = []
    left = iter(thought)
    for told in _rows(result.get("ideas")):
        # The answer writes both on one line and cuts what is long.
        kind, what = (folded(str(told.get(name) or "")) for name in ("kind", "what"))
        kept.append(
            next(
                (
                    idea
                    for idea in left
                    if folded(str(idea.get("kind"))).startswith(kind)
                    and folded(str(idea.get("book_like"))).startswith(what)
                ),
                {},
            )
        )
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
        wishes=_texts([row.get("words") for row in _rows(result.get("asked_for"))]),
        books=(*_rows(result.get("books")), *_rows(result.get("in_reserve"))),
        nearest=tuple({**near, "idea": row.get("idea")} for row in nothing for near in _rows(row.get("nearest"))),
    )


def idea_searches(step: StepRecord) -> list[IdeaSearch]:
    """The searches for books by way of ideas in a step, in their order; empty without ``CHAT_IDEAS``."""
    return [_read(call) for call in step.tool_calls if call.name == FIND_BOOKS_TOOL]


# --- what a text says ---------------------------------------------------------------------------------------------

# Where a denial ends: "a slow start, but gory", "it is not long, a gory little book".
_NEW_CLAUSE = re.compile(
    r"[.;:!?\u2014]|\s-\s|,\s(?=(?:an?|the|it|this|that|his|her|their|with|she|he|they|we|you|i)\b)"
    r"|\b(?:but|yet|however|although|though)\b",
    re.IGNORECASE,
)
# A word of denial counts only when it governs the refused word: right before it, or with nothing between but words
# like these ("does not feature any graphic gore", "no gore or gruesome scenes"). So "no escape from the gore", "no
# detail of the gore", "you won't sleep after this gory tale" and "nothing prepares you for the gore" tell of it.
_BETWEEN = frozenset(
    [
        "a",
        "an",
        "the",
        "any",
        "much",
        "real",
        "graphic",
        "explicit",
        "gratuitous",
        "overt",
        "single",
        "such",
        "quite",
        "so",
        "too",
        "very",
        "really",
        "actual",
        "more",
        "excessive",
        "heavy",
        "of",
        "about",
        "or",
        "nor",
        "have",
        "has",
        "had",
        "having",
        "feature",
        "features",
        "featuring",
        "contain",
        "contains",
        "containing",
        "include",
        "includes",
        "including",
        "involve",
        "involves",
        "show",
        "shows",
        "depict",
        "depicts",
        "mention",
        "mentions",
        "sign",
        "hint",
        "trace",
        "is",
        "are",
        "was",
        "be",
        "get",
        "gets",
        "turn",
        "turns",
        "become",
        "becomes",
    ]
)
_DENIAL = re.compile(
    r"""(?:\b(?:no|not|never|without|nothing|neither|nor|none|lack(?:s|ing)?|avoid(?:s|ed|ing)?|eschew(?:s|ed|ing)?
          |devoid\s+of|(?:free|clear)\s+(?:of|from)|(?:light|short|low)\s+on|(?<!\ba\s)little|minimal|hardly|barely
          |scarcely|rather\s+than|instead\s+of|less|(?:decades|years|centuries|generations|long)\s+after)
        |\w+n['\u2019]t)$""",
    re.IGNORECASE | re.VERBOSE,
)
# "Hardly a page goes by without gore" tells of it: two denials cancel.
_DOUBLE = re.compile(r"\b(?:no|not|never|hardly|scarcely|barely|rarely|seldom)\b|n['\u2019]t\b", re.IGNORECASE)
_FREE_OF_IT = re.compile(r"\s?-?\s?free\b", re.IGNORECASE)


def _denied(before: str, phrases: Iterable[str]) -> bool:
    """Whether the end of a clause, up to a refused word, is a denial that governs it."""
    allowed = _BETWEEN | {word.casefold() for phrase in phrases for word in re.findall(r"\w+", phrase)}
    words = re.findall(r"[\w'\u2019]+", before)
    while words:
        if _DENIAL.search(" ".join(words[-3:])):
            end = _DENIAL.search(" ".join(words[-3:])).group(0)
            head = " ".join(words)[: -len(end)]
            return not (end.lower() == "without" and _DOUBLE.search(head))
        if words[-1].casefold() not in allowed:
            return False
        words.pop()
    return False


def _hits(phrases: Iterable[str], text: str) -> Iterator[tuple[str, bool]]:
    """Each phrase that a text names, as whole words in any case, and whether it tells of it (or only denies it)."""
    phrases = list(phrases)
    line = " ".join(text.split())
    for phrase in phrases:
        found_any = told = False
        for found in re.finditer(rf"(?<!\w){re.escape(phrase)}(?!\w)", line, re.IGNORECASE):
            found_any = True
            before = _NEW_CLAUSE.split(line[: found.start()])[-1]
            if not _denied(before, phrases) and not _FREE_OF_IT.match(line, found.end()):
                told = True
                break
        if found_any:
            yield phrase, told


def says(phrases: Iterable[str], text: str) -> Iterator[str]:
    """The phrases that a text tells of, as whole words in any case, leaving out those it denies.

    A pattern reads words and not sense: a denial it does not know counts as told, and one it takes for a denial is
    listed for a person to read (``denies``). Both sides of a comparison are read alike.

    Args:
        phrases: What to look for ("love story").
        text: A book's description, or what the pages of the web say of it.
    """
    return (phrase for phrase, told in _hits(phrases, text) if told)


def denies(phrases: Iterable[str], text: str) -> Iterator[str]:
    """The phrases that a text names and, by this rule, only denies: what a person should read again."""
    return (phrase for phrase, told in _hits(phrases, text) if not told)


__all__ = ["IdeaSearch", "denies", "folded", "idea_searches", "says"]
