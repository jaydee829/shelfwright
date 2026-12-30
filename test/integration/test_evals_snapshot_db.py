"""Snapshot -> template -> per-run databases, end to end on a local Postgres.

A small source database stands in for prod. Every database this test touches is its own
(``eval_test_...``, ``eval_base_20000101``, ``eval_run_test_...``) and is dropped afterwards.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

from agentic_librarian.evals import snapshot
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.guard import assert_not_cloud_sql
from agentic_librarian.evals.tables import CATALOG_TABLES, READER_TABLES
from alembic import command

pytestmark = pytest.mark.db_integration

SOURCE_DB = "eval_test_snapshot_source"
SNAPSHOT_ID = "20000101"
TEMPLATE = f"eval_base_{SNAPSHOT_ID}"
RUN_A = "test_snapshot_a"
RUN_B = "test_snapshot_b"
MIGRATE_RUN = "test_migrate_head"
OURS = (SOURCE_DB, TEMPLATE, f"eval_run_{RUN_A}", f"eval_run_{RUN_B}", f"eval_run_{MIGRATE_RUN}")


REPO_ROOT = Path(__file__).resolve().parents[2]


def _alembic_config() -> Config:
    """The repo's Alembic config, independent of the directory pytest runs from."""
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    return cfg


def _server_url(db_name: str) -> str:
    user = os.getenv("POSTGRES_USER", "librarian")
    password = os.getenv("POSTGRES_PASSWORD", "librarian_secret_password")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    return f"postgresql://{user}:{password}@{host}:{port}/{db_name}"


def _drop_ours(admin: Engine) -> None:
    with admin.connect() as conn:
        for name in OURS:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def _engine(url: str) -> Engine:
    # NullPool: a pooled connection left open on the template would block CREATE ... TEMPLATE.
    return create_engine(url, poolclass=NullPool)


def _embedding(seed: int) -> str:
    return "[" + ",".join(repr(round((seed + i) / 7.0, 6)) for i in range(1536)) + "]"


def _seed(conn) -> dict[str, object]:
    ids = {name: uuid4() for name in ("w1", "w2", "a1", "e1", "n1", "t1", "t2")}
    conn.execute(
        text(
            "INSERT INTO works (id, title, original_publication_year, description, genres, moods, deep_enriched_at) "
            "VALUES (:w1, 'The First Work', 1999, 'Quotes \"\" and a\ttab', ARRAY['Fantasy', 'Romance'], "
            "ARRAY['dark'], '2026-03-04 05:06:07.123456+00'), "
            "(:w2, 'Second, with comma', NULL, NULL, NULL, '{}', NULL)"
        ),
        ids,
    )
    conn.execute(text("INSERT INTO authors (id, name, bio) VALUES (:a1, 'Ann Author', NULL)"), ids)
    conn.execute(
        text("INSERT INTO work_contributors (work_id, author_id, role) VALUES (:w1, :a1, 'Primary')"),
        ids,
    )
    conn.execute(
        text(
            "INSERT INTO editions (id, work_id, isbn_13, format, page_count, publication_date) "
            "VALUES (:e1, :w1, '9780000000001', NULL, 320, '2001-02-03')"
        ),
        ids,
    )
    conn.execute(text("INSERT INTO narrators (id, name) VALUES (:n1, 'Ned Narrator')"), ids)
    conn.execute(text("INSERT INTO edition_narrators (edition_id, narrator_id) VALUES (:e1, :n1)"), ids)
    conn.execute(
        text(
            "INSERT INTO tropes (id, name, description, embedding, status) VALUES "
            "(:t1, 'Found Family', 'A chosen family', CAST(:emb AS vector), 'approved')"
        ),
        {**ids, "emb": _embedding(1)},
    )
    conn.execute(
        text(
            "INSERT INTO tropes (id, name, embedding, status, alias_to, decided_by, decided_at, reason) VALUES "
            "(:t2, 'Found-Family', NULL, 'rejected', :t1, 'owner', '2026-01-01T00:00:00Z', 'duplicate')"
        ),
        ids,
    )
    conn.execute(
        text(
            "INSERT INTO work_tropes (work_id, trope_id, relevance_score, justification) "
            "VALUES (:w1, :t1, 0.8333333333333334, 'because')"
        ),
        ids,
    )
    conn.execute(
        text(
            "INSERT INTO style_scout_records (id, work_id, scouted_at, outcome, search_fired, search_queries, "
            "research_attempts, source_count, verified, memory_gate, evidence_fields, memory_fields, "
            "empty_fields, thin, attempts, prompt_versions) VALUES (:id, :w1, '2026-05-06T07:08:09+02:00', "
            "'tagged', true, CAST(:queries AS jsonb), 1, 3, true, 'passed', 4, 0, 1, false, 1, "
            "CAST(:versions AS jsonb))"
        ),
        {
            **ids,
            "id": uuid4(),
            "queries": json.dumps(["first query", 'with "quotes"', "ünïcode"]),
            "versions": json.dumps({"style_scout.md": 3, "nested": {"a": [1, 2]}}),
        },
    )
    # Reader rows on the source must never reach the template.
    conn.execute(
        text(
            "INSERT INTO reading_history (id, edition_id, user_id, date_completed, user_rating) "
            "SELECT :h, :e1, id, '2020-03-01', 4 FROM users LIMIT 1"
        ),
        {**ids, "h": uuid4()},
    )
    return ids


