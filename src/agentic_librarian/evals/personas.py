"""Synthetic test readers ("personas"): the TOML file model and its loader.

A persona names its books by title and author, not by catalog id, so the same file works
against every snapshot; ``evals.readers`` resolves them when it seeds the template. History
dates are stored as days before the seed date, so a reader's history keeps the same age
whenever the suite runs. The file format is described in ``evals/personas/README.md``.
"""

import re
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agentic_librarian.core.formats import FORMAT_CHOICES, canonical_format

_KEY = re.compile(r"[a-z0-9_]+")


def _book_key(title: str, author: str) -> tuple[str, str]:
    # The same folding the catalog lookup applies, so two spellings that would resolve to
    # one book are caught here rather than as a constraint violation while seeding.
    return (" ".join(title.lower().split()), " ".join(author.lower().split()))


class BookRef(BaseModel):
    """A book named the way a reader would name it."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    author: str = Field(min_length=1)


class HistoryEntry(BaseModel):
    """One finished read."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    author: str = Field(min_length=1)
    rating: int | None = Field(default=None, ge=1, le=5)
    days_ago: int = Field(ge=0)
    format: str = "ebook"

    @field_validator("format")
    @classmethod
    def _canonical_format(cls, value: str) -> str:
        canonical = canonical_format(value)
        if canonical is None:
            raise ValueError(f"format must be one of {FORMAT_CHOICES}; got {value!r}")
        return canonical


def _refuse_duplicates(keys: list[tuple[object, ...]], describe: list[str], what: str) -> None:
    seen: set[tuple[object, ...]] = set()
    duplicates = []
    for key, text in zip(keys, describe, strict=True):
        if key in seen:
            duplicates.append(text)
        seen.add(key)
    if duplicates:
        raise ValueError(f"duplicate {what}: {'; '.join(duplicates)}")


class Persona(BaseModel):
    """A synthetic reader: a taste description and the books that define it."""

    model_config = ConfigDict(extra="forbid")

    key: str
    description: str
    likes: list[str]
    dislikes: list[str]
    history: list[HistoryEntry]
    to_read: list[BookRef] = []
    dismissed: list[BookRef] = []

    @field_validator("key")
    @classmethod
    def _plain_key(cls, value: str) -> str:
        if not _KEY.fullmatch(value):
            raise ValueError(f"key must match [a-z0-9_]+; got {value!r}")
        return value

    @field_validator("history")
    @classmethod
    def _unique_reads(cls, value: list[HistoryEntry]) -> list[HistoryEntry]:
        _refuse_duplicates(
            [(*_book_key(e.title, e.author), e.days_ago) for e in value],
            [f"{e.title!r} by {e.author!r} {e.days_ago} days ago" for e in value],
            "history entry",
        )
        return value

    @field_validator("to_read", "dismissed")
    @classmethod
    def _unique_books(cls, value: list[BookRef]) -> list[BookRef]:
        _refuse_duplicates(
            [_book_key(b.title, b.author) for b in value],
            [f"{b.title!r} by {b.author!r}" for b in value],
            "book",
        )
        return value


def template_email(key: str) -> str:
    """The email of the template user a persona (or a consenting reader) is seeded as.

    Args:
        key: The persona's key.

    Returns:
        ``eval-template+<key>@example.invalid``.

    Raises:
        ValueError: If ``key`` is not ``[a-z0-9_]+``.
    """
    if not _KEY.fullmatch(key):
        raise ValueError(f"persona key must match [a-z0-9_]+; got {key!r}")
    return f"eval-template+{key}@example.invalid"


def load_personas(directory: Path) -> dict[str, Persona]:
    """Load every ``*.toml`` persona in a directory.

    Args:
        directory: The personas directory, e.g. ``evals/personas``.

    Returns:
        Personas by key, in key order.

    Raises:
        ValueError: If a file's name is not ``<key>.toml``.
        pydantic.ValidationError: If a file breaks the persona model.
    """
    personas: dict[str, Persona] = {}
    for path in sorted(Path(directory).glob("*.toml")):
        with path.open("rb") as handle:
            persona = Persona.model_validate(tomllib.load(handle))
        # Case files name personas by key; tying the key to the file name keeps one obvious
        # place to find each, and makes two files claiming one key impossible.
        if path.stem != persona.key:
            raise ValueError(f"{path.name}: key {persona.key!r} must match the file name ({path.stem}.toml)")
        personas[persona.key] = persona
    return dict(sorted(personas.items()))
