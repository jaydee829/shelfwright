"""The legacy style archive migration (7178d520873c; GH #72, #82, #178; ADR-087), executed,
and the code that retires the legacy tables, run against the schema BEFORE it (CLAUDE.md
rule 11).

The order in production is: switch STYLE_SCOUT_MODE to tags, deploy this code, back up,
then migrate. So this code serves for a while on a database whose legacy tables are still
live, full of rows, with foreign keys into works, authors and narrators. The fixture builds
exactly that database (a scratch database at the revision before the archive, legacy rows
on a tagged and an untagged work, an author and a narrator), runs every reader and the tag
writer there, then migrates and runs them again, and checks that the legacy data survives
the archive and the downgrade byte for byte."""

from __future__ import annotations

import importlib.util
import os
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from agentic_librarian.api import analysis as analysis_mod
from agentic_librarian.api import auth
from agentic_librarian.api import main as api_main
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID
from agentic_librarian.db import legacy_styles
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.mcp import server
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity
from alembic import command
from test.integration.style_reader_baseline import fake_embed
from test.integration.tag_seed import tag

pytestmark = pytest.mark.db_integration

_PATH = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "7178d520873c_archive_legacy_styles.py"
_spec = importlib.util.spec_from_file_location("archive_legacy_styles", _PATH)
migration = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migration)

POST = migration.revision
PRE = migration.down_revision  # follows a re-point of down_revision
SCRATCH_DB = "alembic_legacy_styles_archive_test"
TABLES = migration.TABLES
EMPTY = {f.name: [] for f in SEED_VOCABULARY.fields_for(Entity.WORK)}
TROPE_REVIEW_COLUMNS = (
    "ALTER TABLE tropes ADD COLUMN status varchar NOT NULL DEFAULT 'approved', ADD COLUMN alias_to uuid, "
    "ADD COLUMN decided_by varchar, ADD COLUMN decided_at timestamptz, ADD COLUMN reason text, "
    "ADD COLUMN created_at timestamptz NOT NULL DEFAULT now()"
)


def _server_url(db_name: str) -> str:
    user = os.getenv("POSTGRES_USER", "librarian")
    password = os.getenv("POSTGRES_PASSWORD", "librarian_secret_password")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    return f"postgresql://{user}:{password}@{host}:{port}/{db_name}"


def _seed(conn) -> dict:
    """Production's shape before the archive: two works (one about to be tagged), an author, a
    narrator, an audiobook edition, a work with nothing but a legacy row, legacy styles on all
    of them (one with an embedding), and both works read by the default reader."""
    ids = {k: uuid4() for k in ("tagged", "untagged", "lonely", "author", "narrator", "edition", "read_edition")}
    ids.update({f"s{i}": uuid4() for i in range(5)})
    conn.execute(
        text(
            "INSERT INTO works (id, title, genres) VALUES (:a, 'Tagged Book', '{Invented}'), "
            "(:b, 'Untagged Book', '{Invented}'), (:c, 'Lonely Book', NULL)"
        ),
        {"a": ids["tagged"], "b": ids["untagged"], "c": ids["lonely"]},
    )
    conn.execute(text("INSERT INTO authors (id, name) VALUES (:id, 'Invented Author')"), {"id": ids["author"]})
    conn.execute(text("INSERT INTO narrators (id, name) VALUES (:id, 'Invented Narrator')"), {"id": ids["narrator"]})
    conn.execute(
        text("INSERT INTO work_contributors (work_id, author_id, role) VALUES (:a, :x, 'Author'), (:b, :x, 'Author')"),
        {"a": ids["tagged"], "b": ids["untagged"], "x": ids["author"]},
    )
    conn.execute(
        text("INSERT INTO editions (id, work_id, format) VALUES (:e, :a, 'audiobook'), (:r, :b, 'ebook')"),
        {"e": ids["edition"], "a": ids["tagged"], "r": ids["read_edition"], "b": ids["untagged"]},
    )
    conn.execute(
        text("INSERT INTO edition_narrators (edition_id, narrator_id) VALUES (:e, :n)"),
        {"e": ids["edition"], "n": ids["narrator"]},
    )
    for i, (category, name) in enumerate(
        [
            ("Work", "breakneck, propulsive, relentless (invented)"),
            ("Work", "quiet; it's a slow book"),  # an apostrophe, as real free text has
            ("Author", "cinematic, vivid, immersive"),
            ("Narrator", "distinct voices"),
            ("Work", "a paragraph only the lonely book has"),
        ]
    ):
        conn.execute(
            text("INSERT INTO styles (id, name, category, description, embedding) VALUES (:id, :n, :c, :d, :e)"),
            {
                "id": ids[f"s{i}"],
                "n": name,
                "c": category,
                "d": "invented" if i == 0 else None,
                "e": str(fake_embed(name)) if i == 0 else None,
            },
        )
    conn.execute(
        text(
            "INSERT INTO work_styles (work_id, style_id, attribute_type) VALUES "
            "(:t, :s0, 'pacing'), (:u, :s1, 'pacing'), (:l, :s4, 'tone')"
        ),
        {
            "t": ids["tagged"],
            "u": ids["untagged"],
            "l": ids["lonely"],
            "s0": ids["s0"],
            "s1": ids["s1"],
            "s4": ids["s4"],
        },
    )
    conn.execute(
        text("INSERT INTO author_styles (author_id, style_id, attribute_type) VALUES (:a, :s, 'tone')"),
        {"a": ids["author"], "s": ids["s2"]},
    )
    conn.execute(
        text(
            "INSERT INTO narrator_styles (narrator_id, style_id, attribute_type) "
            "VALUES (:n, :s, 'voice_differentiation')"
        ),
        {"n": ids["narrator"], "s": ids["s3"]},
    )
    conn.execute(
        text(
            "INSERT INTO reading_history (id, edition_id, user_id, date_completed, user_rating) "
            "VALUES (:h1, :e1, :u, '2020-03-01', 4), (:h2, :e2, :u, '2020-03-02', 5)"
        ),
        {"h1": uuid4(), "h2": uuid4(), "e1": ids["edition"], "e2": ids["read_edition"], "u": DEFAULT_USER_ID},
    )
    return ids