def _rows(url: str, table: str, columns: tuple[str, ...]) -> list[str]:
    column_list = ", ".join(f'"{column}"' for column in columns)
    engine = _engine(url)
    try:
        with engine.connect() as conn:
            return sorted(conn.execute(text(f'SELECT ROW({column_list})::text FROM "public"."{table}"')).scalars())
    finally:
        engine.dispose()


def _scalar(url: str, sql: str) -> object:
    engine = _engine(url)
    try:
        with engine.connect() as conn:
            return conn.execute(text(sql)).scalar()
    finally:
        engine.dispose()


def _database_exists(admin: Engine, name: str) -> bool:
    with admin.connect() as conn:
        return bool(conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}).scalar())


@pytest.fixture()
def source(monkeypatch: pytest.MonkeyPatch):
    """(admin engine, admin URL, source URL) with a seeded source database at head."""
    admin_url = _server_url("postgres")
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    _drop_ours(admin)
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{SOURCE_DB}"'))
    source_url = _server_url(SOURCE_DB)
    cfg = _alembic_config()
    cfg.set_main_option("sqlalchemy.url", source_url)
    command.upgrade(cfg, "head")
    engine = _engine(source_url)
    with engine.begin() as conn:
        _seed(conn)
    engine.dispose()
    monkeypatch.setattr(snapshot, "_utcnow", lambda: datetime(2000, 1, 1, 12, 0, tzinfo=UTC))
    yield admin, admin_url, source_url
    _drop_ours(admin)
    admin.dispose()


