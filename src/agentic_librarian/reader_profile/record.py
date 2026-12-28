"""What one book carries that this reader has already rated (GH #334, ADR-115). Pure, like ``ranking``.

The ranker of candidates (the Critic, or the Librarian when it ranks alone) reads this beside each
book when ``CHAT_READER_AWARE_CRITIC`` is on. The counts are the reader profile's: the same books,
baseline, "liked" and "rated low" (``ranking``, ADR-103).

Only names that lean clearly one way are listed, on the side they lean to:

* on five or more of the reader's books, the least the profile lists a style tag on;
* with more books on that side than on the other, and about half of its books or more there;
* to be listed as rated low, also with an average rating that is itself rated low, so half a star
  or more under the reader's baseline.

The second point is the profile's threshold for a dislike, which the Analyst is told in words;
here it is applied in code, so one rating can never be a reason. The third is an addition. The
baseline is the reader's own average, so whatever they read most has many books under it, however
content they are: by the counts alone, a reader who gives mostly threes and fours has their main
kind held against most of what they would read next (ADR-115 has the numbers).

The rest (a name read little of, rated unevenly, or mostly unrated) would not decide a judgment
and would only make a tool result longer.

A reader whose profile does not rest on ratings gets the basis and no list, so nothing here can
count against a book for them.

Residuals, named so nobody assumes otherwise:

* A genre stored in two spellings is two genres, as in the profile.
* A book the reader has read counts in its own record.
"""

from __future__ import annotations

from collections.abc import Collection, Hashable, Mapping
from dataclasses import dataclass

from agentic_librarian.etl.genre_match import NOT_A_KIND_KEYS, genre_key
from agentic_librarian.reader_profile.ranking import (
    BASIS_RATINGS,
    STYLE_MIN_BOOKS,
    ProfileInputs,
    RankedItem,
    baseline,
    basis,
    books_rated,
    collapse_reads,
    counts_entry,
    genre_carriers,
    is_rated_low,
    rank_items,
    style_tag_carriers,
    trope_carriers,
)

MIN_BOOKS = STYLE_MIN_BOOKS
# The Analyst is told that a dislike is "about half of its books or more". A genre with 13 of its
# 28 books rated low and 2 liked is that, and a limit at exactly half would miss it. ADR-115 has
# what 0.4 and 0.5 each set aside for three made-up readers.
ABOUT_HALF = 0.4
# Genres decide whether a book is set aside, so all of them are listed. Tropes and styles only
# help to order, and a book has many.
MAX_TROPES_A_SIDE = 2
MAX_STYLES_A_SIDE = 2


@dataclass(frozen=True)
class BookTags:
    """What the catalog says of a book the reader may be offered.

    Attributes:
        genres: Its genres.
        tropes: Its approved, justified tropes.
        styles: Its tags in the pick-several style fields.
    """

    genres: Collection[str] = ()
    tropes: Collection[str] = ()
    styles: Collection[str] = ()


def _leans(on_this_side: int, on_the_other: int, books: int) -> bool:
    return books >= MIN_BOOKS and on_this_side > on_the_other and on_this_side >= ABOUT_HALF * books


def _mostly_liked(item: RankedItem) -> bool:
    return _leans(item.liked, item.rated_low, item.books)


def _mostly_rated_low(item: RankedItem, level: float) -> bool:
    # ``item.rating`` is a share of the baseline. Rounded, or a kind at exactly half a star under
    # it would be listed or not by the last bit of a division.
    average = round(item.rating * level, 6)
    return _leans(item.rated_low, item.liked, item.books) and is_rated_low(average, level)


class ReaderRecord:
    """One reader's counts, read once and asked about any number of books.

    Attributes:
        basis: What the reader's profile rests on: ``ratings``, ``reads_only`` or ``thin``.
    """

    def __init__(self, inputs: ProfileInputs) -> None:
        """Count the reader's genres, tropes and style tags.

        Args:
            inputs: What ``reads.load_inputs`` gives; its catalog counts are not used and may be
                left out.
        """
        books = collapse_reads(inputs.reads)
        self.basis = basis(len(books), books_rated(books))
        level = self._level = baseline(books)

        def counted(carriers: Mapping[str, Collection[Hashable]]) -> dict[str, RankedItem]:
            return {item.name: item for item in rank_items(carriers, books, level, population=len(books))}

        genres = counted(genre_carriers(inputs.genres_by_book, books))
        self._genres = {name: item for name, item in genres.items() if genre_key(name) not in NOT_A_KIND_KEYS}
        self._tropes = counted(trope_carriers(inputs, books))
        self._styles = counted(style_tag_carriers(inputs, books))

    @property
    def rests_on_ratings(self) -> bool:
        """Whether a book's record can list anything."""
        return self.basis == BASIS_RATINGS

    def _by_side(
        self, items: Mapping[str, RankedItem], names: Collection[str], most: int | None = None
    ) -> dict[str, list[dict]]:
        """The listed ones of ``names`` by the side they lean to, strongest first; no empty side."""
        found = [items[name] for name in dict.fromkeys(names) if name in items]
        low = [item for item in found if _mostly_rated_low(item, self._level)]
        liked = [item for item in found if _mostly_liked(item)]
        low.sort(key=lambda item: (-item.rated_low, item.name))
        liked.sort(key=lambda item: (-item.liked, item.name))
        sides = {"rated_low": low[:most], "liked": liked[:most]}
        return {side: [counts_entry("name", item) for item in listed] for side, listed in sides.items() if listed}

    def of(self, book: BookTags) -> dict:
        """The ``reader_record`` of one book.

        Args:
            book: What the catalog says of it.

        Returns:
            ``basis``, and for each of ``genres``, ``tropes`` and ``styles`` with a listed name
            its ``rated_low`` and ``liked`` lists of ``{name, books, liked, rated_low}``. A side
            or a kind with nothing to list is absent.
        """
        record: dict = {"basis": self.basis}
        if not self.rests_on_ratings:
            return record
        kinds = {
            "genres": self._by_side(self._genres, book.genres),
            "tropes": self._by_side(self._tropes, book.tropes, MAX_TROPES_A_SIDE),
            "styles": self._by_side(self._styles, book.styles, MAX_STYLES_A_SIDE),
        }
        return record | {kind: sides for kind, sides in kinds.items() if sides}
