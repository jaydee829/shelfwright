"""GH #300: what the works-merge tool does with series links, without a database.

`work_series.work_id` references `works` with no ON DELETE action, so a merge must move or
drop a losing work's links before it deletes the work, and series data is a safety check on
every merge: two works at different positions of one series are two books and are never
merged. The rule is pure and tested here; the dry-run and apply round trip against Postgres is
test/integration/test_works_merge_series_db.py (CI)."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from agentic_librarian.etl import dedup_backfill as db_
from agentic_librarian.etl import series_link_merge
from agentic_librarian.etl.dedup_backfill import (
    PLAN_TOKENS_END,
    PLAN_TOKENS_START,
    WorkMergeComposition,
    WorksMergeCluster,
    WorksMergeClusters,
    WorkStats,
    parse_works_merge_report,
    plan_works_merge_clusters,
    render_works_merge_apply_report,
    works_merge_delta,
    works_merge_tokens,
)
from agentic_librarian.etl.series_link_merge import CONFLICT, DROP, MOVE, REPLACE, SeriesLinkOp
from agentic_librarian.series.service import LinkPlace

SERIES, OTHER = UUID(int=900), UUID(int=901)


def place(position=None, end=None, compilation=False) -> LinkPlace:
    return LinkPlace(
        None if position is None else Decimal(str(position)),
        None if end is None else Decimal(str(end)),
        compilation,
    )


# --- one loser's link against the survivor's ------------------------------------------------------


@pytest.mark.parametrize(
    ("survivor", "loser", "expected"),
    [
        (None, place(1), MOVE),  # a series the survivor is not in: the link goes to it
        (None, place(), MOVE),
        (place(1), place(1), DROP),  # the same series at the same position
        (place("1.00"), place(1), DROP),
        (place(1, 3, True), place(1, 3, True), DROP),
        (place(), place(), DROP),
        (place(2), place(), DROP),  # the loser says nothing the survivor does not
        (place(), place(2), REPLACE),  # the loser knows the position: its link is the one kept
        (place(1), place(2), CONFLICT),  # two volumes are two books
        (place(1), place(1.5), CONFLICT),
        (place(1), place(1, 3, True), CONFLICT),  # book 1 and the omnibus 1-3
        (place(1), place(1, None, True), CONFLICT),  # book 1 and a compilation that starts there
    ],
)
def test_merge_operation(survivor, loser, expected):
    assert series_link_merge.merge_operation(survivor, loser) == expected


def test_the_token_carries_the_operation_so_a_flip_is_a_new_token():
    loser, survivor = UUID(int=2), UUID(int=1)
    tokens = {
        operation: SeriesLinkOp(operation, loser, survivor, SERIES, "#1").token for operation in (MOVE, DROP, REPLACE)
    }

    assert tokens == {
        MOVE: f"move_series_link:{(loser, survivor, SERIES)}",
        DROP: f"drop_series_link:{(loser, survivor, SERIES)}",
        REPLACE: f"replace_series_link:{(loser, survivor, SERIES)}",
    }
    assert len(set(tokens.values())) == 3


def test_an_operation_says_in_words_what_happens_to_the_link():
    loser, survivor = UUID(int=2), UUID(int=1)

    assert SeriesLinkOp(MOVE, loser, survivor, SERIES, "#2", "Cradle").describe() == (
        f"series link of work {loser} to 'Cradle' ({SERIES}) at #2: move to {survivor}"
    )
    assert SeriesLinkOp(DROP, loser, survivor, SERIES, "#2", "Cradle").describe() == (
        f"series link of work {loser} to 'Cradle' ({SERIES}) at #2: drop; {survivor} keeps its own"
    )
    assert SeriesLinkOp(REPLACE, loser, survivor, SERIES, "#2", "Cradle").describe() == (
        f"series link of work {loser} to 'Cradle' ({SERIES}) at #2: move to {survivor}, "
        "replacing its link that has no position"
    )


# --- the plan for one cluster (pure simulation) ---------------------------------------------------


def test_links_are_moved_dropped_and_kept_for_a_survivor_and_losers_in_several_series():
    survivor, first, second = UUID(int=1), UUID(int=2), UUID(int=3)
    third_series = UUID(int=902)
    places = {
        survivor: {SERIES: place(8)},
        first: {SERIES: place(8), OTHER: place(1)},
        second: {OTHER: place(1), third_series: place(4)},
    }

    ops = series_link_merge.plan_from_places(places, survivor, [first, second], {SERIES: "Discworld"})

    assert [(op.operation, op.loser_id, op.series_id) for op in ops] == [
        (DROP, first, SERIES),  # the survivor has Discworld #8 already
        (MOVE, first, OTHER),  # the survivor is not in the City Watch books yet
        (DROP, second, OTHER),  # it is now: the first loser's link was moved onto it
        (MOVE, second, third_series),
    ]
    assert all(op.survivor_id == survivor for op in ops)
    assert (ops[0].series_name, ops[0].place, ops[1].series_name) == ("Discworld", "#8", None)


def test_a_loser_with_no_links_and_a_survivor_with_some_plan_nothing():
    survivor, loser = UUID(int=1), UUID(int=2)

    assert series_link_merge.plan_from_places({survivor: {SERIES: place(1)}, loser: {}}, survivor, [loser]) == []


def test_a_position_met_only_at_compose_time_is_planned_as_a_conflict_nobody_can_apply():
    """The plan blocks such a cluster before it is composed (`_why_not_applyable`); a link
    written in between still must not be merged over."""
    survivor, loser = UUID(int=1), UUID(int=2)

    (op,) = series_link_merge.plan_from_places(
        {survivor: {SERIES: place(1)}, loser: {SERIES: place(2)}}, survivor, [loser]
    )

    assert (op.operation, op.token) == (CONFLICT, f"conflict_series_link:{(loser, survivor, SERIES)}")


# --- series positions block a cluster -------------------------------------------------------------


def _stats(work_id: UUID, title: str, series=None, *, trope_links=0) -> WorkStats:
    return WorkStats(
        work_id=work_id,
        title=title,
        justified_trope_links=trope_links,
        deep_enriched_at=None,
        edition_count=1,
        series=series or {},
    )


def _clusters(stats: dict[UUID, WorkStats], *pairs: tuple[UUID, UUID]) -> WorksMergeClusters:
    return plan_works_merge_clusters(
        same_isbn_pairs=list(pairs),
        same_identity_pairs=[],
        detected_duplicate_pairs=[],
        fuzzy_pairs=[],
        stats_by_work=stats,
    )


def test_two_works_at_different_positions_of_one_series_are_never_merged():
    a, b = UUID(int=1), UUID(int=2)
    stats = {
        a: _stats(a, "Unsouled", {SERIES: ("Cradle", place(1))}, trope_links=3),
        b: _stats(b, "Unsouled", {SERIES: ("Cradle", place(2))}),
    }

    clusters = _clusters(stats, (a, b))

    assert clusters.same_isbn == []
    (blocked,) = clusters.conflict_blocked
    assert blocked.class_name == "works_conflict_blocked"
    assert blocked.conflicts == [
        f"{a} and {b} are at different positions of the series 'Cradle' ({SERIES}): #1 / #2. "
        "Two volumes are two books; if one link is wrong, it must be corrected before these can be merged"
    ]
    assert db_.applyable_works_merge_clusters(clusters) == []


def test_a_conflict_between_two_losers_blocks_the_cluster_whoever_survives():
    """Decided on the cluster's works, never on which of them survives."""
    survivor, one, two = UUID(int=1), UUID(int=2), UUID(int=3)
    stats = {
        survivor: _stats(survivor, "Cradle", trope_links=9),
        one: _stats(one, "Cradle", {SERIES: ("Cradle", place(1))}),
        two: _stats(two, "Cradle", {SERIES: ("Cradle", place(2))}),
    }

    clusters = _clusters(stats, (survivor, one), (survivor, two))

    assert clusters.same_isbn == []
    assert len(clusters.conflict_blocked) == 1
    assert len(clusters.conflict_blocked[0].conflicts) == 1


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ({SERIES: ("Cradle", place(1))}, {SERIES: ("Cradle", place(1))}),  # the same volume
        ({SERIES: ("Cradle", place(1))}, {SERIES: ("Cradle", place())}),  # one side has no position
        ({SERIES: ("Cradle", place(1))}, {OTHER: ("Sacred Arts", place(2))}),  # different series
        ({SERIES: ("Cradle", place(1))}, {}),  # one work has no links
        ({}, {}),
    ],
)
def test_links_that_do_not_contradict_each_other_leave_a_cluster_applyable(first, second):
    a, b = UUID(int=1), UUID(int=2)
    clusters = _clusters({a: _stats(a, "Unsouled", first), b: _stats(b, "Unsouled", second)}, (a, b))

    assert clusters.conflict_blocked == []
    assert len(clusters.same_isbn) == 1


