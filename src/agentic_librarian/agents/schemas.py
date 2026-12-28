"""Pydantic output schemas for the recommendation pipeline's structured LLM steps."""

from __future__ import annotations

from pydantic import BaseModel, Field


class Targets(BaseModel):
    """The Analyst's structured reading of the request."""

    tropes: list[str] = Field(default_factory=list, description="Target tropes the user wants.")
    styles: list[str] = Field(default_factory=list, description="Target literary/narrator styles.")
    session_constraints: list[str] = Field(
        default_factory=list, description="Things to avoid just for this session (e.g. 'no gore')."
    )


class TargetsWithGenres(Targets):
    """The Analyst's structured reading of the request."""

    # The docstring above is part of the schema the model reads, so it is ``Targets``'s own.
    # Answered in place of ``Targets`` with CHAT_GENRE_SEARCH on (GH #334, ADR-112). There is no
    # field for genres to avoid: the Analyst never excludes a genre (the owner, 2026-12-26).
    genres: list[str] = Field(
        default_factory=list,
        description="Kinds of book the user wants, as exact genre tags from the list. Never a genre to avoid.",
    )


class Discovery(BaseModel):
    title: str = Field(description="Book title as it appears in search results.")
    author: str = Field(description="Primary author name.")
    why: str = Field(default="", description="One sentence on why it fits.")


class Discoveries(BaseModel):
    """The Explorer's structured web discoveries."""

    books: list[Discovery] = Field(default_factory=list)


class CriticPick(BaseModel):
    # Defaults on every field: ADK validates the Critic's JSON against this schema and raises on
    # a missing field, which would fail the whole run. extract_verdict drops incomplete picks.
    work_id: str = Field(
        default="", description="Catalog work id (UUID) of one recommended book, exactly as the tools returned it."
    )
    justification: str = Field(
        default="",
        description="One or two sentences on why this book fits the reader. About this book only: no other titles.",
    )


class CriticVerdict(BaseModel):
    """The one-shot Critic's answer: the reply the user reads, plus each pick on its own (GH #128)."""

    recommendation: str = Field(default="", description="The complete recommendation text shown to the user.")
    picks: list[CriticPick] = Field(
        default_factory=list, description="One entry per recommended book, in ranked order."
    )


class CriticSetAside(BaseModel):
    # Defaults on every field, for the reason given on CriticPick.
    work_id: str = Field(
        default="", description="Catalog work id (UUID) of one book set aside, exactly as the tools returned it."
    )
    reason: str = Field(
        default="", description="Why: the genre the reader rated low, with its counts from the book's reader_record."
    )


class CriticVerdictWithSetAside(CriticVerdict):
    """The one-shot Critic's answer: the reply the user reads, plus each pick on its own (GH #128)."""

    # The docstring above is part of the schema the model reads, so it is ``CriticVerdict``'s own.
    # Answered in place of ``CriticVerdict`` with CHAT_READER_AWARE_CRITIC on (GH #334, ADR-115).
    set_aside: list[CriticSetAside] = Field(
        default_factory=list, description="One entry per candidate not recommended because of the reader's record."
    )
