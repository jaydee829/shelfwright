"""Response schemas for grounded scouts that ask Gemini for enforced JSON (GH #193).

A field is required (no default) when the code downstream needs the model to state it: a
required field must appear in the answer, while one with a default may be left out by the
model. A fact that may be unknown is required but nullable (``int | None``), so the model says
"unknown" rather than omitting the key.
"""

from typing import Literal

from pydantic import BaseModel, Field


class AudiobookFacts(BaseModel):
    """What an audiobook scout reports about one title."""

    # The title is only a cross-check of which book answered; ScoutManager does not need it.
    title: str | None = None
    narrators: list[str]
    audio_minutes: int | None


class TropeItem(BaseModel):
    """One trope the model found in a book."""

    trope_name: str
    description: str
    relevance_score: float = Field(ge=0, le=1)
    justification: str


class TropeList(BaseModel):
    """The tropes of one book; empty when the model cannot verify the book exists."""

    tropes: list[TropeItem]


class WebBookRecord(BaseModel):
    """What web identification's extraction step reads out of a research note (GH #201).

    Named apart from ``web_identify.WebRecord``, the cleaned record its decisions use: the
    limits (genre count, lengths, year range) stay in ``web_identify.parse_record``, so an
    answer over a limit is trimmed there rather than refused here.
    """

    # judge() needs all three: an omitted ``found`` would turn an identified book into "not found".
    found: bool
    title: str
    author: str
    first_published_year: int | None = None
    genres: list[str] = Field(default_factory=list)
    description: str = ""


class SeriesOrderAnswer(BaseModel):
    """Whether a series' books must be read in order (GH #300). Both fields are required: an
    answer without a reason is no answer (`SeriesOrderScout.ask`)."""

    answer: Literal["matters", "does_not_matter", "unsure"]
    reason: str
