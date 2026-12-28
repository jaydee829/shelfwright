"""The reader profile's arithmetic, as pure functions (GH #258).

The design's worked examples are restated here number by number: Dana, and the three made-up
readers (a), (b) and (c) who show how the baseline behaves. The guarantee tests compare the new
trope order with today's (`_lift_ranked`) on generated histories, so a reader who rates
nothing, or rates everything the same, is shown to keep today's order apart from single-book
tropes moving after the rest.
"""

from __future__ import annotations

import json
import random
from datetime import date, timedelta

import pytest

from agentic_librarian.mcp.server import _lift_ranked
from agentic_librarian.reader_profile import ranking
from agentic_librarian.reader_profile.ranking import Book, Catalog, ProfileInputs
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity
from test.reader_profile_fakes import (
    DANA_PROFILE,
    SCALE_FIELDS,
    TAG_FIELDS,
    FakeBook,
    FakeReader,
    dana,
    days_ago,
    inputs,
    without_marks,
)

DAY = date(2026, 6, 1)


def _books(ratings: list[int | None]) -> dict[str, Book]:
    """Books finished on consecutive days, the first of ``ratings`` most recently."""
    return {f"b{i}": Book(DAY - timedelta(days=i), rating) for i, rating in enumerate(ratings)}


# --- one book: its rating, and a book read more than once ---------------------------------------------


@pytest.mark.parametrize(
    ("stored", "expected"),
    [(1, 1), (3, 3), (5, 5), (0, None), (6, None), (-1, None), (None, None), (True, None), (4.0, None), ("5", None)],
)
def test_only_a_whole_rating_from_1_to_5_counts(stored, expected):
    assert ranking.valid_rating(stored) == expected


def test_a_book_read_twice_counts_once_with_its_latest_rating():
    books = ranking.collapse_reads([("a", date(2020, 1, 1), 2), ("a", date(2026, 3, 1), 5), ("b", date(2024, 1, 1), 4)])
    assert books == {"a": Book(date(2026, 3, 1), 5), "b": Book(date(2024, 1, 1), 4)}


def test_an_unrated_reread_keeps_the_rating_of_the_latest_rated_read():
    books = ranking.collapse_reads(
        [("a", date(2020, 1, 1), 4), ("a", date(2023, 1, 1), 2), ("a", date(2026, 3, 1), None)]
    )
    assert books == {"a": Book(date(2026, 3, 1), 2)}


def test_a_rating_outside_1_to_5_is_not_a_rated_read():
    books = ranking.collapse_reads([("a", date(2020, 1, 1), 4), ("a", date(2026, 3, 1), 0), ("b", date(2026, 1, 1), 6)])
    assert books == {"a": Book(date(2026, 3, 1), 4), "b": Book(date(2026, 1, 1), None)}


def test_two_rated_reads_on_one_date_give_the_same_book_whatever_their_order():
    first = ranking.collapse_reads([("a", DAY, 2), ("a", DAY, 5)])
    second = ranking.collapse_reads([("a", DAY, 5), ("a", DAY, 2)])
    assert first == second == {"a": Book(DAY, 5)}


# --- the baseline ---------------------------------------------------------------------------------------


def test_a_reader_with_no_books_has_the_neutral_baseline():
    assert ranking.baseline({}) == 3.0


def test_a_reader_who_rates_nothing_has_a_baseline_of_exactly_3():
    assert ranking.baseline(_books([None] * 73)) == 3.0


@pytest.mark.parametrize("rating", [1, 2, 3, 4, 5])
def test_a_reader_who_rates_everything_the_same_has_that_rating_as_baseline(rating):
    assert ranking.baseline(_books([rating] * 64)) == float(rating)


def test_a_reader_with_fewer_than_50_books_uses_all_of_them():
    # (5 + 4 + 3 unrated at 3) / 5
    assert ranking.baseline(_books([5, 4, None, None, None])) == pytest.approx(18 / 5)
    assert ranking.baseline(_books([1, 2])) == 1.5


def test_reader_a_imported_480_books_and_rates_half_of_the_new_ones():
    last_50 = [5] * 8 + [4] * 12 + [3] * 6 + [None] * 24
    base = ranking.baseline(_books(last_50 + [None] * 480))
    assert base == pytest.approx(178 / 50) and round(base, 2) == 3.56
    assert [round(ranking.rating_modifier(r, base), 2) for r in (5, 4, 3, None)] == [1.40, 1.12, 0.84, 1.00]


def test_reader_b_rates_everything_and_a_3_is_a_disappointment():
    last_50 = [5] * 15 + [4] * 25 + [3] * 10
    books = _books(last_50 + [None] * 480)
    base = ranking.baseline(books)
    assert base == pytest.approx(205 / 50) and round(base, 2) == 4.10
    assert [round(ranking.rating_modifier(r, base), 2) for r in (5, 4, 3, None)] == [1.22, 0.98, 0.73, 1.00]
    # A trope on five of reader (b)'s 3-star books counts as rated low.
    threes = [key for key, book in books.items() if book.rating == 3][:5]
    (entry,) = ranking.rank_items({"Slow Burn": threes}, books, base, population=len(books))
    assert (entry.books, entry.liked, entry.rated_low) == (5, 0, 5)
    assert entry.rating == pytest.approx(3 / 4.1)


