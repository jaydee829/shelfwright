"""Which credits name a narrator, which names are not people, and whose narrators count (GH #193).

A narrator from a catalog record (Hardcover's audiobook edition credits) is the edition's own
credit. A narrator from a model (DirectKnowledgeScout) comes from the model's memory: in the
2026-12-14 trial it never searched, named the wrong narrator for one book and the author for
another. So catalog narrators win: `ScoutManager` keeps a model's names only when no catalog
source supplied any, and persist adds a model's names only to an edition that has none
(ADR-090).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from typing import TypeVar

from agentic_librarian.scouts.record_guard import person_key

T = TypeVar("T")

CATALOG = "catalog"
MODEL = "model"

# Hardcover writes "Narrator", but also "Reader" (Jim Dale on the Sorcerer's Stone CD) and
# "Performer". Whole words, so a "Proofreader" is not one.
_NARRATOR_ROLE = re.compile(r"narrat|\breader\b|\bread\s+by\b|\bperform(?:er|ed\s+by)\b", re.IGNORECASE)

# Credits that stand for nobody in particular. Compared on the name's words, so "Full-Cast"
# and "A Full Cast" are the same placeholder.
_PLACEHOLDERS = {
    frozenset(words.split())
    for words in (
        "various",
        "various narrators",
        "various readers",
        "various artists",
        "various performers",
        "full cast",
        "a full cast",
        "the full cast",
        "cast",
        "unknown",
        "unknown narrator",
        "uncredited",
        "anonymous",
        "none",
        "n a",
    )
}


def is_narrator_role(role: object) -> bool:
    """Whether a source's credit role names a narrator ("Narrator", "Reader", "Performer", ...)."""
    return isinstance(role, str) and bool(_NARRATOR_ROLE.search(role))


def is_placeholder_narrator(name: object) -> bool:
    """Whether a narrator name is a placeholder ("Various", "Full Cast", "Unknown") or empty."""
    if not isinstance(name, str) or not name.strip():
        return True
    key = person_key(name)
    return not isinstance(key, frozenset) or key in _PLACEHOLDERS


def name_words(name: object) -> tuple[str, ...]:
    """A name's words in order, ignoring case, accents and punctuation (hyphens split words):
    "Kobna Holdbrook-Smith" and "kobna holdbrook smith" are ("kobna", "holdbrook", "smith").
    Empty for a name with no words or no string."""
    if not isinstance(name, str):
        return ()
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", name) if not unicodedata.combining(ch))
    return tuple(re.sub(r"[^\w]+", " ", plain.casefold()).split())


def same_person_id(name: str, rows: Iterable[tuple[T, str]]) -> T | None:
    """The id of the stored narrator that `name` names, or None (GH #236).

    The same name ignoring case wins; else a name with the same words in the same order
    (`name_words`: "Kobna Holdbrook Smith" is "Kobna Holdbrook-Smith"), the lowest id first
    when several rows hold one person, so every caller resolves the same way until the
    narrator repair merges them. Persist attaches a credit with no review, so nothing looser:
    not `person_key`'s set of words, under which "R. R. Smith" is "R. Smith" and "Lee James" is
    "James Lee". A name with no words names nobody.

    Args:
        name: The incoming narrator name.
        rows: (id, name) of the stored narrators to compare.
    """
    key = name_words(name)
    if not key:
        return None
    folded = name.lower()
    same = sorted(((str(row_id), row_id, stored) for row_id, stored in rows if name_words(stored) == key))
    exact = [row_id for _s, row_id, stored in same if stored.lower() == folded]
    if exact:
        return exact[0]
    return same[0][1] if same else None


def usable_narrators(names: object) -> list[str]:
    """The real narrator names among `names`, stripped, once per person, in order. A single
    string is one name (a model may answer that way)."""
    if isinstance(names, str):
        names = [names]
    if not isinstance(names, list | tuple):
        return []
    kept: list[str] = []
    seen: set = set()
    for name in names:
        if is_placeholder_narrator(name):
            continue
        key = person_key(name)
        if key not in seen:
            seen.add(key)
            kept.append(name.strip())
    return kept
