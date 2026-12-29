"""The Analysis page's signature tropes (GH #257, ADR-132), as pure functions.

The page ranks a reader's tropes with the chat's reader-profile ranking (`ranking.rank_tropes`)
over the same rows (`reads.load_trope_inputs`), keeps those on at least 3 of the reader's books
or 5% of them, whichever is more, and gives each a size for the cloud by its place in the list.
Nothing here executes SQL: the loader is driven by a session that answers by statement, as in
`test_reader_profile_reads.py`; the endpoint runs for real in `test_analysis_api.py` (CI).
"""

from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID

import pytest

from agentic_librarian.api import analysis
from agentic_librarian.reader_profile import ranking, reads
from agentic_librarian.reader_profile.ranking import Catalog, ProfileInputs
from test.reader_profile_fakes import SCALE_FIELDS, TAG_FIELDS
from test.unit.test_reader_profile_reads import CATALOG_BOOKS, CATALOG_COUNTS, HISTORY, LINKS, _AnsweringSession

READER = UUID("00000000-0000-4000-8000-0000000000b7")
DAY = date(2026, 6, 1)


def _reads(n: int, ratings: dict[int, int] | None = None) -> list[tuple[str, date, int | None]]:
    """One read each of books b0..b(n-1), b0 finished most recently; unrated unless given."""
    ratings = ratings or {}
    return [(f"b{i}", DAY - timedelta(days=i), ratings.get(i)) for i in range(n)]


def _links(spec: dict[str, range | list[int]]) -> list[tuple[str, str]]:
    return [(f"b{i}", trope) for trope, on in spec.items() for i in on]


def _names(items) -> list[str]:
    return [item.name for item in items]


# --- the minimum ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("books_read", "minimum"),
    [(0, 3), (1, 3), (14, 3), (30, 3), (60, 3), (61, 4), (100, 5), (189, 10), (190, 10), (201, 11)],
)
def test_the_minimum_is_three_books_or_five_percent_whichever_is_more(books_read, minimum):
    assert ranking.signature_min_books(books_read) == minimum


def test_a_trope_on_two_books_is_out_for_a_thirty_book_reader_and_one_on_three_is_in():
    catalog = Catalog({"Rare Two": 1, "Common Three": 400}, 1000)
    minimum, items = ranking.signature_tropes(
        _reads(30), _links({"Rare Two": [0, 1], "Common Three": [2, 3, 4]}), catalog
    )
    assert minimum == 3
    # "Rare Two" is far more unusual (2/30 over 2/1001) than "Common Three", and still out.
    assert _names(items) == ["Common Three"]
    assert items[0].books == 3


def test_for_a_189_book_reader_a_trope_needs_ten_books():
    catalog = Catalog({"Nine": 9, "Ten": 10, "Thirty": 300}, 1000)
    minimum, items = ranking.signature_tropes(
        _reads(189), _links({"Nine": range(9), "Ten": range(10, 20), "Thirty": range(20, 50)}), catalog
    )
    assert minimum == 10
    assert _names(items) == ["Ten", "Thirty"]
    assert [item.books for item in items] == [10, 30]


def test_a_reread_counts_once_toward_the_minimum_and_the_books_read():
    # Three history rows for b0 and one for b1: two books. The trope is on two of them.
    history = [*_reads(20), ("b0", DAY - timedelta(days=400), 4), ("b0", DAY - timedelta(days=800), 5)]
    catalog = Catalog({"Twice Read": 5, "Three Books": 5}, 1000)
    minimum, items = ranking.signature_tropes(
        history, _links({"Twice Read": [0, 1], "Three Books": [2, 3, 4]}), catalog
    )
    assert minimum == 3
    assert _names(items) == ["Three Books"]


def test_a_reread_does_not_lift_the_minimum():
    # 60 books read 61 times: 5% of the books is 3, of the rows it would be 4.
    history = [*_reads(60), ("b0", DAY - timedelta(days=900), None)]
    minimum, items = ranking.signature_tropes(history, _links({"On Three": [1, 2, 3]}), Catalog({"On Three": 3}, 99))
    assert minimum == 3
    assert _names(items) == ["On Three"]


def test_a_reader_with_no_books_gets_an_empty_list_and_the_floor():
    assert ranking.signature_tropes([], [], Catalog({}, 0)) == (3, [])


def test_a_reader_whose_tropes_are_all_below_the_minimum_gets_an_empty_list():
    minimum, items = ranking.signature_tropes(_reads(8), _links({"A": [0, 1], "B": [2]}), Catalog({"A": 1, "B": 1}, 50))
    assert (minimum, items) == (3, [])


def test_at_most_ten_are_kept():
    spec = {f"Trope {k:02d}": range(k, k + 3) for k in range(14)}
    _, items = ranking.signature_tropes(_reads(40), _links(spec), Catalog(dict.fromkeys(spec, 3), 500))
    assert len(items) == 10


# --- the order: the chat's ranking -----------------------------------------------------------------------