def test_reader_c_rates_one_book_in_ten_and_only_favourites():
    last_50 = [5] * 3 + [4] * 2 + [None] * 45
    base = ranking.baseline(_books(last_50))
    assert base == pytest.approx(158 / 50) and round(base, 2) == 3.16
    assert [round(ranking.rating_modifier(r, base), 2) for r in (5, 4, None)] == [1.58, 1.27, 1.00]


def test_a_rating_outside_the_window_does_not_move_the_baseline_but_still_counts_for_its_tropes():
    recent = [4] * 50
    with_old_one_star = _books(recent + [1])
    assert ranking.baseline(with_old_one_star) == ranking.baseline(_books(recent)) == 4.0
    (entry,) = ranking.rank_items({"Grimdark": ["b50"]}, with_old_one_star, 4.0, population=51)
    assert (entry.rated_low, entry.rating) == (1, 0.25)


def test_an_old_book_reread_last_month_is_inside_the_window():
    reads = [(f"b{i}", DAY - timedelta(days=i), None) for i in range(50)]
    old_five = ("old", DAY - timedelta(days=4000), 5)
    assert ranking.baseline(ranking.collapse_reads([*reads, old_five])) == 3.0
    reread = ("old", DAY + timedelta(days=1), None)
    # The re-read brings the book, with its 5, into the 50 and pushes the oldest unrated book out.
    assert ranking.baseline(ranking.collapse_reads([*reads, old_five, reread])) == pytest.approx((5 + 49 * 3) / 50)


def test_books_sharing_a_finish_date_at_the_edge_of_the_window_are_taken_in_a_fixed_order():
    # 60 books imported on one date, ten of them rated 5: which 50 count must not depend on
    # the order the rows arrive in.
    same_day = {f"b{i:02d}": Book(DAY, 5 if i >= 50 else None) for i in range(60)}
    shuffled = dict(random.Random(7).sample(sorted(same_day.items()), k=60))
    assert ranking.baseline(same_day) == ranking.baseline(shuffled) == 3.0
    assert ranking.baseline(same_day, window=60) == pytest.approx((10 * 5 + 50 * 3) / 60)


def test_the_modifier_is_the_rating_over_the_baseline_and_one_for_an_unrated_book():
    assert ranking.rating_modifier(5, 4.0) == 1.25
    assert ranking.rating_modifier(2, 4.0) == 0.5
    assert ranking.rating_modifier(None, 4.0) == 1.0
    # The baseline is never below 1 (every counted rating is 1 to 5, an unrated book is 3).
    assert ranking.rating_modifier(5, 1.0) == 5.0


# --- the ranking: Dana ------------------------------------------------------------------------------------


def _dana_tropes() -> list[ranking.RankedItem]:
    given = inputs(dana())
    books = ranking.collapse_reads(given.reads)
    carriers: dict[str, list[str]] = {}
    for key, trope in given.trope_links:
        carriers.setdefault(trope, []).append(key)
    return ranking.rank_items(carriers, books, ranking.baseline(books), population=len(books), catalog=given.catalog)


def test_danas_baseline_is_4():
    books = ranking.collapse_reads(inputs(dana()).reads)
    assert len(books) == 100
    assert ranking.baseline(books) == 4.0


def test_danas_four_tropes_get_the_scores_of_the_designs_table():
    ranked = {item.name: item for item in _dana_tropes()}
    # trope: (books, how unusual, rating, score, liked, rated low)
    expected = {
        "Amateur Sleuth": (15, 5.0, 1.15, 5.75, 9, 0),
        "Enemies to Lovers": (20, 2.0, 0.60, 1.20, 0, 16),
        "Found Family": (30, 1.0, 1.00, 1.00, 5, 5),
        "Heist": (1, 2.0, 1.25, 2.50, 1, 0),
    }
    assert set(ranked) == set(expected)
    for name, (books, unusual, rating, score, liked, rated_low) in expected.items():
        item = ranked[name]
        assert (item.books, item.liked, item.rated_low) == (books, liked, rated_low), name
        assert item.unusual == pytest.approx(unusual), name
        assert item.rating == pytest.approx(rating), name
        assert item.score == pytest.approx(score), name


def test_danas_low_rated_trope_stays_second_and_the_single_book_trope_is_last():
    assert [item.name for item in _dana_tropes()] == ["Amateur Sleuth", "Enemies to Lovers", "Found Family", "Heist"]


def test_danas_profile_is_the_designs_appendix_a():
    assert ranking.build_profile(inputs(dana())) == DANA_PROFILE


def test_dana_without_her_ratings_gets_no_usual_pacing():
    """By plain count her most common pacing is the one she rated low, and none reaches half."""
    reader = dana()
    unrated = FakeReader(
        tuple(FakeBook(b.key, b.finished, None, b.tropes, b.genres, b.style) for b in reader.books),
        reader.catalog_counts,
        reader.catalog_books,
    )
    profile = ranking.build_profile(inputs(unrated))
    assert profile["books_rated"] == 0 and profile["basis"] == "reads_only"
    assert "pacing" not in profile["style"]["usual"]
    # 18 of the 34 tagged books: still more than half, with or without ratings.
    assert profile["style"]["usual"] == {"humor": "Occasional Humor"}
    assert all((t["liked"], t["rated_low"]) == (0, 0) for t in profile["tropes"] + profile["style"]["tags"])


