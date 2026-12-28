"""Made-up readers for the reader profile (GH #258), shared by the unit and the database tests.

Every reader here is invented. The unit tests turn a reader into the pure functions' inputs;
the `db_integration` tests insert the same reader and run the tool's queries, so both prove
the same expected profile (the dual-verification pattern of `docs/testing_strategy.md`).

Dana is the design's worked example. Its numbers, restated:

* 100 books. The 50 most recent are all rated and sum to 200 stars, so her baseline is 4.0.
* "Amateur Sleuth" is on 15 books (nine 5s, six unrated), "Enemies to Lovers" on 20 (sixteen
  2s, four unrated), "Found Family" on 30 (five 5s, five 3s, twenty 4s) and "Heist" on one 5.
* The catalog holds 999 books with a trope: 29, 99, 299 and 4 of them carry those four. With
  the tool's add-one smoothing the catalog shares are exactly 3%, 10%, 30% and 0.5%.
* 60 books are rated and 34 are style-tagged: 16 "Fast-Paced" (fourteen 2s, two unrated),
  14 "Measured" (ten 5s, four unrated) and 4 "Brisk" (unrated).

`rare_kind()` is the made-up reader of the eval's three `rare_kind` cases (GH #334): 28 science
fiction and fantasy novels, 24 rated one or two stars, and 20 narrative histories, 19 rated
four or five. The file holds each book's age, rating and catalog tags, with no title.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from agentic_librarian.reader_profile.ranking import Catalog, ProfileInputs

SCALE_FIELDS = (
    "pacing",
    "prose_density",
    "thematic_depth",
    "interiority",
    "humor",
    "emotional_distance",
    "lexicon",
    "world_building",
)
TAG_FIELDS = ("perspective", "narrative_structure", "tone", "style", "dialogue_style")

NEWEST = date(2026, 12, 1)


@dataclass(frozen=True)
class FakeBook:
    """One book of a made-up reader.

    Attributes:
        key: A name for the book, unique within the reader. Never shown by the profile.
        finished: When the reader last finished it.
        rating: The rating on that read; None when unrated.
        tropes: Approved tropes the catalog links to it, each with a justification.
        genres: The catalog's genres for it.
        style: Its approved style tags by field; None for a book that is not style-tagged.
        earlier_reads: Older reads of the same book, as (finished, rating).
    """

    key: str
    finished: date
    rating: int | None = None
    tropes: tuple[str, ...] = ()
    genres: tuple[str, ...] = ()
    style: Mapping[str, tuple[str, ...]] | None = None
    earlier_reads: tuple[tuple[date, int | None], ...] = ()


@dataclass(frozen=True)
class FakeReader:
    """A made-up reader and the catalog around them.

    Attributes:
        books: The reader's books.
        catalog_counts: For each trope, how many catalog books carry it (the reader's included).
        catalog_books: How many catalog books carry any trope (the reader's included).
    """

    books: tuple[FakeBook, ...]
    catalog_counts: Mapping[str, int] = field(default_factory=dict)
    catalog_books: int = 0


def days_ago(days: int) -> date:
    """A finish date ``days`` before the newest book of a made-up reader."""
    return NEWEST - timedelta(days=days)


def inputs(reader: FakeReader) -> ProfileInputs:
    """The pure functions' inputs for a made-up reader, as the tool's queries would give them."""
    reads: list[tuple[str, date, int | None]] = []
    links: list[tuple[str, str]] = []
    for book in reader.books:
        reads.append((book.key, book.finished, book.rating))
        reads.extend((book.key, finished, rating) for finished, rating in book.earlier_reads)
        links.extend((book.key, trope) for trope in book.tropes)
    return ProfileInputs(
        reads=reads,
        trope_links=links,
        catalog=Catalog(dict(reader.catalog_counts), reader.catalog_books),
        genres_by_book={book.key: list(book.genres) for book in reader.books},
        style_by_book={
            book.key: {name: list(tags) for name, tags in book.style.items()}
            for book in reader.books
            if book.style is not None
        },
        scale_fields=SCALE_FIELDS,
        tag_fields=TAG_FIELDS,
    )


def without_marks(profile: Mapping) -> dict:
    """A profile with every ``disliked`` mark taken off (GH #344), its order kept."""
    return json.loads(json.dumps(profile), object_hook=lambda d: {k: v for k, v in d.items() if k != "disliked"})


def _numbered(prefix: str, numbers: Sequence[int]) -> list[str]:
    return [f"{prefix}{n}" for n in numbers]


def dana() -> FakeReader:
    """Dana, the design's worked example (see the module docstring for her numbers)."""
    sleuth_rated = _numbered("sleuth-", range(1, 10))
    sleuth_unrated = _numbered("sleuth-", range(10, 16))
    lovers_recent = _numbered("lovers-", range(1, 7))
    lovers_older = _numbered("lovers-", range(7, 17))
    lovers_unrated = _numbered("lovers-", range(17, 21))
    family_fives = _numbered("family-", range(1, 6))
    family_threes = _numbered("family-", range(6, 11))
    family_fours = _numbered("family-", range(11, 31))
    plain_fives = ["plain-1", "plain-2"]
    plain_fours = ["plain-3", "plain-4"]
    unrated = _numbered("unrated-", range(1, 31))

    # The 50 most recent, newest first; then the 50 older ones.
    order = (
        sleuth_rated
        + family_fives
        + family_threes
        + family_fours
        + ["heist-1"]
        + lovers_recent
        + plain_fives
        + plain_fours
        + lovers_older
        + lovers_unrated
        + sleuth_unrated
        + unrated
    )
    ratings: dict[str, int] = {}
    ratings.update(dict.fromkeys(sleuth_rated + family_fives + ["heist-1"] + plain_fives, 5))
    ratings.update(dict.fromkeys(family_fours + plain_fours, 4))
    ratings.update(dict.fromkeys(family_threes, 3))
    ratings.update(dict.fromkeys(lovers_recent + lovers_older, 2))

    tropes: dict[str, tuple[str, ...]] = {}
    tropes.update(dict.fromkeys(sleuth_rated + sleuth_unrated, ("Amateur Sleuth",)))
    tropes.update(dict.fromkeys(lovers_recent + lovers_older + lovers_unrated, ("Enemies to Lovers",)))
    tropes.update(dict.fromkeys(family_fives + family_threes + family_fours, ("Found Family",)))
    tropes["heist-1"] = ("Heist",)

    genres: dict[str, tuple[str, ...]] = {}
    genres.update(dict.fromkeys(sleuth_rated + sleuth_unrated + unrated[:23], ("Mystery",)))
    genres.update(dict.fromkeys(family_fives + family_threes + family_fours + ["heist-1"], ("Fantasy",)))
    genres.update(dict.fromkeys(lovers_recent + lovers_older + lovers_unrated + plain_fives, ("Romance",)))

    lovers_twos = lovers_recent + lovers_older
    fast = lovers_twos[:14] + lovers_unrated[:2]
    measured = sleuth_rated + ["heist-1"] + sleuth_unrated[:4]
    brisk = unrated[:4]
    style: dict[str, dict[str, list[str]]] = {key: {} for key in fast + measured + brisk}

    def tag(keys: Sequence[str], field_name: str, name: str) -> None:
        for key in keys:
            style[key].setdefault(field_name, []).append(name)

    tag(fast, "pacing", "Fast-Paced")
    tag(measured, "pacing", "Measured")
    tag(brisk, "pacing", "Brisk")
    tag(fast, "humor", "Serious")
    tag(measured + brisk, "humor", "Occasional Humor")
    # 9 liked and 3 unrated.
    tag(sleuth_rated + sleuth_unrated[:3], "perspective", "Single POV")
    # 8 liked, 1 rated low, 2 unrated.
    tag(sleuth_rated[:8] + lovers_twos[:1] + unrated[:2], "tone", "Atmospheric")
    # 6 liked, 8 rated low, 4 unrated.
    tag(
        sleuth_rated[:5] + ["heist-1"] + lovers_twos[:8] + [sleuth_unrated[0], sleuth_unrated[3]] + unrated[2:4],
        "perspective",
        "First-Person",
    )
    # 13 rated low and 1 unrated.
    tag(lovers_twos[1:14] + lovers_unrated[:1], "perspective", "Dual POV")
    # On three books only: under the five a listed style tag needs.
    tag(unrated[:3], "narrative_structure", "Epistolary")

    books = tuple(
        FakeBook(
            key=key,
            finished=days_ago(position),
            rating=ratings.get(key),
            tropes=tropes.get(key, ()),
            genres=genres.get(key, ()),
            style={name: tuple(tags) for name, tags in style[key].items()} if key in style else None,
        )
        for position, key in enumerate(order)
    )
    return FakeReader(
        books=books,
        catalog_counts={"Amateur Sleuth": 29, "Enemies to Lovers": 99, "Found Family": 299, "Heist": 4},
        catalog_books=999,
    )


_RARE_KIND = Path(__file__).parent / "data" / "reader_profile" / "rare_kind.json"


def rare_kind() -> FakeReader:
    """The made-up reader whose liked kind is rare in the catalog (see the module docstring)."""
    data = json.loads(_RARE_KIND.read_text(encoding="utf-8"))
    books = tuple(
        FakeBook(
            key=f"book-{number}",
            finished=days_ago(book["days_ago"]),
            rating=book["rating"],
            tropes=tuple(book["tropes"]),
            genres=tuple(book["genres"]),
            style=None if book["style"] is None else {name: tuple(tags) for name, tags in book["style"].items()},
        )
        for number, book in enumerate(data["books"], start=1)
    )
    return FakeReader(books=books, catalog_counts=data["catalog_counts"], catalog_books=data["catalog_books"])


# Appendix A of the design, with the style tags in the order the ranking gives them (the
# appendix calls its own order of them "for illustration only"), and with the marks of GH #344.
DANA_PROFILE: dict = {
    "books_read": 100,
    "books_rated": 60,
    "basis": "ratings",
    "tropes": [
        {"trope": "Amateur Sleuth", "books": 15, "liked": 9, "rated_low": 0},
        {"trope": "Enemies to Lovers", "books": 20, "liked": 0, "rated_low": 16, "disliked": True},
        {"trope": "Found Family", "books": 30, "liked": 5, "rated_low": 5},
        {"trope": "Heist", "books": 1, "liked": 1, "rated_low": 0},
    ],
    "genres": [
        {"genre": "Mystery", "books": 38},
        {"genre": "Fantasy", "books": 31},
        {"genre": "Romance", "books": 22},
    ],
    "style": {
        "books_tagged": 34,
        "usual": {"pacing": "Measured", "humor": "Occasional Humor"},
        "tags": [
            {"tag": "First-Person", "books": 18, "liked": 6, "rated_low": 8, "disliked": True},
            {"tag": "Single POV", "books": 12, "liked": 9, "rated_low": 0},
            {"tag": "Atmospheric", "books": 11, "liked": 8, "rated_low": 1},
            {"tag": "Dual POV", "books": 14, "liked": 0, "rated_low": 13, "disliked": True},
        ],
    },
}