@pytest.fixture()
def scratch(monkeypatch):
    """(alembic config, engine, manager, ids) on a scratch database at the revision before the
    archive, seeded with legacy rows, the tagged work tagged through the service, and every
    reader pointed at it."""
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{SCRATCH_DB}"'))
    url = _server_url(SCRATCH_DB)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, PRE)
    engine = create_engine(url)
    with engine.begin() as conn:
        # The readers now also need the trope review columns of a4ff97e8b8da (GH #204), a later
        # migration than the archive; they are unrelated to the legacy tables, so they are
        # added here by hand, with the migration's defaults, to run this code at PRE and POST.
        conn.execute(text(TROPE_REVIEW_COLUMNS))
        ids = _seed(conn)
    manager = DatabaseManager(url)
    # The tags-mode writer, at the schema before the archive.
    tag(manager, Entity.WORK, ids["tagged"], {"pacing": ["Fast-Paced"], "tone": ["Dark"]})

    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    for module in (api_main, analysis_mod, server):
        monkeypatch.setattr(module, "db_manager", manager)
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=DEFAULT_USER_ID, email=DEFAULT_USER_EMAIL),
    )
    monkeypatch.setattr(server.TropeManager, "_get_embedding", lambda self, t: fake_embed(t))
    monkeypatch.setattr(server, "_embed_style", fake_embed)

    def refuse(model, t):
        raise RuntimeError("no embedding in this test")

    monkeypatch.setattr(server, "get_cached_embedding", refuse)
    yield cfg, engine, manager, ids
    manager.engine.dispose()
    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
    admin.dispose()


def _schema_of(engine, table: str) -> str | None:
    with engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relname = :t AND c.relkind = 'r'"
            ),
            {"t": table},
        ).scalar_one_or_none()


def _legacy_state(engine, schema: str) -> dict:
    """Every row (embedding as text, so vectors compare exactly), column, primary key and index
    of the legacy tables in ``schema``."""
    insp = inspect(engine)
    state = {}
    with engine.connect() as conn:
        for table in TABLES:
            columns = [(c["name"], str(c["type"]), c["nullable"]) for c in insp.get_columns(table, schema=schema)]
            select_list = ", ".join(f"{name}::text" if name == "embedding" else name for name, _type, _null in columns)
            rows = sorted(
                tuple(str(v) for v in row) for row in conn.execute(text(f"SELECT {select_list} FROM {schema}.{table}"))
            )
            state[table] = {
                "columns": columns,
                "rows": rows,
                "pk": insp.get_pk_constraint(table, schema=schema)["constrained_columns"],
                "indexes": sorted(
                    (i["name"], tuple(i["column_names"])) for i in insp.get_indexes(table, schema=schema)
                ),
            }
    return state


