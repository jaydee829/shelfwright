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
