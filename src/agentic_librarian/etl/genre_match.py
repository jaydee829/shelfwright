"""When two genre tags are the same genre (GH #334).

`tag_cleaning.clean_genres` keeps a tag it does not know, so the catalog holds one genre in
several spellings ("Fantasy Romance" and "Fantasyromance"). Search and the genre list compare
tags by `genre_key` instead of by text: lower case, ASCII letters and digits only. The stored
tags are never changed.

The cleaner also stores the spellings its maps hold as another genre ("historical fiction" as
"Historical"), so a search looks for what it is asked under those too (`asked_genres`).

`mcp.server._genre_key_sql` is the same fold in SQL; change both together.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from agentic_librarian.etl import tag_maps
from agentic_librarian.etl.tag_cleaning import mapped_genres

logger = logging.getLogger(__name__)

_DROPPED = re.compile("[^0-9a-z]")

# An audience, or no kind at all: each sits on histories and romances alike, so asking for one
# lifts books of every kind. A search takes one only when it is all an entry says.
NOT_A_KIND = ("Fiction", "Young Adult", "Adult", "Juvenile Fiction", "Juvenile Nonfiction")

# A search names a few genres; the Analyst is told at most three. More than this is a mistake.
MAX_ASKED_GENRES = 20
# The longest genre tag of the design's catalog has 73 characters. A longer text is no genre, and
# is not worth folding and sending to the database.
MAX_ASKED_CHARS = 200


def genre_key(text: str) -> str:
    """What a genre is compared by. Empty for a text with no ASCII letter or digit."""
    return _DROPPED.sub("", text.lower())


NOT_A_KIND_KEYS = frozenset(genre_key(name) for name in NOT_A_KIND)


@dataclass(frozen=True)
class AskedGenre:
    """One genre a search was asked for.

    Attributes:
        spelled: As the caller wrote it, cut at `MAX_ASKED_CHARS`.
        keys: What it may be stored as, its own key first. A book carrying any of them carries
            the genre. Empty for a text that can match no tag: one that folds to nothing (a
            non-Latin script), whose empty key would match every other such tag, or one longer
            than any genre.
        passed_over: The text is one of `NOT_A_KIND`, or is stored only as one, in an entry that
            names other genres too. It is not looked for, and it is not an unknown genre.
    """

    spelled: str
    keys: tuple[str, ...]
    passed_over: bool = False


def _entries(value: object) -> Iterator[str]:
    """The texts of a model-supplied argument, lists in lists and JSON texts read through.

    With a stack, not by recursion: how deep the argument is nested is the model's doing."""
    waiting = [value]
    while waiting:
        item = waiting.pop()
        if isinstance(item, (list, tuple)):
            waiting.extend(reversed(item))
        elif isinstance(item, str):
            try:
                parsed = json.loads(item)
            except (ValueError, RecursionError):
                parsed = None
            if isinstance(parsed, (list, str)):
                waiting.append(parsed)
            else:
                yield item


def _key(text: str) -> str:
    return genre_key(text) if len(text) <= MAX_ASKED_CHARS else ""


def _genres_of(entry: str) -> Iterator[tuple[str, str | None]]:
    """Each genre an entry names, with the key of the whole entry when it names several."""
    stripped = (part.strip(" []\"'") for part in re.split("[,/]", entry))
    parts = [part for part in stripped if part]
    whole = _key(entry) if len(parts) > 1 else None
    for part in parts:
        yield part, whole


def _asked(spelled: str, whole: str | None) -> AskedGenre:
    own = _key(spelled)
    stored = [genre_key(genre) for genre in mapped_genres(spelled)]
    named = [own, *stored]
    says_only_this = whole is None and len(stored) <= 1
    kept = named if says_only_this else [key for key in named if key not in NOT_A_KIND_KEYS]
    passed_over = len(kept) < len(named) and NOT_A_KIND_KEYS.issuperset(stored or [own])
    keys = dict.fromkeys(key for key in [*kept, whole] if key)
    return AskedGenre(spelled[:MAX_ASKED_CHARS], tuple(keys), passed_over)


