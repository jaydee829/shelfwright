"""Works-merge and the To Read list (GH #160). When two catalog works are merged, the
loser's `to_read` rows are repointed or dropped by the same rule as its suggestions, the
dry-run report names every affected row tagged with its operation, apply refuses on any
drift, and the whole tool still runs against a database that has not had migration
e5f6a7b8c9d0 (CLAUDE.md rules 6, 7 and 11).

Sibling of test_works_merge_apply.py; same seeding style."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import inspect, select, text

from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import Edition, Suggestions, ToRead, User, Work
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import dedup_backfill as db_
from alembic import command

pytestmark = pytest.mark.db_integration

ME = DEFAULT_USER_ID
_ISBN = "9781039452275"
_T = datetime(2026, 3, 1, tzinfo=UTC)


@pytest.fixture
def session(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as s:
        yield s
    manager.engine.dispose()


def _pair(session, title="Beware of Chicken") -> tuple[Work, Work]:
    """Two works sharing an ISBN in DIFFERENT formats: an applyable works_same_isbn cluster
    with no edition collision, so the to_read ops are the only interesting ones."""
    survivor = Work(title=title, deep_enriched_at=datetime(2026, 6, 12, tzinfo=UTC))
    loser = Work(title=title)
    session.add_all([survivor, loser])
    session.flush()
    session.add(Edition(work_id=survivor.id, isbn_13=_ISBN, format="ebook"))
    session.add(Edition(work_id=loser.id, isbn_13=_ISBN, format="audiobook"))
    session.flush()
    return survivor, loser


def _user(session) -> User:
    user = User(email=f"{uuid4()}@example.test")
    session.add(user)
    session.flush()
    return user


def _entry(session, work, *, user_id=ME, state="saved", suggestion_id=None, fmt=None) -> ToRead:
    """Seeded directly (not through the service): these tests need arbitrary states,
    including resolved ones, on specific works."""
    entry = ToRead(
        user_id=user_id,
        work_id=work.id,
        source="chat" if suggestion_id else "reader",
        state=state,
        suggestion_id=suggestion_id,
        format=fmt,
        started_at=_T if state == "reading" else None,
        resolved_at=_T if state in ("finished", "removed") else None,
        created_at=_T,
        updated_at=_T,
    )
    session.add(entry)
    session.flush()
    return entry


def _suggestion(session, work, *, user_id=ME, status="Suggested") -> Suggestions:
    s = Suggestions(work_id=work.id, user_id=user_id, status=status, justification="why")
    session.add(s)
    session.flush()
    return s


def _compose(session, survivor, loser):
    cluster = db_.WorksMergeCluster(
        class_name="works_same_isbn",
        work_ids=[survivor.id, loser.id],
        titles=[survivor.title, loser.title],
        survivor_id=survivor.id,
    )
    return db_.compose_cluster_merge(session, cluster)


def _rows(session) -> dict:
    session.expire_all()
    return {r["id"]: dict(r) for r in session.execute(select(ToRead.__table__).order_by(ToRead.id)).mappings().all()}


def _plan_and_report(session, tmp_path):
    clusters = db_.plan_works_merge(session)
    compositions = [db_.compose_cluster_merge(session, c) for c in db_.applyable_works_merge_clusters(clusters)]
    return compositions, db_.write_works_merge_apply_report(clusters, compositions, reports_dir=tmp_path)


# --- composition ----------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["saved", "reading", "finished", "removed"])
def test_loser_entry_repoints_when_reader_has_nothing_active_on_survivor(session, state):
    survivor, loser = _pair(session)
    entry = _entry(session, loser, state=state)

    comp = _compose(session, survivor, loser)

    assert comp.repoint_to_read_ids == [entry.id]
    assert comp.drop_duplicate_to_read_ids == []
    assert comp.relink_to_read == []


@pytest.mark.parametrize("survivor_state", ["saved", "reading"])
@pytest.mark.parametrize("loser_state", ["saved", "reading"])
def test_active_loser_entry_drops_when_reader_is_active_on_survivor(session, survivor_state, loser_state):
    survivor, loser = _pair(session)
    kept = _entry(session, survivor, state=survivor_state)
    dropped = _entry(session, loser, state=loser_state)

    comp = _compose(session, survivor, loser)

    assert comp.drop_duplicate_to_read_ids == [dropped.id]
    assert comp.repoint_to_read_ids == []
    assert kept.id not in comp.drop_duplicate_to_read_ids


@pytest.mark.parametrize("loser_state", ["finished", "removed"])
def test_resolved_loser_entry_always_repoints_even_on_collision(session, loser_state):
    survivor, loser = _pair(session)
    _entry(session, survivor, state="saved")
    resolved = _entry(session, loser, state=loser_state)

    comp = _compose(session, survivor, loser)

    assert comp.repoint_to_read_ids == [resolved.id]
    assert comp.drop_duplicate_to_read_ids == []


def test_collision_is_per_reader(session):
    survivor, loser = _pair(session)
    other = _user(session)
    _entry(session, survivor, user_id=other.id)  # someone else is active on the survivor
    mine = _entry(session, loser)

    comp = _compose(session, survivor, loser)

    assert comp.repoint_to_read_ids == [mine.id]
    assert comp.drop_duplicate_to_read_ids == []


def test_resolved_survivor_entry_is_not_a_collision(session):
    survivor, loser = _pair(session)
    _entry(session, survivor, state="removed")
    mine = _entry(session, loser, state="reading")

    comp = _compose(session, survivor, loser)

    assert comp.repoint_to_read_ids == [mine.id]
    assert comp.drop_duplicate_to_read_ids == []


def test_three_work_cluster_keeps_one_active_entry_per_reader(session):
    """Two losers each carry the reader's active entry and the survivor has none: the
    first is repointed and becomes the survivor's, the second then collides with it."""
    survivor, loser_a = _pair(session)
    loser_b = Work(title=survivor.title)
    session.add(loser_b)
    session.flush()
    entry_a = _entry(session, loser_a)
    entry_b = _entry(session, loser_b)
    cluster = db_.WorksMergeCluster(
        class_name="works_same_identity",
        work_ids=[survivor.id, loser_a.id, loser_b.id],
        titles=[survivor.title] * 3,
        survivor_id=survivor.id,
    )

    comp = db_.compose_cluster_merge(session, cluster)

    first, second = sorted([(loser_a.id, entry_a.id), (loser_b.id, entry_b.id)], key=lambda t: str(t[0]))
    assert comp.repoint_to_read_ids == [first[1]]
    assert comp.drop_duplicate_to_read_ids == [second[1]]


