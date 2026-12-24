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
from agentic_librarian.series.names import HARDCOVER, OPEN_LIBRARY, OPERATOR, TITLE_LABEL
from agentic_librarian.series.service import LinkPlace

SERIES, OTHER = UUID(int=900), UUID(int=901)


def place(position=None, end=None, compilation=False, *, source=HARDCOVER, agreed_with=None) -> LinkPlace:
    return LinkPlace(
        None if position is None else Decimal(str(position)),
        None if end is None else Decimal(str(end)),
        compilation,
        source,
        agreed_with,
    )


def op(operation, loser, survivor, series, link, kept=None, name=None) -> SeriesLinkOp:
    return SeriesLinkOp(operation, loser, survivor, series, link, kept, name)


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


# What a link's word counts for, weakest first: a label's, Hardcover's, one a second source
# settled, the operator's (`service.link_rank`).
LABEL = {"source": TITLE_LABEL}
SETTLED = {"source": TITLE_LABEL, "agreed_with": OPEN_LIBRARY}
BY_OPERATOR = {"source": OPERATOR}


@pytest.mark.parametrize(
    ("survivor", "loser", "expected"),
    [
        # The reviewer's case: allowed (the position is worth keeping), and now shown.
        (place(), place(3, **LABEL), REPLACE),
        # A settled or operator link is never deleted in favour of a weaker one.
        (place(**BY_OPERATOR), place(3), DROP),
        (place(**BY_OPERATOR), place(3, **SETTLED), DROP),
        (place(3, **SETTLED), place(3), DROP),
        (place(3), place(3, **SETTLED), REPLACE),  # the same place: the settled one is the one kept
        (place(3, **LABEL), place(3, **BY_OPERATOR), REPLACE),
        (place(3), place(**BY_OPERATOR), REPLACE),  # the operator's "place unknown" outranks a scout's number
        (place(3, **BY_OPERATOR), place(3, **BY_OPERATOR), DROP),  # equals: the survivor's stays
        # Between two links nobody settled, at one place, the stronger source is kept.
        (place(3, **LABEL), place(3), REPLACE),
        (place(3), place(3, **LABEL), DROP),
        (place(3, **LABEL), place(3, **LABEL), DROP),
        # Strength never overrides two different places: that is two books.
        (place(1, **BY_OPERATOR), place(2), CONFLICT),
        (place(1), place(2, **SETTLED), CONFLICT),
        # "No position" is not agreement about the kind of volume: a compilation and a single
        # volume are two books whether or not both are placed.
        (place(None, None, True), place(1), CONFLICT),
        (place(1), place(None, None, True), CONFLICT),
        (place(None, None, True), place(), CONFLICT),
        (place(None, None, True), place(1, 3, True), REPLACE),  # both compilations: the placed one is kept
    ],
)
def test_merge_operation_keeps_the_stronger_link(survivor, loser, expected):
    """PR #317 review: replace and drop decided on position alone."""
    assert series_link_merge.merge_operation(survivor, loser) == expected


def test_the_token_carries_the_operation_and_both_links_as_they_are():
    """The operation is part of the token, so a move that became a drop is a new token; and so
    are the loser's link and the survivor's (place, source, who agreed), so a position or a
    source that changed while the operation stayed the same is a new token too (PR #317
    review: a link reviewed at #2 was applied at #5)."""
    loser, survivor = UUID(int=2), UUID(int=1)
    ids = (loser, survivor, SERIES)

    assert op(MOVE, loser, survivor, SERIES, place(2)).token == f"move_series_link:{ids}:2|-|single|hardcover|-"
    assert op(DROP, loser, survivor, SERIES, place(2, **LABEL), place(2)).token == (
        f"drop_series_link:{ids}:2|-|single|title_label|-:2|-|single|hardcover|-"
    )
    assert op(REPLACE, loser, survivor, SERIES, place(1, 3, True, **SETTLED), place()).token == (
        f"replace_series_link:{ids}:1|3|compilation|title_label|open_library:-|-|single|hardcover|-"
    )
    moved_at_two, moved_at_five = (op(MOVE, loser, survivor, SERIES, place(n)).token for n in (2, 5))
    assert moved_at_two != moved_at_five
    assert (
        op(MOVE, loser, survivor, SERIES, place(2)).token != op(MOVE, loser, survivor, SERIES, place(2, **LABEL)).token
    )
    kept_changed = (
        op(DROP, loser, survivor, SERIES, place(), place(2)),
        op(DROP, loser, survivor, SERIES, place(), place(4)),
    )
    assert kept_changed[0].token != kept_changed[1].token


