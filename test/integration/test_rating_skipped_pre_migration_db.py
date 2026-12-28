"""GH #334, CLAUDE.md rule 11: the catalog tools on the schema BEFORE migration a3b4c5d6e7f8,
where `reading_history` has no `rating_skipped_at`.

The works merge and the dedup gate load `ReadingHistory` as an entity, move and delete its rows, and
are run from a newer checkout against whatever prod is at. The model maps the new column `deferred`
so that none of that names it. If it ever does, the statement fails here with UndefinedColumn, in
the round trip the operator runs: the dry run, then the apply with the report it wrote.

The fixture takes the test database back one revision, which drops the column and nothing else."""

from __future__ import annotations

import importlib.util
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import Author, Edition, User, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import dedup_backfill as db_
from alembic import command
from test.integration.constraint_helpers import drop_unique_indexes, recreate_unique_indexes

pytestmark = pytest.mark.db_integration

PRE = "f2a3b4c5d6e7"
ME = DEFAULT_USER_ID
_REPO = Path(__file__).resolve().parents[2]
_DUPLICATES_NEED = ["uq_editions_work_format", "uq_reading_history_user_edition_date"]

_spec = importlib.util.spec_from_file_location("clean_catalog", _REPO / "scripts" / "clean_catalog.py")
clean_catalog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(clean_catalog)