def test_snapshot_restore_and_run_databases_round_trip(source, tmp_path: Path) -> None:
    admin, admin_url, source_url = source
    # The Cloud SQL fingerprint must pass on a stock local Postgres, or every entry point refuses.
    with admin.connect() as conn:
        assert_not_cloud_sql(conn)
    assert _scalar(source_url, "SELECT count(*) FROM reading_history") == 1
    assert _scalar(source_url, "SELECT count(*) FROM users") >= 1

    manifest = snapshot.take_snapshot(source_url, tmp_path, dry_run=False)

    assert manifest.snapshot_id == SNAPSHOT_ID
    assert set(manifest.tables) == CATALOG_TABLES
    assert manifest.absent_tables == ()
    head = _scalar(source_url, "SELECT version_num FROM alembic_version")
    assert manifest.prod_alembic_revision == head
    assert manifest.catalog_row_counts["works"] == 2
    assert manifest.catalog_row_counts["tropes"] == 2
    assert manifest.catalog_row_counts["style_vocabulary"] > 0

    template = snapshot.restore_template(tmp_path / SNAPSHOT_ID, admin_url)
    assert template == TEMPLATE
    template_url = _server_url(TEMPLATE)

    # Every catalog column, row for row (vectors, JSONB, arrays, timestamptz as text).
    for table in manifest.tables:
        expected = _rows(source_url, table, manifest.columns[table])
        assert len(expected) == manifest.catalog_row_counts[table], table
        assert _rows(template_url, table, manifest.columns[table]) == expected, table
    for table in READER_TABLES:
        assert _scalar(template_url, f'SELECT count(*) FROM "public"."{table}"') == 0, table
    assert _scalar(template_url, "SELECT version_num FROM alembic_version") == head
    assert snapshot.read_manifest(template_url) == manifest
    assert not (tmp_path / f"{SNAPSHOT_ID}.partial").exists()

    run_a = snapshot.create_run_database(admin_url, template, RUN_A)
    run_b = snapshot.create_run_database(admin_url, template, RUN_B)
    engine = _engine(run_a)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO works (id, title) VALUES (:id, 'Only in run A')"), {"id": uuid4()})
    engine.dispose()

    assert _scalar(run_a, "SELECT count(*) FROM works") == 3
    assert _scalar(run_b, "SELECT count(*) FROM works") == 2
    assert _scalar(template_url, "SELECT count(*) FROM works") == 2
    assert snapshot.read_manifest(run_b) == manifest

    snapshot.drop_run_database(admin_url, f"eval_run_{RUN_A}")
    snapshot.drop_run_database(admin_url, f"eval_run_{RUN_B}")
    assert not _database_exists(admin, f"eval_run_{RUN_A}")
    assert not _database_exists(admin, f"eval_run_{RUN_B}")
    assert _database_exists(admin, TEMPLATE)
    assert _database_exists(admin, SOURCE_DB)


# The revision before a4ff97e8b8da: tropes have no review columns yet and trope_decisions /
# trope_digests do not exist, so a source here is a prod that is behind the branch. Nor do
# the series tables of e1f2a3b4c5d6 (GH #300), which came later still.
EARLIER_REVISION = "7178d520873c"
ABSENT_AT_EARLIER_REVISION = ("series", "trope_decisions", "trope_digests", "work_alternative_titles", "work_series")


@pytest.fixture()
def earlier_source(monkeypatch: pytest.MonkeyPatch):
    """(admin engine, admin URL, source URL) with a source database at EARLIER_REVISION."""
    admin_url = _server_url("postgres")
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    _drop_ours(admin)
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{SOURCE_DB}"'))
    source_url = _server_url(SOURCE_DB)
    cfg = _alembic_config()
    cfg.set_main_option("sqlalchemy.url", source_url)
    command.upgrade(cfg, EARLIER_REVISION)
    engine = _engine(source_url)
    with engine.begin() as conn:
        # Column-explicit: these models describe head, not this revision (CLAUDE.md rule 11).
        conn.execute(
            text(
                "INSERT INTO works (id, title, genres) VALUES (:a, 'Behind A', ARRAY['Horror']), (:b, 'Behind B', NULL)"
            ),
            {"a": uuid4(), "b": uuid4()},
        )
        conn.execute(
            text("INSERT INTO tropes (id, name, embedding) VALUES (:t, 'Old Trope', CAST(:emb AS vector))"),
            {"t": uuid4(), "emb": _embedding(3)},
        )
    engine.dispose()
    monkeypatch.setattr(snapshot, "_utcnow", lambda: datetime(2000, 1, 1, 12, 0, tzinfo=UTC))
    yield admin, admin_url, source_url
    _drop_ours(admin)
    admin.dispose()


