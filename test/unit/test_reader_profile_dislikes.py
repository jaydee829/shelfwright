"""Which entries of the reader profile are marked as disliked (GH #344).

A reader's usual is their own average rating, so whatever they read most has many books under it.
Told to work a dislike out from the counts alone, the Analyst would hold their main kind of book
against a reader who gives mostly threes and fours. Code decides it now, with the average rating as
well, and marks the entry; an entry that is not marked carries nothing.
"""

from __future__ import annotations

import json
import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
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


def by_the_recent_usual_alone(reader: FakeReader, kind: str) -> bool:
    """Whether the kind's trope is a dislike when its average is held only against the reader's usual,
    which is of their last 50 books."""
    given = inputs(reader)
    books = ranking.collapse_reads(given.reads)
    usual = ranking.baseline(books)
    on = [book for book, trope in given.trope_links if trope == kind]
    (item,) = ranking.rank_items({kind: on}, books, usual, population=len(books))
    return is_disliked(item, usual, math.inf)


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
        (20, 0, 7, False),  # seven in twenty is not, though it averages 0.7 stars under their usual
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
    assert is_disliked(item, 3.0, 3.0) is expected


@pytest.mark.parametrize("books", [50, 49, 37, 30])
def test_an_average_of_exactly_half_a_star_under_is_a_dislike_whatever_the_division_rounds_to(books: int) -> None:
    """Every usual that many books can give, from 2 to 4.5 stars: 3.64 is one where a plain
    comparison of the two numbers says no. Both averages of the rule are held to it."""

    def kind(recent: float, own: float, usual: float) -> ranking.RankedItem:
        return ranking.RankedItem("Kind", 10, liked=0, rated_low=8, unusual=1.0, rating=recent / usual, stars=own)

    for usual in (stars / books for stars in range(2 * books, 9 * books // 2 + 1)):
        line, above = usual - 0.5, usual - 0.4999
        assert is_disliked(kind(line, line, usual), usual, usual), usual
        assert not is_disliked(kind(above, line, usual), usual, usual), usual
        assert not is_disliked(kind(line, above, usual), usual, usual), usual


@pytest.mark.parametrize("stars", range(16, 23))
def test_a_kind_they_only_ever_gave_one_star_is_a_dislike_whatever_their_usual_above_it(stars: int) -> None:
    """No rating is half a star under a usual of 1.1 to 1.5. Fifteen books, of which 5 to 14 are
    the kind's: six 1-star books against a usual of 17/15 average 0.9999999999999999 as computed."""
    usual = stars / 15
    for books in range(5, 15):
        own = {f"b{n}": ranking.Book(days_ago(n), 1) for n in range(books)}
        (item,) = ranking.rank_items({"Kind": list(own)}, own, usual, population=15)
        assert is_disliked(item, usual, usual), books
    unrated_low = ranking.RankedItem("Kind", 10, liked=0, rated_low=0, unusual=1.0, rating=1.0, stars=1.0)
    assert not is_disliked(unrated_low, 1.0, 1.0)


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
    # First-Person is not marked: 8 of its 18 books are rated low and 6 liked, and its ratings
    # average 3.29 where all of Dana's average 3.67.
    assert disliked(build_profile(inputs(dana()), rated_genres=True)) == [
        "Enemies to Lovers",
        "Romance",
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


def test_a_main_kind_is_not_marked_because_the_reader_has_become_more_generous() -> None:
    """Their usual is of their last 50 books, a kind's average of all of its books. Fantasy is 150
    of these 170 books. They used to give it 3 stars and give it 4 now, beside a few 5-star
    mysteries, so against today's usual of 4.4 its average of 3.2 looks low."""
    now = [(5 if n % 5 in (1, 3) else 4, "Mystery" if n % 5 in (1, 3) else "Fantasy") for n in range(50)]
    reader = reader_of([*now, *[(3, "Fantasy")] * 120])
    profile = build_profile(inputs(reader), rated_genres=True)
    fantasy = entries(profile, "Fantasy")
    assert len(fantasy) == 3 and all((e["books"], e["liked"], e["rated_low"]) == (150, 0, 120) for e in fantasy)
    assert by_the_recent_usual_alone(reader, "Fantasy")
    assert disliked(profile) == []


def test_a_kind_that_is_nearly_all_of_their_reading_is_never_marked() -> None:
    """However the ratings moved: over seven eighths of the rated books, a kind cannot average half a
    star under all of them, on a scale of five. (One they only ever gave 1 star is the exception.)"""
    rng, held = random.Random(344), 0
    for _ in range(100):
        now, before = ([rng.random() ** 3 for _ in range(5)] for _ in range(2))
        kinds = ["Fantasy"] * 180 + ["Cozy"] * 20
        rng.shuffle(kinds)
        reader = reader_of(
            [(rng.choices((5, 4, 3, 2, 1), now if n < 50 else before)[0], kind) for n, kind in enumerate(kinds)]
        )
        held += by_the_recent_usual_alone(reader, "Fantasy")
        assert "Fantasy" not in disliked(build_profile(inputs(reader)))
    assert held >= 10


def test_unrated_imports_do_not_hide_a_dislike() -> None:
    """400 books imported without a rating. Counted as 3 stars, as the usual counts them, they
    would pull "all their books" down to 3.16 and spare a kind that averages 2.8."""
    rated = [(4, "Mystery")] * 42 + [(5, "Mystery")] * 28
    rated += [(4, "Romance")] * 6 + [(3, "Romance")] * 13 + [(2, "Romance")] * 10 + [(1, "Romance")]
    spread = [rated[n * 61 % 100] for n in range(100)]
    reader = reader_of([*spread, *[(None, "History")] * 400])
    books = ranking.collapse_reads(inputs(reader).reads)
    assert ranking.baseline(books, window=500) - 0.5 < 2.8 < ranking.average_rating(books) - 0.5
    assert disliked(build_profile(inputs(reader))) == ["Romance"] * 2


def test_four_stars_can_be_a_dislike_for_a_reader_who_otherwise_gives_five() -> None:
    """A named limit of ADR-117: ratings are read against each other."""
    reader = reader_of([(4, "Fantasy"), (5, "Mystery")] * 25)
    assert disliked(build_profile(inputs(reader))) == ["Fantasy"] * 2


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
    # On the style tags alone: a trope is seldom on the five books a mark needs.
    assert sum(entry["books"] >= ranking.DISLIKE_MIN_BOOKS for entry in built["tropes"]) == 2
    assert not any("disliked" in entry for entry in built["tropes"]) and len(built["tropes"]) == 15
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
Stars = tuple[int, int, int, int, int]
CONTENT: Stars = (20, 35, 35, 10, 0)
FEWER_FIVES: Stars = (10, 40, 40, 10, 0)
MORE_FIVES: Stars = (25, 25, 40, 10, 0)
FIVES_OR_THREES: Stars = (45, 0, 55, 0, 0)
MORE_GENEROUS: Stars = (45, 40, 15, 0, 0)
ALL_FIVE_EVENLY: Stars = (20, 20, 20, 20, 20)
NOT_ENJOYED: Stars = (0, 10, 20, 35, 35)


@dataclass(frozen=True)
class Period:
    """Books read one after another: 70 in a hundred of the reader's main kind, the rest of another.

    Attributes:
        books: How many.
        main: How the main kind is rated.
        other: How the other kind is rated.
        unrated: The share of them left without a rating.
    """

    books: int
    main: Stars
    other: Stars
    unrated: float = 0.0


def simulated(seed: int, *periods: Period) -> FakeReader:
    """A reader whose ratings are drawn from the given periods, the newest first."""
    rng = random.Random(seed)
    shelf_: list[tuple[int | None, str]] = []
    for period in periods:
        main = period.books * 7 // 10
        kinds = ["Main"] * main + ["Other"] * (period.books - main)
        rng.shuffle(kinds)
        rated = [
            (rng.choices((5, 4, 3, 2, 1), period.main if kind == "Main" else period.other)[0], kind) for kind in kinds
        ]
        shelf_ += [(None if rng.random() < period.unrated else rating, kind) for rating, kind in rated]
    return reader_of(shelf_)


@dataclass
class Held:
    """Of 100 readers, how many have a kind held against them.

    Attributes:
        counts: By the wording until GH #344, with "about half" read as two in five.
        exactly_half: The same, with "about half" read as exactly half.
        recent: By the counts, and an average half a star under the usual of the last 50 books.
        marked: By the rule: under the average of everything they rated as well.
    """

    counts: int = 0
    exactly_half: int = 0
    recent: int = 0
    marked: int = 0


def held_against(*periods: Period) -> dict[str, Held]:
    """How often each kind is held against 100 readers simulated from ``periods``."""
    held = {"Main": Held(), "Other": Held()}
    for seed in range(100):
        reader = simulated(seed, *periods)
        for entry in build_profile(inputs(reader))["tropes"]:
            of_kind = held[entry["trope"]]
            of_kind.counts += by_the_counts_alone(entry)
            of_kind.exactly_half += by_the_counts_alone(entry, 0.5)
            of_kind.recent += by_the_recent_usual_alone(reader, entry["trope"])
            of_kind.marked += "disliked" in entry
    return held


def alike(books: int, stars: Stars) -> Period:
    return Period(books, stars, stars)


def one_not_enjoyed(books: int, stars: Stars, unrated: float = 0.0) -> Period:
    return Period(books, stars, NOT_ENJOYED, unrated)


NOBODY = Held()
# ADR-117 quotes these figures, so they are pinned and not bounded. The seeds are fixed: only another
# rule, or a change to Python's `random`, moves them. The columns are those of `Held`.
FIGURES = {
    # Both kinds rated alike: neither should be held against the reader.
    "alike": ([alike(100, CONTENT)], Held(66, 13, 0, 0), Held(64, 23, 0, 0)),
    "alike, fewer fives": ([alike(100, FEWER_FIVES)], Held(44, 21, 0, 0), Held(44, 24, 0, 0)),
    "alike, more fives": ([alike(100, MORE_FIVES)], Held(77, 44, 0, 0), Held(74, 46, 0, 0)),
    "alike, fives or threes": ([alike(100, FIVES_OR_THREES)], Held(74, 74, 0, 0), Held(63, 63, 0, 0)),
    "alike, all five evenly": ([alike(100, ALL_FIVE_EVENLY)], Held(46, 4, 0, 0), Held(39, 16, 2, 0)),
    # The same, by a reader who gives more stars in their last 50 books than in the 150 or 350 before.
    "alike, now more generous, 150 before": (
        [alike(50, MORE_GENEROUS), alike(150, CONTENT)],
        Held(20, 1, 14, 0),
        Held(36, 4, 30, 0),
    ),
    "alike, now more generous, 350 before": (
        [alike(50, MORE_GENEROUS), alike(350, CONTENT)],
        Held(72, 1, 64, 0),
        Held(56, 3, 48, 0),
    ),
    # The other kind not enjoyed: that one should be, and the main kind should not.
    "not enjoyed": ([one_not_enjoyed(100, CONTENT)], NOBODY, Held(100, 99, 100, 100)),
    "not enjoyed, fewer fives": ([one_not_enjoyed(100, FEWER_FIVES)], NOBODY, Held(100, 99, 100, 100)),
    "not enjoyed, more fives": ([one_not_enjoyed(100, MORE_FIVES)], Held(1, 0, 0, 0), Held(100, 99, 100, 100)),
    "not enjoyed, fives or threes": (
        [one_not_enjoyed(100, FIVES_OR_THREES)],
        Held(10, 10, 0, 0),
        Held(100, 99, 100, 100),
    ),
    "not enjoyed, now more generous, 350 before": (
        [one_not_enjoyed(50, MORE_GENEROUS), one_not_enjoyed(350, CONTENT)],
        Held(55, 0, 0, 0),
        Held(100, 100, 100, 100),
    ),
    "not enjoyed, half unrated": ([one_not_enjoyed(100, CONTENT, 0.5)], NOBODY, Held(28, 6, 25, 25)),
}


@pytest.mark.parametrize(("periods", "main", "other"), FIGURES.values(), ids=FIGURES)
def test_how_often_a_kind_is_held_against_simulated_readers(periods: list[Period], main: Held, other: Held) -> None:
    assert held_against(*periods) == {"Main": main, "Other": other}
