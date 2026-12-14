"""The web-fallback migration (6878bf489d84, GH #201, ADR-084) against the model, without a
database; executed from the revision before it and back in test/integration/test_web_fallback_db.py.
Also the deploy wiring of the switch and the cap."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import FetchedValue, String, select
from sqlalchemy.dialects import postgresql

from agentic_librarian.db import models
from agentic_librarian.enrichment import web_fallback
from test.unit.test_access_deploy_wiring import _flag

REPO = Path(__file__).resolve().parents[2]
REVISION = "6878bf489d84"
DOWN_REVISION = "d0e1f2a3b4c5"
PATH = REPO / "alembic" / "versions" / f"{REVISION}_web_fallback.py"


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("web_fallback_migration_under_test", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_sits_on_the_performance_type_migration_on_the_single_line_of_history(migration):
    """It was the head until the legacy style archive (7178d520873c, ADR-087;
    test_legacy_styles_retired.py pins the head now); it must stay an ancestor of the one head."""
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    script = ScriptDirectory.from_config(config)

    (head,) = script.get_heads()
    assert REVISION in {rev.revision for rev in script.iterate_revisions(head, "base")}
    assert (migration.revision, migration.down_revision) == (REVISION, DOWN_REVISION)


def test_the_marker_is_a_deferred_nullable_string_with_the_migrations_check(migration):
    column = models.Work.__table__.c[migration.COLUMN]
    assert (models.Work.__tablename__, column.nullable, type(column.type)) == (migration.WORKS, True, String)
    # FetchedValue, not a DDL default: the migration adds none, and the ORM leaves the column
    # out of an INSERT when it is unset (rule 11; see test_web_fallback_db.py).
    assert type(column.server_default) is FetchedValue and column.default is None
    assert models.Work.__mapper__.column_attrs[migration.COLUMN].deferred is True
    checks = {c.name: str(c.sqltext) for c in models.Work.__table__.constraints if c.name}
    assert checks[migration.WORK_CHECK] == migration.WORK_CHECK_SQL == models.WORK_METADATA_SOURCE_CHECK_SQL


def test_loading_or_inserting_a_work_never_names_the_marker():
    """CLAUDE.md rule 11: every path that predates the migration keeps working before it."""
    loaded = str(select(models.Work).compile(dialect=postgresql.dialect()))
    assert "metadata_source" not in loaded and "deep_enriched_at" in loaded
    # An INSERT leaves it out when unset (FetchedValue) and does not RETURNING it back.
    assert models.Work.__mapper__.eager_defaults is False


def test_the_search_log_matches_the_migration(migration):
    table = models.WebFallbackSearch.__table__
    assert table.name == migration.TABLE
    assert [c.name for c in table.columns] == ["id", "searched_at", "outcome", "work_id"]
    assert (table.c.searched_at.nullable, table.c.outcome.nullable, table.c.work_id.nullable) == (False, False, True)
    assert not table.foreign_keys  # merging or deleting a work never fails on the log
    checks = {c.name: str(c.sqltext) for c in table.constraints if c.name and c.name.startswith("ck_")}
    assert checks == {migration.OUTCOME_CHECK: migration.OUTCOME_CHECK_SQL}
    assert migration.OUTCOMES == models.WEB_FALLBACK_OUTCOMES == web_fallback.OUTCOMES
    assert models.WEB_FALLBACK_OUTCOME_CHECK_SQL == migration.OUTCOME_CHECK_SQL
    assert {index.name for index in table.indexes} == {migration.INDEX}


def test_the_upgrade_adds_and_never_rewrites(migration):
    source = PATH.read_text(encoding="utf-8")
    upgrade = source.split("def upgrade()", 1)[1].split("def downgrade()", 1)[0]
    assert re.findall(r"op\.(\w+)\(", upgrade) == [
        "execute",
        "add_column",
        "create_check_constraint",
        "create_table",
        "create_index",
    ]
    assert "lock_timeout" in upgrade and "UPDATE" not in upgrade.upper().replace("LOCK_TIMEOUT", "")
    downgrade = source.split("def downgrade()", 1)[1]
    assert re.findall(r"op\.(\w+)\(", downgrade) == [
        "execute",
        "drop_index",
        "drop_table",
        "drop_constraint",
        "drop_column",
    ]
    assert "agentic_librarian" not in source.split('"""', 2)[2]


def _env() -> dict[str, str]:
    return dict(pair.split("=", 1) for pair in _flag("set-env-vars").split(","))


def test_the_switch_and_cap_come_from_repo_variables_and_default_to_off_and_25():
    env = _env()
    assert env["WEB_FALLBACK_MODE"] == "${{ vars.WEB_FALLBACK_MODE || 'off' }}"
    assert env["WEB_FALLBACK_DAILY_CAP"] == "${{ vars.WEB_FALLBACK_DAILY_CAP || '25' }}"


def test_what_an_unset_variable_deploys_is_off(monkeypatch):
    monkeypatch.setenv(web_fallback.MODE_ENV, "off")
    monkeypatch.setenv(web_fallback.CAP_ENV, "25")

    assert (web_fallback.enabled(), web_fallback.daily_cap()) == (False, web_fallback.DEFAULT_DAILY_CAP)
