"""GH #300 ("Slice (a): identity"): the works-merge plan lists works that sit at the same main
volume of one series, for the owner to judge. The class is report only: no merge comes of it
until `--promote-pair`. Pure; the round trip an operator runs is in
test/integration/test_works_merge_series_db.py (CI)."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import pytest

from agentic_librarian.etl import dedup_backfill as db_
from agentic_librarian.etl.dedup_backfill import WorkStats, plan_works_merge_clusters
from agentic_librarian.series import service
from agentic_librarian.series.names import HARDCOVER, OPEN_LIBRARY, TITLE_LABEL
from agentic_librarian.series.service import LinkPlace

CLASS = "works_same_series_position"
RIVERS, PUBLICATION, LEGACY = UUID(int=900), UUID(int=901), UUID(int=902)
A, B, C = UUID(int=1), UUID(int=2), UUID(int=3)
AARONOVITCH = "Ben Aaronovitch"


def place(position=None, end=None, compilation=False, *, source=HARDCOVER, agreed_with=None) -> LinkPlace:
    return LinkPlace(
        None if position is None else Decimal(str(position)),
        None if end is None else Decimal(str(end)),
        compilation,
        source,
        agreed_with,
    )


def stats(work_id: UUID, title: str, series: dict[UUID, LinkPlace], *, year: int | None = 2011) -> WorkStats:
    names = {RIVERS: "Rivers of London", PUBLICATION: "Publication Order", LEGACY: "Legacy"}
    return WorkStats(
        work_id=work_id,
        title=title,
        justified_trope_links=0,
        deep_enriched_at=None,
        edition_count=1,
        original_publication_year=year,
        series={series_id: (names[series_id], link) for series_id, link in series.items()},
    )


def pairs(works: list[WorkStats], authors: dict[UUID, tuple[str, ...]] | None = None) -> dict[frozenset, str]:
    authors = authors or {}
    credits = [(w.work_id, w.title, name) for w in works for name in authors.get(w.work_id, (AARONOVITCH,))]
    return db_.same_position_pairs(credits, {w.work_id: w for w in works})


def clusters(works: list[WorkStats], **detected) -> db_.WorksMergeClusters:
    found = pairs(works)
    return plan_works_merge_clusters(
        same_isbn_pairs=detected.pop("same_isbn", []),
        same_identity_pairs=[],
        detected_duplicate_pairs=detected.pop("promoted", []),
        fuzzy_pairs=detected.pop("fuzzy", []),
        same_position_pairs=[tuple(pair) for pair in found],
        pair_details={CLASS: found},
        feed_sources=detected.pop("feed_sources", {}),
        stats_by_work={w.work_id: w for w in works},
    )


TWO_TITLES = [
    stats(A, "Midnight Riot", {RIVERS: place(1)}),
    stats(B, "Rivers of London", {RIVERS: place(1)}),
]


# --- the same main volume, and apart in no series they share ------------------------------------------


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        (place(1), True),
        (place("41.00"), True),
        (place(0), False),  # a prequel
        (place(0.5), False),  # two different novellas are often both at one half position
        (place(1.5), False),
        (place(), False),  # in the series, place unknown
        (place(1, 3, True), False),  # an omnibus sits at the position of its first book
        (place(1, None, True), False),  # a compilation whose range the source did not give
        (place(1, 2), False),
    ],
)
def test_a_main_volume_is_one_book_at_a_whole_position_from_one(link, expected):
    assert db_._main_volume(link) is expected


def test_the_same_main_volume_of_one_series_is_one_place():
    assert db_._same_main_volumes({RIVERS: place(8)}, {RIVERS: place("8.00", source=TITLE_LABEL)}) == [RIVERS]


def test_every_series_in_which_they_share_a_volume_is_named_in_one_order():
    first = {RIVERS: place(8), PUBLICATION: place(1)}

    assert db_._same_main_volumes(first, dict(reversed(first.items()))) == [RIVERS, PUBLICATION]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param({RIVERS: place(8)}, {PUBLICATION: place(8)}, id="the same number of two series"),
        pytest.param({RIVERS: place(8)}, {RIVERS: place(15)}, id="two volumes"),
        pytest.param({RIVERS: place(1.5)}, {RIVERS: place(1.5)}, id="two novellas at one half position"),
        pytest.param({RIVERS: place(1, 3, True)}, {RIVERS: place(1, 3, True)}, id="two omnibuses"),
        pytest.param({RIVERS: place(1)}, {RIVERS: place(1, 3, True)}, id="a book and the omnibus that opens on it"),
        pytest.param({RIVERS: place(8)}, {RIVERS: place()}, id="one place is not known"),
        pytest.param({RIVERS: place(8)}, {}, id="one is in no series"),
        # Hardcover: Ender's Game and Earth Unaware are both "The Enderverse" #1, and #1 and #13 of
        # its publication order.
        pytest.param(
            {RIVERS: place(1), LEGACY: place(1)}, {RIVERS: place(1), LEGACY: place(13)}, id="apart in another series"
        ),
        pytest.param(
            {RIVERS: place(1), LEGACY: place()},
            {RIVERS: place(1), LEGACY: place(None, None, True)},
            id="a compilation beside a single volume elsewhere",
        ),
    ],
)  # fmt: skip
def test_anything_else_is_not_one_place(first, second):
    assert db_._same_main_volumes(first, second) == []
    assert db_._same_main_volumes(second, first) == []


def test_a_series_only_one_of_them_is_in_says_nothing_against_them():
    assert db_._same_main_volumes({RIVERS: place(8), PUBLICATION: place(1)}, {RIVERS: place(8)}) == [RIVERS]


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("The Way of Kings, Part 1", True),
        ("The Way of Kings Part Two", True),
        ("The Way of Kings, Pt. II", True),
        ("The Eye of the World, Part 1 of 2: From The Two Rivers", True),
        ("The Way of Kings (3 of 5)", True),
        ("The Way of Kings", False),
        ("Part of Your World", False),
        ("The Name of the Wind, Book 1", False),
        ("Catch-22", False),
    ],
)
def test_a_title_that_says_it_is_a_part_of_a_book(title, expected):
    assert db_._names_a_part(title) is expected


# --- which works are a pair -----------------------------------------------------------------------


def test_one_book_under_two_titles_is_a_pair_and_the_line_says_what_was_compared():
    assert pairs(TWO_TITLES) == {
        frozenset((A, B)): "both #1 of 'Rivers of London' [hardcover / hardcover]; author 'Ben Aaronovitch'"
    }


def test_the_line_says_where_each_link_came_from():
    """A label and Hardcover may number one series differently (the design's first risk): who
    placed each work is what the owner needs to see to judge the pair."""
    works = [
        stats(A, "Midnight Riot", {RIVERS: place(1, source=TITLE_LABEL)}),
        stats(B, "Rivers of London", {RIVERS: place(1, source=TITLE_LABEL, agreed_with=OPEN_LIBRARY)}),
    ]

    (detail,) = pairs(works).values()

    assert detail == (
        "both #1 of 'Rivers of London' [title_label / title_label, agreed with open_library]; author 'Ben Aaronovitch'"
    )


def test_the_line_names_the_works_links_in_the_order_of_their_ids_whatever_order_they_arrive_in():
    works = [
        stats(A, "Midnight Riot", {RIVERS: place(1, source=TITLE_LABEL)}),
        stats(B, "Rivers of London", {RIVERS: place(1)}),
    ]

    assert pairs(works) == pairs(works[::-1])
    assert "[title_label / hardcover]" in pairs(works)[frozenset((A, B))]


def test_an_author_spelled_two_ways_is_one_author():
    """The catalog lookup's own fold (PR #295), as everywhere the tool compares credits."""
    assert list(pairs(TWO_TITLES, {A: ("C.G. Drews",), B: ("CG Drews", "Somebody Else")}).values()) == [
        "both #1 of 'Rivers of London' [hardcover / hardcover]; author 'C.G. Drews' / 'CG Drews'"
    ]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param({RIVERS: place(1.5)}, {RIVERS: place(1.5)}, id="novellas at a half position"),
        pytest.param({RIVERS: place(1, 3, True)}, {RIVERS: place(1)}, id="an omnibus at its first book's position"),
        pytest.param({RIVERS: place(1, None, True)}, {RIVERS: place(1, None, True)}, id="two compilations"),
        pytest.param({RIVERS: place(8)}, {PUBLICATION: place(8)}, id="a series and its sub-series: another row"),
        pytest.param(
            {RIVERS: place(1), PUBLICATION: place(1)},
            {RIVERS: place(1), PUBLICATION: place(13)},
            id="apart in another series they share",
        ),
        pytest.param({RIVERS: place()}, {RIVERS: place()}, id="neither place is known"),
    ],
)
def test_the_designs_risks_that_never_make_a_pair(first, second):
    assert pairs([stats(A, "One", first), stats(B, "Another", second)]) == {}


