"""Migration e5f6a7b8c9d0 (GH #160/#129) against the TRUE pre-state schema (CLAUDE.md rule 11):
a scratch database is migrated to d4e5f6a7b8c9, seeded with raw SQL (the ORM already
describes the post-state), then upgraded. The copy must put every active pick on the To
Read list and must not touch a single existing suggestions row."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command

pytestmark = pytest.mark.db_integration

SCRATCH_DB = "alembic_to_read_migration_test"
PRE = "d4e5f6a7b8c9"
POST = "e5f6a7b8c9d0"

_SUGGESTION_PRE_COLS = "id, work_id, user_id, suggested_at, context, justification, status, conversation_id"
_NEW_SUGGESTION_COLS = {"turn_id", "because_tropes", "because_title", "verdict_at", "turn_position"}


def _server_url(db_name: str) -> str:
    user = os.getenv("POSTGRES_USER", "librarian")
    password = os.getenv("POSTGRES_PASSWORD", "librarian_secret_password")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    return f"postgresql://{user}:{password}@{host}:{port}/{db_name}"


@pytest.fixture()
def scratch():
    """(alembic config, engine) on a scratch database migrated to the pre-state revision."""
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{SCRATCH_DB}"'))
    url = _server_url(SCRATCH_DB)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, PRE)
    engine = create_engine(url)
    yield cfg, engine
    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
    admin.dispose()


# (label, status, context) — one of every shape the copy must classify or ignore.
_SEED = [
    ("chat", "Suggested", "recommendation"),
    ("no_context", "Suggested", None),
    ("import_to_read", "Suggested", "imported:to-read"),
    ("import_reading", "Suggested", "imported:currently-reading"),
    ("dismissed", "Dismissed", "recommendation"),
    ("removed", "Removed", "recommendation"),
    ("read", "Read", "imported:to-read"),
]


def _seed(engine) -> dict:
    """Seed one user with one work + suggestion per _SEED row. Returns ids by label."""
    user_id = uuid4()
    base = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    ids: dict = {"user": user_id, "suggestion": {}, "work": {}, "suggested_at": {}}
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO users (id, email, created_at) VALUES (:id, :email, now())"),
            {"id": user_id, "email": "reader@example.test"},
        )
        for i, (label, status, context) in enumerate(_SEED):
            work_id, suggestion_id = uuid4(), uuid4()
            suggested_at = base + timedelta(days=i)
            conn.execute(text("INSERT INTO works (id, title) VALUES (:id, :t)"), {"id": work_id, "t": label})
            conn.execute(
                text(
                    "INSERT INTO suggestions (id, work_id, user_id, suggested_at, context, justification, status) "
                    "VALUES (:id, :w, :u, :at, :ctx, :j, :st)"
                ),
                {
                    "id": suggestion_id,
                    "w": work_id,
                    "u": user_id,
                    "at": suggested_at,
                    "ctx": context,
                    "j": f"why {label}",
                    "st": status,
                },
            )
            ids["suggestion"][label] = suggestion_id
            ids["work"][label] = work_id
            ids["suggested_at"][label] = suggested_at
    return ids


def _suggestion_snapshot(engine) -> list[tuple]:
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(text(f"SELECT {_SUGGESTION_PRE_COLS} FROM suggestions ORDER BY id"))]


def test_pre_state_schema_has_no_to_read(scratch):
    """Guards the fixture itself: if PRE ever stopped being the pre-state, every assertion
    below would pass against the wrong schema."""
    _cfg, engine = scratch
    insp = inspect(engine)
    assert "to_read" not in insp.get_table_names()
    assert not _NEW_SUGGESTION_COLS & {c["name"] for c in insp.get_columns("suggestions")}
    assert "turn_id" not in {c["name"] for c in insp.get_columns("messages")}


def test_upgrade_copies_active_suggestions(scratch):
    cfg, engine = scratch
    ids = _seed(engine)
    before = _suggestion_snapshot(engine)

    command.upgrade(cfg, POST)

    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT work_id, user_id, source, state, suggestion_id, format, started_at, "
                "resolved_at, created_at, updated_at FROM to_read"
            )
        ).all()
    by_work = {r.work_id: r for r in rows}

    # Exactly the four 'Suggested' rows; Dismissed / Removed / Read are not on the list.
    active = ("chat", "no_context", "import_to_read", "import_reading")
    assert set(by_work) == {ids["work"][label] for label in active}
    assert len(rows) == len(active)

    expected = {
        "chat": ("chat", "saved", ids["suggestion"]["chat"], None),
        "no_context": ("chat", "saved", ids["suggestion"]["no_context"], None),
        "import_to_read": ("import", "saved", None, None),
        "import_reading": ("import", "reading", None, ids["suggested_at"]["import_reading"]),
    }
    for label, (source, state, suggestion_id, started_at) in expected.items():
        row = by_work[ids["work"][label]]
        assert (row.source, row.state, row.suggestion_id, row.started_at) == (
            source,
            state,
            suggestion_id,
            started_at,
        ), label
        assert row.user_id == ids["user"], label
        assert row.format is None, label
        assert row.resolved_at is None, label
        assert row.created_at == ids["suggested_at"][label], label
        assert row.updated_at == ids["suggested_at"][label], label

    # Every pre-existing suggestions column is untouched on every row, and the new columns
    # are NULL (nothing was backfilled into them).
    assert _suggestion_snapshot(engine) == before
    with engine.connect() as conn:
        filled = conn.execute(
            text(
                "SELECT count(*) FROM suggestions WHERE turn_id IS NOT NULL OR because_tropes IS NOT NULL "
                "OR because_title IS NOT NULL OR verdict_at IS NOT NULL OR turn_position IS NOT NULL"
            )
        ).scalar()
    assert filled == 0


def test_upgrade_schema_shape(scratch):
    cfg, engine = scratch
    command.upgrade(cfg, POST)

    insp = inspect(engine)
    assert {c["name"] for c in insp.get_columns("suggestions")} >= _NEW_SUGGESTION_COLS
    assert "turn_id" in {c["name"] for c in insp.get_columns("messages")}
    indexes = {i["name"]: i for i in insp.get_indexes("to_read")}
    assert {"ix_to_read_user_id", "ix_to_read_work_id", "ix_to_read_suggestion_id", "uq_to_read_active"} <= set(indexes)
    assert indexes["uq_to_read_active"]["unique"] is True
    assert indexes["uq_to_read_active"]["column_names"] == ["user_id", "work_id"]
    checks = {c["name"] for c in insp.get_check_constraints("to_read")}
    assert checks == {"ck_to_read_source", "ck_to_read_state"}


def test_active_unique_allows_resolved_duplicates_only(scratch):
    """The partial unique in the migrated database, executed for real: a second ACTIVE row
    for the same (user, work) is refused; resolved rows never collide."""
    from sqlalchemy.exc import IntegrityError

    cfg, engine = scratch
    ids = _seed(engine)
    command.upgrade(cfg, POST)
    work_id = ids["work"]["chat"]  # already has one 'saved' row from the copy

    insert = text(
        "INSERT INTO to_read (id, user_id, work_id, source, state, created_at, updated_at) "
        "VALUES (gen_random_uuid(), :u, :w, 'reader', :state, now(), now())"
    )
    with engine.begin() as conn:
        conn.execute(insert, {"u": ids["user"], "w": work_id, "state": "removed"})
        conn.execute(insert, {"u": ids["user"], "w": work_id, "state": "finished"})
    with pytest.raises(IntegrityError, match="uq_to_read_active"), engine.begin() as conn:
        conn.execute(insert, {"u": ids["user"], "w": work_id, "state": "reading"})
    with pytest.raises(IntegrityError, match="ck_to_read_state"), engine.begin() as conn:
        conn.execute(insert, {"u": ids["user"], "w": ids["work"]["read"], "state": "Unknown"})


def test_downgrade_drops_everything_and_leaves_suggestions_intact(scratch):
    cfg, engine = scratch
    _seed(engine)
    before = _suggestion_snapshot(engine)
    command.upgrade(cfg, POST)

    command.downgrade(cfg, PRE)

    insp = inspect(engine)
    assert "to_read" not in insp.get_table_names()
    assert not _NEW_SUGGESTION_COLS & {c["name"] for c in insp.get_columns("suggestions")}
    assert "turn_id" not in {c["name"] for c in insp.get_columns("messages")}
    assert _suggestion_snapshot(engine) == before
