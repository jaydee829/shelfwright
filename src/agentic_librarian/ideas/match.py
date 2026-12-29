"""When a catalog book is a good match for an idea (GH #347, ADR-122).

THE RULE. An idea says four things of a book: its three story elements and its kind. A book is a good match when

1. it has at least two of the four, at least one of them a story element. One that more than a fifth of all
   books have does not count ("Found Family", "Fantasy"): sharing it says too little;
2. it is known to have everything the reader asked for that some name in the catalog can say; and
3. its genres do not say that it is another kind of book. So a novel is no match for "narrative history",
   whatever it shares.

An idea is **met** when two such books may be offered to the reader as new, so that whoever ranks them has a
choice. If it is not, the nearest books are named, apart and as such: an idea is never bent to fit them. Whether
the web is searched does not depend on it.

HOW IT WAS CHOSEN. 230 pairs of an idea and a book were judged as a reader would, without seeing what they shared.
Of the books this rule accepts, 41% fitted and 83% fitted at least partly; of those with two of the three story
elements and nothing else asked, 33% and 69%. **What it finds is not much more than that simpler rule.** Two of the
three batches were drawn with nearly this rule, or with it, and favour it. On the one batch that was not, it finds
11 of 18 fitting books and the simpler rule 10. ADR-122 has the numbers, and what the rule gets wrong.

Pure: no database, no model.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from uuid import UUID

from agentic_librarian.ideas.phrases import KindSays

THINGS_NEEDED = 2
MATCHES_NEEDED = 2

_SUREST_FIRST: tuple[KindSays, ...] = ("same", "broadly", "unknown")

# Farther than any two story elements of the catalog are apart (0.35), for one that cannot be measured.
_FAR = 1.0


@dataclass(frozen=True)
class Likeness:
    """How a book compares with an idea.

    Attributes:
        work_id: The book.
        shared: The idea's story elements that it carries, by id, without those that say too little.
        distances: For each story element of the idea, the distance to the nearest the book carries.
        kind: What its genres say of the idea's kind.
        not_known: What the reader asked for and is not known of this book.
    """

    work_id: UUID
    shared: frozenset[UUID]
    distances: Mapping[UUID, float | None] = field(repr=False)
    kind: KindSays
    not_known: tuple[str, ...] = ()

    @property
    def things(self) -> int:
        """How much of what the idea says it has: story elements, and the kind."""
        return len(self.shared) + (self.kind == "same")

    @property
    def shares_enough(self) -> bool:
        """The first condition of a good match alone. The kind is one thing, so there is a story element."""
        return self.things >= THINGS_NEEDED

    @property
    def is_good(self) -> bool:
        """Whether the book is a good match: the rule above."""
        return self.shares_enough and not self.not_known and self.kind != "other"

    @property
    def distance(self) -> float:
        """How far the book is from the idea: the mean over the idea's story elements."""
        measured = [_FAR if distance is None else distance for distance in self.distances.values()]
        return sum(measured) / len(measured) if measured else _FAR


def best_first(likenesses: Iterable[Likeness]) -> list[Likeness]:
    """Good matches in the order they should be looked at: what they have of the idea, story elements before
    the kind, then how near their other elements come to the rest of it."""
    return sorted(
        likenesses, key=lambda like: (-like.things, -len(like.shared), round(like.distance, 6), str(like.work_id))
    )


def nearest_first(likenesses: Iterable[Likeness]) -> list[Likeness]:
    """The books that are no good match but may be named as the nearest: never one of another kind. Those known to
    have what was asked for come first, then the surer the kind the earlier."""
    near = [like for like in likenesses if like.kind != "other" and not like.is_good]
    return sorted(
        near,
        key=lambda like: (
            len(like.not_known),
            _SUREST_FIRST.index(like.kind),
            -len(like.shared),
            like.distance,
            str(like.work_id),
        ),
    )