# --- the ranking: the guarantees ----------------------------------------------------------------------------


def _generated_history(seed: int) -> tuple[dict[str, list[str]], dict[str, int], int, int]:
    """A made-up reader's trope links and a made-up catalog: (carriers, catalog counts, books, catalog books)."""
    rng = random.Random(seed)
    books = rng.randint(2, 120)
    keys = [f"b{i}" for i in range(books)]
    carriers: dict[str, list[str]] = {}
    for t in range(rng.randint(1, 40)):
        # Many tropes on one book, some on a few, a few on many: ties and near-ties included.
        size = rng.choice([1, 1, 1, 2, 2, 3, rng.randint(1, books)])
        carriers[f"Trope {t:02d}"] = rng.sample(keys, k=min(size, books))
    # Small whole numbers on the catalog side, so that different tropes land on exactly the
    # same lift and the tie-breaks (more books first, then the name) are exercised too.
    catalog_books = rng.randint(books + 10, books + 200)
    catalog_counts = {
        name: min(len(on) + rng.randint(0, 6), catalog_books) for name, on in carriers.items() if rng.random() < 0.9
    }
    return carriers, catalog_counts, books, catalog_books


def _todays_order_with_single_book_tropes_last(carriers, catalog_counts, books, catalog_books) -> list[str]:
    user_counts = {name: len(on) for name, on in carriers.items()}
    today = _lift_ranked(user_counts, catalog_counts, books, catalog_books, limit=len(user_counts))
    return [n for n in today if user_counts[n] >= 2] + [n for n in today if user_counts[n] == 1]


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("rating", [None, 5, 3, 2], ids=["unrated", "all_5", "all_3", "all_2"])
def test_no_ratings_or_equal_ratings_give_todays_order_with_single_book_tropes_last(seed, rating):
    carriers, catalog_counts, count, catalog_books = _generated_history(seed)
    books = {f"b{i}": Book(DAY - timedelta(days=i), rating) for i in range(count)}
    base = ranking.baseline(books)

    ranked = ranking.rank_items(carriers, books, base, population=count, catalog=Catalog(catalog_counts, catalog_books))

    assert [item.name for item in ranked] == _todays_order_with_single_book_tropes_last(
        carriers, catalog_counts, count, catalog_books
    )
    assert all(item.rating == 1.0 and (item.liked, item.rated_low) == (0, 0) for item in ranked)


def _reader_from(
    carriers: dict[str, list[str]], catalog_counts: dict[str, int], count: int, catalog_books: int, rating
):
    on_book: dict[str, list[str]] = {}
    for name, keys in carriers.items():
        for key in keys:
            on_book.setdefault(key, []).append(name)
    books = tuple(FakeBook(f"b{i}", days_ago(i), rating, tropes=tuple(on_book.get(f"b{i}", ()))) for i in range(count))
    return FakeReader(books, catalog_counts, catalog_books)


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("rating", [None, 4], ids=["unrated", "all_4"])
def test_the_whole_profile_lists_todays_order_with_single_book_tropes_last_cut_at_fifteen(seed, rating):
    """The same guarantee one level up, through `build_profile`: the cut at fifteen, the name
    filter and the size cap sit between the ranking and what the Analyst reads. The generated
    names are short, so the filter and the cap remove nothing here."""
    carriers, catalog_counts, count, catalog_books = _generated_history(seed)

    profile = ranking.build_profile(inputs(_reader_from(carriers, catalog_counts, count, catalog_books, rating)))

    expected = _todays_order_with_single_book_tropes_last(carriers, catalog_counts, count, catalog_books)
    assert profile["tropes"] == [
        {"trope": name, "books": len(carriers[name]), "liked": 0, "rated_low": 0} for name in expected[:15]
    ]


def test_the_generated_histories_do_include_exact_ties_and_more_than_fifteen_tropes():
    """Guards the guarantee tests against a vacuous pass on the tie-breaks and on the cut."""
    tied, long_lists = 0, 0
    for seed in range(40):
        carriers, catalog_counts, count, catalog_books = _generated_history(seed)
        ranked = ranking.rank_items(
            carriers,
            {f"b{i}": Book(DAY - timedelta(days=i)) for i in range(count)},
            3.0,
            population=count,
            catalog=Catalog(catalog_counts, catalog_books),
        )
        scores = [(item.books >= 2, item.score) for item in ranked]
        tied += len(scores) != len(set(scores))
        long_lists += len(ranked) > 15
    assert tied >= 20 and long_lists >= 10


def test_the_generated_histories_do_include_single_book_tropes_that_today_outrank_others():
    """Guards the guarantee test against a vacuous pass: today's order and the new one differ."""
    moved = 0
    for seed in range(40):
        carriers, catalog_counts, count, catalog_books = _generated_history(seed)
        user_counts = {name: len(on) for name, on in carriers.items()}
        today = _lift_ranked(user_counts, catalog_counts, count, catalog_books, limit=len(user_counts))
        moved += today != _todays_order_with_single_book_tropes_last(carriers, catalog_counts, count, catalog_books)
    assert moved >= 20


