"""What a book's `reader_record` says (GH #334, ADR-115). Pure: no database, no model.

The counts are the reader profile's, so they are compared with what `build_profile` gives for the
same made-up readers. `sets_aside` applies the rule of the Critic's instruction to a record as a
model is told to: it proves that the record carries what the owner's examples need. Whether a
model follows the instruction is the eval's question.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date, timedelta

import pytest

from agentic_librarian.reader_profile.ranking import Catalog, ProfileInputs, build_profile
from agentic_librarian.reader_profile.record import BookTags, ReaderRecord
from test.reader_profile_fakes import DANA_PROFILE, SCALE_FIELDS, TAG_FIELDS, dana, inputs, rare_kind

BOTH_WAYS = ("rated_low", "liked")


def shelf(*groups: tuple[int, int | None, Sequence[str]], tropes: Mapping[str, Sequence[int]] | None = None):
    """A made-up reader: ``(how many books, their rating, their genres)`` per group, books numbered on."""
    reads, genres = [], {}
    for count, rating, tags in groups:
        for _ in range(count):
            book = len(reads)
            reads.append((book, date(2026, 12, 1) - timedelta(days=book), rating))
            genres[book] = list(tags)
    links = [(book, name) for name, on in (tropes or {}).items() for book in on]
    return ProfileInputs(reads, links, Catalog({}, 0), genres, {}, SCALE_FIELDS, TAG_FIELDS)


def sets_aside(record: Mapping) -> bool:
    """The rule of `critic_genres_reader.md`, applied to a record by hand."""
    genres = record.get("genres", {})
    low, liked = (genres.get(side, []) for side in BOTH_WAYS)
    return any(entry["liked"] == 0 for entry in low) or len(low) > len(liked)


# --- whose counts they are ----------------------------------------------------------------------------


def test_a_genres_counts_are_the_reader_profiles() -> None:
    """Every genre the profile rates is given in a book's record with the same counts, under the
    side they fall on."""
    rated = {e["genre"]: e for e in build_profile(inputs(rare_kind()), rated_genres=True)["genres"]}
    genres = ReaderRecord(inputs(rare_kind())).of(BookTags(genres=list(rated)))["genres"]

    # The strongest first, so what decides is read first.
    assert [e["name"] for e in genres["liked"]] == ["History", "Nonfiction"]
    assert [e["name"] for e in genres["rated_low"]] == ["Fantasy", "Science Fiction", "Adventure", "Space"]
    for entry in genres["liked"] + genres["rated_low"]:
        assert {"genre": entry["name"], **{k: v for k, v in entry.items() if k != "name"}} == rated[entry["name"]]
    # Left out: Young Adult is no kind of book (`etl.genre_match.NOT_A_KIND`), as in genre search,
    # and War, 13 of 20 rated low but 6 liked, averages 0.4 stars under this reader's usual.
    assert set(rated) - {e["name"] for side in genres.values() for e in side} == {"Young Adult", "War"}


def test_a_tropes_and_a_style_tags_counts_are_the_reader_profiles() -> None:
    record = ReaderRecord(inputs(dana()))
    tropes = [entry["trope"] for entry in DANA_PROFILE["tropes"]]
    styles = [entry["tag"] for entry in DANA_PROFILE["style"]["tags"]]
    assert record.of(BookTags(genres=["Mystery", "Romance"], tropes=tropes, styles=styles)) == {
        "basis": "ratings",
        # Mystery is on 38 books of which 9 are liked and none rated low: under two in five, left out.
        "genres": {"rated_low": [{"name": "Romance", "books": 22, "liked": 2, "rated_low": 16}]},
        # Found Family (5 liked, 5 low of 30) leans neither way; Heist rests on one book.
        "tropes": {
            "rated_low": [{"name": "Enemies to Lovers", "books": 20, "liked": 0, "rated_low": 16}],
            "liked": [{"name": "Amateur Sleuth", "books": 15, "liked": 9, "rated_low": 0}],
        },
        "styles": {
            "rated_low": [
                {"name": "Dual POV", "books": 14, "liked": 0, "rated_low": 13},
                {"name": "First-Person", "books": 18, "liked": 6, "rated_low": 8},
            ],
            "liked": [
                {"name": "Single POV", "books": 12, "liked": 9, "rated_low": 0},
                {"name": "Atmospheric", "books": 11, "liked": 8, "rated_low": 1},
            ],
        },
    }


# --- what is listed ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("books", "liked", "rated_low", "side"),
    [
        (10, 0, 4, "rated_low"),  # two in five: "about half"
        (10, 0, 3, None),
        (10, 4, 4, None),  # as many liked as rated low
        (10, 2, 6, "rated_low"),
        (10, 4, 5, None),  # more rated low than liked, and yet near their usual on average
        (8, 3, 5, "rated_low"),  # exactly half a star under it
        (10, 5, 4, "liked"),
        (10, 4, 0, "liked"),
        (10, 3, 0, None),
        (5, 0, 2, "rated_low"),
        (4, 0, 4, None),  # under five books
        (4, 4, 0, None),
        (1, 0, 1, None),  # one rating
        (30, 0, 1, None),  # one low rating among many
    ],
)
def test_a_genre_is_listed_only_when_it_leans_clearly_one_way(books, liked, rated_low, side) -> None:
    """Twenty 3-star books of another genre, and as many more 1s and 5s as keep the baseline at 3."""
    between = books - liked - rated_low
    balance = (rated_low - liked) if rated_low > liked else 0, (liked - rated_low) if liked > rated_low else 0
    reader = shelf(
        (liked, 5, ["Kind"]),
        (rated_low, 1, ["Kind"]),
        (between, 3, ["Kind"]),
        (balance[0], 5, []),
        (balance[1], 1, []),
        (20, 3, []),
    )
    record = ReaderRecord(reader).of(BookTags(genres=["Kind"]))
    entry = {"name": "Kind", "books": books, "liked": liked, "rated_low": rated_low}
    assert record == {"basis": "ratings"} | ({"genres": {side: [entry]}} if side else {})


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
    """A reader's usual is their own average, so whatever they read most has many books under it.
    By the counts alone this reader's whole shelf would speak against every book like it."""
    # High and low in turn, so the 50 most recent books, which set the usual, are like the rest.
    ordered = [rating for n in range(50) for rating in (ratings[n], ratings[99 - n])]
    record = ReaderRecord(shelf(*((1, rating, ["Fantasy"]) for rating in ordered))).of(BookTags(genres=["Fantasy"]))
    assert "rated_low" not in record.get("genres", {})
    assert not sets_aside(record)


