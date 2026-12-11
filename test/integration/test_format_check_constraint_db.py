"""The format CHECK constraints (GH #81, migration f6a7b8c9d0e1), executed.

Two schemas are exercised. The session test database is at head, so the constraints are
tried there directly. The migration itself runs on a scratch database taken to the revision
before it and seeded with raw SQL, which is the state production is in when the operator
runs it (CLAUDE.md rule 11)."""

from __future__ import annotations

import json
import os
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CheckConstraint

from agentic_librarian.core.formats import CANONICAL_FORMATS
from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import Base, Edition, Work
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import format_cleanup
from alembic import command

pytestmark = pytest.mark.db_integration

SCRATCH_DB = "alembic_format_check_test"
PRE = "e5f6a7b8c9d0"
POST = "f6a7b8c9d0e1"

CHECKS = {"editions": "ck_editions_format_canonical", "to_read": "ck_to_read_format_canonical"}
TABLES = tuple(CHECKS)

# Spellings the cleanup found in production, a capitalised canonical value, the old
# "Unknown" placeholder, and the empty string (which is not NULL).
REFUSED = ("e-book", "trade paperback", "Paperback", "EBOOK", "Kindle", "Unknown", "", " ebook")


def _insert(conn, table: str, fmt: str | None, *, user_id=DEFAULT_USER_ID):
    """One row in `table` holding `fmt`, on a new work. Raw SQL, so nothing in the
    application can normalise or refuse the value before the database sees it."""
    work_id, row_id = uuid4(), uuid4()
    conn.execute(text("INSERT INTO works (id, title) VALUES (:id, 'Invented Title')"), {"id": work_id})
    if table == "editions":
        conn.execute(
            text("INSERT INTO editions (id, work_id, format) VALUES (:id, :w, :f)"),
            {"id": row_id, "w": work_id, "f": fmt},
        )
    else:
        conn.execute(
            text(
                "INSERT INTO to_read (id, user_id, work_id, source, state, format, created_at, updated_at) "
                "VALUES (:id, :u, :w, 'reader', 'saved', :f, now(), now())"
            ),
            {"id": row_id, "u": user_id, "w": work_id, "f": fmt},
        )
    return row_id


def _formats(engine, table: str) -> list[str | None]:
    with engine.connect() as conn:
        return sorted(
            (row[0] for row in conn.execute(text(f"SELECT format FROM {table}"))),
            key=lambda value: (value is not None, value or ""),
        )


def _checks(engine, table: str) -> set[str]:
    return {c["name"] for c in inspect(engine).get_check_constraints(table)}


# --- the constraints on the migrated test database ---------------------------------------------


@pytest.fixture
def engine(db_url):
    eng = create_engine(db_url)
    yield eng
    eng.dispose()


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("fmt", [*CANONICAL_FORMATS, None])
def test_accepts_the_four_formats_and_null(engine, table, fmt):
    with engine.begin() as conn:
        _insert(conn, table, fmt)

    assert _formats(engine, table) == [fmt]


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("fmt", REFUSED)
def test_refuses_any_other_value_on_insert(engine, table, fmt):
    with pytest.raises(IntegrityError, match=CHECKS[table]), engine.begin() as conn:
        _insert(conn, table, fmt)

    assert _formats(engine, table) == []


@pytest.mark.parametrize("table", TABLES)
def test_refuses_an_update_away_from_the_four(engine, table):
    with engine.begin() as conn:
        row_id = _insert(conn, table, "ebook")

    with pytest.raises(IntegrityError, match=CHECKS[table]), engine.begin() as conn:
        conn.execute(text(f"UPDATE {table} SET format = 'e-book' WHERE id = :id"), {"id": row_id})

    assert _formats(engine, table) == ["ebook"]


def test_refuses_an_edition_built_through_the_orm(db_url):
    """Code that constructs an Edition without going through `require_format` is the gap
    ADR-074 named; the database now closes it."""
    manager = DatabaseManager(db_url)
    try:
        with pytest.raises(IntegrityError, match=CHECKS["editions"]), manager.get_session() as session:
            work = Work(title="Invented Title")
            session.add(work)
            session.flush()
            session.add(Edition(work_id=work.id, format="Mass Market Paperback"))
            session.flush()
    finally:
        manager.engine.dispose()