def test_surviving_entry_linked_to_a_dropped_suggestion_is_relinked(session):
    """The loser's active suggestion is dropped (the reader has one on the survivor too).
    A resolved loser entry that points at it survives the merge, so it must be moved onto
    the suggestion that is kept — otherwise deleting the suggestion breaks the FK."""
    survivor, loser = _pair(session)
    kept_suggestion = _suggestion(session, survivor)
    dropped_suggestion = _suggestion(session, loser)
    _entry(session, survivor, suggestion_id=kept_suggestion.id)
    orphaned = _entry(session, loser, state="finished", suggestion_id=dropped_suggestion.id)

    comp = _compose(session, survivor, loser)

    assert comp.drop_duplicate_suggestion_ids == [dropped_suggestion.id]
    assert comp.repoint_to_read_ids == [orphaned.id]
    assert comp.relink_to_read == [(orphaned.id, kept_suggestion.id)]


def test_dropped_entry_is_not_also_relinked(session):
    survivor, loser = _pair(session)
    kept_suggestion = _suggestion(session, survivor)
    dropped_suggestion = _suggestion(session, loser)
    _entry(session, survivor, suggestion_id=kept_suggestion.id)
    dropped = _entry(session, loser, suggestion_id=dropped_suggestion.id)

    comp = _compose(session, survivor, loser)

    assert comp.drop_duplicate_to_read_ids == [dropped.id]
    assert comp.relink_to_read == []