def _alembic(db_url: str) -> Config:
    # Absolute paths: a test here changes the working directory, and the teardown runs before that
    # is undone (test_series_pre_migration_db.py has the story).
    cfg = Config(str(_REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(_REPO / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.fixture
def pre_migration(db_url, monkeypatch, tmp_path) -> Iterator[DatabaseManager]:
    """A manager on the test database without the column, the CLI pointed at it, and its reports
    kept out of the repo. The database is back at head afterwards, whatever the test did."""
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    monkeypatch.setattr(clean_catalog, "resolve_database_url", lambda: db_url)
    monkeypatch.setattr(clean_catalog, "is_prod_url", lambda url: True)
    monkeypatch.chdir(tmp_path)
    cfg = _alembic(db_url)
    command.downgrade(cfg, PRE)
    try:
        manager = DatabaseManager(db_url)
        try:
            yield manager
        finally:
            manager.engine.dispose()
    finally:
        command.upgrade(cfg, "head")


@pytest.fixture
def duplicates_allowed(pre_migration, db_url) -> Iterator[None]:
    """Without the two unique indexes the dedup gate's rows would break. They are put back on empty
    tables, so a failed test cannot leave rows behind that the indexes refuse."""
    engine = create_engine(db_url)
    with engine.begin() as connection:
        drop_unique_indexes(connection, _DUPLICATES_NEED)
    try:
        yield
    finally:
        with engine.begin() as connection:
            connection.execute(text("TRUNCATE editions, reading_history CASCADE"))
            recreate_unique_indexes(connection, _DUPLICATES_NEED)
        engine.dispose()


def _columns(manager: DatabaseManager) -> set[str]:
    with manager.engine.connect() as connection:
        return {c["name"] for c in inspect(connection).get_columns("reading_history")}


def _read(session: Session, edition: Edition, on: str, *, user: UUID = ME, rating: int | None = None) -> UUID:
    """A row as prod already holds it. Raw SQL: an ORM INSERT names every mapped column."""
    entry_id = uuid4()
    session.execute(
        text(
            "INSERT INTO reading_history (id, edition_id, user_id, date_completed, user_rating)"
            " VALUES (:id, :edition, :user, :on, :rating)"
        ),
        {"id": entry_id, "edition": edition.id, "user": user, "on": date.fromisoformat(on), "rating": rating},
    )
    return entry_id


def _reads(manager: DatabaseManager) -> set[tuple]:
    with manager.engine.connect() as connection:
        rows = connection.execute(
            text("SELECT id, edition_id, user_id, date_completed, user_rating FROM reading_history")
        )
        return {tuple(row) for row in rows}


def test_the_fixture_drops_the_column_and_nothing_else(pre_migration):
    from agentic_librarian.db.models import ReadingHistory

    assert _columns(pre_migration) == {c.name for c in ReadingHistory.__table__.columns} - {"rating_skipped_at"}


def test_the_works_merge_moves_and_drops_reads_without_the_column(pre_migration, tmp_path, capsys):
    """Two works that are one book, each with an ebook edition: the loser's reads move to the
    survivor's edition, except the one the survivor has already."""
    with pre_migration.get_session() as session:
        friend = User(email="friend@example.com")
        author = Author(name="Casual Farmer")
        survivor = Work(title="Beware of Chicken", deep_enriched_at=datetime(2026, 6, 12, tzinfo=UTC))
        loser = Work(title="Beware of Chicken")
        session.add_all([friend, author, survivor, loser])
        session.flush()
        editions = [Edition(work_id=w.id, isbn_13="9781039452275", format="ebook") for w in (survivor, loser)]
        session.add_all(editions)
        session.add_all([WorkContributor(work_id=w.id, author_id=author.id, role="Author") for w in (survivor, loser)])
        session.flush()
        kept_edition, lost_edition = editions
        kept = _read(session, kept_edition, "2023-01-01", rating=4)
        double = _read(session, lost_edition, "2023-01-01")
        moved = _read(session, lost_edition, "2024-05-05", rating=2)
        theirs = _read(session, lost_edition, "2024-03-01", user=friend.id, rating=5)
        kept_edition_id, loser_id, friend_id = kept_edition.id, loser.id, friend.id

    assert clean_catalog.main(["--merge-works"]) == 0
    (report,) = (tmp_path / "data" / "reports").glob("works-merge-*.txt")
    tokens = db_.parse_works_merge_report(report.read_text(encoding="utf-8"))
    assert {t for t in tokens if "_read:" in t} == {
        f"repoint_read:{moved}", f"repoint_read:{theirs}", f"drop_duplicate_read:{double}",
    }  # fmt: skip
    capsys.readouterr()

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", str(report)]) == 0
    applied = capsys.readouterr().out.splitlines()
    for operation, times in (("repoint_read", 2), ("drop_duplicate_read", 1), ("delete_work", 1), ("skipped_stale", 0)):
        assert f"  {operation:32} {times}" in applied
    assert _reads(pre_migration) == {
        (kept, kept_edition_id, ME, date(2023, 1, 1), 4),
        (moved, kept_edition_id, ME, date(2024, 5, 5), 2),
        (theirs, kept_edition_id, friend_id, date(2024, 3, 1), 5),
    }
    with pre_migration.engine.connect() as connection:
        assert loser_id not in set(connection.execute(text("SELECT id FROM works")).scalars())


def test_the_dedup_gate_merges_editions_and_drops_double_reads_without_the_column(
    pre_migration, duplicates_allowed, tmp_path, capsys
):
    """Both of the gate's classes that load history rows: two editions of one format, and one read
    recorded twice."""
    with pre_migration.get_session() as session:
        first, second = Work(title="Two ebook editions"), Work(title="One read, recorded twice")
        session.add_all([first, second])
        session.flush()
        kept_edition, lost_edition = (
            Edition(work_id=first.id, format="ebook"),
            Edition(work_id=first.id, format="ebook"),
        )
        other = Edition(work_id=second.id, format="ebook")
        session.add_all([kept_edition, lost_edition, other])
        session.flush()
        kept = {_read(session, kept_edition, "2024-01-01", rating=3), _read(session, kept_edition, "2024-03-01")}
        moved = _read(session, lost_edition, "2024-02-01", rating=5)
        doubles = sorted((_read(session, other, "2020-05-01"), _read(session, other, "2020-05-01")), key=str)
        kept_edition_id, lost_edition_id, other_id = kept_edition.id, lost_edition.id, other.id

    assert clean_catalog.main(["--dedup-for-constraints", "--dry-run"]) == 0
    (report,) = (tmp_path / "data" / "reports").glob("dedup-*.txt")
    plan = report.read_text(encoding="utf-8")
    assert str(lost_edition_id) in plan and str(doubles[1]) in plan
    capsys.readouterr()

    assert clean_catalog.main(["--dedup-for-constraints", "--apply", "--yes", "--report", str(report)]) == 0
    assert "REFUSING" not in capsys.readouterr().out
    after = _reads(pre_migration)
    assert {(row[0], row[1]) for row in after} == {
        *((entry, kept_edition_id) for entry in kept), (moved, kept_edition_id), (doubles[0], other_id),
    }  # fmt: skip
    assert {row[0]: row[4] for row in after}[moved] == 5
    with pre_migration.get_session() as session:
        left = db_.plan_dedup(session).summary()
    assert (left["duplicate_editions"], left["duplicate_reading_history"]) == (0, 0)


def test_the_database_is_back_at_head_after_the_tests_above(db_url):
    """Checked from outside the fixture: at the earlier revision every later test would fail."""
    manager = DatabaseManager(db_url)
    try:
        assert "rating_skipped_at" in _columns(manager)
        with manager.engine.connect() as connection:
            at = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
            indexes = {i["name"] for t in ("editions", "reading_history") for i in inspect(connection).get_indexes(t)}
        assert at == ScriptDirectory.from_config(_alembic(db_url)).get_current_head()
        assert set(_DUPLICATES_NEED) <= indexes
    finally:
        manager.engine.dispose()