def test_one_bad_book_does_not_sink_a_trope_read_thirty_times():
    books = _books([1] + [None] * 29)
    carriers = {"Found Family": list(books)}
    (rated,) = ranking.rank_items(carriers, books, ranking.baseline(books), population=30)
    (unrated,) = ranking.rank_items(carriers, _books([None] * 30), 3.0, population=30)
    assert rated.score >= 0.95 * unrated.score
    assert rated.score < unrated.score
    assert (rated.books, rated.liked, rated.rated_low) == (30, 0, 1)


def test_a_rare_one_off_ranks_below_every_trope_on_two_or_more_books():
    books = _books([5] + [None] * 19)
    carriers = {"Heist": ["b0"], "Found Family": ["b1", "b2"], "Slow Burn": [f"b{i}" for i in range(3, 20)]}
    catalog = Catalog({"Heist": 0, "Found Family": 4000, "Slow Burn": 4500}, 5000)
    ranked = ranking.rank_items(carriers, books, ranking.baseline(books), population=20, catalog=catalog)
    assert [item.name for item in ranked][-1] == "Heist"
    assert ranked[-1].score > 100 * ranked[0].score  # by score alone it would lead


def test_ties_break_by_count_then_name():
    books = _books([None] * 12)
    keys = list(books)
    carriers = {
        "Beta": keys[0:4],
        "Alpha": keys[4:8],
        "Wide": keys[0:8],
        "Solo B": keys[8:9],
        "Solo A": keys[9:10],
    }
    # Equal lift for Alpha, Beta and Wide: (n / 12) / ((2n - 1 + 1) / 24) = 1 for each.
    catalog = Catalog({"Alpha": 7, "Beta": 7, "Wide": 15, "Solo A": 1, "Solo B": 1}, 23)
    ranked = ranking.rank_items(carriers, books, 3.0, population=12, catalog=catalog)
    assert [item.name for item in ranked] == ["Wide", "Alpha", "Beta", "Solo A", "Solo B"]
    assert ranked[0].score == ranked[1].score == ranked[2].score


def test_the_order_does_not_depend_on_the_order_the_links_arrive_in():
    carriers, catalog_counts, count, catalog_books = _generated_history(3)
    books = {
        f"b{i}": Book(DAY - timedelta(days=i), random.Random(i).choice([None, 1, 2, 3, 4, 5])) for i in range(count)
    }
    base = ranking.baseline(books)
    catalog = Catalog(catalog_counts, catalog_books)
    reversed_carriers = {name: list(reversed(on)) for name, on in reversed(carriers.items())}
    forward = ranking.rank_items(carriers, books, base, population=count, catalog=catalog)
    backward = ranking.rank_items(reversed_carriers, books, base, population=count, catalog=catalog)
    assert [(i.name, i.books, i.liked, i.rated_low) for i in forward] == [
        (i.name, i.books, i.liked, i.rated_low) for i in backward
    ]


def test_a_trope_the_catalog_lacks_divides_by_the_smoothed_count():
    books = _books([None, None])
    (item,) = ranking.rank_items({"New": ["b0", "b1"]}, books, 3.0, population=2, catalog=Catalog({}, 9))
    assert item.unusual == pytest.approx((2 / 2) / (1 / 10))


@pytest.mark.parametrize(
    ("population", "catalog"),
    [(0, Catalog({"X": 1}, 10)), (2, Catalog({}, 0))],
    ids=["no_books", "empty_catalog"],
)
def test_nothing_to_divide_by_gives_an_empty_list_not_an_error(population, catalog):
    assert ranking.rank_items({"X": ["b0"]}, _books([None, None]), 3.0, population=population, catalog=catalog) == []


def test_a_book_listed_twice_for_a_trope_counts_once_and_an_unknown_book_is_ignored():
    books = _books([5, None])
    (item,) = ranking.rank_items({"X": ["b0", "b0", "b1", "not-in-history"]}, books, 3.0, population=2)
    assert (item.books, item.liked) == (2, 1)
    assert ranking.rank_items({"Y": ["not-in-history"]}, books, 3.0, population=2) == []


def test_liked_and_rated_low_are_half_a_star_from_the_baseline():
    books = _books([5, 4, 3, 2, None])
    (at_35,) = ranking.rank_items({"X": list(books)}, books, 3.5, population=5)
    assert (at_35.liked, at_35.rated_low) == (2, 2)  # 4 is exactly half a star above, 3 half below
    (at_4,) = ranking.rank_items({"X": list(books)}, books, 4.0, population=5)
    assert (at_4.liked, at_4.rated_low) == (1, 2)  # Dana: 5 stars liked, 3 or fewer rated low


# --- liked and rated low at the ends of the scale ---------------------------------------------------------


def _counts(ratings: list[int | None], on: range) -> ranking.RankedItem:
    books = _books(ratings)
    (item,) = ranking.rank_items({"X": [f"b{i}" for i in on]}, books, ranking.baseline(books), population=len(books))
    return item


def test_one_low_rating_among_thirty_unrated_books_is_one_low_rating_and_costs_two_percent():
    """Review case A: 60 books, one rated 1 star, a trope on 30 of them with the 1-star among them."""
    rated = _counts([1] + [None] * 59, range(30))
    unrated = _counts([None] * 60, range(30))
    assert ranking.baseline(_books([1] + [None] * 59)) == pytest.approx(2.96)
    assert (rated.books, rated.liked, rated.rated_low) == (30, 0, 1)
    assert rated.score / unrated.score == pytest.approx((29 + 1 / 2.96) / 30)
    assert rated.score / unrated.score > 0.97


