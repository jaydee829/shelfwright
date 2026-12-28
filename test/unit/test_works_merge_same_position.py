"""GH #300 ("Slice (a): identity"): the works-merge plan lists works that sit at the same main
volume of one series, for the owner to judge. The class is report only: no merge comes of it
until `--promote-pair`. Pure; the round trip an operator runs is
test/integration/test_works_merge_same_position_db.py (CI)."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import pytest

from agentic_librarian.etl import dedup_backfill as db_
from agentic_librarian.etl.dedup_backfill import WorkStats, plan_works_merge_clusters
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
