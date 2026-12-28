"""Which entries of the reader profile are marked as disliked (GH #344).

A reader's usual is their own average rating, so whatever they read most has many books under it.
Told to work a dislike out from the counts alone, the Analyst would hold their main kind of book
against a reader who gives mostly threes and fours. Code decides it now, with the average rating as
well, and marks the entry; an entry that is not marked carries nothing.
"""

from __future__ import annotations

import json
import random
from collections.abc import Sequence
from pathlib import Path

import pytest

from agentic_librarian.reader_profile import ranking
from agentic_librarian.reader_profile.ranking import build_profile, is_disliked
from test.reader_profile_fakes import FakeBook, FakeReader, dana, days_ago, inputs, rare_kind, without_marks

BEFORE_GENRES = Path(__file__).resolve().parents[1] / "data" / "reader_profile" / "rare_kind_profile_before_genres.json"
Group = tuple[int, int | None, str | None]


def reader_of(books: Sequence[tuple[int | None, str | None]]) -> FakeReader:
    """A made-up reader: ``(rating, kind)`` a book, newest first. A book's kind is its trope, its
    genre and its style tag at once, so one reader shows what all three lists say of it."""
    return FakeReader(
        tuple(
            FakeBook(
                f"b{number}",
                days_ago(number),
                rating,
                tropes=(kind,) if kind else (),
                genres=(kind,) if kind else (),
                style={"tone": (kind,)} if kind else None,
            )
            for number, (rating, kind) in enumerate(books)
        ),
        {},
        1000,
    )


def shelf(*groups: Group) -> FakeReader:
    """A made-up reader: ``(how many books, their rating, their kind)`` a group."""
    return reader_of([(rating, kind) for count, rating, kind in groups for _ in range(count)])


def entries(profile: dict, name: str) -> list[dict]:
    """What the profile's rated lists say of one kind: its trope, genre and style tag entries."""
    listed = [*profile["tropes"], *profile["genres"], *profile["style"]["tags"]]
    return [entry for entry in listed if name in entry.values()]


def disliked(profile: dict) -> list[str]:
    """The name of every marked entry, in the order the profile lists them."""
    listed = [*profile["tropes"], *profile["genres"], *profile["style"]["tags"]]
    return [next(iter(entry.values())) for entry in listed if "disliked" in entry]


def by_the_counts_alone(entry: dict, about_half: float = ranking.ABOUT_HALF) -> bool:
    """The rule the Analyst was told in words until GH #344: "rated_low is more than liked AND
    rated_low is about half of its books or more"."""
    return entry["rated_low"] > entry["liked"] and entry["rated_low"] >= about_half * entry["books"]


# --- the rule ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("books", "liked", "rated_low", "expected"),
    [
        (10, 0, 4, True),  # two in five is "about half"
        (10, 0, 3, False),
        (10, 2, 6, True),
        (10, 4, 5, False),  # more rated low than liked, and yet near their usual on average
        (8, 3, 5, True),  # exactly half a star under it
        (10, 4, 4, False),  # a tie
        (10, 5, 5, False),  # a tie, with every book rated
        (10, 9, 1, False),
        (5, 0, 2, True),
        (4, 0, 4, False),  # under five books
        (1, 0, 1, False),  # one rating
        (30, 0, 1, False),  # one low rating among many
        (30, 0, 0, False),
    ],
)
def test_a_dislike_needs_enough_books_the_counts_and_the_average(books, liked, rated_low, expected) -> None:
    """Fives, ones, and threes in between, for a reader whose usual is 3 stars."""
    keys = [f"b{n}" for n in range(books)]
    ratings = [5] * liked + [1] * rated_low + [3] * (books - liked - rated_low)
    own = {key: ranking.Book(days_ago(n), rating) for n, (key, rating) in enumerate(zip(keys, ratings, strict=True))}
    (item,) = ranking.rank_items({"Kind": keys}, own, 3.0, population=books)
    assert (item.liked, item.rated_low) == (liked, rated_low)
    assert is_disliked(item, 3.0) is expected