def test_a_5_above_the_baseline_is_liked_even_inside_the_half_star_band():
    """Review case B: forty-nine 5s and one 4 (baseline 4.98); a trope on the 4 and nineteen 5s."""
    item = _counts([4] + [5] * 49, range(20))
    assert ranking.baseline(_books([4] + [5] * 49)) == pytest.approx(4.98)
    assert (item.books, item.liked, item.rated_low) == (20, 19, 1)


def test_a_reader_whose_baseline_is_above_4_5_can_still_have_liked_books():
    """Review case C: forty 5s and ten 4s (baseline 4.8). No rating reaches 5.3, so with the
    half-star rule alone nothing could ever be liked while every 4 counted as rated low."""
    ratings = [5] * 40 + [4] * 10
    item = _counts(ratings, range(25, 45))  # fifteen 5s and five 4s
    assert ranking.baseline(_books(ratings)) == pytest.approx(4.8)
    assert (item.books, item.liked, item.rated_low) == (20, 15, 5)


def test_a_1_below_the_baseline_is_rated_low_even_inside_the_half_star_band():
    ratings = [1] * 40 + [2] * 10
    item = _counts(ratings, range(25, 45))  # fifteen 1s and five 2s
    assert ranking.baseline(_books(ratings)) == pytest.approx(1.2)
    assert (item.books, item.liked, item.rated_low) == (20, 5, 15)


def test_only_the_ends_of_the_scale_count_inside_the_band():
    # Baseline 3.75: a 4 is above it and a 3.5-or-lower would be below, but neither end of the scale.
    books = _books([4, 4, 4, 3])
    (item,) = ranking.rank_items({"X": list(books)}, books, ranking.baseline(books), population=4)
    assert ranking.baseline(books) == 3.75
    assert (item.liked, item.rated_low) == (0, 1)  # the 3 is three quarters of a star below


@pytest.mark.parametrize("rating", [1, 2, 3, 4, 5])
def test_a_reader_who_rates_everything_the_same_has_nothing_liked_and_nothing_rated_low(rating):
    """Their rating IS their baseline, so a 5 is not above it and a 1 is not below it."""
    item = _counts([rating] * 64, range(64))
    assert (item.books, item.liked, item.rated_low, item.rating) == (64, 0, 0, 1.0)


# --- genres -------------------------------------------------------------------------------------------------


def test_genres_count_each_book_once_most_read_first_then_by_name():
    counted = ranking.genre_counts(
        {
            "a": ["Mystery", "Mystery", "Fantasy"],
            "b": ["Mystery", " "],
            "c": ["Fantasy", "Romance"],
            "d": None,
            "e": ["Romance", None],
        }
    )
    assert counted == [("Fantasy", 2), ("Mystery", 2), ("Romance", 2)]
    assert ranking.genre_counts({"a": ["Mystery"], "b": ["Mystery"], "c": ["Fantasy"]}) == [
        ("Mystery", 2),
        ("Fantasy", 1),
    ]
    assert ranking.genre_counts({}) == []


# --- style ----------------------------------------------------------------------------------------------------


def _style_reader(tagged: list[tuple[int | None, dict[str, tuple[str, ...]]]], untagged: int = 0) -> FakeReader:
    books = [FakeBook(f"t{i}", days_ago(i), rating, style=style) for i, (rating, style) in enumerate(tagged)]
    books += [FakeBook(f"u{i}", days_ago(100 + i)) for i in range(untagged)]
    return FakeReader(tuple(books))


def _style(reader: FakeReader) -> dict:
    return ranking.build_profile(inputs(reader))["style"]


def test_an_untagged_book_adds_nothing_to_style():
    tagged = [(None, {"pacing": ("Measured",), "tone": ("Atmospheric",)})] * 5
    alone, with_untagged = _style(_style_reader(tagged)), _style(_style_reader(tagged, untagged=40))
    assert (
        alone
        == with_untagged
        == {
            "books_tagged": 5,
            "usual": {"pacing": "Measured"},
            "tags": [{"tag": "Atmospheric", "books": 5, "liked": 0, "rated_low": 0}],
        }
    )


def test_a_reader_with_no_tagged_book_has_an_empty_style():
    assert _style(_style_reader([], untagged=30)) == {"books_tagged": 0, "usual": {}, "tags": []}


def test_tagged_books_with_no_tag_on_five_of_them_give_an_empty_style():
    tagged = [(5, {"pacing": ("Measured",), "tone": ("Atmospheric",), "perspective": ("Single POV",)})] * 4
    assert _style(_style_reader(tagged, untagged=30)) == {"books_tagged": 4, "usual": {}, "tags": []}


