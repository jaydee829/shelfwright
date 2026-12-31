"""The series rulings migration (f2a3b4c5d6e7, GH #300, ADR-110) against the models, without a
database. Executed in CI by the migration chain (test/integration/test_migrations.py compares
the migrated schema with the models) and by test_series_rulings_db.py."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import ARRAY, DateTime, Integer

from agentic_librarian.db import models
from agentic_librarian.series import service

REPO = Path(__file__).resolve().parents[2]
FILE = "f2a3b4c5d6e7_series_rulings.py"
NEW_COLUMNS = ["alias_hardcover_ids", "owner_named_at", "not_a_series_at", "merged_series_ids"]


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("under_test_series_rulings", REPO / "alembic" / "versions" / FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _body(part: str) -> str:
    text = (REPO / "alembic" / "versions" / FILE).read_text(encoding="utf-8")
    upgrade, downgrade = text.split("def upgrade()")[1].split("def downgrade()")
    return {"upgrade": upgrade, "downgrade": downgrade}[part]


def test_it_sits_on_top_of_the_series_tables(migration):
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    later = [r.revision for r in ScriptDirectory.from_config(config).walk_revisions("f2a3b4c5d6e7", "heads")][:-1]
    # The rating screen's skip mark (ADR-121), then the alternative titles (ADR-136).
    assert later == ["f9a0b1c2d3e4", "e8f9a0b1c2d3", "d7e8f9a0b1c2", "b4c5d6e7f8a9", "a3b4c5d6e7f8"]
    assert (migration.revision, migration.down_revision) == ("f2a3b4c5d6e7", "e1f2a3b4c5d6")
    # The new code reads the new columns, so this is migrate-then-deploy (ADR-058).
    assert getattr(migration, "POST_DEPLOY", False) is False
    assert migration.revision == service.RULINGS_MIGRATION
    assert tuple(NEW_COLUMNS) == service.RULING_COLUMNS


def test_the_migration_adds_four_columns_to_series_and_nothing_else():
    """No row is read or written, no other table is touched, no constraint changes."""
    upgrade = _body("upgrade")

    assert re.findall(r"op\.add_column\(\s*\"(\w+)\",\s*sa\.Column\(\s*\"(\w+)\"", upgrade) == [
        ("series", name) for name in NEW_COLUMNS
    ]
    for forbidden in (
        "create_table", "alter_column", "drop_column", "drop_table", "drop_constraint", "create_foreign_key",
        "create_unique_constraint", "create_check_constraint", "create_index", "rename_table", "bulk_insert",
        "UPDATE ", "INSERT ", "DELETE ", "TRUNCATE",
    ):  # fmt: skip
        assert forbidden not in upgrade, forbidden
    assert re.findall(r"op\.execute\((.+)\)", upgrade) == ["\"SET LOCAL lock_timeout = '5s'\""]


def test_the_downgrade_drops_exactly_the_four_columns():
    assert re.findall(r"op\.drop_column\(\"(\w+)\", \"(\w+)\"\)", _body("downgrade")) == [
        ("series", name) for name in reversed(NEW_COLUMNS)
    ]


def test_the_model_declares_the_columns_as_the_migration_adds_them():
    table = models.Series.__table__
    aliases = table.c.alias_hardcover_ids
    assert isinstance(aliases.type, ARRAY) and isinstance(aliases.type.item_type, Integer)
    # NOT NULL with an empty default: every existing row reads as "no merged Hardcover id".
    assert not aliases.nullable and aliases.server_default.arg.text == "'{}'"
    for name in ("owner_named_at", "not_a_series_at"):
        column = table.c[name]
        assert isinstance(column.type, DateTime) and column.type.timezone
        # NULL = no ruling: every existing row keeps behaving as before the migration.
        assert column.nullable and column.server_default is None
    merged = table.c.merged_series_ids
    assert isinstance(merged.type, ARRAY) and not merged.nullable and merged.server_default.arg.text == "'{}'"
    assert [c.name for c in table.columns][-4:] == NEW_COLUMNS


def test_the_new_columns_hold_catalog_data_only():
    for name in NEW_COLUMNS:
        assert "user" not in name and "author" not in name
