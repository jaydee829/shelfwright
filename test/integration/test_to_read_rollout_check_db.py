"""The To Read rollout's post-deploy drift check (docs/runbooks/to-read-rollout.md section 5;
GH #207), run in the order the rollout ran (CLAUDE.md rules 6 and 11).

A scratch database is migrated to the revision BEFORE e5f6a7b8c9d0 and seeded with raw SQL
(the ORM already describes the schema after it). The migration copies the active picks onto
the list. Then the previous release, which does not know `to_read`, resolves some of those
picks and files a new one; then the new release does what it does to a few rows. Only then
are the runbook's queries run, as the text the runbook shows.

The finding: the copy leaves an imported pick's row without `suggestion_id`, so the first two
queries cannot see one that was resolved in the window. The third query can. Everything is
checked twice: on the schema the migration leaves, and on today's head schema, which is
where the check is run now.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from sqlalchemy import Connection, Engine, Row, create_engine, text

from alembic import command
from test.to_read_rollout_sql import drift_queries

pytestmark = pytest.mark.db_integration

SCRATCH_DB = "alembic_to_read_rollout_check_test"
PRE = "d4e5f6a7b8c9"
POST = "e5f6a7b8c9d0"

# Microseconds on purpose: the copy must carry the pick's instant exactly, and the third
# query matches on it.
_FIRST_PICK = datetime(2026, 6, 1, 12, 0, 0, 123456, tzinfo=UTC)
_AFTER_DEPLOY = datetime(2026, 12, 11, 9, 30, 0, 654321, tzinfo=UTC)

# (pick, reader, work, context, status when the migration runs, day). Picks with the same day
# share an instant to the microsecond. At most one pick per (reader, work) is 'Suggested',
# as uq_suggestions_active requires.
_PICKS: list[tuple[str, str, str, str | None, str, int]] = [
    # The previous release resolves each of these in the window.
    ("import_saved", "a", "import_saved", "imported:to-read", "Suggested", 1),
    ("import_reading", "a", "import_reading", "imported:currently-reading", "Suggested", 2),
    ("import_plain", "a", "import_plain", "imported", "Suggested", 3),
    ("chat", "a", "chat", "recommendation", "Suggested", 4),
    ("chat_no_context", "a", "chat_no_context", None, "Suggested", 5),
    # Two shelves at one instant: only the currently-reading pick can be the one behind a
    # row the copy put under Reading now.
    ("shelf_reading", "a", "shelf", "imported:currently-reading", "Suggested", 6),
    ("shelf_to_read", "a", "shelf", "imported:to-read", "Dismissed", 6),
    # An imported pick nobody resolved, with three resolved picks at its instant that each
    # differ from it in one thing the match needs: the reader, the work, the context.
    ("unresolved", "a", "unresolved", "imported:to-read", "Suggested", 7),
    ("unresolved_other_reader", "b", "unresolved", "imported:to-read", "Dismissed", 7),
    ("unresolved_other_work", "a", "unresolved_other_work", "imported:to-read", "Dismissed", 7),
    ("unresolved_chat_pick", "a", "unresolved", "recommendation", "Dismissed", 7),
    # Resolved in the window, but the reader has used the row since the deploy.
    ("touched", "a", "touched", "imported:to-read", "Suggested", 8),
    # Finished through the new release, which moves the row and the pick together.
    ("finished", "a", "finished", "imported:currently-reading", "Suggested", 9),
    # Dismissed before the migration (so never copied), imported again after the deploy.
    ("reimported", "a", "reimported", "imported:to-read", "Dismissed", 10),
    # Two picks the match cannot tell apart.
    ("twin_resolved_1", "a", "twin_resolved", "imported:to-read", "Suggested", 11),
    ("twin_resolved_2", "a", "twin_resolved", "imported:to-read", "Dismissed", 11),
    ("twin_open_1", "a", "twin_open", "imported:to-read", "Suggested", 12),
    ("twin_open_2", "a", "twin_open", "imported:to-read", "Removed", 12),
]

# What the previous release did between the migration and the deploy: a status, nothing else.
_RESOLVED_IN_WINDOW = {
    "import_saved": "Dismissed",
    "import_reading": "Read",
    "import_plain": "Removed",
    "chat": "Dismissed",
    "chat_no_context": "Removed",
    "shelf_reading": "Read",
    "touched": "Dismissed",
    "twin_resolved_1": "Removed",
}


@dataclass(frozen=True)
class Rollout:
    """The database after the migration, the window and the deploy, with the ids to check.

    Attributes:
        engine: Engine on the scratch database.
        reader: Reader A, who owns every row the queries should report.
        picks: Suggestion id by pick name.
        works: Work id by work name.
        instants: `suggested_at` by pick name.
        entries: Reader A's To Read row id by work name.
        copied: Every `to_read` row as the migration left it, before anything else happened.
        filed: The pick the previous release filed in the window.
    """

    engine: Engine
    reader: UUID
    picks: dict[str, UUID]
    works: dict[str, UUID]
    instants: dict[str, datetime]
    entries: dict[str, UUID]
    copied: list[Row]
    filed: UUID


def _server_url(db_name: str) -> str:
    user = os.getenv("POSTGRES_USER", "librarian")
    password = os.getenv("POSTGRES_PASSWORD", "librarian_secret_password")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    return f"postgresql://{user}:{password}@{host}:{port}/{db_name}"


def _seed_pre_state(conn: Connection) -> tuple[dict[str, UUID], dict[str, UUID], dict[str, UUID], dict[str, datetime]]:
    """Two made-up readers and one suggestion per _PICKS row, in the pre-migration columns.

    Returns:
        (reader ids, pick ids, work ids, pick instants), each by name.
    """
    readers = {"a": uuid4(), "b": uuid4()}
    for name, reader_id in readers.items():
        conn.execute(
            text("INSERT INTO users (id, email, created_at) VALUES (:id, :email, now())"),
            {"id": reader_id, "email": f"reader-{name}@example.test"},
        )
    picks: dict[str, UUID] = {}
    works: dict[str, UUID] = {}
    instants: dict[str, datetime] = {}
    for pick, reader, work, context, status, day in _PICKS:
        if work not in works:
            works[work] = uuid4()
            conn.execute(
                text("INSERT INTO works (id, title) VALUES (:id, :t)"), {"id": works[work], "t": f"Invented: {work}"}
            )
        picks[pick] = uuid4()
        instants[pick] = _FIRST_PICK + timedelta(days=day)
        conn.execute(
            text(
                "INSERT INTO suggestions (id, work_id, user_id, suggested_at, context, status) "
                "VALUES (:id, :w, :u, :at, :ctx, :st)"
            ),
            {
                "id": picks[pick],
                "w": works[work],
                "u": readers[reader],
                "at": instants[pick],
                "ctx": context,
                "st": status,
            },
        )
    return readers, picks, works, instants


def _previous_release_in_the_window(conn: Connection, picks: dict[str, UUID], reader: UUID) -> UUID:
    """The release that does not know `to_read`: it resolves picks by writing their status,
    and files one new pick, with the columns it knows.

    Returns:
        The id of the pick it filed.
    """
    for pick, status in _RESOLVED_IN_WINDOW.items():
        conn.execute(text("UPDATE suggestions SET status = :st WHERE id = :id"), {"st": status, "id": picks[pick]})
    filed, work = uuid4(), uuid4()
    conn.execute(text("INSERT INTO works (id, title) VALUES (:id, :t)"), {"id": work, "t": "Invented: filed"})
    conn.execute(
        text(
            "INSERT INTO suggestions (id, work_id, user_id, suggested_at, context, status) "
            "VALUES (:id, :w, :u, :at, 'recommendation', 'Suggested')"
        ),
        {"id": filed, "w": work, "u": reader, "at": _AFTER_DEPLOY - timedelta(hours=1)},
    )
    return filed


def _new_release_after_the_deploy(
    conn: Connection, picks: dict[str, UUID], works: dict[str, UUID], reader: UUID
) -> None:
    """What toread/service.py and add_read_event write, as raw SQL (the ORM describes head,
    and this also runs on the schema the migration leaves)."""
    params = {"u": reader, "now": _AFTER_DEPLOY}
    # Start reading: a transition, so `updated_at` moves.
    conn.execute(
        text(
            "UPDATE to_read SET state = 'reading', started_at = :now, updated_at = :now "
            "WHERE user_id = :u AND work_id = :w"
        ),
        {**params, "w": works["touched"]},
    )
    # Finished: the row and the pick are resolved in one transaction.
    conn.execute(
        text(
            "UPDATE to_read SET state = 'finished', resolved_at = :now, updated_at = :now "
            "WHERE user_id = :u AND work_id = :w"
        ),
        {**params, "w": works["finished"]},
    )
    conn.execute(text("UPDATE suggestions SET status = 'Read' WHERE id = :id"), {"id": picks["finished"]})
    # An import through the new release: a row stamped from the clock, and no pick.
    conn.execute(
        text(
            "INSERT INTO to_read (id, user_id, work_id, source, state, created_at, updated_at) "
            "VALUES (gen_random_uuid(), :u, :w, 'import', 'saved', :now, :now)"
        ),
        {**params, "w": works["reimported"]},
    )


@pytest.fixture(scope="module", params=[POST, "head"])
def rollout(request: pytest.FixtureRequest) -> Iterator[Rollout]:
    """The whole sequence on a scratch database, left at the revision in `request.param`."""
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{SCRATCH_DB}"'))
    url = _server_url(SCRATCH_DB)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    engine = create_engine(url)
    try:
        command.upgrade(cfg, PRE)
        with engine.begin() as conn:
            readers, picks, works, instants = _seed_pre_state(conn)
        command.upgrade(cfg, POST)
        with engine.begin() as conn:
            copied = conn.execute(
                text(
                    "SELECT user_id, work_id, source, state, suggestion_id, started_at, created_at, updated_at "
                    "FROM to_read"
                )
            ).all()
            filed = _previous_release_in_the_window(conn, picks, readers["a"])
            _new_release_after_the_deploy(conn, picks, works, readers["a"])
        command.upgrade(cfg, request.param)
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT id, work_id FROM to_read WHERE user_id = :u"), {"u": readers["a"]}).all()
        by_work = {work_id: name for name, work_id in works.items()}
        entries = {by_work[r.work_id]: r.id for r in rows}
        assert len(entries) == len(rows), "one To Read row per work for reader A, or `entries` hides one"
        yield Rollout(engine, readers["a"], picks, works, instants, entries, copied, filed)
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
        admin.dispose()


def _run(engine: Engine, sql: str) -> list[Row]:
    """Run a runbook query the way the runbook does (`text()` on a plain connection), inside
    a read-only transaction: Postgres itself refuses the query if it writes anything."""
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        return list(conn.execute(text(sql)).all())


def _counts(sql: str) -> str:
    """The third query as counts per finding: the form to run first against production."""
    return f"SELECT finding, count(*) FROM ({sql}) AS found GROUP BY finding ORDER BY finding"


def test_copy_leaves_imported_picks_unlinked_and_stamped_with_the_picks_instant(rollout: Rollout) -> None:
    """What the third query relies on, read from the rows as the migration left them."""
    copied = {(r.user_id, r.work_id): r for r in rollout.copied}
    # Every pick that is 'Suggested' in _PICKS is reader A's.
    was_active = [(pick, work, context) for pick, _, work, context, status, _ in _PICKS if status == "Suggested"]
    assert len(rollout.copied) == len(was_active)

    for pick, work, context in was_active:
        row = copied[(rollout.reader, rollout.works[work])]
        imported = context is not None and context.startswith("imported")
        reading = context == "imported:currently-reading"
        assert row.source == ("import" if imported else "chat"), pick
        assert row.suggestion_id == (None if imported else rollout.picks[pick]), pick
        assert row.state == ("reading" if reading else "saved"), pick
        assert row.started_at == (rollout.instants[pick] if reading else None), pick
        assert row.created_at == rollout.instants[pick], pick
        assert row.updated_at == rollout.instants[pick], pick


def test_first_list_still_reports_the_pick_filed_in_the_window(rollout: Rollout) -> None:
    rows = _run(rollout.engine, drift_queries().filed)

    assert [r.id for r in rows] == [rollout.filed]
    assert rows[0].user_id == rollout.reader


def test_second_list_reports_linked_picks_and_cannot_see_an_imported_one(rollout: Rollout) -> None:
    rows = _run(rollout.engine, drift_queries().resolved_linked)

    assert {(r.id, r.user_id, r.work_id, r.status) for r in rows} == {
        (rollout.entries["chat"], rollout.reader, rollout.works["chat"], "Dismissed"),
        (rollout.entries["chat_no_context"], rollout.reader, rollout.works["chat_no_context"], "Removed"),
    }
    assert len(rows) == 2


def test_third_list_reports_exactly_the_stale_imports_and_the_ambiguous_ones(rollout: Rollout) -> None:
    rows = _run(rollout.engine, drift_queries().resolved_imports)

    def found(finding: str, work: str, state: str, *candidates: tuple[str, str]) -> tuple:
        by_id = sorted((rollout.picks[pick], status) for pick, status in candidates)
        return (
            finding,
            rollout.entries[work],
            rollout.works[work],
            state,
            [pick_id for pick_id, _ in by_id],
            [status for _, status in by_id],
        )

    # Not here: `unresolved` (its pick is still 'Suggested', and the three resolved picks at
    # its instant are another reader's, another work's and a chat pick), `touched`,
    # `finished`, `reimported`, and the chat picks, which the second list reports.
    assert [tuple(r) for r in rows] == [
        found("resolved", "import_saved", "saved", ("import_saved", "Dismissed")),
        found("resolved", "import_reading", "reading", ("import_reading", "Read")),
        found("resolved", "import_plain", "saved", ("import_plain", "Removed")),
        found("resolved", "shelf", "reading", ("shelf_reading", "Read")),
        found("review", "twin_resolved", "saved", ("twin_resolved_1", "Removed"), ("twin_resolved_2", "Dismissed")),
        found("review", "twin_open", "saved", ("twin_open_1", "Suggested"), ("twin_open_2", "Removed")),
    ]


def test_third_list_as_counts(rollout: Rollout) -> None:
    rows = _run(rollout.engine, _counts(drift_queries().resolved_imports))

    assert [tuple(r) for r in rows] == [("resolved", 4), ("review", 2)]