@pytest.mark.parametrize(
    ("measured", "fast", "expected"),
    [
        (5, 4, {"pacing": "Measured"}),  # more than half, on five books
        (4, 3, {}),  # more than half, but on four books only
        (5, 6, {"pacing": "Fast-Paced"}),
        (6, 6, {}),  # exactly half each: neither is the reader's usual
        (5, 0, {"pacing": "Measured"}),
    ],
)
def test_a_scale_is_named_only_at_half_the_weight_and_five_books(measured, fast, expected):
    tagged = [(None, {"pacing": ("Measured",)})] * measured + [(None, {"pacing": ("Fast-Paced",)})] * fast
    assert _style(_style_reader(tagged))["usual"] == expected


def test_a_scale_split_three_ways_with_none_at_half_is_not_named():
    tagged = (
        [(None, {"pacing": ("Measured",)})] * 6
        + [(None, {"pacing": ("Fast-Paced",)})] * 5
        + [(None, {"pacing": ("Brisk",)})] * 5
    )
    assert _style(_style_reader(tagged))["usual"] == {}


def test_ratings_decide_a_scale_that_counts_alone_would_not():
    """Six fast books rated 1 and five measured ones rated 5: by count fast leads, by liking measured does."""
    tagged = [(1, {"pacing": ("Fast-Paced",)})] * 6 + [(5, {"pacing": ("Measured",)})] * 5
    assert _style(_style_reader(tagged))["usual"] == {"pacing": "Measured"}


def test_the_usual_tags_come_in_the_vocabularys_field_order():
    tagged = [(None, {"humor": ("Serious",), "world_building": ("Immersive",), "pacing": ("Brisk",)})] * 5
    assert list(_style(_style_reader(tagged))["usual"].items()) == [
        ("pacing", "Brisk"),
        ("humor", "Serious"),
        ("world_building", "Immersive"),
    ]


def test_another_style_tag_needs_five_books_and_carries_the_three_counts():
    tagged = (
        [(5, {"tone": ("Atmospheric", "Hopeful")})] * 4
        + [(None, {"tone": ("Atmospheric",)})] * 1
        + [(1, {"tone": ("Grim",)})] * 5
        + [(None, {})] * 2
    )
    style = _style(_style_reader(tagged))
    # 12 tagged books, baseline (4 x 5 + 5 x 1 + 3 x 3) / 12 = 34/12: the 5s are liked, the 1s rated low.
    assert style["books_tagged"] == 12
    assert style["tags"] == [
        {"tag": "Atmospheric", "books": 5, "liked": 4, "rated_low": 0},
        {"tag": "Grim", "books": 5, "liked": 0, "rated_low": 5},
    ]


def test_at_most_eight_other_style_tags_are_listed_and_only_from_the_fields_asked_for():
    names = [t.name for t in SEED_VOCABULARY.get(Entity.WORK, "tone").approved_tags][:10]
    tagged = [(None, {"tone": tuple(names), "humor_style": ("Dry",)})] * 5
    tags = _style(_style_reader(tagged))["tags"]
    assert [t["tag"] for t in tags] == sorted(names)[:8]


def test_the_test_fields_are_the_vocabularys_and_every_style_name_returned_is_an_approved_tag():
    fields = SEED_VOCABULARY.fields_for(Entity.WORK)
    assert tuple(f.name for f in fields if f.is_scale) == SCALE_FIELDS
    assert tuple(f.name for f in fields if f.cloud) == TAG_FIELDS
    approved = {name for f in fields for name in f.approved_names}
    style = ranking.build_profile(inputs(dana()))["style"]
    returned = set(style["usual"].values()) | {t["tag"] for t in style["tags"]}
    assert returned and returned <= approved
    assert all(SEED_VOCABULARY.get(Entity.WORK, name).tag(tag) is not None for name, tag in style["usual"].items())


# --- the whole profile ----------------------------------------------------------------------------------------


def test_a_reader_with_no_history_gets_empty_lists_and_a_thin_basis():
    assert ranking.build_profile(inputs(FakeReader(()))) == {
        "books_read": 0,
        "books_rated": 0,
        "basis": "thin",
        "tropes": [],
        "genres": [],
        "style": {"books_tagged": 0, "usual": {}, "tags": []},
    }


@pytest.mark.parametrize(
    ("books", "rated", "expected"),
    [(0, 0, "thin"), (14, 14, "thin"), (15, 4, "reads_only"), (15, 5, "ratings"), (400, 0, "reads_only")],
)
def test_the_basis_says_what_the_profile_rests_on(books, rated, expected):
    assert ranking.basis(books, rated) == expected


def test_a_reader_with_ten_books_is_thin_with_single_book_tropes_and_genres_filled():
    reader = FakeReader(
        tuple(
            FakeBook(
                f"b{i}", days_ago(i), 5 if i == 0 else None, tropes=(f"Trope {i}",), genres=("Mystery", f"G{i % 2}")
            )
            for i in range(10)
        ),
        catalog_counts={f"Trope {i}": 3 for i in range(10)},
        catalog_books=500,
    )
    profile = ranking.build_profile(inputs(reader))
    assert (profile["books_read"], profile["books_rated"], profile["basis"]) == (10, 1, "thin")
    assert len(profile["tropes"]) == 10 and all(t["books"] == 1 for t in profile["tropes"])
    # The one 5-star book is liked (baseline 3.2) and leads the single-book tropes.
    assert profile["tropes"][0] == {"trope": "Trope 0", "books": 1, "liked": 1, "rated_low": 0}
    assert profile["genres"] == [
        {"genre": "Mystery", "books": 10},
        {"genre": "G0", "books": 5},
        {"genre": "G1", "books": 5},
    ]
    assert profile["style"] == {"books_tagged": 0, "usual": {}, "tags": []}


