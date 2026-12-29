"""The Analyst's answer: how it read the request, and three ideas for books (GH #347, ADR-122).

The field order is the order the model writes in, so it settles the request before it thinks up ideas, and
the kind of book before the story elements. The descriptions are part of what the model reads: a change to
them is a change to the prompt (`agents/prompt_files/analyst_ideas.md`), which then gets a new version. It is
the format of the trial of 2026-12-28.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from agentic_librarian.ideas.phrases import fold

IDEAS = 3
TROPES_PER_IDEA = 3
# How many of an idea's tropes the reader's profile should not hold, for the idea to go beyond it.
NEW_TROPES_WANTED: dict[str, int] = {"close": 1, "stretch": 2}
# "New" is this year or the last one: a book of last December is still new in January.
NEW_FOR_YEARS = 1


class Idea(BaseModel):
    """One idea for a book to look for. Not a real book."""

    reach: Literal["close", "stretch"] = Field(
        description="close: a new side of what they already like. stretch: a kind of book they would not expect."
    )
    kind: str = Field(description="The kind of book in two to four words, as a bookshop would label it.")
    book_like: str = Field(
        description="One sentence on what makes this kind of book special. No invented plot, no title, no author."
    )
    why: str = Field(description="One sentence: what this reader said or showed that led to the idea.")
    tropes: list[str] = Field(
        min_length=TROPES_PER_IDEA,
        max_length=TROPES_PER_IDEA,
        description="Exactly three story elements, copied from TROPE NAMES where one fits.",
    )


class Brainstorm(BaseModel):
    """The reading of the request, and three ideas."""

    asked_for: list[str] = Field(
        description="What every book must have, from the request only. Empty when nothing in particular is asked."
    )
    avoid: list[str] = Field(description="What the request says they do not want. Empty when it says nothing.")
    recent: bool = Field(description="True only when the request asks for new or recent books.")
    ideas: list[Idea] = Field(min_length=IDEAS, max_length=IDEAS, description="Three clearly different ideas.")


class ScoutedIdea(Idea):
    """An idea with a few words to search the book sources by (``CHAT_FINDING_SCOUTS``, GH #360, ADR-131).

    No limit is set on the list: an answer whose list is too long would be refused whole, and the turn would lose its
    ideas for it. Code reads what it can use (`ideas.scouts.words_for`).
    """

    search_words: list[str] = Field(
        default_factory=list,
        description="Two or three things a description of such a book would name, the kind first. Alternatives with a"
        " slash.",
    )

    @field_validator("search_words", mode="before")
    @classmethod
    def _only_texts(cls, value: object) -> list[str]:
        """A text alone is a list of one, null is no words, and an entry that is not a text is left out: words of the
        wrong type cost the words, never the turn's ideas."""
        if isinstance(value, str):
            return [value]
        if isinstance(value, (list, tuple)):
            return [entry for entry in value if isinstance(entry, str)]
        return []


class ScoutedBrainstorm(Brainstorm):
    """The reading of the request, and three ideas with their search words."""

    ideas: list[ScoutedIdea] = Field(min_length=IDEAS, max_length=IDEAS, description="Three clearly different ideas.")


def without_ideas(asked_for: Iterable[str] = (), avoid: Iterable[str] = (), recent: bool = False) -> Brainstorm:
    """The reading of a request alone, for a search that has no idea to go by."""
    return Brainstorm.model_construct(asked_for=list(asked_for), avoid=list(avoid), recent=recent, ideas=[])


def new_tropes(idea: Idea, profile_tropes: Iterable[str]) -> tuple[str, ...]:
    """The idea's tropes that the reader's profile does not hold, each once."""
    known = {fold(name) for name in profile_tropes}
    return tuple(name for name in dict.fromkeys(idea.tropes) if fold(name) not in known)


def goes_far_enough(idea: Idea, profile_tropes: Iterable[str]) -> bool:
    """Whether an idea holds as many tropes from outside the profile as its reach calls for.

    To be COUNTED, never to reject an idea: in the trial the small model's stretches often fell short of
    this, and the owner found them sensible all the same.
    """
    return len(new_tropes(idea, profile_tropes)) >= NEW_TROPES_WANTED[idea.reach]