def test_restore_from_a_source_behind_head_migrates_to_head(earlier_source, tmp_path: Path) -> None:
    admin, admin_url, source_url = earlier_source

    manifest = snapshot.take_snapshot(source_url, tmp_path, dry_run=False)

    assert manifest.prod_alembic_revision == EARLIER_REVISION
    assert manifest.absent_tables == ABSENT_AT_EARLIER_REVISION
    assert "status" not in manifest.columns["tropes"]
    assert set(manifest.tables) == CATALOG_TABLES - set(ABSENT_AT_EARLIER_REVISION)

    template = snapshot.restore_template(tmp_path / SNAPSHOT_ID, admin_url)
    template_url = _server_url(template)

    head = ScriptDirectory.from_config(_alembic_config()).get_current_head()
    assert head != EARLIER_REVISION
    assert _scalar(template_url, "SELECT version_num FROM alembic_version") == head
    for table in manifest.tables:
        expected = _rows(source_url, table, manifest.columns[table])
        assert len(expected) == manifest.catalog_row_counts[table], table
        assert _rows(template_url, table, manifest.columns[table]) == expected, table
    # The head migration ran over the loaded rows: its default reached the copied trope.
    assert _scalar(template_url, "SELECT status FROM tropes WHERE name = 'Old Trope'") == "approved"
    assert _scalar(template_url, "SELECT count(*) FROM trope_decisions") == 0
    for table in READER_TABLES:
        assert _scalar(template_url, f'SELECT count(*) FROM "public"."{table}"') == 0, table
    assert snapshot.read_manifest(template_url) == manifest


def test_restore_refuses_an_existing_template_and_leaves_it(source, tmp_path: Path) -> None:
    admin, admin_url, source_url = source
    snapshot.take_snapshot(source_url, tmp_path, dry_run=False)
    snapshot.restore_template(tmp_path / SNAPSHOT_ID, admin_url)

    with pytest.raises(FileExistsError):
        snapshot.restore_template(tmp_path / SNAPSHOT_ID, admin_url)
    assert _scalar(_server_url(TEMPLATE), "SELECT count(*) FROM works") == 2


def test_failed_restore_drops_the_half_built_template(source, tmp_path: Path) -> None:
    admin, admin_url, source_url = source
    snapshot.take_snapshot(source_url, tmp_path, dry_run=False)
    # A truncated data file: the binary COPY must fail and the template must not survive.
    data = tmp_path / SNAPSHOT_ID / "tropes.copy"
    data.write_bytes(data.read_bytes()[:-40])

    with pytest.raises(Exception):  # noqa: B017 - the driver's error class is not the point
        snapshot.restore_template(tmp_path / SNAPSHOT_ID, admin_url)
    assert not _database_exists(admin, TEMPLATE)


@pytest.fixture()
def run_database():
    """(admin engine, run database URL): an empty ``eval_run_`` database of this test's own."""
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool)
    _drop_ours(admin)
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "eval_run_{MIGRATE_RUN}"'))
    yield admin, _server_url(f"eval_run_{MIGRATE_RUN}")
    _drop_ours(admin)
    admin.dispose()


def test_migrate_run_database_reaches_head(run_database) -> None:
    _, url = run_database
    cfg = _alembic_config()
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, EARLIER_REVISION)
    head = ScriptDirectory.from_config(_alembic_config()).get_current_head()
    assert _scalar(url, "SELECT version_num FROM alembic_version") == EARLIER_REVISION
    assert _scalar(url, "SELECT to_regclass('public.trope_decisions')") is None
    before = os.environ.get("DATABASE_URL")
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level

    revision = snapshot.migrate_run_database(url)

    # alembic/env.py's fileConfig must not have taken over the process's logging.
    assert root.handlers == handlers and root.level == level
    assert revision == head
    assert _scalar(url, "SELECT version_num FROM alembic_version") == head
    assert _scalar(url, "SELECT to_regclass('public.trope_decisions')") is not None
    assert os.environ.get("DATABASE_URL") == before
    # Already at head: a second call changes nothing and still reports it.
    assert snapshot.migrate_run_database(url) == head


def test_template_ahead_of_tree_is_refused(run_database) -> None:
    _, url = run_database
    cfg = _alembic_config()
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    head = ScriptDirectory.from_config(_alembic_config()).get_current_head()
    engine = _engine(url)
    with engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = 'ffffffffffff'"))
    engine.dispose()
    tables_before = _scalar(url, "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")

    with pytest.raises(EvalInputError) as raised:
        snapshot.migrate_run_database(url)

    assert "ffffffffffff" in str(raised.value) and head in str(raised.value)
    assert _scalar(url, "SELECT version_num FROM alembic_version") == "ffffffffffff"
    assert _scalar(url, "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'") == tables_before