def asked_genres(value: object) -> tuple[AskedGenre, ...]:
    """Read a model-supplied list of genres.

    Each entry is looked for under its own key and under what the maps store for that spelling. An
    entry with commas or slashes is split, and each part is also looked for under the whole:
    a stored tag can hold a comma ("Gods, Greek") or run the words together.

    A tag of `NOT_A_KIND` is looked for only when it is all the entry says: "Young Adult", or
    "young adult fiction", which is stored as that. "Fiction, Historical" does not ask for every
    book tagged Fiction.

    Args:
        value: Meant to be a list of texts. One text, a JSON text and lists in lists are read as
            the list they stand for. Blank and non-text entries are skipped, and any other value
            asks for nothing: a wrong argument may not fail the search.

    Returns:
        The first `MAX_ASKED_GENRES` genres, each once, in the order given.
    """
    read: list[tuple[str, str | None]] = []
    given = 0
    for entry in _entries(value):
        for genre in _genres_of(entry):
            given += 1
            if given <= MAX_ASKED_GENRES:
                read.append(genre)
    if given > MAX_ASKED_GENRES:
        # A count only: a genre can be in the reader's own words.
        logger.info("catalog search: %d genres asked for, only the first %d read", given, MAX_ASKED_GENRES)
    asked: dict[object, AskedGenre] = {}
    for spelled, whole in read:
        genre = _asked(spelled, whole)
        asked.setdefault((genre.keys or genre.spelled, genre.passed_over), genre)
    return tuple(asked.values())


def _words(text: str) -> str:
    """`text` as words between spaces, so that a name is found only as whole words."""
    return f" {' '.join(re.findall('[0-9a-z]+', text.lower()))} "


def _named(text: str) -> set[str]:
    """What a text says a kind of book by: its own words, and the genres the maps store it as."""
    return {words for name in (text, *mapped_genres(text)) if (words := _words(name)).strip()}


_KNOWN = frozenset(map(_words, (*tag_maps.COMMON_GENRES, *tag_maps.ALIAS_MAP, *tag_maps.COMBO_MAP)))


def _is_about(exclusion: str, genre: str) -> bool:
    """Whether a search away from ``exclusion`` is one away from ``genre``.

    It is when the exclusion starts with the genre ("fantasy elements"), and with no genre of a
    longer name ("science fiction setting" is not about Science), or when the whole exclusion
    stands in the genre's name ("romance" in "Fantasy Romance"). A genre further on in it is only
    part of the kind to avoid: a reader who avoids urban fantasy may be looking for fantasy.
    """
    names = _named(genre)
    if any(avoided in name for avoided in _named(exclusion) for name in names):
        return True
    words = _words(exclusion)
    starts_with = max((name for name in _KNOWN | names if words.startswith(name)), key=len, default="")
    return not names.isdisjoint(_named(starts_with))


def without_avoided(wanted: object, avoided: Sequence[str]) -> tuple[object, tuple[str, ...]]:
    """Leave out the wanted genres the search is told to avoid (GH #182; the rule is `_is_about`).

    Args:
        wanted: The model-supplied genres, read as `asked_genres` reads them.
        avoided: The search's exclusions.

    Returns:
        The genres to look for, ``wanted`` itself when none is left out, and those left out.
    """
    kept: list[object] = []
    dropped: list[str] = []
    for entry in wanted if isinstance(wanted, (list, tuple)) else [wanted]:
        genres = asked_genres(entry)
        named = [genre for genre in genres if any(_is_about(text, genre.spelled) for text in avoided)]
        if named:
            dropped.extend(genre.spelled for genre in named)
            # One passed over beside another genre would be looked for once it stands alone.
            kept.extend(genre.spelled for genre in genres if genre not in named and not genre.passed_over)
        else:
            kept.append(entry)
    return (kept if dropped else wanted), tuple(dropped)