def test_a_cluster_lists_each_works_series_so_the_reader_of_the_plan_sees_them():
    a, b = UUID(int=1), UUID(int=2)
    stats = {
        a: _stats(a, "Guards! Guards!", {SERIES: ("Discworld", place(8)), OTHER: ("City Watch", place(1))}),
        b: _stats(b, "Guards! Guards!"),
    }
    (cluster,) = _clusters(stats, (a, b)).same_isbn

    lines = db_.cluster_lines(cluster)

    assert f"      series of {a}: 'Discworld' #8; 'City Watch' #1" in lines
    assert not any(line.startswith(f"      series of {b}") for line in lines)


# --- tokens and the report --------------------------------------------------------------------------


def _composition(ops: list[SeriesLinkOp]) -> WorkMergeComposition:
    survivor, loser = ops[0].survivor_id, ops[0].loser_id
    cluster = WorksMergeCluster(
        class_name="works_same_isbn", work_ids=[survivor, loser], titles=["A", "A"], survivor_id=survivor
    )
    return WorkMergeComposition(
        cluster=cluster, survivor_id=survivor, loser_ids=[loser], delete_work_ids=[loser], series_link_ops=ops
    )


def test_every_series_operation_is_a_token_and_a_line_of_the_report():
    survivor, loser = uuid4(), uuid4()
    ops = [
        SeriesLinkOp(MOVE, loser, survivor, SERIES, "#1", "Cradle"),
        SeriesLinkOp(DROP, loser, survivor, OTHER, "#8"),
    ]
    comp = _composition(ops)

    tokens = works_merge_tokens([comp])
    report = render_works_merge_apply_report(WorksMergeClusters(), [comp])

    assert {op.token for op in ops} <= tokens
    assert parse_works_merge_report(report) == tokens
    human = report.split(PLAN_TOKENS_START)[0]
    assert all(f"    {op.describe()}" in human.splitlines() for op in ops)
    assert {"move_series_link", "drop_series_link", "replace_series_link"} <= set(db_.WORKS_MERGE_OPS)