def test_fewer_than_five_rated_books_still_count_and_the_basis_is_reads_only():
    books = [FakeBook(f"b{i}", days_ago(i), tropes=("Found Family",)) for i in range(18)]
    books += [
        FakeBook("loved-1", days_ago(20), 5, tropes=("Heist",)),
        FakeBook("loved-2", days_ago(21), 5, tropes=("Heist",)),
    ]
    reader = FakeReader(tuple(books), {"Found Family": 100, "Heist": 100}, 1000)
    profile = ranking.build_profile(inputs(reader))
    assert (profile["books_rated"], profile["basis"]) == (2, "reads_only")
    # Without the two ratings Found Family (18 books) would lead; with them Heist's score is
    # (2/20) x (5/3.2) against Found Family's (18/20) x 1, so the order holds but the counts show.
    assert profile["tropes"] == [
        {"trope": "Found Family", "books": 18, "liked": 0, "rated_low": 0},
        {"trope": "Heist", "books": 2, "liked": 2, "rated_low": 0},
    ]


def test_a_reader_who_rates_everything_1_or_2_has_the_2s_as_their_better_books():
    books = [FakeBook(f"one-{i}", days_ago(i), 1, tropes=("Grimdark",)) for i in range(10)]
    books += [FakeBook(f"two-{i}", days_ago(20 + i), 2, tropes=("Cozy",)) for i in range(10)]
    profile = ranking.build_profile(inputs(FakeReader(tuple(books), {"Grimdark": 9, "Cozy": 9}, 99)))
    assert profile["basis"] == "ratings"
    # Baseline 1.5: a 2 is half a star above it, a 1 half a star below.
    assert profile["tropes"] == [
        {"trope": "Cozy", "books": 10, "liked": 10, "rated_low": 0},
        {"trope": "Grimdark", "books": 10, "liked": 0, "rated_low": 10, "disliked": True},
    ]


def test_at_most_fifteen_tropes_and_six_genres_and_nothing_cut_by_rating():
    books = [
        FakeBook(
            f"b{i}",
            days_ago(i),
            1 if i < 4 else None,
            tropes=tuple(f"Trope {t:02d}" for t in range(20)),
            genres=tuple(f"Genre {g}" for g in range(9)),
        )
        for i in range(20)
    ]
    reader = FakeReader(tuple(books), {f"Trope {t:02d}": 50 + t for t in range(20)}, 1000)
    profile = ranking.build_profile(inputs(reader))
    assert [t["trope"] for t in profile["tropes"]] == [f"Trope {t:02d}" for t in range(15)]
    assert all((t["books"], t["rated_low"]) == (20, 4) for t in profile["tropes"])
    assert [g["genre"] for g in profile["genres"]] == [f"Genre {g}" for g in range(6)]


def test_a_trope_or_tag_on_a_book_missing_from_the_history_is_left_out():
    """The history and the links are read by separate statements: a book logged in between
    must not break the profile."""
    given = inputs(FakeReader((FakeBook("a", days_ago(0), 5, tropes=("Heist",)), FakeBook("b", days_ago(1)))))
    drifted = ProfileInputs(
        reads=given.reads,
        trope_links=[*given.trope_links, ("late", "Heist"), ("late", "Late Only")],
        catalog=Catalog({"Heist": 1, "Late Only": 1}, 10),
        genres_by_book={**given.genres_by_book, "late": ["Mystery"]},
        style_by_book={"late": {"pacing": ["Brisk"]}},
        scale_fields=given.scale_fields,
        tag_fields=given.tag_fields,
    )
    profile = ranking.build_profile(drifted)
    assert profile["books_read"] == 2
    assert profile["tropes"] == [{"trope": "Heist", "books": 1, "liked": 1, "rated_low": 0}]
    assert profile["genres"] == []
    assert profile["style"] == {"books_tagged": 0, "usual": {}, "tags": []}


# --- names and counts only, under the size cap ------------------------------------------------------------


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in [k, *_strings(v)]]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def test_the_profile_holds_one_trope_list_and_only_names_counts_and_marks():
    reader = dana()
    whole = ranking.build_profile(inputs(reader))
    assert [t["disliked"] for t in whole["tropes"] + whole["style"]["tags"] if "disliked" in t] == [True] * 2
    profile = without_marks(whole)
    assert list(profile) == ["books_read", "books_rated", "basis", "tropes", "genres", "style"]
    assert list(profile["style"]) == ["books_tagged", "usual", "tags"]
    assert all(list(t) == ["trope", "books", "liked", "rated_low"] for t in profile["tropes"])
    assert all(list(g) == ["genre", "books"] for g in profile["genres"])
    assert all(list(t) == ["tag", "books", "liked", "rated_low"] for t in profile["style"]["tags"])
    # Every string is a field name, a basis, or the name of a trope, genre or style tag: the
    # book keys (which stand in for titles here) and the finish dates are nowhere.
    text = json.dumps(profile)
    for book in reader.books:
        assert book.key not in text
        assert book.finished.isoformat() not in text
    names = {t for b in reader.books for t in b.tropes} | {g for b in reader.books for g in b.genres}
    names |= {tag for b in reader.books for tags in (b.style or {}).values() for tag in tags}
    fields = {"books_read", "books_rated", "basis", "tropes", "genres", "style", "books_tagged", "usual", "tags"}
    fields |= {"trope", "genre", "tag", "books", "liked", "rated_low", "ratings", *SCALE_FIELDS}
    assert set(_strings(profile)) <= names | fields


