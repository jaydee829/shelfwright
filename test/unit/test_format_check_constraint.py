"""The format CHECK constraints (GH #81, ADR-074) are written in three places: the migration,
the ORM models and `core/formats.py`. Alembic's autogenerate does not compare CHECK
constraints, so the migration drift test cannot see them disagree. These tests can. The
constraints themselves are executed in test/integration/test_format_check_constraint_db.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from agentic_librarian.core.formats import CANONICAL_FORMATS
from agentic_librarian.db import models

REPO = Path(__file__).resolve().parents[2]
REVISION = "f6a7b8c9d0e1"
EXPECTED_SQL = "format IS NULL OR format IN ('ebook', 'audiobook', 'paperback', 'hardcover')"


@pytest.fixture(scope="module")
def migration():
    path = REPO / "alembic" / "versions" / f"{REVISION}_format_check_constraints.py"
    spec = importlib.util.spec_from_file_location("format_check_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_allows_exactly_the_canonical_formats(migration):
    """Fails when `CANONICAL_FORMATS` changes: the database still enforces the old list
    until a new migration replaces the constraints."""
    assert migration.FORMATS == CANONICAL_FORMATS
    assert migration.FORMAT_CHECK == EXPECTED_SQL


def test_models_and_migration_declare_the_same_check(migration):
    assert models.FORMAT_CHECK_SQL == migration.FORMAT_CHECK


@pytest.mark.parametrize(
    ("model", "name"),
    [
        (models.Edition, "ck_editions_format_canonical"),
        (models.ToRead, "ck_to_read_format_canonical"),
    ],
)
def test_model_ddl_carries_the_check(migration, model, name):
    sql = str(CreateTable(model.__table__).compile(dialect=postgresql.dialect()))

    assert f"CONSTRAINT {name} CHECK ({EXPECTED_SQL})" in sql
    assert (model.__tablename__, name) in migration.CONSTRAINTS


def test_migration_is_on_the_single_line_of_history_on_top_of_to_read(migration):
    """It was the head until the style-tags migration (test_style_tags_migration.py pins the
    head now); it must stay an ancestor of whatever the one head is."""
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    script = ScriptDirectory.from_config(config)

    heads = script.get_heads()
    assert len(heads) == 1
    assert REVISION in {rev.revision for rev in script.iterate_revisions(heads[0], "base")}
    assert migration.revision == REVISION
    assert migration.down_revision == "e5f6a7b8c9d0"