def test_ruling_out_the_row_that_kept_two_books_apart_lists_them():
    """Production, 2026-12-28: "Ender's Game" and "Earth Unaware" are both #1 of one row. The row that
    has them at #1 and #13 was changed by the owner's rulings, and its links are the only evidence.
    The pair is listed, and it is wrong: the place alone is why nothing here is ever merged."""
    game, unaware = {RIVERS: place(1)}, {RIVERS: place(1)}
    kept_apart = [
        stats(A, "Earth Unaware", {**unaware, PUBLICATION: place(13)}),
        stats(B, "Ender's Game", {**game, PUBLICATION: place(1)}),
    ]

    assert pairs(kept_apart) == {}
    listed = clusters([stats(A, "Earth Unaware", unaware), stats(B, "Ender's Game", game)])
    assert [c.titles for c in listed.same_series_position] == [["Earth Unaware", "Ender's Game"]]
    assert db_.applyable_works_merge_clusters(listed) == []


def test_a_work_has_one_place_in_a_series_row():
    """The comparison reads one link per work and row. That is the table's key, not a choice made
    here: were two places possible, one of them would have to count as "apart"."""
    assert [column.name for column in service.WORK_SERIES.primary_key] == ["work_id", "series_id"]


def test_two_authors_series_of_one_name_are_not_a_pair():
    """Two authors' "Legacy" are two rows (R6). And should they ever share a row, the works
    must still share an author."""
    works = [stats(A, "One", {LEGACY: place(1)}), stats(B, "Another", {LEGACY: place(1)})]

    assert pairs(works, {A: ("Mara Ellison",), B: ("Tomas Reyes",)}) == {}