def test_a_scale_tag_too_long_to_be_real_is_not_named_and_cannot_empty_the_trope_list():
    long_tag = "P" * 5000
    reader = FakeReader(
        tuple(
            FakeBook(
                f"b{i}",
                days_ago(i),
                tropes=("Found Family",),
                genres=("Mystery",),
                style={"pacing": (long_tag,), "humor": ("Serious",), "tone": ("Atmospheric",)},
            )
            for i in range(20)
        ),
        {"Found Family": 30},
        1000,
    )
    profile = ranking.build_profile(inputs(reader))
    assert len(json.dumps(profile, ensure_ascii=False)) <= ranking.MAX_PROFILE_CHARS
    assert profile["tropes"] == [{"trope": "Found Family", "books": 20, "liked": 0, "rated_low": 0}]
    assert profile["genres"] == [{"genre": "Mystery", "books": 20}]
    assert profile["style"] == {
        "books_tagged": 20,
        "usual": {"humor": "Serious"},
        "tags": [{"tag": "Atmospheric", "books": 20, "liked": 0, "rated_low": 0}],
    }


def _heavy_reader(name_length: int) -> FakeReader:
    """1,000 books, forty tropes and many style tags, every name ``name_length`` characters long."""
    rng = random.Random(11)
    pad = "x" * name_length
    tropes = [f"Trope {t:02d} {pad}"[:name_length] for t in range(40)]
    genres = [f"Genre {g:02d} {pad}"[:name_length] for g in range(12)]
    tones = [t.name for t in SEED_VOCABULARY.get(Entity.WORK, "tone").approved_tags]
    books = tuple(
        FakeBook(
            f"b{i}",
            days_ago(i),
            rng.choice([None, None, 1, 2, 3, 4, 5]),
            tropes=tuple(rng.sample(tropes, k=6)),
            genres=tuple(rng.sample(genres, k=3)),
            style={"pacing": ("Measured",), "humor": ("Serious",), "tone": tuple(rng.sample(tones, k=3))},
        )
        for i in range(1000)
    )
    return FakeReader(books, dict.fromkeys(tropes, 400), 5000)


@pytest.mark.parametrize("name_length", [12, 40, 80, 600])
def test_a_reader_with_1000_books_stays_under_the_size_cap(name_length):
    profile = ranking.build_profile(inputs(_heavy_reader(name_length)))
    assert len(json.dumps(profile, ensure_ascii=False)) <= ranking.MAX_PROFILE_CHARS == 2400
    assert profile["books_read"] == 1000
    assert len(profile["tropes"]) <= 15 and len(profile["genres"]) <= 6 and len(profile["style"]["tags"]) <= 8


def test_a_profile_under_the_cap_is_returned_whole():
    profile = ranking.build_profile(inputs(_heavy_reader(12)))
    assert (len(profile["tropes"]), len(profile["genres"]), len(profile["style"]["tags"])) == (15, 6, 8)
    assert ranking.cap_size(DANA_PROFILE) == DANA_PROFILE


def test_the_cap_drops_entries_from_the_end_of_the_lists_and_keeps_their_order():
    whole = ranking.build_profile(inputs(_heavy_reader(12)))
    cut = ranking.cap_size(whole, max_chars=900)
    assert len(json.dumps(cut, ensure_ascii=False)) <= 900
    assert cut["tropes"] == whole["tropes"][: len(cut["tropes"])] and 0 < len(cut["tropes"]) < 15
    assert cut["genres"] == whole["genres"][: len(cut["genres"])]
    assert cut["style"]["tags"] == whole["style"]["tags"][: len(cut["style"]["tags"])]
    assert (cut["books_read"], cut["books_rated"], cut["basis"]) == (
        whole["books_read"],
        whole["books_rated"],
        whole["basis"],
    )
    # The argument is not changed.
    assert len(whole["tropes"]) == 15


def test_a_name_too_long_to_be_real_is_left_out_and_cannot_crowd_out_the_rest():
    longest_kept = "K" * ranking.MAX_NAME_CHARS
    reader = FakeReader(
        tuple(
            FakeBook(f"b{i}", days_ago(i), tropes=("T" * 5000, "Short", longest_kept), genres=("G" * 5000, "Mystery"))
            for i in range(20)
        ),
        {"T" * 5000: 30, "Short": 900, longest_kept: 950},
        1000,
    )
    profile = ranking.build_profile(inputs(reader))
    assert len(json.dumps(profile, ensure_ascii=False)) <= ranking.MAX_PROFILE_CHARS
    assert profile["tropes"] == [
        {"trope": "Short", "books": 20, "liked": 0, "rated_low": 0},
        {"trope": longest_kept, "books": 20, "liked": 0, "rated_low": 0},
    ]
    assert profile["genres"] == [{"genre": "Mystery", "books": 20}]