@pytest.mark.parametrize("books", [50, 49, 37, 30])
def test_an_average_of_exactly_half_a_star_under_is_a_dislike_whatever_the_division_rounds_to(books: int) -> None:
    """Every usual that many books can give, from 2 to 4.5 stars: 3.64 is one where a plain
    comparison of the two numbers says no."""

    def kind(average: float, usual: float) -> ranking.RankedItem:
        return ranking.RankedItem("Kind", books=10, liked=0, rated_low=8, unusual=1.0, rating=average / usual)

    for usual in (stars / books for stars in range(2 * books, 9 * books // 2 + 1)):
        assert is_disliked(kind(usual - 0.5, usual), usual), usual
        assert not is_disliked(kind(usual - 0.4999, usual), usual), usual


def test_a_reader_whose_usual_is_near_one_star_can_still_dislike_a_kind() -> None:
    """No rating is half a star under 1.2, so all ones is as low as an average goes."""
    item = ranking.RankedItem("Kind", books=10, liked=0, rated_low=10, unusual=1.0, rating=1 / 1.2)
    assert is_disliked(item, 1.2)
    assert not is_disliked(ranking.RankedItem("Kind", 10, 0, 0, 1.0, 1.0), 1.0)


# --- the profile: who is marked ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ratings", "liked", "rated_low"),
    [
        ([5] * 20 + [4] * 35 + [3] * 35 + [2] * 10, 20, 45),
        ([5] * 25 + [4] * 25 + [3] * 45 + [2] * 5, 25, 50),
        ([5] * 45 + [3] * 55, 45, 55),
        ([5] * 10 + [4] * 60 + [3] * 30, 10, 30),
        ([5] * 10 + [4] * 15 + [3] * 15 + [2] * 10 + [None] * 50, 25, 10),
    ],
    ids=["threes and fours", "threes and fours, more fives", "fives or threes", "mostly fours", "half unrated"],
)
def test_the_kind_a_reader_mostly_reads_is_not_marked_for_how_they_spread_their_ratings(
    ratings: list[int | None], liked: int, rated_low: int
) -> None:
    """The counts of the first three readers alone say they did not enjoy what they read most."""
    # Spread evenly, so the 50 most recent books, which set the usual, are like the rest.
    order = [ratings[n * 61 % 100] for n in range(100)]
    profile = build_profile(inputs(reader_of([(rating, "Fantasy") for rating in order])), rated_genres=True)

    counts = {"books": 100, "liked": liked, "rated_low": rated_low}
    assert entries(profile, "Fantasy") == [
        {"trope": "Fantasy", **counts},
        {"genre": "Fantasy", **counts},
        {"tag": "Fantasy", **counts},
    ]
    assert by_the_counts_alone(counts) is (rated_low >= 45)


def test_a_real_dislike_is_marked_in_every_rated_list() -> None:
    """Twelve romances rated one or two stars by a reader who gives the rest threes and fours."""
    reader = shelf((20, 4, "Mystery"), (6, 1, "Romance"), (20, 3, "Mystery"), (6, 2, "Romance"))
    marked = build_profile(inputs(reader), rated_genres=True)
    romance = {"books": 12, "liked": 0, "rated_low": 12, "disliked": True}
    assert entries(marked, "Romance") == [
        {"trope": "Romance", **romance},
        {"genre": "Romance", **romance},
        {"tag": "Romance", **romance},
    ]
    assert disliked(marked) == ["Romance"] * 3

    # With genre search off a genre is a plain count, and says nothing of ratings.
    plain = build_profile(inputs(reader))
    assert plain["genres"] == [{"genre": "Mystery", "books": 40}, {"genre": "Romance", "books": 12}]
    assert disliked(plain) == ["Romance"] * 2


def test_the_made_up_readers_dislikes_are_marked() -> None:
    assert disliked(build_profile(inputs(dana()), rated_genres=True)) == [
        "Enemies to Lovers",
        "Romance",
        "First-Person",
        "Dual POV",
    ]
    genres = build_profile(inputs(rare_kind()), rated_genres=True)["genres"]
    # War is not marked: 13 of its 20 books are rated low, but 6 are liked, and it averages 0.4
    # stars under this reader's usual.
    assert [entry["genre"] for entry in genres if entry.get("disliked")] == [
        "Adventure",
        "Fantasy",
        "Science Fiction",
        "Space",
        "Young Adult",
    ]


@pytest.mark.parametrize(
    ("reader", "basis"),
    [
        (shelf((10, None, "Fantasy"), (4, 1, "Fantasy"), (6, None, None)), "reads_only"),
        (shelf((1, None, "Fantasy"), (4, 1, "Fantasy"), (30, None, None)), "reads_only"),
        (shelf((7, 1, "Fantasy"), (7, 5, "Cozy")), "thin"),
        (shelf((4, 1, "Fantasy"), (30, 4, "Cozy")), "ratings"),
        (shelf((1, 1, "Fantasy"), (30, 4, "Cozy")), "ratings"),
        (shelf((29, None, "Fantasy"), (1, 1, "Fantasy"), (10, 4, None)), "ratings"),
    ],
    ids=["four ratings", "four of its five low", "fourteen books", "four books", "one book", "one low of thirty"],
)
def test_few_ratings_mark_nothing(reader: FakeReader, basis: str) -> None:
    profile = build_profile(inputs(reader), rated_genres=True)
    assert profile["basis"] == basis
    assert entries(profile, "Fantasy") and disliked(profile) == []


def test_as_many_liked_as_rated_low_is_not_a_dislike() -> None:
    profile = build_profile(inputs(shelf((10, 5, "Fantasy"), (10, 1, "Fantasy"), (20, 4, "Cozy"))), rated_genres=True)
    fantasy = entries(profile, "Fantasy")
    assert len(fantasy) == 3 and all((e["liked"], e["rated_low"]) == (10, 10) for e in fantasy)
    # Its average, 3.0, is half a star under their usual of 3.5: the tie alone spares it.
    assert disliked(profile) == []


@pytest.mark.parametrize("rating", [None, 1, 3, 5], ids=["unrated", "all_1", "all_3", "all_5"])
def test_a_reader_with_no_ratings_or_equal_ones_has_no_mark(rating) -> None:
    profile = build_profile(inputs(shelf((30, rating, "Fantasy"), (10, rating, "Cozy"))), rated_genres=True)
    assert entries(profile, "Fantasy") and disliked(profile) == []


# --- the profile: the mark is all that is added --------------------------------------------------------------


def test_the_mark_is_the_only_thing_added_to_the_profile_main_built() -> None:
    """`rare_kind`'s profile as main built it, 2,367 of its 2,400 characters: the marks must not
    push an entry off a list."""
    before = json.loads(BEFORE_GENRES.read_text(encoding="utf-8"))
    built = build_profile(inputs(rare_kind()))
    assert disliked(built)
    # As text: the model reads the order too.
    assert json.dumps(without_marks(built)) == json.dumps(before)


def test_marks_come_on_top_of_the_size_cap_and_cost_no_entry() -> None:
    names = [f"Trope {n:02d} {'x' * 60}" for n in range(15)]
    kinds = tuple(f"Genre {n} {'x' * 60}" for n in range(6))
    low = [FakeBook(f"low-{n}", days_ago(2 * n), 1, tropes=tuple(names), genres=kinds) for n in range(10)]
    high = [FakeBook(f"high-{n}", days_ago(2 * n + 1), 5) for n in range(10)]
    profile = build_profile(inputs(FakeReader(tuple(low + high), {}, 1000)))
    listed = len(profile["tropes"])
    assert disliked(profile) == [entry["trope"] for entry in profile["tropes"]] and 5 <= listed < 15

    without = len(json.dumps(without_marks(profile), ensure_ascii=False))
    one_more = len(json.dumps({"trope": names[0], "books": 10, "liked": 0, "rated_low": 10})) + 2
    assert without <= ranking.MAX_PROFILE_CHARS < without + one_more
    assert len(json.dumps(profile, ensure_ascii=False)) == without + listed * len(', "disliked": true')


# --- a simulation: how often a kind is held against a reader ----------------------------------------------------

# How many books in a hundred get 5, 4, 3, 2 and 1 stars.
CONTENT = {
    "threes and fours": (20, 35, 35, 10, 0),
    "threes and fours, fewer fives": (10, 40, 40, 10, 0),
    "threes and fours, more fives": (25, 25, 40, 10, 0),
    "fives or threes": (45, 0, 55, 0, 0),
}
NOT_ENJOYED = (0, 10, 20, 35, 35)


def simulated(seed: int, main: Sequence[int], other: Sequence[int]) -> FakeReader:
    """100 books in a random order, 70 of the reader's main kind and 30 of another, each with a
    rating drawn from its kind's distribution."""
    rng = random.Random(seed)
    kinds = ["Main"] * 70 + ["Other"] * 30
    rng.shuffle(kinds)
    return reader_of([(rng.choices((5, 4, 3, 2, 1), main if kind == "Main" else other)[0], kind) for kind in kinds])


def held_against(main: Sequence[int], other: Sequence[int]) -> dict[str, tuple[int, int]]:
    """Of 100 such readers, how many have each kind held against them: by the counts alone, and marked."""
    counts, marks = {"Main": 0, "Other": 0}, {"Main": 0, "Other": 0}
    for seed in range(100):
        for entry in build_profile(inputs(simulated(seed, main, other)))["tropes"]:
            counts[entry["trope"]] += by_the_counts_alone(entry)
            marks[entry["trope"]] += "disliked" in entry
    return {kind: (counts[kind], marks[kind]) for kind in counts}


@pytest.mark.parametrize("ratings", CONTENT.values(), ids=CONTENT)
def test_simulated_readers_who_like_both_their_kinds_alike_have_neither_held_against_them(ratings) -> None:
    held = held_against(ratings, ratings)
    for before, after in held.values():
        assert before >= 40 and after <= 1


@pytest.mark.parametrize("ratings", CONTENT.values(), ids=CONTENT)
def test_simulated_readers_who_did_not_enjoy_a_kind_have_that_one_marked_and_not_the_other(ratings) -> None:
    held = held_against(ratings, NOT_ENJOYED)
    before, after = held["Other"]
    assert before == 100 and after >= 98
    assert held["Main"][1] == 0