def test_distinctive_beats_frequent():
    # "Found Family" is on 12 of 20 books but on a third of the catalog; "Heist" on 4 of 20 and
    # on 1% of it. By count the page used to lead with Found Family.
    catalog = Catalog({"Found Family": 333, "Heist": 9}, 999)
    _, items = ranking.signature_tropes(
        _reads(20), _links({"Found Family": range(12), "Heist": range(12, 16)}), catalog
    )
    assert _names(items) == ["Heist", "Found Family"]


def test_ratings_move_a_trope_as_they_do_for_the_chat():
    # Equally common for the reader and in the catalog; the reader rated one's books 5 and the
    # other's 1, against a baseline of 3.
    ratings = {0: 1, 1: 1, 2: 1, 3: 5, 4: 5, 5: 5}
    catalog = Catalog({"Rated Low": 10, "Liked": 10}, 500)
    _, items = ranking.signature_tropes(
        _reads(20, ratings), _links({"Rated Low": [0, 1, 2], "Liked": [3, 4, 5]}), catalog
    )
    assert _names(items) == ["Liked", "Rated Low"]


def test_ties_break_by_books_then_name_whatever_order_the_links_arrive_in():
    catalog = Catalog({"Beta": 5, "Alpha": 5, "Gamma": 5}, 500)
    spec = {"Gamma": [0, 1, 2], "Beta": [3, 4, 5], "Alpha": [6, 7, 8]}
    links = _links(spec)
    _, forward = ranking.signature_tropes(_reads(30), links, catalog)
    _, backward = ranking.signature_tropes(_reads(30), list(reversed(links)), catalog)
    assert _names(forward) == _names(backward) == ["Alpha", "Beta", "Gamma"]


def test_the_page_ranks_with_the_function_the_chat_profile_ranks_with():
    """Both lists come from `rank_tropes` on the same rows: the page's is the profile's, cut at
    the page's minimum and at ten. Fork either ranking and this fails."""
    ratings = {i: (5 if i % 3 == 0 else 2 if i % 3 == 1 else None) for i in range(24)}
    spec = {
        "Spy Infiltration": [0, 3, 6, 9],
        "Cat and Mouse": [1, 4, 7, 10, 13],
        "Found Family": list(range(0, 24, 2)),
        "Badass Normal": [2, 5, 8],
        "Rogue Agent": [11, 12],
        "One Off": [14],
        "Heist": [15, 16, 17, 18],
    }
    catalog = Catalog({"Spy Infiltration": 6, "Cat and Mouse": 20, "Found Family": 340, "Badass Normal": 3,
                       "Rogue Agent": 2, "One Off": 1, "Heist": 40}, 1000)  # fmt: skip
    history = [*_reads(24, ratings), ("b3", DAY - timedelta(days=700), 1)]
    links = _links(spec)

    profile = ranking.build_profile(ProfileInputs(history, links, catalog, {}, {}, SCALE_FIELDS, TAG_FIELDS))
    minimum, items = ranking.signature_tropes(history, links, catalog)

    assert minimum == 3
    from_profile = [(e["trope"], e["books"]) for e in profile["tropes"] if e["books"] >= minimum]
    assert [(item.name, item.books) for item in items] == from_profile
    # The ratings did decide something: by how unusual alone, Badass Normal would lead.
    assert len(items) == 5
    by_unusual = sorted(items, key=lambda item: -item.unusual)
    assert _names(items) != _names(by_unusual)


def test_the_profile_and_the_page_both_call_rank_tropes(monkeypatch):
    calls: list[str] = []
    real = ranking.rank_tropes

    def spy(*args, **kwargs):
        calls.append("rank_tropes")
        return real(*args, **kwargs)

    monkeypatch.setattr(ranking, "rank_tropes", spy)
    history, links, catalog = _reads(5), _links({"X": [0, 1, 2]}), Catalog({"X": 3}, 30)
    ranking.build_profile(ProfileInputs(history, links, catalog, {}, {}, SCALE_FIELDS, TAG_FIELDS))
    ranking.signature_tropes(history, links, catalog)
    assert calls == ["rank_tropes", "rank_tropes"]


# --- the page's loader is the chat's -----------------------------------------------------------------


def test_the_page_and_the_chat_load_their_trope_rows_with_one_loader(monkeypatch):
    loaded: list[tuple[object, UUID]] = []
    real = reads.load_trope_inputs

    def spy(session, user_id):
        loaded.append((session, user_id))
        return real(session, user_id)

    monkeypatch.setattr(reads, "load_trope_inputs", spy)
    monkeypatch.setattr(reads.style_reads, "work_style_tags", lambda *a: {})
    answers = {
        HISTORY: [(1, DAY, 5), (2, DAY, None), (3, DAY, None)],
        LINKS: [(1, "Heist"), (2, "Heist"), (3, "Heist")],
        CATALOG_COUNTS: [("Heist", 4)],
        CATALOG_BOOKS: [(99,)],
        "works.id, works.genres": [],
    }
    chat_session, page_session = _AnsweringSession(answers), _AnsweringSession(answers)

    reads.load_inputs(chat_session, READER)
    analysis.signature_tropes(page_session, READER)

    assert loaded == [(chat_session, READER), (page_session, READER)]
    assert chat_session.asked[:4] == page_session.asked == [HISTORY, LINKS, CATALOG_COUNTS, CATALOG_BOOKS]


