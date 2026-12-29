"""The works merge where a title no longer says its series, because the links do (GH #300, ADR-129).

Until then a surviving work took the series label of its labelled copy, and two volumes were told apart by
their labels. Pure; the dry run and the apply against Postgres are in test/integration/test_retitle_db.py.
Made-up books."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import pytest

from agentic_librarian.etl import dedup_backfill as db_
from agentic_librarian.etl.dedup_backfill import WorkStats, applyable_works_merge_clusters, lookup_rule_pairs
from agentic_librarian.etl.series_link_merge import plan_from_places
from agentic_librarian.series.display import LinkRow
from agentic_librarian.series.names import OPERATOR, series_key
from agentic_librarian.series.service import LinkPlace

FIRST, SECOND = UUID(int=1), UUID(int=2)
MARROW, OTHER = UUID(int=900), UUID(int=901)
NAMES = {MARROW: "Marrow Coast", OTHER: "The Tidewrights"}
AUTHOR = "Mara Ellison"
BARE, VOLUME_ONE, VOLUME_TWO = "Hollow Tide", "Hollow Tide (Marrow Coast, #1)", "Hollow Tide (Marrow Coast, #2)"


def _place(position=None, end=None, *, source="hardcover") -> LinkPlace:
    return LinkPlace(
        None if position is None else Decimal(position), None if end is None else Decimal(end), end is not None, source
    )


def _row(work_id: UUID, series_id: UUID, place: LinkPlace) -> LinkRow:
    name = NAMES[series_id]
    return LinkRow(
        work_id, series_id, name, series_key(name), (), 5, place.position, place.position_end, place.is_compilation
    )


def _clusters(first: tuple[str, dict], second: tuple[str, dict], *, feed=(), tropes=(5, 0), keys=None):
    """The plan for two works, each (title, {series id: place}); the first is the survivor."""
    works = {FIRST: first, SECOND: second}
    stats = {
        work_id: WorkStats(
            work_id=work_id,
            title=title,
            justified_trope_links=links,
            deep_enriched_at=None,
            edition_count=0,
            series={series_id: (NAMES[series_id], place) for series_id, place in series.items()},
            series_keys=keys or {},
        )
        for (work_id, (title, series)), links in zip(works.items(), tropes, strict=True)
    }
    found = lookup_rule_pairs([(work_id, title, AUTHOR) for work_id, (title, _series) in works.items()])
    return db_.plan_works_merge_clusters(
        same_isbn_pairs=[],
        same_identity_pairs=[],
        detected_duplicate_pairs=[(FIRST, SECOND)] if feed else [],
        fuzzy_pairs=[],
        stats_by_work=stats,
        lookup_rule_pairs=found.applyable,
        lookup_conflicts=found.conflict_groups,
        lookup_other_label_pairs=found.other_label,
        lookup_matches=found.matches,
        feed_sources={frozenset((FIRST, SECOND)): list(feed)} if feed else {},
    )


# --- the survivor's title ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("links", "taken"),
    [
        pytest.param([(MARROW, _place(1))], None, id="the links say it"),
        pytest.param([], VOLUME_ONE, id="no link"),
        pytest.param([(MARROW, _place())], VOLUME_ONE, id="the place is not known"),
        pytest.param([(OTHER, _place(1))], VOLUME_ONE, id="another series"),
        pytest.param([(MARROW, _place(1, 3))], VOLUME_ONE, id="as a set"),
    ],
)
def test_a_survivor_takes_the_label_only_when_its_links_do_not_say_it(links, taken):
    (cluster,) = applyable_works_merge_clusters(_clusters((BARE, {}), (VOLUME_ONE, {})))
    rows = [_row(FIRST, series_id, place) for series_id, place in links]
    assert db_.survivor_title_plan(cluster, rows) == (BARE, taken)


def _after(monkeypatch, survivor: dict, loser: dict, *, tables=True, shown=(MARROW, OTHER)) -> list[LinkRow]:
    """`_links_after_merge` for one loser, the operations planned by the merge's own rule. `shown` are the
    series that are not ruled out."""
    held = {FIRST: survivor, SECOND: loser}
    monkeypatch.setattr(db_, "links_can_be_read", lambda _session: tables)
    monkeypatch.setattr(
        db_,
        "read_links",
        lambda _session, work_ids: {
            w: [_row(w, series_id, place) for series_id, place in held[w].items() if series_id in shown]
            for w in work_ids
        },
    )
    return db_._links_after_merge(object(), FIRST, [SECOND], plan_from_places(held, FIRST, [SECOND]))


def _places(rows: list[LinkRow]) -> dict[UUID, Decimal | None]:
    return {row.series_id: row.position for row in rows}


def test_the_losers_links_count_as_the_merge_leaves_them(monkeypatch):
    # Moved, replaced (the survivor's had no place) and dropped (the owner's "place unknown" is kept).
    assert _places(_after(monkeypatch, {}, {MARROW: _place(1)})) == {MARROW: 1}
    assert _places(_after(monkeypatch, {MARROW: _place()}, {MARROW: _place(1)})) == {MARROW: 1}
    owners = {MARROW: _place(source=OPERATOR)}
    assert _places(_after(monkeypatch, owners, {MARROW: _place(1)})) == {MARROW: None}
    assert _places(_after(monkeypatch, {OTHER: _place(4)}, {MARROW: _place(1)})) == {OTHER: 4, MARROW: 1}


def test_a_series_that_is_none_and_a_database_without_the_tables_say_nothing(monkeypatch):
    assert _after(monkeypatch, {}, {MARROW: _place(1)}, shown=()) == []
    assert _after(monkeypatch, {}, {MARROW: _place(1)}, tables=False) == []


# --- two volumes, one of them bare ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bare_links", "labelled", "labelled_links", "merged"),
    [
        pytest.param({MARROW: _place(1)}, VOLUME_TWO, {}, False, id="the label is another volume"),
        pytest.param({MARROW: _place(1)}, VOLUME_ONE, {}, True, id="the label is this volume"),
        pytest.param({MARROW: _place(1)}, VOLUME_TWO, {MARROW: _place(2)}, False, id="both links, two places"),
        pytest.param({MARROW: _place(1)}, VOLUME_TWO, {MARROW: _place(1)}, True, id="the label was outvoted"),
        pytest.param({MARROW: _place(1, 3)}, "Hollow Tide (Marrow Coast, #4-6)", {}, False, id="two sets"),
        pytest.param({OTHER: _place(1)}, VOLUME_TWO, {}, True, id="another series says nothing"),
        # A series the two share says nothing of another one the label names (Codex on PR #371).
        pytest.param(
            {MARROW: _place(1), OTHER: _place()},
            VOLUME_TWO,
            {OTHER: _place()},
            False,
            id="a shared series does not hide the label's",
        ),
        pytest.param({}, VOLUME_TWO, {}, True, id="nobody knows which volume the bare one is"),
    ],
)
@pytest.mark.parametrize("bare_first", [True, False])
def test_a_bare_work_is_not_merged_with_another_volume_of_its_series(
    bare_links, labelled, labelled_links, merged, bare_first
):
    pair = [(BARE, bare_links), (labelled, labelled_links)]
    clusters = _clusters(*(pair if bare_first else pair[::-1]))
    assert len(applyable_works_merge_clusters(clusters)) == (1 if merged else 0)
    assert len(clusters.conflict_blocked) == (0 if merged else 1)


def test_a_series_renamed_since_is_known_by_its_old_name(monkeypatch):
    """The owner named Marrow Coast "Tidewater"; the label still says Marrow Coast (Codex on PR #371)."""
    monkeypatch.setitem(NAMES, MARROW, "Tidewater")
    keys = {MARROW: ("tidewater", "marrow coast")}
    clusters = _clusters((BARE, {MARROW: _place(1)}), (VOLUME_TWO, {}), keys=keys)
    assert applyable_works_merge_clusters(clusters) == [] and len(clusters.conflict_blocked) == 1


def test_the_block_says_which_title_and_which_work():
    (blocked,) = _clusters((BARE, {MARROW: _place(1)}), (VOLUME_TWO, {})).conflict_blocked
    assert blocked.conflicts == [
        f"the series label of {SECOND} {VOLUME_TWO!r} names another volume than {FIRST} {BARE!r} is linked to"
    ]


def test_the_operators_word_on_the_pair_merges_it_as_it_does_for_two_labels():
    promoted = _clusters((BARE, {MARROW: _place(1)}), (VOLUME_TWO, {}), feed=["operator"])
    assert len(applyable_works_merge_clusters(promoted)) == 1
    redirected = _clusters((BARE, {MARROW: _place(1)}), (VOLUME_TWO, {}), feed=["deep_pass_redirect"])
    assert applyable_works_merge_clusters(redirected) == []
