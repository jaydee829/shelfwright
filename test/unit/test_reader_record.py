"""What a reader's ratings say of the kinds of book they are offered (GH #334, GH #360, ADR-115, ADR-130). Pure.

Taken over from the reader-aware Critic (PR #343). A dislike is the profile's own (`ranking.is_disliked`); the rule for
one book is ADR-115's: a kind they rated low and never liked, or more kinds rated low than liked.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

import pytest

from agentic_librarian.reader_profile.ranking import Catalog, ProfileInputs
from agentic_librarian.reader_profile.record import ReaderRecord
from test.reader_profile_fakes import SCALE_FIELDS, TAG_FIELDS, dana, inputs, rare_kind


def shelf(*groups: tuple[int, int | None, Sequence[str]]) -> ProfileInputs:
    """A made-up reader: ``(how many books, their rating, their genres)`` per group."""
    reads, genres = [], {}
    for count, rating, tags in groups:
        for _ in range(count):
            book = len(reads)
            reads.append((book, date(2026, 12, 1) - timedelta(days=book), rating))
            genres[book] = list(tags)
    return ProfileInputs(reads, [], Catalog({}, 0), genres, {}, SCALE_FIELDS, TAG_FIELDS)


def against(record: ReaderRecord, *genres: str) -> list[str]:
    """The kinds that speak against a book of these genres."""
    return [kind.name for kind in record.against(genres)]


# --- the reader's likes and dislikes -------------------------------------------------------------------------------------


def test_what_they_mostly_liked_and_what_they_did_not_enjoy_are_named_apart() -> None:
    record = ReaderRecord(inputs(dana()))

    # "Found Family" (5 liked, 5 low of 30) leans neither way, and "Heist" rests on one book.
    assert record.liked == ("Amateur Sleuth", "Single POV", "Atmospheric")
    assert record.disliked == ("Enemies to Lovers", "Romance", "Dual POV")
    assert record.basis == "ratings"


def test_a_name_that_is_no_kind_of_book_is_no_like_and_no_dislike() -> None:
    record = ReaderRecord(shelf((10, 1, ["Young Adult", "War"]), (10, 5, ["Fiction", "History"])))

    assert (record.liked, record.disliked) == (("History",), ("War",))
    assert against(record, "Young Adult") == []


# --- what speaks against one book ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("books", "liked", "rated_low", "speaks"),
    [
        (10, 0, 4, True),  # two in five: "about half"
        (10, 0, 3, False),
        (10, 4, 4, False),  # as many liked as rated low
        (10, 0, 6, True),
        (5, 0, 2, True),
        (4, 0, 4, False),  # under five books
        (1, 0, 1, False),  # one rating
        (30, 0, 1, False),  # one low rating among many
    ],
)
def test_a_kind_speaks_against_a_book_only_on_enough_books_mostly_rated_low(books, liked, rated_low, speaks) -> None:
    """Among twenty 3-star books of another kind, and as many 5s as keep the reader's usual at 3."""
    between = books - liked - rated_low
    kind = ["Kind"]
    reader = shelf((liked, 5, kind), (rated_low, 1, kind), (between, 3, kind), (max(rated_low - liked, 0), 5, []))
    reader = ProfileInputs(
        [*reader.reads, *((100 + n, date(2026, 1, 1), 3) for n in range(20))],
        [],
        Catalog({}, 0),
        reader.genres_by_book,
        {},
        SCALE_FIELDS,
        TAG_FIELDS,
    )

    assert against(ReaderRecord(reader), "Kind") == (["Kind"] if speaks else [])


@pytest.mark.parametrize(
    "ratings",
    [
        [5] * 20 + [4] * 35 + [3] * 35 + [2] * 10,  # 45 below their average and 20 above it
        [5] * 45 + [3] * 55,
        [4] * 60 + [1] * 40,
        [5] * 10 + [3] * 40 + [1] * 50,
    ],
    ids=["threes and fours", "fives or threes", "fours or ones", "mostly ones"],
)
def test_the_kind_a_reader_mostly_reads_is_not_held_against_it(ratings: list[int]) -> None:
    """A reader's usual is their own average, so whatever they read most has many books under it."""
    ordered = [rating for n in range(50) for rating in (ratings[n], ratings[99 - n])]

    assert against(ReaderRecord(shelf(*((1, rating, ["Fantasy"]) for rating in ordered))), "Fantasy") == []


def test_a_kind_they_like_outweighs_one_they_rated_low_unless_they_never_liked_that_one() -> None:
    """The owner's examples: a history that is also adventure stays; a fantasy detective goes for a reader who never
    liked a fantasy, and stays for one who liked some."""
    record = ReaderRecord(inputs(rare_kind()))
    assert against(record, "History", "War") == [] and against(record, "Fantasy", "History") == ["Fantasy"]
    assert against(record, "History", "Adventure") == []

    epic = (15, 1, ["Fantasy"])
    never_liked = ReaderRecord(shelf(epic, (15, 5, ["Mystery", "Thriller"])))
    likes_some = ReaderRecord(shelf(epic, (12, 5, ["Mystery", "Thriller"]), (3, 5, ["Fantasy", "Mystery"])))
    assert against(never_liked, "Fantasy", "Mystery") == ["Fantasy"]
    assert against(likes_some, "Fantasy", "Mystery") == []
    assert against(likes_some, "Fantasy") == ["Fantasy"]  # more kinds rated low than liked


def test_what_speaks_against_a_book_comes_with_its_counts() -> None:
    (kind,) = ReaderRecord(inputs(dana())).against(["Romance", "Mystery"])

    assert (kind.name, kind.books, kind.liked, kind.rated_low) == ("Romance", 22, 2, 16)


# --- readers with little to go on ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reader", "basis"),
    [
        (shelf(), "thin"),
        (shelf((14, 1, ["Fantasy"])), "thin"),
        (shelf((10, None, ["Fantasy"]), (4, 1, ["Fantasy"]), (6, None, [])), "reads_only"),
        (shelf((7, 1, ["Fantasy"]), (7, 5, ["History"])), "thin"),
    ],
    ids=["no books", "fourteen low", "four ratings", "fourteen, half liked"],
)
def test_without_enough_ratings_nothing_is_said_and_nothing_speaks_against_a_book(reader, basis) -> None:
    """Of 15 production readers 14 are here."""
    record = ReaderRecord(reader)

    assert (record.basis, record.liked, record.disliked) == (basis, (), ())
    assert against(record, "Fantasy", "History") == []