def _foreign_keys(engine, schema: str) -> set[tuple]:
    """(table, constraint, referenced schema.table, validated) of every foreign key on the
    legacy tables in ``schema``."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT c.conrelid::regclass::text, c.conname, c.confrelid::regclass::text, c.convalidated "
                "FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid "
                "JOIN pg_namespace n ON n.oid = t.relnamespace "
                "WHERE c.contype = 'f' AND n.nspname = :s AND t.relname = ANY(:tables)"
            ),
            {"s": schema, "tables": list(TABLES)},
        )
        return {tuple(row) for row in rows}


def _comments(engine) -> dict[str, str | None]:
    with engine.connect() as conn:
        return {
            t: conn.execute(text("SELECT obj_description(to_regclass(:t), 'pg_class')"), {"t": t}).scalar()
            for t in [f"{migration.ARCHIVE_SCHEMA}.{t}" for t in TABLES]
        }


def _revision(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def _reader_outputs(ids) -> dict:
    """What every style reader returns: the works list, the Analysis style fields, the
    Librarian's work details for both works, and a style search."""
    client = TestClient(api_main.app)
    works = {row["title"]: row["styles"] for row in client.get("/api/works", params={"limit": 200}).json()}
    analysis = client.get("/api/analysis").json()
    return {
        "works": works,
        "radar": analysis["style_radar"],
        "cloud": analysis["style_cloud"],
        "details_tagged": server.get_work_details(str(ids["tagged"]))["styles"],
        "details_untagged": server.get_work_details(str(ids["untagged"]))["styles"],
        "search": [
            row["title"] for row in server.search_internal_database(target_tropes=[], target_styles=["Fast-Paced"])
        ],
    }


EXPECTED_READS = {
    "works": {
        "Tagged Book": [{"attribute": "pacing", "name": "Fast-Paced"}, {"attribute": "tone", "name": "Dark"}],
        "Untagged Book": [],  # its legacy pacing row is never read
        "Lonely Book": [],
    },
    "radar": {
        "pace": 1.0,
        "density": None,
        "depth": None,
        "inner_focus": None,
        "humor": None,
        "warmth": None,
        "lexicon": None,
        "world_building": None,
    },
    "cloud": [{"name": "Dark", "count": 1}],  # not the author's legacy "cinematic, vivid, immersive"
    "details_tagged": {**EMPTY, "pacing": ["Fast-Paced"], "tone": ["Dark"]},
    "details_untagged": EMPTY,  # no free text from its own or its author's legacy rows
    "search": ["Tagged Book"],
}


def test_before_the_archive_every_reader_reads_tags_only_and_nothing_touches_the_legacy_rows(scratch):
    cfg, engine, _manager, ids = scratch
    live = "public"
    before = _legacy_state(engine, live)
    assert {t: len(before[t]["rows"]) for t in TABLES} == {
        "styles": 5,
        "author_styles": 1,
        "narrator_styles": 1,
        "work_styles": 3,
    }

    assert _reader_outputs(ids) == EXPECTED_READS

    assert _legacy_state(engine, live) == before
    assert _revision(engine) == PRE


def test_before_the_archive_a_delete_of_an_entity_with_legacy_rows_is_refused_by_name(scratch):
    _cfg, _engine, manager, ids = scratch
    with manager.get_session() as session:
        assert legacy_styles.live_legacy_tables(session) == list(legacy_styles.LEGACY_STYLE_TABLES)
        assert legacy_styles.legacy_references(
            session, work_ids=[ids["untagged"], ids["lonely"]], author_ids=[ids["author"]], narrator_ids=[uuid4()]
        ) == {"work_styles": 2, "author_styles": 1}
        with pytest.raises(legacy_styles.LegacyStyleRowsError, match=r"work_styles: 1.*7178d520873c"):
            legacy_styles.refuse_if_referenced(session, work_ids=[ids["lonely"]])
        legacy_styles.refuse_if_referenced(session, work_ids=[uuid4()])  # no legacy row: no refusal


