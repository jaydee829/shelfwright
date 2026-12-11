"""The catalog's book formats: four values, and the one function that maps a source's
spelling onto them (GH #81, ADR-074).

Every place a format string enters the database goes through this module, so a variant
("e-book", "Trade Paperback", "Audio CD") collapses to its canonical value in one place.
No finer distinction is kept: a mass market and a trade paperback are both "paperback".

Two entry points, because callers disagree about input that is not recognised at all:

- `canonical_format` answers None, and the caller applies its own rule (the CSV import
  defaults to "ebook"; the API and the Librarian's tools refuse).
- `normalize_format` hands the value back unchanged, for the paths that have always stored
  what they were given.
"""

from __future__ import annotations

import re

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


def normalize_format(value: str | None) -> str | None:
    """Collapse a recognised variant to its canonical format; leave anything else alone.

    Args:
        value: A format string, or None.

    Returns:
        The canonical format when the value is a known spelling of one; otherwise the value
        exactly as given (None stays None).
    """
    return canonical_format(value) or value
