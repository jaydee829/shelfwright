"""The prompt-versions migration (b8c9d0e1f2a3; GH #14, ADR-079), executed, and the
operator tools that can run before it, run against the schema before it (CLAUDE.md rule 11).

The branch's `StyleScoutRecord` model already has `prompt_versions`, so loading that entity
against a database at `a7b8c9d0e1f2` fails with UndefinedColumn. The works merge, the
plain style-row delete and the style rollback must therefore reach `style_scout_records`
by column-explicit statements only. The fixture below takes the session test database
back to `a7b8c9d0e1f2` (the true pre-state: the style tables exist, the column does not),
runs each tool's dry run and apply there, and returns to head whatever happened. Every
state read in these tests is column-explicit too, for the same reason."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select, text

from agentic_librarian.db.models import (
    EditionStyleTag,
    StyleScoutRecord,
    StyleVocabularyTag,
    Work,
    WorkStyleTag,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import dedup_backfill as db_
from agentic_librarian.etl import style_rollback as rb
from agentic_librarian.etl import style_tag_merge
from agentic_librarian.style_vocab.vocabulary import Entity
from alembic import command
from test.integration.test_style_tag_merge_db import CAST, FAST, SLOW, _duplicate_works, _plan_and_report, _tag

pytestmark = pytest.mark.db_integration

PRE = "a7b8c9d0e1f2"
POST = "b8c9d0e1f2a3"
SCRATCH_DB = "alembic_style_prompt_versions_test"
_RECORD_OWNERS = ("work_id", "author_id", "narrator_id", "edition_id")


def _columns(engine_or_conn) -> dict[str, dict]:
    return {c["name"]: c for c in inspect(engine_or_conn).get_columns("style_scout_records")}


def _records(session) -> set[tuple]:
    """(owner column, owner, outcome) of every scout record, column-explicit."""
    columns = [getattr(StyleScoutRecord, owner) for owner in _RECORD_OWNERS]
    out = set()
    for row in session.execute(select(*columns, StyleScoutRecord.outcome)):
        owner = next(i for i in range(len(_RECORD_OWNERS)) if row[i] is not None)
        out.add((_RECORD_OWNERS[owner], row[owner], row.outcome))
    return out


def _links(session, model, owner: str) -> set[tuple]:
    rows = session.execute(
        select(getattr(model, owner), StyleVocabularyTag.name).join(
            StyleVocabularyTag, StyleVocabularyTag.id == model.vocabulary_id
        )
    )
    return {tuple(row) for row in rows}


# --- the migration, from the revision before it -----------------------------------------------------


def _server_url(db_name: str) -> str:
    user = os.getenv("POSTGRES_USER", "librarian")
    password = os.getenv("POSTGRES_PASSWORD", "librarian_secret_password")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    return f"postgresql://{user}:{password}@{host}:{port}/{db_name}"


@pytest.fixture()
def scratch():
    """(alembic config, engine) on a scratch database at the style-tags revision, holding
    one tagged work's scout record written before prompts were versioned."""
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{SCRATCH_DB}"'))
    url = _server_url(SCRATCH_DB)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, PRE)
    engine = create_engine(url)
    work_id = uuid4()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO works (id, title) VALUES (:id, 'Invented Title')"), {"id": work_id})
        conn.execute(
            text(
                "INSERT INTO style_scout_records (id, work_id, scouted_at, outcome, research_attempts, source_count, "
                "verified, memory_gate, evidence_fields, memory_fields, empty_fields, thin, attempts, research_note) "
                "VALUES (:id, :w, :t, 'tagged', 1, 3, true, 'passed', 6, 1, 7, false, 1, 'An invented note.')"
            ),
            {"id": uuid4(), "w": work_id, "t": datetime(2026, 12, 12, tzinfo=UTC)},
        )
    yield cfg, engine
    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
    admin.dispose()


def _rows(engine) -> list[tuple]:
    columns = "id, work_id, scouted_at, outcome, evidence_fields, memory_fields, research_note, attempts"
    with engine.connect() as conn:
        return [tuple(row) for row in conn.execute(text(f"SELECT {columns} FROM style_scout_records"))]


def test_upgrade_adds_the_nullable_column_and_leaves_existing_records_null(scratch):
    cfg, engine = scratch
    before = _rows(engine)
    assert "prompt_versions" not in _columns(engine)

    command.upgrade(cfg, POST)

    column = _columns(engine)["prompt_versions"]
    assert column["nullable"] is True
    assert str(column["type"]) == "JSONB"
    assert column["default"] is None
    assert _rows(engine) == before
    with engine.connect() as conn:
        assert conn.execute(text("SELECT prompt_versions FROM style_scout_records")).scalars().all() == [None]
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == POST


def test_downgrade_drops_only_the_column_and_upgrade_restores_it(scratch):
    cfg, engine = scratch
    before = _rows(engine)
    columns_before = set(_columns(engine))
    command.upgrade(cfg, POST)
    with engine.begin() as conn:
        conn.execute(text("""UPDATE style_scout_records SET prompt_versions = '{"research_work": 1}'"""))

    command.downgrade(cfg, PRE)

    assert set(_columns(engine)) == columns_before
    assert _rows(engine) == before

    command.upgrade(cfg, POST)

    assert set(_columns(engine)) == columns_before | {"prompt_versions"}
    assert _rows(engine) == before


