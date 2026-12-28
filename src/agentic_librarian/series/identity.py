"""When two works' series links say they are one book: the same main volume of one series (GH #300,
"Slice (a): identity"; ADR-120). Pure.

Three places ask, and share what is here:
- the works-merge plan's report-only class (`etl/dedup_backfill.same_position_pairs`);
- the fast pass, before it makes a new work (`enrichment/same_volume.py`), which needs a second
  fact as well;
- the links backfill's list for its reviewer (`etl/series_backfill._same_position_candidates`),
  which shares `is_main_volume`. It differs in two ways. It lists the catalog as its plan would
  leave it, not as it is stored. And it calls two works apart only when both have a position in
  another series, where `same_volumes` also counts a compilation beside a single volume
  (`LinkPlace.contradicts`): the works merge refuses such a pair, so listing it for a promotion
  would lead nowhere.

The place alone never joins two works. It can be wrong at the source: Hardcover files "Ender's
Game" and "Earth Unaware" both as "The Enderverse" #1 (seen 2026-12-26; its publication order,
#1 and #13, is what keeps them apart here).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from agentic_librarian.series.service import LinkPlace

NUMBER_WORDS = {
    word: number
    for number, word in enumerate(
        ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"), start=1
    )
}
_NUMBER = rf"(?:\d+|{'|'.join(NUMBER_WORDS)}|[ivx]+)"
_PART = re.compile(rf"\b(?:part|pt)\b\.?\s*{_NUMBER}\b|\b\d+\s+of\s+\d+\b", re.IGNORECASE)


class Placed(Protocol):
    """A link with the three fields that say where a book sits."""

    position: Decimal | None
    position_end: Decimal | None
    is_compilation: bool


def is_main_volume(link: Placed) -> bool:
    """Whether a link puts one book at a whole position of 1 or more. A novella at 1.5 and a
    prequel at 0 do not count (two different novellas are often both "#1.5"), nor a compilation
    or a range, which sits at the position of the first book it holds."""
    position = link.position
    return (
        position is not None
        and position >= 1
        and position == position.to_integral_value()
        and link.position_end is None
        and not link.is_compilation
    )


def same_volumes(first: Mapping[UUID, LinkPlace], second: Mapping[UUID, LinkPlace]) -> list[UUID]:
    """The series in which two works sit at the same main volume; empty when they are apart in
    any series they share.

    Args:
        first: One work's links, by series row.
        second: The other work's. Positions are compared inside one row only: two numberings of
            the same books are two rows at Hardcover, and so are a series and its sub-series.
    """
    shared = first.keys() & second.keys()
    if any(first[series_id].contradicts(second[series_id]) for series_id in shared):
        return []
    # Equal places: position, end and kind of volume (`LinkPlace`).
    return sorted((key for key in shared if is_main_volume(first[key]) and first[key] == second[key]), key=str)


def names_a_part(title: object) -> bool:
    """Whether a title says it is a part of a book ("The Way of Kings, Part 1", "... (3 of 5)").
    A long novel sold in two parts in one market can have both filed at its own number."""
    return isinstance(title, str) and _PART.search(title) is not None