def test_only_the_books_own_tags_that_the_reader_has_read_are_listed() -> None:
    record = ReaderRecord(inputs(rare_kind()))
    assert record.of(BookTags(genres=["History", "Cryptozoology"]))["genres"] == {
        "liked": [{"name": "History", "books": 21, "liked": 19, "rated_low": 1}]
    }
    assert record.of(BookTags(genres=["Cryptozoology"], tropes=["Nobody Read This"])) == {"basis": "ratings"}
    assert record.of(BookTags()) == {"basis": "ratings"}


@pytest.mark.parametrize(
    "name", ["Fiction", "Young Adult", "Youngadult", "Adult", "Juvenile Fiction", "Juvenile Nonfiction"]
)
def test_a_tag_that_is_no_kind_of_book_is_never_listed(name: str) -> None:
    reader = shelf((10, 1, [name]), (10, 5, ["History"]))
    assert ReaderRecord(reader).of(BookTags(genres=[name, "History"]))["genres"] == {
        "liked": [{"name": "History", "books": 10, "liked": 10, "rated_low": 0}]
    }


def test_every_clear_genre_is_listed_but_at_most_two_tropes_and_styles_a_side() -> None:
    """The genres decide, so none may be cut; the rest only orders."""
    kinds, themes = [f"Kind {n}" for n in range(9)], {f"Theme {n}": range(5 + n) for n in range(4)}
    reader = shelf((20, 1, kinds), (20, 5, []), tropes=themes)
    record = ReaderRecord(reader).of(BookTags(genres=kinds, tropes=list(themes)))
    assert [e["name"] for e in record["genres"]["rated_low"]] == kinds
    assert [e["name"] for e in record["tropes"]["rated_low"]] == ["Theme 3", "Theme 2"]