def test_the_trope_loader_reads_the_justified_links_and_the_two_catalog_counts():
    session = _AnsweringSession(
        {
            HISTORY: [(1, DAY, 5), (1, DAY - timedelta(days=9), 2), (2, DAY, None)],
            LINKS: [(1, "Heist"), (2, "Found Family")],
            CATALOG_COUNTS: [("Heist", 4), ("Found Family", 30)],
            CATALOG_BOOKS: [(99,)],
        }
    )
    history, links, catalog = reads.load_trope_inputs(session, READER)
    assert history == [(1, DAY, 5), (1, DAY - timedelta(days=9), 2), (2, DAY, None)]
    assert links == [(1, "Heist"), (2, "Found Family")]
    assert catalog == Catalog({"Heist": 4, "Found Family": 30}, 99)
    assert session.asked == [HISTORY, LINKS, CATALOG_COUNTS, CATALOG_BOOKS]


def test_the_trope_loader_costs_one_statement_for_a_reader_with_no_books_and_two_with_no_tropes():
    empty = _AnsweringSession({HISTORY: []})
    assert reads.load_trope_inputs(empty, READER) == ([], [], Catalog({}, 0))
    assert empty.asked == [HISTORY]
    untroped = _AnsweringSession({HISTORY: [(1, DAY, None)], LINKS: []})
    assert reads.load_trope_inputs(untroped, READER) == ([(1, DAY, None)], [], Catalog({}, 0))
    assert untroped.asked == [HISTORY, LINKS]


# --- what the page returns ---------------------------------------------------------------------------


def test_the_page_returns_name_books_and_a_size_for_each_trope(monkeypatch):
    spec = {f"Trope {k:02d}": range(k, k + 3 + (k == 0)) for k in range(12)}
    catalog = Catalog({name: 3 + k for k, name in enumerate(spec)}, 500)
    given = (_reads(40), _links(spec), catalog)
    monkeypatch.setattr(reads, "load_trope_inputs", lambda session, user_id: given)

    minimum, rows = analysis.signature_tropes(object(), READER)

    _, items = ranking.signature_tropes(*given)
    assert minimum == 3
    assert [set(row) for row in rows] == [{"name", "count", "weight"}] * 10
    assert [(row["name"], row["count"]) for row in rows] == [(item.name, item.books) for item in items]
    assert rows[0] == {"name": "Trope 00", "count": 4, "weight": 1.0}
    weights = [row["weight"] for row in rows]
    assert weights == sorted(weights, reverse=True)
    assert weights[-1] == analysis.CLOUD_WEIGHT_FLOOR


def test_the_page_returns_nothing_for_a_reader_with_no_books(monkeypatch):
    monkeypatch.setattr(reads, "load_trope_inputs", lambda session, user_id: ([], [], Catalog({}, 0)))
    assert analysis.signature_tropes(object(), READER) == (3, [])


# --- the size rule ---------------------------------------------------------------------------------------


def test_sizes_step_down_by_place_from_one_to_the_floor_at_tenth():
    weights = analysis.cloud_weights([float(10 - k) for k in range(10)])
    assert weights[0] == 1.0
    assert weights[-1] == analysis.CLOUD_WEIGHT_FLOOR == 0.25
    steps = [a - b for a, b in zip(weights, weights[1:], strict=False)]
    # Rounded to three places, so a step is 0.083 or 0.084.
    assert steps == pytest.approx([0.75 / 9] * 9, abs=1e-3)


def test_sizes_do_not_follow_the_score_spread():
    # A leader eleven times the tenth gets the same sizes as one a tenth above it.
    spread = [11.0, 3.0, 2.9, 2.5, 2.0, 1.8, 1.6, 1.4, 1.2, 1.0]
    close = [1.5, 1.45, 1.4, 1.35, 1.3, 1.25, 1.2, 1.15, 1.1, 1.0]
    assert analysis.cloud_weights(spread) == analysis.cloud_weights(close)


def test_tied_scores_share_a_size_and_the_next_takes_its_own_place():
    weights = analysis.cloud_weights([3.0, 2.0, 2.0, 1.0])
    step = 0.75 / 9
    assert weights == [1.0, round(1 - step, 3), round(1 - step, 3), round(1 - 3 * step, 3)]


def test_a_short_list_keeps_the_steps_of_a_full_one():
    # Three words are not stretched from 1 to the floor: a reader with three signature tropes
    # does not see the third shrunk as if it were tenth.
    assert analysis.cloud_weights([3.0, 2.0, 1.0]) == analysis.cloud_weights([3.0, 2.0, 1.0, 0.5])[:3]
    assert analysis.cloud_weights([]) == []
