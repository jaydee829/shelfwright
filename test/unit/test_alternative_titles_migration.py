"""The alternative-titles migration (b4c5d6e7f8a9, GH #373, ADR-136) against the model, without a database.
Executed in CI by the migration chain (test/integration/test_migrations.py compares the migrated schema with the
models) and by test/integration/test_alternative_titles_db.py, which also takes it back down."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CheckConstraint, CreateTable

from agentic_librarian.db import models
from agentic_librarian.enrichment import alternative_titles

REPO = Path(__file__).resolve().parents[2]
FILE = REPO / "alembic" / "versions" / "b4c5d6e7f8a9_work_alternative_titles.py"
TABLE = "work_alternative_titles"


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("under_test_alternative_titles", FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _body(part: str) -> str:
    upgrade, downgrade = FILE.read_text(encoding="utf-8").split("def upgrade()")[1].split("def downgrade()")
    return {"upgrade": upgrade, "downgrade": downgrade}[part]


def test_it_sits_on_top_of_the_rating_skip_under_the_usage_cache_counts(migration):
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    later = [r.revision for r in ScriptDirectory.from_config(config).walk_revisions("b4c5d6e7f8a9", "heads")][:-1]
    # the own-key store (ADR-149), who answered (ADR-146), the usage cache counts (ADR-139)
    assert later == ["f9a0b1c2d3e4", "e8f9a0b1c2d3", "d7e8f9a0b1c2"]
    assert (migration.revision, migration.down_revision) == ("b4c5d6e7f8a9", "a3b4c5d6e7f8")
    assert migration.revision == alternative_titles.MIGRATION
    # Migrate, then deploy (ADR-058): the code is safe before it, but the startup guard still asks for it.
    assert getattr(migration, "POST_DEPLOY", False) is False


def test_it_creates_one_table_and_touches_nothing_that_exists():
    upgrade = _body("upgrade")
    assert re.findall(r"op\.(\w+)\(", upgrade) == ["execute", "create_table"]
    assert re.findall(r"op\.create_table\(\s*\"(\w+)\"", upgrade) == [TABLE]
    for forbidden in (
        "add_column", "alter_column", "drop_column", "drop_table", "create_index", "bulk_insert",
        "UPDATE ", "INSERT ", "DELETE ", "TRUNCATE", "ALTER TABLE",
    ):  # fmt: skip
        assert forbidden not in upgrade, forbidden
    assert re.findall(r"op\.execute\((.+)\)", upgrade) == ["\"SET LOCAL lock_timeout = '5s'\""]


def test_the_downgrade_drops_that_table_and_nothing_else():
    assert re.findall(r"op\.(\w+)\((.+)\)", _body("downgrade")) == [("drop_table", f'"{TABLE}"')]


def test_the_migration_names_every_column_of_the_model():
    created = _body("upgrade").split("op.create_table(")[1]
    assert re.findall(r"sa\.Column\(\"(\w+)\"", created) == [c.name for c in models.Base.metadata.tables[TABLE].columns]


def test_models_and_migration_declare_the_same_check_constraints(migration):
    declared = {
        c.name: str(c.sqltext) for c in models.Base.metadata.tables[TABLE].constraints if isinstance(c, CheckConstraint)
    }
    assert declared == migration.CHECKS
    assert migration.SOURCES == models.ALTERNATIVE_TITLE_SOURCES == alternative_titles.SOURCES


def test_one_row_per_folded_title_per_work_and_no_cascade():
    """The uniqueness rule is the primary key. No ON DELETE (ADR-082's house rule, as `work_series`): a works merge
    whose loser holds an alternative title fails at the delete and rolls back, and nothing removes a title that no
    reviewed plan named (slice 3 moves them)."""
    sql = " ".join(str(CreateTable(models.Base.metadata.tables[TABLE]).compile(dialect=postgresql.dialect())).split())
    assert "PRIMARY KEY (work_id, title_key)" in sql
    assert "CONSTRAINT fk_work_alternative_titles_work_id FOREIGN KEY(work_id) REFERENCES works (id)" in sql
    assert "ON DELETE" not in sql and "ON UPDATE" not in sql
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in sql
    for column in ("title", "title_key", "source", "reason", "report_sha256", "report_location"):
        assert f"{column} " in sql and not models.Base.metadata.tables[TABLE].c[column].nullable, column


def test_no_model_reaches_the_new_table_and_no_column_is_added_to_works():
    """CLAUDE.md rule 11. The works merge deletes a work through the ORM, which loads every collection declared on
    `Work`, and it runs against a database that may not have this table yet."""
    configure_mappers()
    for mapper in models.Base.registry.mappers:
        if mapper.local_table.name == TABLE:
            assert list(mapper.relationships) == []
            continue
        for relationship in mapper.relationships:
            reached = {relationship.mapper.local_table.name}
            if relationship.secondary is not None:
                reached.add(relationship.secondary.name)
            assert TABLE not in reached, f"{mapper.class_.__name__}.{relationship.key}"
    for table in models.Base.metadata.tables.values():
        if table.name != TABLE:
            assert TABLE not in {fk.column.table.name for fk in table.foreign_keys}, table.name
    assert not any("alternative" in column.name for column in models.Work.__table__.columns)


def test_a_row_holds_catalog_data_only():
    columns = {c.name for c in models.Base.metadata.tables[TABLE].columns}
    assert not any("user" in name or "reader" in name for name in columns)
    assert {fk.column.table.name for fk in models.Base.metadata.tables[TABLE].foreign_keys} == {"works"}