def test_a_blank_credit_or_a_work_with_no_stats_yet_pairs_nothing():
    works = {w.work_id: w for w in TWO_TITLES}

    assert db_.same_position_pairs([(A, "Midnight Riot", " "), (B, "Rivers of London", None)], works) == {}
    # A work added after the works were read: the next plan sees it.
    assert db_.same_position_pairs([(A, "Midnight Riot", AARONOVITCH), (C, "New", AARONOVITCH)], works) == {}


# --- how the plan lists them ------------------------------------------------------------------------


def test_the_pair_is_listed_and_never_applied():
    plan = clusters(TWO_TITLES)

    (listed,) = plan.same_series_position
    assert (listed.class_name, listed.work_ids, listed.titles) == (CLASS, [A, B], ["Midnight Riot", "Rivers of London"])
    assert listed.reasons == [
        f"{A} + {B}: {CLASS} (both #1 of 'Rivers of London' [hardcover / hardcover]; author 'Ben Aaronovitch')"
    ]
    assert listed.notes == []
    assert plan.summary()[CLASS] == 1
    assert db_.applyable_works_merge_clusters(plan) == []
    assert {key: count for key, count in plan.summary().items() if count} == {CLASS: 1}


def test_the_report_shows_the_section_as_never_applied_and_the_plan_holds_no_token_for_it():
    plan = clusters(TWO_TITLES)

    text = db_.render_works_merge_apply_report(plan, [])

    human, _, tokens = text.partition(db_.PLAN_TOKENS_START)
    assert f"=== {CLASS} (1){db_.NEVER_APPLIED_SUFFIX} ===" in human.splitlines()
    assert f"    why: {plan.same_series_position[0].reasons[0]}" in human.splitlines()
    assert str(A) not in tokens and str(B) not in tokens
    assert db_.parse_works_merge_report(text) == set()