# --- tokens and report ------------------------------------------------------------------------


def test_report_names_every_affected_entry_tagged_with_its_operation(session, tmp_path):
    survivor, loser = _pair(session)
    other = _user(session)
    kept_suggestion = _suggestion(session, survivor)
    dropped_suggestion = _suggestion(session, loser)
    _entry(session, survivor, suggestion_id=kept_suggestion.id)
    dropped = _entry(session, loser, suggestion_id=dropped_suggestion.id)
    relinked = _entry(session, loser, state="removed", suggestion_id=dropped_suggestion.id)
    repointed = _entry(session, loser, user_id=other.id, state="reading", fmt="ebook")

    compositions, report_path = _plan_and_report(session, tmp_path)
    report = report_path.read_text(encoding="utf-8")
    tokens = db_.parse_works_merge_report(report)

    expected = {
        f"drop_duplicate_to_read:{dropped.id}",
        f"repoint_to_read:{relinked.id}",
        f"repoint_to_read:{repointed.id}",
        f"relink_to_read:{(relinked.id, kept_suggestion.id)}",
    }
    assert {t for t in tokens if "to_read" in t} == expected
    assert tokens == db_.works_merge_tokens(compositions)
    # The human-readable section carries the same ids, so what the operator reads is what
    # the gate checks.
    for entry_id in (dropped.id, relinked.id, repointed.id):
        assert str(entry_id) in report.split(db_.PLAN_TOKENS_START)[0]
    assert {"repoint_to_read", "drop_duplicate_to_read", "relink_to_read"} <= set(db_.WORKS_MERGE_OPS)


@pytest.mark.parametrize(
    ("loser_state", "flagged"),
    [("reading", True), ("saved", False)],
)
def test_report_calls_out_a_dropped_entry_that_was_in_progress(session, tmp_path, loser_state, flagged):
    """Dropping a 'reading' entry discards the reader's format and start date. The rule
    stands (the survivor's entry wins), but the operator must see it before approving."""
    survivor, loser = _pair(session)
    _entry(session, survivor, state="saved")
    dropped = _entry(session, loser, state=loser_state, fmt="audiobook" if loser_state == "reading" else None)

    compositions, report_path = _plan_and_report(session, tmp_path)
    human = report_path.read_text(encoding="utf-8").split(db_.PLAN_TOKENS_START)[0]

    (comp,) = compositions
    assert comp.drop_duplicate_to_read_ids == [dropped.id]
    assert comp.dropped_reading_to_read_ids == ([dropped.id] if flagged else [])
    assert ("IN PROGRESS" in human) is flagged
    if flagged:
        assert str(dropped.id) in human.split("IN PROGRESS", 1)[1].splitlines()[0]


# --- apply ------------------------------------------------------------------------------------