def test_an_operation_says_in_words_what_happens_to_each_link_and_where_it_came_from():
    loser, survivor = UUID(int=2), UUID(int=1)

    assert op(MOVE, loser, survivor, SERIES, place(2), None, "Cradle").describe() == (
        f"series link of work {loser} to 'Cradle' ({SERIES}) at #2 [hardcover]: move to {survivor}"
    )
    assert op(DROP, loser, survivor, SERIES, place(2, **LABEL), place(2), "Cradle").describe() == (
        f"series link of work {loser} to 'Cradle' ({SERIES}) at #2 [title_label]: drop; "
        f"{survivor} keeps its own (#2 [hardcover])"
    )
    assert op(REPLACE, loser, survivor, SERIES, place(3, **SETTLED), place(), "Cradle").describe() == (
        f"series link of work {loser} to 'Cradle' ({SERIES}) at #3 [title_label, agreed with open_library]: "
        f"move to {survivor}, replacing its link (no position [hardcover])"
    )
    assert op(MOVE, loser, survivor, SERIES, place(**BY_OPERATOR)).describe() == (
        f"series link of work {loser} to series {SERIES} with no position [operator]: move to {survivor}"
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
    assert (ops[0].series_name, ops[0].link, ops[0].kept, ops[1].series_name) == ("Discworld", place(8), place(8), None)
    assert (ops[1].link, ops[1].kept) == (place(1), None)
    assert (ops[2].link, ops[2].kept) == (place(1), place(1))  # kept: the link the first loser brought


def test_a_loser_with_no_links_and_a_survivor_with_some_plan_nothing():
    survivor, loser = UUID(int=1), UUID(int=2)

    assert series_link_merge.plan_from_places({survivor: {SERIES: place(1)}, loser: {}}, survivor, [loser]) == []


def test_a_position_met_only_at_compose_time_is_planned_as_a_conflict_nobody_can_apply():
    """The plan blocks such a cluster before it is composed (`_why_not_applyable`); a link
    written in between still must not be merged over."""
    survivor, loser = UUID(int=1), UUID(int=2)

    (planned,) = series_link_merge.plan_from_places(
        {survivor: {SERIES: place(1)}, loser: {SERIES: place(2)}}, survivor, [loser]
    )

    assert planned.operation == CONFLICT
    assert planned.token.startswith(f"conflict_series_link:{(loser, survivor, SERIES)}:")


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


def test_an_unplaced_compilation_and_a_single_volume_block_the_cluster_too():
    a, b = UUID(int=1), UUID(int=2)
    stats = {
        a: _stats(a, "Dune", {SERIES: ("Dune", place(None, None, True))}),
        b: _stats(b, "Dune", {SERIES: ("Dune", place(1))}),
    }

    clusters = _clusters(stats, (a, b))

    assert clusters.same_isbn == []
    (blocked,) = clusters.conflict_blocked
    # Not "different positions": one link has none. The line says what is wrong.
    assert blocked.conflicts == [
        f"{a} and {b} are a compilation beside a single volume in the series 'Dune' ({SERIES}): "
        "no position (a compilation) / #1. "
        "Two volumes are two books; if one link is wrong, it must be corrected before these can be merged"
    ]
    # The same wording when both have a position and one is the omnibus that starts there.
    stats[a] = _stats(a, "Dune", {SERIES: ("Dune", place(1, 3, True))})
    (omnibus,) = _clusters(stats, (a, b)).conflict_blocked
    assert omnibus.conflicts == [
        f"{a} and {b} are a compilation beside a single volume in the series 'Dune' ({SERIES}): #1-3 / #1. "
        "Two volumes are two books; if one link is wrong, it must be corrected before these can be merged"
    ]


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
        op(MOVE, loser, survivor, SERIES, place(1), None, "Cradle"),
        op(DROP, loser, survivor, OTHER, place(8), place(8)),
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
    reviewed_op = op(MOVE, loser, survivor, SERIES, place(1))
    reviewed = works_merge_tokens([_composition([reviewed_op])])

    added_op = op(MOVE, loser, survivor, OTHER, place(2))
    flipped_op = op(DROP, loser, survivor, SERIES, place(1), place(1))
    renumbered_op = op(MOVE, loser, survivor, SERIES, place(5))  # still a move, at another position

    assert works_merge_delta(reviewed, [_composition([reviewed_op, added_op])]) == {added_op.token}
    assert works_merge_delta(reviewed, [_composition([flipped_op])]) == {flipped_op.token}
    assert works_merge_delta(reviewed, [_composition([renumbered_op])]) == {renumbered_op.token}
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
        lambda places, survivor, loser: places[loser].update({SERIES: place(5)}),  # still a move, at #5 not #1
        lambda places, survivor, loser: places[loser].update({SERIES: place(1, **LABEL)}),  # another source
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


def test_apply_names_a_compilation_beside_a_single_volume_as_what_it_is(links):
    survivor, loser = UUID(int=1), UUID(int=2)
    links({survivor: {SERIES: place(None, None, True)}, loser: {SERIES: place(1)}})
    planned = series_link_merge.plan_merges(None, survivor, [loser])

    with pytest.raises(series_link_merge.SeriesLinkDriftError, match="a compilation beside a single volume") as raised:
        series_link_merge.apply_merges(None, survivor, [loser], planned)
    assert "different positions" not in str(raised.value)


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