def test_upgrade_archives_every_row_intact_and_drops_only_the_live_foreign_keys(scratch):
    cfg, engine, manager, ids = scratch
    before = _legacy_state(engine, "public")
    fks_before = _foreign_keys(engine, "public")
    assert fks_before == {
        ("author_styles", "author_styles_author_id_fkey", "authors", True),
        ("author_styles", "author_styles_style_id_fkey", "styles", True),
        ("narrator_styles", "narrator_styles_narrator_id_fkey", "narrators", True),
        ("narrator_styles", "narrator_styles_style_id_fkey", "styles", True),
        ("work_styles", "work_styles_work_id_fkey", "works", True),
        ("work_styles", "work_styles_style_id_fkey", "styles", True),
    }

    command.upgrade(cfg, POST)

    assert _revision(engine) == POST
    assert {t: _schema_of(engine, t) for t in TABLES} == dict.fromkeys(TABLES, "archive")
    assert _legacy_state(engine, "archive") == before  # rows, columns, keys and indexes
    assert _foreign_keys(engine, "archive") == {
        ("archive.author_styles", "author_styles_style_id_fkey", "archive.styles", True),
        ("archive.narrator_styles", "narrator_styles_style_id_fkey", "archive.styles", True),
        ("archive.work_styles", "work_styles_style_id_fkey", "archive.styles", True),
    }
    today = datetime.now(UTC).date()
    expected_comment = (
        f"Legacy free-text style data (GH #72), archived {today.isoformat()}, retention until 2027-06-15; "
        "drop only with the owner's approval (ADR-087)."
    )
    assert _comments(engine) == {f"archive.{t}": expected_comment for t in TABLES}
    assert date(2027, 6, 15) == migration.RETENTION_UNTIL
    # The readers answer exactly as they did on the schema before.
    assert _reader_outputs(ids) == EXPECTED_READS
    with manager.get_session() as session:
        assert legacy_styles.live_legacy_tables(session) == []
        legacy_styles.refuse_if_referenced(session, work_ids=[ids["lonely"]])  # nothing live to protect


def test_once_archived_a_live_row_can_be_deleted_and_its_archived_rows_stay(scratch):
    cfg, engine, _manager, ids = scratch
    command.upgrade(cfg, POST)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM works WHERE id = :id"), {"id": ids["lonely"]})
        kept = conn.execute(
            text("SELECT count(*) FROM archive.work_styles WHERE work_id = :id"), {"id": ids["lonely"]}
        ).scalar_one()
    assert kept == 1


def test_downgrade_restores_the_tables_their_foreign_keys_and_no_comment(scratch):
    cfg, engine, _manager, _ids = scratch
    before = _legacy_state(engine, "public")
    fks_before = _foreign_keys(engine, "public")
    command.upgrade(cfg, POST)

    command.downgrade(cfg, PRE)

    assert _revision(engine) == PRE
    assert {t: _schema_of(engine, t) for t in TABLES} == dict.fromkeys(TABLES, "public")
    assert _legacy_state(engine, "public") == before
    assert _foreign_keys(engine, "public") == fks_before  # same names, validated
    with engine.connect() as conn:
        assert {
            t: conn.execute(text("SELECT obj_description(to_regclass(:t), 'pg_class')"), {"t": t}).scalar()
            for t in TABLES
        } == dict.fromkeys(TABLES)
        assert conn.execute(text("SELECT to_regnamespace('archive')")).scalar() is None
    # And the round trip can be repeated.
    command.upgrade(cfg, POST)
    assert _legacy_state(engine, "archive") == before


def test_downgrade_keeps_archived_rows_whose_owner_was_deleted_and_enforces_the_key_for_new_rows(scratch):
    cfg, engine, _manager, ids = scratch
    command.upgrade(cfg, POST)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM works WHERE id = :id"), {"id": ids["lonely"]})

    command.downgrade(cfg, PRE)

    fks = _foreign_keys(engine, "public")
    assert ("work_styles", "work_styles_work_id_fkey", "works", False) in fks  # NOT VALID: an orphan exists
    assert ("author_styles", "author_styles_author_id_fkey", "authors", True) in fks
    assert ("narrator_styles", "narrator_styles_narrator_id_fkey", "narrators", True) in fks
    with engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM work_styles WHERE work_id = :id"), {"id": ids["lonely"]}
            ).scalar_one()
            == 1
        )
    with pytest.raises(IntegrityError, match="work_styles_work_id_fkey"), engine.begin() as conn:
        conn.execute(
            text("INSERT INTO work_styles (work_id, style_id, attribute_type) VALUES (:w, :s, 'tone')"),
            {"w": uuid4(), "s": ids["s1"]},
        )