def test_apply_repoints_drops_and_relinks_exactly_what_was_reviewed(session, tmp_path):
    survivor, loser = _pair(session)
    other = _user(session)
    kept_suggestion = _suggestion(session, survivor)
    dropped_suggestion = _suggestion(session, loser)
    kept = _entry(session, survivor, suggestion_id=kept_suggestion.id)
    dropped = _entry(session, loser, suggestion_id=dropped_suggestion.id)
    relinked = _entry(session, loser, state="removed", suggestion_id=dropped_suggestion.id)
    repointed = _entry(session, loser, user_id=other.id, state="reading", fmt="ebook")
    # Ids captured now: apply deletes some of these rows out from under the ORM objects.
    kept_id, dropped_id, relinked_id, repointed_id = kept.id, dropped.id, relinked.id, repointed.id
    survivor_id, loser_id, kept_suggestion_id = survivor.id, loser.id, kept_suggestion.id
    before = _rows(session)
    _compositions, report_path = _plan_and_report(session, tmp_path)

    applied = db_.apply_works_merge(session, report_path)
    session.flush()

    assert applied["repoint_to_read"] == 2
    assert applied["drop_duplicate_to_read"] == 1
    assert applied["relink_to_read"] == 1
    assert applied["drop_duplicate_suggestion"] == 1
    assert applied["delete_work"] == 1
    assert applied["skipped_stale"] == 0

    after = _rows(session)
    assert set(after) == {kept_id, relinked_id, repointed_id}
    assert dropped_id not in after
    assert after[kept_id] == before[kept_id]  # the survivor's own entry is untouched
    # Repointed rows change work_id (and, for the relinked one, suggestion_id) and nothing
    # else: state, format, timestamps and updated_at all survive the merge.
    assert after[repointed_id] == {**before[repointed_id], "work_id": survivor_id}
    assert after[relinked_id] == {
        **before[relinked_id],
        "work_id": survivor_id,
        "suggestion_id": kept_suggestion_id,
    }
    assert session.execute(select(Work.id)).scalars().all() == [survivor_id]
    assert session.execute(select(Suggestions.id)).scalars().all() == [kept_suggestion_id]
    assert session.execute(select(ToRead.id).where(ToRead.work_id == loser_id)).all() == []

    converged = db_.plan_works_merge(session)
    assert db_.applyable_works_merge_clusters(converged) == []


def test_apply_refuses_when_a_repoint_became_a_drop(session, tmp_path):
    """Operation flip on the SAME row between the reviewed dry-run and apply: the reader
    saved the survivor in the gap, so the loser entry the operator approved as a repoint
    would now be deleted. Apply must refuse and change nothing."""
    survivor, loser = _pair(session)
    mine = _entry(session, loser)
    compositions, report_path = _plan_and_report(session, tmp_path)
    assert f"repoint_to_read:{mine.id}" in db_.works_merge_tokens(compositions)

    _entry(session, survivor)  # live traffic in the gap
    before = _rows(session)

    with pytest.raises(db_.WorksMergeDriftError, match="drifted") as exc_info:
        db_.apply_works_merge(session, report_path)
    session.flush()

    assert f"drop_duplicate_to_read:{mine.id}" in exc_info.value.delta
    assert _rows(session) == before
    assert session.execute(select(Work.id)).scalars().all().__len__() == 2


def test_apply_refuses_when_a_new_entry_appeared_on_the_loser(session, tmp_path):
    survivor, loser = _pair(session)
    _compositions, report_path = _plan_and_report(session, tmp_path)

    late = _entry(session, loser)
    before = _rows(session)

    with pytest.raises(db_.WorksMergeDriftError) as exc_info:
        db_.apply_works_merge(session, report_path)

    assert exc_info.value.delta == {f"repoint_to_read:{late.id}"}
    assert _rows(session) == before


def test_apply_tolerates_a_reviewed_entry_that_vanished(session, tmp_path):
    """fresh ⊆ reviewed is fine: an entry the report named that is gone by apply time is
    counted stale, not an error."""
    survivor, loser = _pair(session)
    gone = _entry(session, loser)
    stays = _entry(session, loser, user_id=_user(session).id)
    _compositions, report_path = _plan_and_report(session, tmp_path)

    session.execute(ToRead.__table__.delete().where(ToRead.id == gone.id))
    session.flush()

    stays_id, survivor_id = stays.id, survivor.id
    applied = db_.apply_works_merge(session, report_path)

    assert applied["repoint_to_read"] == 1
    assert applied["skipped_stale"] == 1
    assert _rows(session)[stays_id]["work_id"] == survivor_id


# --- the pre-migration schema (rule 11) ---------------------------------------------------------

PRE = "d4e5f6a7b8c9"


@pytest.fixture
def pre_migration_session(db_url):
    """The test database taken back to the revision BEFORE e5f6a7b8c9d0 — the true
    pre-state: no `to_read`, and none of the new suggestions/messages columns — then
    returned to head whatever the test did."""
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.downgrade(cfg, PRE)
    manager = DatabaseManager(db_url)
    try:
        with manager.get_session() as s:
            yield s
    finally:
        manager.engine.dispose()
        command.upgrade(cfg, "head")