def test_repeats_and_unusable_names_are_passed_over() -> None:
    reader = shelf((10, 1, ["War", "x" * 81]), (10, 5, []))
    tags = BookTags(genres=["War", "War", "x" * 81, "", None, 7])  # type: ignore[list-item]
    assert ReaderRecord(reader).of(tags)["genres"] == {
        "rated_low": [{"name": "War", "books": 10, "liked": 0, "rated_low": 10}]
    }


# --- readers with little to go on --------------------------------------------------------------------------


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
def test_without_enough_ratings_the_record_says_so_and_lists_nothing(reader, basis) -> None:
    """Of 15 production readers 14 are here. No list means nothing to set a book aside on."""
    record = ReaderRecord(reader)
    assert record.basis == basis
    assert record.of(BookTags(genres=["Fantasy", "History"])) == {"basis": basis}
    assert not sets_aside(record.of(BookTags(genres=["Fantasy"])))


def test_a_reader_who_rates_everything_the_same_gives_no_lists() -> None:
    record = ReaderRecord(shelf((30, 2, ["Fantasy"])))
    assert record.of(BookTags(genres=["Fantasy"])) == {"basis": "ratings"}


# --- the owner's two examples ------------------------------------------------------------------------------


def test_a_history_book_that_is_also_adventure_is_kept() -> None:
    """The `rare_kind` reader rated 20 of 26 Adventure books low, and liked 19 of 21 History ones."""
    record = ReaderRecord(inputs(rare_kind()))
    assert not sets_aside(record.of(BookTags(genres=["History", "Adventure"])))
    assert not sets_aside(record.of(BookTags(genres=["History", "War"])))
    # And what they never liked is set aside, also where it is filed under a kind they do.
    assert sets_aside(record.of(BookTags(genres=["Fantasy"])))
    assert sets_aside(record.of(BookTags(genres=["Fantasy", "History"])))


def test_a_fantasy_detective_is_set_aside_for_one_thriller_reader_and_kept_for_another() -> None:
    detective = BookTags(genres=["Fantasy", "Mystery"])
    epic = (15, 1, ["Fantasy"])
    never_liked = shelf(epic, (15, 5, ["Mystery", "Thriller"]))
    likes_such_books = shelf(epic, (12, 5, ["Mystery", "Thriller"]), (3, 5, ["Fantasy", "Mystery"]))

    against, mixed = (ReaderRecord(reader).of(detective) for reader in (never_liked, likes_such_books))

    assert sets_aside(against) and not sets_aside(mixed)
    # The same two genres on the same two sides: the liked count in Fantasy is what tells them apart.
    assert against["genres"]["rated_low"] == [{"name": "Fantasy", "books": 15, "liked": 0, "rated_low": 15}]
    assert mixed["genres"]["rated_low"] == [{"name": "Fantasy", "books": 18, "liked": 3, "rated_low": 15}]
    assert (
        [e["name"] for e in against["genres"]["liked"]] == [e["name"] for e in mixed["genres"]["liked"]] == ["Mystery"]
    )
    # The plain fantasy is set aside for both.
    assert sets_aside(ReaderRecord(likes_such_books).of(BookTags(genres=["Fantasy"])))


def test_the_record_is_names_and_counts_that_json_can_carry() -> None:
    record = ReaderRecord(inputs(rare_kind())).of(BookTags(genres=["History", "Fantasy"]))
    assert json.loads(json.dumps(record)) == record
    entries = [entry for side in BOTH_WAYS for entry in record["genres"][side]]
    assert all(list(entry) == ["name", "books", "liked", "rated_low"] for entry in entries)
    assert "book-" not in json.dumps(record)
