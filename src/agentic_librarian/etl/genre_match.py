"""When two genre tags are the same genre (GH #334).

`tag_cleaning.clean_genres` keeps a tag it does not know, so the catalog holds one genre in
several spellings ("Fantasy Romance" and "Fantasyromance"). Search and the genre list compare
tags by `genre_key` instead of by text: lower case, ASCII letters and digits only. The stored
tags are never changed.

The cleaner also turns the spellings it does know into one genre before a tag is stored
("historical fiction" into "Historical"). So what a search is asked for goes through the cleaner
too (`asked_genres`); compared by key alone it would miss what was stored for the same words.

`mcp.server._genre_key_sql` is the same fold in SQL; change both together.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass

from agentic_librarian.etl.tag_cleaning import clean_genres

_DROPPED = re.compile("[^0-9a-z]")

# An audience, or no kind at all: each sits on histories and romances alike, so asking for one
# lifts books of every kind. A search takes one only from a reader who names it.
NOT_A_KIND = ("Fiction", "Young Adult", "Adult", "Juvenile Fiction", "Juvenile Nonfiction")


def genre_key(text: str) -> str:
    """What a genre is compared by. Empty for a text with no ASCII letter or digit."""
    return _DROPPED.sub("", text.lower())


NOT_A_KIND_KEYS = frozenset(genre_key(name) for name in NOT_A_KIND)


@dataclass(frozen=True)
class AskedGenre:
    """One genre a search was asked for.

    Attributes:
        spelled: As the caller wrote it.
        keys: What it may be stored as, its own key first. A book carrying any of them carries
            the genre. Empty for a text that folds to nothing (a non-Latin script): that can
            match no tag, and as a key it would match every other such tag.
    """

    spelled: str
    keys: tuple[str, ...]


def _texts(value: object) -> Iterator[tuple[str, str]]:
    """Each genre in a model-supplied argument, with the text it was part of ("" for none)."""
    if isinstance(value, (list, tuple)):
        for entry in value:
            if isinstance(entry, str):
                yield from _texts(entry)
        return
    if not isinstance(value, str):
        return
    try:
        parsed = json.loads(value)
    except (ValueError, RecursionError):
        parsed = None
    if isinstance(parsed, (list, str)):
        yield from _texts(parsed)
        return
    parts = [part.strip(" []\"'") for part in value.split(",")]
    for part in parts:
        yield part, value if len(parts) > 1 else ""


def asked_genres(value: object) -> tuple[AskedGenre, ...]:
    """Read a model-supplied list of genres.

    A genre is looked for under its own key and under those of the tags the cleaner stores for
    the same words, but for `NOT_A_KIND`: "young adult fiction" does not become a request for
    every Young Adult book unless the caller names that tag too.

    Args:
        value: Meant to be a list of texts. A list sent as one text, comma-separated or as JSON,
            is read as the list; a part of a comma-separated one is also looked for under the
            whole, since a few stored tags hold a comma ("Gods, Greek"). Blank and non-text
            entries are skipped, and any other value asks for nothing: a wrong argument may not
            fail the search.

    Returns:
        Each genre once, in the order given.
    """
    entries: dict[str, tuple[str, str]] = {}
    for text, whole in _texts(value):
        spelled = text.strip()
        if spelled:
            entries.setdefault(genre_key(spelled) or spelled, (spelled, whole))
    named = {genre_key(spelled) for spelled, _whole in entries.values()}
    asked = []
    for spelled, whole in entries.values():
        cleaned = [genre_key(tag) for tag in clean_genres([spelled])]
        allowed = [key for key in cleaned if key not in NOT_A_KIND_KEYS or key in named]
        keys = dict.fromkeys([genre_key(spelled), *allowed, genre_key(whole)])
        asked.append(AskedGenre(spelled, tuple(key for key in keys if key)))
    return tuple(asked)