def _raw_suggestion(session, work_id, *, user_id=ME, status="Suggested"):
    """Raw SQL: the ORM model already has the post-migration columns."""
    sid = uuid4()
    session.execute(
        text("INSERT INTO suggestions (id, work_id, user_id, suggested_at, status) VALUES (:id, :w, :u, now(), :st)"),
        {"id": sid, "w": work_id, "u": user_id, "st": status},
    )
    return sid


def _raw_suggestions(session) -> set[tuple]:
    return {tuple(r) for r in session.execute(text("SELECT id, work_id, user_id, status FROM suggestions")).all()}


def test_fixture_really_is_the_pre_migration_schema(pre_migration_session):
    insp = inspect(pre_migration_session.connection())
    assert not insp.has_table("to_read")
    columns = {c["name"] for c in insp.get_columns("suggestions")}
    assert not columns & {"turn_id", "because_tropes", "because_title", "verdict_at", "turn_position"}
    assert "turn_id" not in {c["name"] for c in insp.get_columns("messages")}
    # Below a7b8c9d0e1f2 too: the style-tag paths of the merge tools (GH #72) must stay away.
    assert not insp.has_table("style_scout_records")
    assert not insp.has_table("work_style_tags")


def test_works_merge_plans_and_applies_on_the_pre_migration_schema(pre_migration_session, tmp_path):
    """The whole dry-run -> apply round trip, suggestions included, on a database that has
    no `to_read` table and no new suggestions columns: no UndefinedTable/UndefinedColumn,
    no to_read ops in the plan, and the suggestion ops behave exactly as before."""
    session = pre_migration_session
    survivor, loser = _pair(session)
    other = _user(session)
    kept = _raw_suggestion(session, survivor.id)
    dropped = _raw_suggestion(session, loser.id)  # same reader, active on both -> dropped
    repointed_active = _raw_suggestion(session, loser.id, user_id=other.id)
    repointed_resolved = _raw_suggestion(session, loser.id, status="Read")
    survivor_id, other_id = survivor.id, other.id

    compositions, report_path = _plan_and_report(session, tmp_path)
    (comp,) = compositions
    assert (comp.repoint_to_read_ids, comp.drop_duplicate_to_read_ids, comp.relink_to_read) == ([], [], [])
    assert not [t for t in db_.parse_works_merge_report(report_path.read_text(encoding="utf-8")) if "to_read" in t]
    assert comp.drop_duplicate_suggestion_ids == [dropped]
    assert set(comp.repoint_suggestion_ids) == {repointed_active, repointed_resolved}
    assert (comp.style_tag_ops, comp.recompute_author_ids) == ([], [])

    applied = db_.apply_works_merge(session, report_path)
    session.flush()

    assert (applied["move_style_tags"], applied["drop_style_tags"], applied["recompute_author_profile"]) == (0, 0, 0)
    assert applied["repoint_suggestion"] == 2
    assert applied["drop_duplicate_suggestion"] == 1
    assert applied["delete_work"] == 1
    assert (applied["repoint_to_read"], applied["drop_duplicate_to_read"], applied["relink_to_read"]) == (0, 0, 0)
    assert applied["skipped_stale"] == 0
    assert _raw_suggestions(session) == {
        (kept, survivor_id, ME, "Suggested"),
        (repointed_active, survivor_id, other_id, "Suggested"),
        (repointed_resolved, survivor_id, ME, "Read"),
    }
    assert session.execute(select(Work.id)).scalars().all() == [survivor_id]


def test_constraint_dedup_plan_runs_on_the_pre_migration_schema(pre_migration_session):
    """plan_dedup's duplicate-suggestions class loads Suggestions too."""
    session = pre_migration_session
    survivor, _loser = _pair(session)
    _raw_suggestion(session, survivor.id)

    plan = db_.plan_dedup(session)

    assert plan.duplicate_suggestions == []