def test_a_link_added_or_flipped_after_the_review_is_a_token_the_reviewed_report_does_not_hold():
    """The gate: apply refuses on any token of the fresh plan that the reviewed one lacks."""
    survivor, loser = uuid4(), uuid4()
    reviewed_op = SeriesLinkOp(MOVE, loser, survivor, SERIES, "#1")
    reviewed = works_merge_tokens([_composition([reviewed_op])])

    added = _composition([reviewed_op, SeriesLinkOp(MOVE, loser, survivor, OTHER, "#2")])
    flipped = _composition([SeriesLinkOp(DROP, loser, survivor, SERIES, "#1")])

    assert works_merge_delta(reviewed, [added]) == {f"move_series_link:{(loser, survivor, OTHER)}"}
    assert works_merge_delta(reviewed, [flipped]) == {f"drop_series_link:{(loser, survivor, SERIES)}"}
    assert works_merge_delta(reviewed, [_composition([reviewed_op])]) == set()


def test_the_token_block_is_version_three_and_a_version_two_report_is_refused():
    """The set of operations changed (the series links), so the version did: a report written
    before this change plans a merge that would leave a loser's series links behind."""
    lines = render_works_merge_apply_report(WorksMergeClusters(), []).splitlines()

    assert (PLAN_TOKENS_START, PLAN_TOKENS_END) == ("== PLAN TOKENS v3 ==", "== END PLAN TOKENS v3 ==")
    for old_start, old_end in (
        ("== PLAN TOKENS v2 ==", "== END PLAN TOKENS v2 =="),
        ("== PLAN TOKENS ==", "== END PLAN TOKENS =="),
    ):
        older = [{PLAN_TOKENS_START: old_start, PLAN_TOKENS_END: old_end}.get(line, line) for line in lines]
        with pytest.raises(ValueError, match="older version of this tool.*new --merge-works dry run"):
            parse_works_merge_report("\n".join(older))


# --- the apply re-decides each operation ------------------------------------------------------------