def test_a_promoted_pair_is_merged_and_no_longer_listed():
    """The way from the list to a merge: `--promote-pair`, then the normal dry run."""
    plan = clusters(TWO_TITLES, promoted=[(A, B)], feed_sources={frozenset((A, B)): ["operator"]})

    assert [c.work_ids for c in db_.applyable_works_merge_clusters(plan)] == [[A, B]]
    assert plan.same_series_position == []
    assert plan.conflict_blocked == []


def test_a_same_position_pair_never_joins_a_third_work_to_a_merge():
    """A report-only edge cannot grow an applyable cluster (the 2026-07-15 rule)."""
    works = [*TWO_TITLES, stats(C, "Midnight Riot", {})]

    plan = clusters(works, same_isbn=[(A, C)])

    assert [c.work_ids for c in db_.applyable_works_merge_clusters(plan)] == [[A, C]]
    assert [c.work_ids for c in plan.same_series_position] == [[A, B]]


def test_the_other_classes_list_what_they_listed_before():
    """The class is added beside the others: a pair it finds stays in the list it was in."""
    works = [
        stats(A, "The Tide Glass", {RIVERS: place(1)}),
        stats(B, "Tide Glass Rising", {RIVERS: place(1)}),
    ]

    with_class = clusters(works, fuzzy=[(A, B)])

    without = plan_works_merge_clusters(
        same_isbn_pairs=[],
        same_identity_pairs=[],
        detected_duplicate_pairs=[],
        fuzzy_pairs=[(A, B)],
        stats_by_work={w.work_id: w for w in works},
    )
    assert with_class.fuzzy_report_only == without.fuzzy_report_only != []
    assert [c.work_ids for c in with_class.same_series_position] == [[A, B]]
    before = {title: getattr(without, attribute) for title, attribute, _ in db_.WORKS_MERGE_SECTIONS if title != CLASS}
    after = {
        title: getattr(with_class, attribute) for title, attribute, _ in db_.WORKS_MERGE_SECTIONS if title != CLASS
    }
    assert after == before


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("The Way of Kings, Part 1", "The Way of Kings, Part 2"),
        ("The Way of Kings", "The Way of Kings, Part One"),
    ],
)
def test_a_book_split_in_two_is_listed_with_a_note(first, second):
    """One long novel sold as two parts in one market, both filed at its number. Only a person
    can judge it, and the note says what to look for."""
    works = [stats(A, first, {RIVERS: place(1)}), stats(B, second, {RIVERS: place(1)})]

    (listed,) = clusters(works).same_series_position

    assert len(listed.notes) == 1
    assert "names a part of a book" in listed.notes[0]


def test_two_first_publication_years_are_noted():
    works = [
        stats(A, "Midnight Riot", {RIVERS: place(1)}, year=2011),
        stats(B, "Rivers of London", {RIVERS: place(1)}, year=1998),
    ]

    (listed,) = clusters(works).same_series_position

    assert len(listed.notes) == 1
    assert "disagree on the first-publication year (1998, 2011)" in listed.notes[0]
