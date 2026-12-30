"""The catalog's book formats: four values, and the one function that maps a source's
spelling onto them (GH #81, ADR-074).

Every place a format string enters the database goes through this module, so a variant
("e-book", "Trade Paperback", "Audio CD") collapses to its canonical value in one place.
No finer distinction is kept: a mass market and a trade paperback are both "paperback".

Nothing outside the four is stored. Two entry points, for the two kinds of caller:

- `canonical_format` answers None for a value it does not recognise. Boundaries use it and
  answer in their own way: the API with a 422, the Librarian's tools with an error the model
  can act on, the CSV import with its deliberate "ebook" default.
- `require_format` raises `UnknownFormatError`. The write paths underneath the boundaries
  call it, so a caller that forgot to check cannot store a fifth value.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType

CANONICAL_FORMATS: tuple[str, ...] = ("ebook", "audiobook", "paperback", "hardcover")

# Keys are in the folded form `_fold` produces: lowercase, with hyphens, underscores and
# runs of whitespace each reduced to one space.
_VARIANTS: dict[str, str] = {
    "ebook": "ebook",
    "e book": "ebook",
    "electronic book": "ebook",
    "kindle": "ebook",
    "kindle edition": "ebook",
    "epub": "ebook",
    "audiobook": "audiobook",
    "audio book": "audiobook",
    "audio": "audiobook",
    "audio cd": "audiobook",
    "audio cassette": "audiobook",
    "audio drama": "audiobook",
    "audible": "audiobook",
    "audible audio": "audiobook",
    "audible audiobook": "audiobook",
    "mp3 cd": "audiobook",
    "paperback": "paperback",
    "paper back": "paperback",
    "mass market": "paperback",
    "mass market paperback": "paperback",
    "trade paperback": "paperback",
    "softcover": "paperback",
    "soft cover": "paperback",
    "softback": "paperback",
    "hardcover": "hardcover",
    "hard cover": "hardcover",
    "hardback": "hardcover",
    "hard back": "hardcover",
    "leatherbound": "hardcover",
    "leather bound": "hardcover",
    "library binding": "hardcover",
}

# Read-only, for code that looks for these spellings in a reader's words (pitches/format_match.py)
# instead of mapping one value.
FORMAT_SPELLINGS: Mapping[str, str] = MappingProxyType(_VARIANTS)

_SEPARATORS = re.compile(r"[-_\s]+")


def _fold(value: str) -> str:
    return _SEPARATORS.sub(" ", value).strip().lower()


def canonical_format(value: object) -> str | None:
    """Map a format as some source spells it onto the catalog's vocabulary.

    Args:
        value: A format string from a reader, a CSV export, a scout or a model. Case,
            surrounding whitespace, hyphens and underscores do not matter.

    Returns:
        One of `CANONICAL_FORMATS`, or None when the value is not a string or is not a
        spelling this module knows.
    """
    if not isinstance(value, str):
        return None
    return _VARIANTS.get(_fold(value))


FORMAT_CHOICES = ", ".join(CANONICAL_FORMATS)


class UnknownFormatError(ValueError):
    """A format that is not one of the four and not a known spelling of one."""

    def __init__(self, value: object):
        self.value = value
        super().__init__(f"format must be one of {FORMAT_CHOICES}; got {value!r}")


def require_format(value: object) -> str:
    """The canonical format for a value, or an error.

    Args:
        value: A format string as some source spells it.

    Returns:
        One of `CANONICAL_FORMATS`.

    Raises:
        UnknownFormatError: The value is not a string or not a spelling this module knows.
    """
    canonical = canonical_format(value)
    if canonical is None:
        raise UnknownFormatError(value)
    return canonical