# --- the operator tools that can run before it (rule 11) --------------------------------------------


@pytest.fixture
def pre_state(db_url):
    """Seed tags and scout records at head, then take the test database back to the
    style-tags revision (no `prompt_versions`), hand over a manager, and return to head."""
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", db_url)
    holder: dict = {}

    def seed(build):
        manager = DatabaseManager(db_url)
        try:
            with manager.get_session() as session:
                holder["ids"] = build(session)
        finally:
            manager.engine.dispose()
        command.downgrade(cfg, PRE)
        holder["manager"] = DatabaseManager(db_url)
        return holder["manager"], holder["ids"]

    try:
        yield seed
    finally:
        if "manager" in holder:
            holder["manager"].engine.dispose()
        command.upgrade(cfg, "head")


def _seed_duplicates(session) -> dict:
    ids = _duplicate_works(session)
    _tag(session, Entity.WORK, ids["loser"], SLOW)
    _tag(session, Entity.EDITION, ids["loser_audio"], CAST)
    _tag(session, Entity.WORK, ids["unrelated"], FAST)
    _tag(session, Entity.AUTHOR, ids["ann"], FAST)
    return ids


def test_the_fixture_really_is_the_schema_before_this_migration(pre_state):
    manager, _ids = pre_state(_seed_duplicates)
    with manager.get_session() as session:
        assert "prompt_versions" not in _columns(session.connection())
        assert style_tag_merge.has_style_tables(session)
        # Loading the entity is exactly what fails here: the guard rule 11 exists for.
        with pytest.raises(Exception, match="prompt_versions"):
            session.execute(select(StyleScoutRecord)).first()
        session.rollback()


def test_works_merge_plans_and_applies_its_style_moves_on_the_pre_migration_schema(pre_state, tmp_path):
    manager, ids = pre_state(_seed_duplicates)
    with manager.get_session() as session:
        compositions, report = _plan_and_report(session, tmp_path)
        (comp,) = compositions
        assert [(op.operation, op.loser_id) for op in comp.style_tag_ops] == [("move", ids["loser"])]

        applied = db_.apply_works_merge(session, report)
        session.flush()

        assert (applied["move_style_tags"], applied["drop_style_tags"]) == (2, 0)
        assert applied["recompute_author_profile"] == 1
        assert session.execute(select(Work.id).where(Work.id == ids["loser"])).first() is None
        assert _records(session) == {
            ("work_id", ids["survivor"], "tagged"),
            ("edition_id", ids["survivor_audio"], "tagged"),
            ("work_id", ids["unrelated"], "tagged"),
            ("author_id", ids["ann"], "tagged"),
        }
        assert _links(session, WorkStyleTag, "work_id") == {
            (ids["survivor"], "Slow-Burn"),
            (ids["survivor"], "Hopeful"),
            (ids["unrelated"], "Brisk"),
            (ids["unrelated"], "Dark"),
        }
        assert _links(session, EditionStyleTag, "edition_id") == {(ids["survivor_audio"], "Full Cast")}


def test_a_plain_delete_drops_style_rows_on_the_pre_migration_schema(pre_state):
    manager, ids = pre_state(_seed_duplicates)
    with manager.get_session() as session:
        planned = style_tag_merge.plan_deletes(session, Entity.WORK, [ids["unrelated"], ids["another"]])
        assert [(op.operation, op.loser_id, op.links) for op in planned] == [("drop", ids["unrelated"], 2)]

        assert style_tag_merge.apply_deletes(session, Entity.WORK, [ids["unrelated"], ids["another"]]) == 1

        assert ("work_id", ids["unrelated"], "tagged") not in _records(session)
        assert not {row for row in _links(session, WorkStyleTag, "work_id") if row[0] == ids["unrelated"]}
        assert ("work_id", ids["loser"], "tagged") in _records(session)


def test_the_style_rollback_plans_and_applies_on_the_pre_migration_schema(pre_state):
    manager, ids = pre_state(_seed_duplicates)
    since, until = datetime.now(UTC) - timedelta(hours=1), datetime.now(UTC) + timedelta(hours=1)
    with manager.get_session() as session:
        entities = rb.plan_rollback(session, since, until)
    expected = tuple(
        sorted(
            [
                ("works", str(ids["loser"])),
                ("works", str(ids["unrelated"])),
                ("editions", str(ids["loser_audio"])),
                ("authors", str(ids["ann"])),
            ]
        )
    )
    assert entities == expected
    report = rb.RollbackReport(datetime.now(UTC).isoformat(), "test", since, until, entities)

    with manager.get_session() as session:
        counts = rb.apply_rollback(session, report)

    # Ann (scouted, and author of the loser) and Other (author of the unrelated work).
    assert counts == {"entities": 4, "links_deleted": 2 + 1 + 2 + 2, "records_deleted": 4, "authors_recomputed": 2}
    with manager.get_session() as session:
        assert _records(session) == set()
        assert _links(session, WorkStyleTag, "work_id") == set()