class _Links:
    """An in-memory stand-in for the two service calls the apply makes."""

    def __init__(self, places: dict[UUID, dict[UUID, LinkPlace]]):
        self.places = {work_id: dict(links) for work_id, links in places.items()}
        self.statements: list[tuple] = []

    def links_of_works(self, session, work_ids):
        return {work_id: dict(self.places.get(work_id, {})) for work_id in work_ids}

    def move_link(self, session, *, series_id, from_work, to_work):
        self.statements.append(("move", from_work, to_work, series_id))
        self.places.setdefault(to_work, {})[series_id] = self.places[from_work].pop(series_id)
        return 1

    def delete_link(self, session, *, work_id, series_id):
        self.statements.append(("delete", work_id, series_id))
        return 1 if self.places.get(work_id, {}).pop(series_id, None) is not None else 0


@pytest.fixture()
def links(monkeypatch):
    def install(places):
        fake = _Links(places)
        monkeypatch.setattr(series_link_merge, "has_series_tables", lambda session: True)
        monkeypatch.setattr(series_link_merge.service, "links_of_works", fake.links_of_works)
        monkeypatch.setattr(series_link_merge.service, "move_link", fake.move_link)
        monkeypatch.setattr(series_link_merge.service, "delete_link", fake.delete_link)
        monkeypatch.setattr(series_link_merge.service, "series_names", lambda session, ids: {})
        return fake

    return install


def test_apply_moves_drops_and_replaces_exactly_as_planned(links):
    survivor, loser = UUID(int=1), UUID(int=2)
    third = UUID(int=902)
    places = {
        survivor: {SERIES: place(8), third: place()},
        loser: {SERIES: place(8), OTHER: place(1), third: place(3)},
    }
    fake = links(places)
    planned = series_link_merge.plan_merges(None, survivor, [loser])

    counts = series_link_merge.apply_merges(None, survivor, [loser], planned)

    assert counts == {MOVE: 1, DROP: 1, REPLACE: 1}
    assert fake.places == {survivor: {SERIES: place(8), OTHER: place(1), third: place(3)}, loser: {}}
    assert fake.statements == [
        ("delete", loser, SERIES),
        ("move", loser, survivor, OTHER),
        ("delete", survivor, third),
        ("move", loser, survivor, third),
    ]


@pytest.mark.parametrize(
    "change",
    [
        lambda places, survivor, loser: places[loser].update({OTHER: place(1)}),  # a link added to the loser
        lambda places, survivor, loser: places[survivor].update(
            {SERIES: place(1)}
        ),  # the survivor linked: move -> drop
        lambda places, survivor, loser: places[loser].clear(),  # the planned link is gone
        lambda places, survivor, loser: places[survivor].update({SERIES: place(5)}),  # now two volumes
    ],
)
def test_apply_refuses_when_what_a_link_calls_for_now_is_not_what_was_planned(links, change):
    survivor, loser = UUID(int=1), UUID(int=2)
    fake = links({survivor: {}, loser: {SERIES: place(1)}})
    planned = series_link_merge.plan_merges(None, survivor, [loser])
    assert [op.operation for op in planned] == [MOVE]
    change(fake.places, survivor, loser)

    with pytest.raises(series_link_merge.SeriesLinkDriftError, match="run a new dry run"):
        series_link_merge.apply_merges(None, survivor, [loser], planned)


def test_apply_refuses_a_planned_conflict(links):
    survivor, loser = UUID(int=1), UUID(int=2)
    links({survivor: {SERIES: place(1)}, loser: {SERIES: place(2)}})
    planned = series_link_merge.plan_merges(None, survivor, [loser])

    with pytest.raises(series_link_merge.SeriesLinkDriftError, match="different positions"):
        series_link_merge.apply_merges(None, survivor, [loser], planned)


def test_without_the_series_tables_nothing_is_planned_or_applied(monkeypatch):
    """The tool runs by design against a database from before the migration (rule 11)."""
    monkeypatch.setattr(series_link_merge, "has_series_tables", lambda session: False)
    monkeypatch.setattr(series_link_merge.service, "links_of_works", lambda *a: pytest.fail("read the links"))

    assert series_link_merge.plan_merges(None, UUID(int=1), [UUID(int=2)]) == []
    assert series_link_merge.apply_merges(None, UUID(int=1), [UUID(int=2)], []) == {MOVE: 0, DROP: 0, REPLACE: 0}
    assert series_link_merge.catalog_series(None) == {}
