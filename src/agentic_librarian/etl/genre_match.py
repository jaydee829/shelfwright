"""When two genre tags are the same genre (GH #334).

`tag_cleaning.clean_genres` keeps a tag it does not know, so the catalog holds one genre in
several spellings ("Fantasy Romance" and "Fantasyromance"). Search and the genre list compare
tags by `genre_key` instead of by text: lower case, ASCII letters and digits only. The stored
tags are never changed.

`mcp.server._genre_key_sql` is the same fold in SQL; change both together.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

_DROPPED = re.compile("[^0-9a-z]")


def genre_key(text: str) -> str:
    """What a genre is compared by. Empty for a text with no ASCII letter or digit."""
    return _DROPPED.sub("", text.lower())


@dataclass(frozen=True)
class AskedGenres:
    """The genres a search was asked for.

    Attributes:
        by_key: Each genre once, by its key, as it was first spelled, in the order given.
        without_key: Genres that fold to nothing (a non-Latin script). They can match no tag;
            as a key they would all match each other.
    """

    by_key: Mapping[str, str]
    without_key: tuple[str, ...]


def asked_genres(value: object) -> AskedGenres:
    """Read a model-supplied list of genres.

    Args:
        value: Meant to be a list of texts. A single text is taken as one genre. Blank and
            non-text entries are skipped, and any other value asks for nothing: a wrong
            argument may not fail the search.
    """
    entries = [value] if isinstance(value, str) else value if isinstance(value, (list, tuple)) else []
    by_key: dict[str, str] = {}
    without_key: dict[str, None] = {}
    for entry in entries:
        spelled = entry.strip() if isinstance(entry, str) else ""
        if not spelled:
            continue
        key = genre_key(spelled)
        if key:
            by_key.setdefault(key, spelled)
        else:
            without_key.setdefault(spelled)
    return AskedGenres(by_key, tuple(without_key))
