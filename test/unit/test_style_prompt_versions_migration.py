"""The prompt-versions migration (b8c9d0e1f2a3, GH #14, ADR-079) against the model, without a
database. It is executed, from the revision before it and back, in
test/integration/test_style_prompt_versions_db.py."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.dialects.postgresql import JSONB

from agentic_librarian.db import models

REPO = Path(__file__).resolve().parents[2]
REVISION = "b8c9d0e1f2a3"
DOWN_REVISION = "a7b8c9d0e1f2"
PATH = REPO / "alembic" / "versions" / f"{REVISION}_style_prompt_versions.py"


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("style_prompt_versions_migration_under_test", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_is_on_the_single_line_of_history_on_top_of_the_style_tags(migration):
    """It was the head until the web-fallback migration (test_web_fallback_migration.py pins
    the head now); it must stay an ancestor of whatever the one head is."""
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    script = ScriptDirectory.from_config(config)

    heads = script.get_heads()
    assert len(heads) == 1
    assert REVISION in {rev.revision for rev in script.iterate_revisions(heads[0], "base")}
    assert (migration.revision, migration.down_revision) == (REVISION, DOWN_REVISION)


def test_the_model_column_is_the_nullable_jsonb_the_migration_adds(migration):
    column = models.StyleScoutRecord.__table__.c[migration.COLUMN]
    assert models.StyleScoutRecord.__tablename__ == migration.TABLE
    assert column.nullable is True
    assert isinstance(column.type, JSONB)
    assert column.server_default is None and column.default is None


def test_the_upgrade_adds_one_column_and_touches_nothing_else(migration):
    """Additive and no backfill: no UPDATE, no constraint, no other table, no app import."""
    source = PATH.read_text(encoding="utf-8")
    upgrade = source.split("def upgrade()", 1)[1].split("def downgrade()", 1)[0]
    assert re.findall(r"op\.(\w+)\(", upgrade) == ["execute", "add_column"]
    assert "lock_timeout" in upgrade
    assert "UPDATE" not in upgrade.upper().replace("LOCK_TIMEOUT", "")
    downgrade = source.split("def downgrade()", 1)[1]
    assert re.findall(r"op\.(\w+)\(", downgrade) == ["execute", "drop_column"]
    assert "agentic_librarian" not in source.split('"""', 2)[2]
