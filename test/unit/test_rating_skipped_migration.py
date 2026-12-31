"""The rating_skipped_at migration (a3b4c5d6e7f8, GH #334, ADR-121) against the model, without a
database. Executed in CI by the migration chain (test/integration/test_migrations.py compares the
migrated schema with the models) and by test_unrated_books_db.py."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import DateTime
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from agentic_librarian.db.models import ReadingHistory

REPO = Path(__file__).resolve().parents[2]
FILE = REPO / "alembic" / "versions" / "a3b4c5d6e7f8_rating_skipped_at.py"


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("under_test_rating_skipped", FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _body(part: str) -> str:
    upgrade, downgrade = FILE.read_text(encoding="utf-8").split("def upgrade()")[1].split("def downgrade()")
    return {"upgrade": upgrade, "downgrade": downgrade}[part]


def test_it_sits_on_top_of_the_series_rulings_under_the_alternative_titles(migration):
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    later = [r.revision for r in ScriptDirectory.from_config(config).walk_revisions("a3b4c5d6e7f8", "heads")][:-1]
    assert (
        later
        == [
            "f9a0b1c2d3e4",
            "e8f9a0b1c2d3",
            "d7e8f9a0b1c2",
            "b4c5d6e7f8a9",
        ]
    )  # the own-key store (ADR-149), who answered (ADR-146), the usage cache counts (ADR-139), the alternative titles (ADR-136)
    assert (migration.revision, migration.down_revision) == ("a3b4c5d6e7f8", "f2a3b4c5d6e7")
    # The new code writes the column, so this is migrate-then-deploy (ADR-058).
    assert getattr(migration, "POST_DEPLOY", False) is False


def test_it_adds_one_column_and_nothing_else():
    upgrade = _body("upgrade")
    assert re.findall(r"op\.add_column\(\"(\w+)\", sa\.Column\(\"(\w+)\"", upgrade) == [
        ("reading_history", "rating_skipped_at")
    ]
    assert re.findall(r"op\.(\w+)\(", upgrade) == ["execute", "add_column"]
    assert re.findall(r"op\.execute\((.+)\)", upgrade) == ["\"SET LOCAL lock_timeout = '5s'\""]
    assert re.findall(r"op\.(\w+)\((.+)\)", _body("downgrade")) == [
        ("drop_column", '"reading_history", "rating_skipped_at"')
    ]


def test_the_model_declares_the_column_as_the_migration_adds_it():
    column = ReadingHistory.__table__.c.rating_skipped_at
    assert isinstance(column.type, DateTime) and column.type.timezone
    # NULL = not skipped: every existing row keeps its meaning.
    assert column.nullable and column.server_default is None and column.default is None


def test_an_entity_load_of_a_history_row_does_not_name_the_column():
    """CLAUDE.md rule 11: the works merge and the dedup gate entity-load ReadingHistory, by design
    also on a database that has not had this revision."""
    sql = str(Session().query(ReadingHistory).statement.compile(dialect=postgresql.dialect()))
    assert "reading_history.user_rating" in sql
    assert "rating_skipped_at" not in sql
