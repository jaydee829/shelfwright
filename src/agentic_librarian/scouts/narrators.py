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


def same_person_id(name: str, rows: Iterable[tuple[T, str]]) -> T | None:
    """The id of the stored narrator that `name` names, or None (GH #236).

    The same name ignoring case wins; else a name with the same `person_key` (its words,
    ignoring case, accents and punctuation: "Kobna Holdbrook Smith" is "Kobna
    Holdbrook-Smith"), the lowest id first when several rows hold one person, so every caller
    resolves the same way until the narrator repair merges them. A name with no words names
    nobody.

    Args:
        name: The incoming narrator name.
        rows: (id, name) of the stored narrators to compare.
    """
    key = person_key(name)
    if not isinstance(key, frozenset):
        return None
    folded = name.lower()
    same = sorted(((str(row_id), row_id, stored) for row_id, stored in rows if person_key(stored) == key))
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
