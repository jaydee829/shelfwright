"""Response schemas for grounded scouts that ask Gemini for enforced JSON (GH #193)."""

from pydantic import BaseModel, Field


class AudiobookFacts(BaseModel):
    """What an audiobook scout reports about one title."""

    title: str | None = None
    narrators: list[str] = Field(default_factory=list)
    audio_minutes: int | None = None


class TropeItem(BaseModel):
    """One trope the model found in a book."""

    trope_name: str
    description: str
    relevance_score: float = Field(ge=0, le=1)
    justification: str


class TropeList(BaseModel):
    """The tropes of one book; empty when the model cannot verify the book exists."""

    tropes: list[TropeItem] = Field(default_factory=list)


class WebBookRecord(BaseModel):
    """What web identification's extraction step reads out of a research note (GH #201).

    Named apart from ``web_identify.WebRecord``, the cleaned record its decisions use: the
    limits (genre count, lengths, year range) stay in ``web_identify.parse_record``, so an
    answer over a limit is trimmed there rather than refused here.
    """

    found: bool = False
    title: str = ""
    author: str = ""
    first_published_year: int | None = None
    genres: list[str] = Field(default_factory=list)
    description: str = ""