def test_every_check_constraint_the_models_declare_is_in_the_database_and_no_other(engine):
    """Autogenerate (test_migrations.py) does not compare CHECK constraints, so this is the
    drift probe for them: by name, for every table."""
    insp = inspect(engine)
    declared = {
        table.name: {c.name for c in table.constraints if isinstance(c, CheckConstraint)}
        for table in Base.metadata.sorted_tables
    }
    in_database = {name: {c["name"] for c in insp.get_check_constraints(name)} for name in declared}

    assert in_database == declared
    assert CHECKS["editions"] in declared["editions"]
    assert CHECKS["to_read"] in declared["to_read"]


def test_format_cleanup_still_runs_with_the_constraints_in_place(engine, db_url, tmp_path, monkeypatch, capsys):
    """The runbook's verify step is a dry run of the cleanup, and an operator may run it
    again after this migration. On the constrained schema it must plan nothing, and applying
    that empty plan must change nothing."""
    monkeypatch.setenv("DATABASE_URL", db_url)
    with engine.begin() as conn:
        for table in TABLES:
            for fmt in (*CANONICAL_FORMATS, None):
                _insert(conn, table, fmt)
    before = {table: _formats(engine, table) for table in TABLES}
    report = tmp_path / "report.json"

    assert format_cleanup.main(["--report", str(report)]) == 0
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["operations"] == {"edition_renames": [], "edition_merges": [], "format_renames": []}
    assert payload["summary"]["unmappable_rows"] == []
    assert "BLOCKED" not in capsys.readouterr().out

    assert format_cleanup.main(["--apply", "--report", str(report)]) == 0
    assert "none are planned now: nothing to do" in capsys.readouterr().out
    assert {table: _formats(engine, table) for table in TABLES} == before
    assert CHECKS["editions"] in _checks(engine, "editions")
    assert CHECKS["to_read"] in _checks(engine, "to_read")


# --- the migration, from the revision before it -------------------------------------------------


def _server_url(db_name: str) -> str:
    user = os.getenv("POSTGRES_USER", "librarian")
    password = os.getenv("POSTGRES_PASSWORD", "librarian_secret_password")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    return f"postgresql://{user}:{password}@{host}:{port}/{db_name}"


@pytest.fixture()
def scratch():
    """(alembic config, engine, user id) on a scratch database migrated to the revision
    before the constraints."""
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{SCRATCH_DB}"'))
    url = _server_url(SCRATCH_DB)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, PRE)
    engine = create_engine(url)
    user_id = uuid4()
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO users (id, email, created_at) VALUES (:id, 'reader@example.test', now())"),
            {"id": user_id},
        )
    yield cfg, engine, user_id
    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
    admin.dispose()


