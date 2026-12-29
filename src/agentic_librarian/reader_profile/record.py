"""What a reader's ratings say of the kinds of book they are offered (GH #360, ADR-130). Pure.

The counts are the profile's (`ranking.build_profile`), and so is what a dislike is (`ranking.is_disliked`, ADR-117). A
name counts as liked by the mirror of its first three conditions: on five of the reader's books or more, more of them
liked than rated low, and two in five or more liked.

**One book** (`ReaderRecord.against`): its kinds speak against it when one of them is a dislike they never liked a
single book of, or when it has more disliked kinds than liked ones. A fantasy detective goes for a reader who never
liked a fantasy, and stays for one who liked three. Only genres count: with tropes and styles as well the rule threw out
more than half of the books of a kind they like (ADR-130 has the numbers).

Code works this out and not the Critic, which is a small model and would have to compare two numbers for every kind of
every book. A reader whose profile does not rest on ratings has no likes and no dislikes here.

Residuals: a genre stored in two spellings is two genres. A kind they have read fewer than five of never counts.
"""

from __future__ import annotations

from collections.abc import Collection

from agentic_librarian.etl.genre_match import NOT_A_KIND_KEYS, genre_key
from agentic_librarian.reader_profile.ranking import (
    ABOUT_HALF,
    BASIS_RATINGS,
    DISLIKE_MIN_BOOKS,
    ProfileInputs,
    RankedItem,
    _rated_genres,
    average_rating,
    baseline,
    build_profile,
    collapse_reads,
    is_disliked,
)


def _is_kind(genre: str) -> bool:
    return genre_key(genre) not in NOT_A_KIND_KEYS


def _mostly_liked(books: int, liked: int, rated_low: int) -> bool:
    return books >= DISLIKE_MIN_BOOKS and liked > rated_low and liked >= ABOUT_HALF * books


class ReaderRecord:
    """One reader's likes and dislikes, counted once and asked about any number of books.

    Attributes:
        basis: What they rest on: ``ratings``, ``reads_only`` or ``thin``.
        liked: The tropes, genres and style tags they mostly liked, in the profile's order.
        disliked: Those they read and did not enjoy.
    """

    def __init__(self, inputs: ProfileInputs) -> None:
        profile = build_profile(inputs, rated_genres=True)
        self.basis = profile["basis"]
        self.liked: tuple[str, ...] = ()
        self.disliked: tuple[str, ...] = ()
        self._liked_kinds: frozenset[str] = frozenset()
        self._disliked_kinds: dict[str, RankedItem] = {}
        if self.basis != BASIS_RATINGS:
            return

        named = [(entry["trope"], entry) for entry in profile["tropes"]]
        named += [(entry["genre"], entry) for entry in profile["genres"] if _is_kind(entry["genre"])]
        named += [(entry["tag"], entry) for entry in profile["style"]["tags"]]
        self.liked = tuple(name for name, e in named if _mostly_liked(e["books"], e["liked"], e["rated_low"]))
        self.disliked = tuple(name for name, entry in named if entry.get("disliked"))

        # The profile lists eight genres; a book can carry any.
        books = collapse_reads(inputs.reads)
        usual, overall = baseline(books), average_rating(books)
        genres = {book: tags for book, tags in inputs.genres_by_book.items() if book in books}
        kinds = [item for item in _rated_genres(genres, books, usual) if _is_kind(item.name)]
        self._liked_kinds = frozenset(k.name for k in kinds if _mostly_liked(k.books, k.liked, k.rated_low))
        self._disliked_kinds = {kind.name: kind for kind in kinds if is_disliked(kind, usual, overall)}

    def against(self, genres: Collection[str]) -> tuple[RankedItem, ...]:
        """The disliked kinds that speak against a book of these genres, with their counts. Empty: none do, or what
        they like about it weighs more."""
        low = tuple(self._disliked_kinds[name] for name in dict.fromkeys(genres) if name in self._disliked_kinds)
        weighs_more = len(low) > len(self._liked_kinds.intersection(genres))
        return low if weighs_more or any(kind.liked == 0 for kind in low) else ()