def _revision(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def _seed(engine, user_id, formats_by_table: dict[str, list[str | None]]) -> None:
    with engine.begin() as conn:
        for table, formats in formats_by_table.items():
            for fmt in formats:
                _insert(conn, table, fmt, user_id=user_id)


CLEAN = [*CANONICAL_FORMATS, None, "ebook"]


def test_pre_state_schema_has_no_format_checks(scratch):
    """Guards the fixture: if PRE stopped being the pre-state, the tests below would pass
    against the wrong schema."""
    _cfg, engine, user_id = scratch

    assert _revision(engine) == PRE
    assert not {CHECKS["editions"]} & _checks(engine, "editions")
    assert not {CHECKS["to_read"]} & _checks(engine, "to_read")
    _seed(engine, user_id, {"editions": ["e-book"], "to_read": ["Unknown"]})


def test_upgrade_on_clean_data_adds_both_constraints_validated(scratch):
    cfg, engine, user_id = scratch
    _seed(engine, user_id, {"editions": CLEAN, "to_read": CLEAN})
    before = {table: _formats(engine, table) for table in TABLES}

    command.upgrade(cfg, POST)

    assert _revision(engine) == POST
    assert _checks(engine, "editions") == {CHECKS["editions"]}
    assert _checks(engine, "to_read") == {"ck_to_read_source", "ck_to_read_state", CHECKS["to_read"]}
    with engine.connect() as conn:
        validated = dict(
            conn.execute(
                text("SELECT conname, convalidated FROM pg_constraint WHERE conname = ANY(:names)"),
                {"names": list(CHECKS.values())},
            ).all()
        )
    assert validated == {CHECKS["editions"]: True, CHECKS["to_read"]: True}
    assert {table: _formats(engine, table) for table in TABLES} == before
    for table in TABLES:
        with pytest.raises(IntegrityError, match=CHECKS[table]), engine.begin() as conn:
            _insert(conn, table, "e-book", user_id=user_id)


@pytest.mark.parametrize(
    ("bad", "expected"),
    [
        pytest.param(
            {"editions": ["e-book", "e-book", "Unknown"]},
            ["editions.format: 3 row(s) outside the four formats: 'e-book' (2), 'Unknown' (1)"],
            id="editions",
        ),
        pytest.param(
            {"to_read": ["Paperback"]},
            ["to_read.format: 1 row(s) outside the four formats: 'Paperback' (1)"],
            id="to_read",
        ),
        pytest.param(
            {"editions": ["trade paperback"], "to_read": ["Kindle", ""]},
            [
                "editions.format: 1 row(s) outside the four formats: 'trade paperback' (1)",
                "to_read.format: 2 row(s) outside the four formats: '' (1), 'Kindle' (1)",
            ],
            id="both_tables",
        ),
    ],
)
def test_upgrade_refuses_and_changes_nothing_when_a_row_is_outside_the_four(scratch, bad, expected):
    cfg, engine, user_id = scratch
    _seed(engine, user_id, {"editions": CLEAN, "to_read": CLEAN})
    _seed(engine, user_id, bad)
    before = {table: _formats(engine, table) for table in TABLES}

    with pytest.raises(RuntimeError) as refusal:
        command.upgrade(cfg, POST)

    message = str(refusal.value)
    assert "Refusing to add the book format CHECK constraints; nothing was changed." in message
    for line in expected:
        assert line in message
    for table in set(TABLES) - set(bad):
        assert f"{table}.format" not in message
    assert "docs/runbooks/format-cleanup-81.md" in message

    # One transaction: neither constraint exists, the revision did not move, no row changed.
    assert _revision(engine) == PRE
    assert _checks(engine, "editions") == set()
    assert _checks(engine, "to_read") == {"ck_to_read_source", "ck_to_read_state"}
    assert {table: _formats(engine, table) for table in TABLES} == before


def test_upgrade_succeeds_once_the_bad_rows_are_corrected(scratch):
    cfg, engine, user_id = scratch
    _seed(engine, user_id, {"editions": ["e-book"], "to_read": ["Paperback"]})
    with pytest.raises(RuntimeError, match="Refusing to add the book format CHECK constraints"):
        command.upgrade(cfg, POST)

    with engine.begin() as conn:
        conn.execute(text("UPDATE editions SET format = 'ebook' WHERE format = 'e-book'"))
        conn.execute(text("UPDATE to_read SET format = 'paperback' WHERE format = 'Paperback'"))
    command.upgrade(cfg, POST)

    assert _revision(engine) == POST
    assert CHECKS["editions"] in _checks(engine, "editions")
    assert CHECKS["to_read"] in _checks(engine, "to_read")


def test_downgrade_then_upgrade_round_trip(scratch):
    cfg, engine, user_id = scratch
    _seed(engine, user_id, {"editions": CLEAN, "to_read": CLEAN})
    before = {table: _formats(engine, table) for table in TABLES}
    command.upgrade(cfg, POST)

    command.downgrade(cfg, PRE)

    assert _revision(engine) == PRE
    assert _checks(engine, "editions") == set()
    assert _checks(engine, "to_read") == {"ck_to_read_source", "ck_to_read_state"}
    assert {table: _formats(engine, table) for table in TABLES} == before
    # The downgraded schema takes a variant again, as it did before the migration.
    with engine.begin() as conn:
        variant_id = _insert(conn, "editions", "e-book", user_id=user_id)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM editions WHERE id = :id"), {"id": variant_id})

    command.upgrade(cfg, POST)

    assert _revision(engine) == POST
    assert _checks(engine, "editions") == {CHECKS["editions"]}
    assert _checks(engine, "to_read") == {"ck_to_read_source", "ck_to_read_state", CHECKS["to_read"]}
    assert {table: _formats(engine, table) for table in TABLES} == before
