"""The trope review-status migration (a4ff97e8b8da, GH #204, ADR-088) against the models and
the service, without a database. Executed in test/integration/test_trope_vocabulary_db.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CheckConstraint, CreateTable

from agentic_librarian.db import models
from agentic_librarian.trope_vocab import service

REPO = Path(__file__).resolve().parents[2]
FILE = "a4ff97e8b8da_trope_review_status.py"


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location(
        "under_test_trope_review_status", REPO / "alembic" / "versions" / FILE
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_it_sits_on_top_of_the_legacy_style_archive_and_under_the_single_head(migration):
    """It was the head until the series tables (e1f2a3b4c5d6, GH #300), which
    test_series_migration.py pins as the head now; it must stay an ancestor of the one head."""
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    script = ScriptDirectory.from_config(config)
    (head,) = script.get_heads()
    assert "a4ff97e8b8da" in {rev.revision for rev in script.iterate_revisions(head, "base")}
    assert (migration.revision, migration.down_revision) == ("a4ff97e8b8da", "7178d520873c")
    # Code needs the status column, so this is an ordinary migrate-then-deploy revision.
    assert getattr(migration, "POST_DEPLOY", False) is False


def _model_checks(table: str) -> dict[str, str]:
    return {
        c.name: str(c.sqltext) for c in models.Base.metadata.tables[table].constraints if isinstance(c, CheckConstraint)
    }


@pytest.mark.parametrize("table", ["tropes", "trope_decisions", "trope_digests"])
def test_models_and_migration_declare_the_same_check_constraints(migration, table):
    assert _model_checks(table) == migration.CHECKS[table]


def test_allowed_values_agree_between_the_migration_the_models_and_the_service(migration):
    assert migration.STATUSES == models.TROPE_STATUSES == (service.APPROVED, service.PROPOSED, service.REJECTED)
    assert migration.DECIDERS == models.TROPE_DECIDERS == (service.DISCRIMINATOR, service.OWNER)
    assert migration.DECISIONS == models.TROPE_DECISIONS == service.DECISIONS


def test_every_existing_trope_is_approved_by_a_server_default_that_stays(migration):
    status = models.Trope.__table__.c.status
    assert not status.nullable and status.server_default.arg.text == "'approved'"
    upgrade = (REPO / "alembic" / "versions" / FILE).read_text(encoding="utf-8").split("def upgrade()")[1]
    upgrade = upgrade.split("def downgrade()")[0]
    assert "server_default=sa.text(\"'approved'\")" in upgrade
    # No statement rewrites existing rows or drops the default.
    for forbidden in ("UPDATE tropes", "DELETE FROM", "alter_column", "drop_column"):
        assert forbidden not in upgrade
    assert set(migration.NEW_COLUMNS) == {c.name for c in models.Trope.__table__.columns} - {
        "id",
        "name",
        "description",
        "embedding",
    }


def test_the_decisions_table_points_only_at_tropes_and_holds_no_reader_column():
    ddl = str(CreateTable(models.TropeDecision.__table__).compile(dialect=postgresql.dialect()))
    assert "FOREIGN KEY(trope_id) REFERENCES tropes (id)" in ddl
    assert "FOREIGN KEY(alias_to) REFERENCES tropes (id)" in ddl
    columns = {c.name for c in models.TropeDecision.__table__.columns}
    assert not any("user" in name or "work" in name for name in columns)


def test_the_decisions_table_is_append_only_by_trigger_and_downgrade_guards_the_history(migration):
    source = (REPO / "alembic" / "versions" / FILE).read_text(encoding="utf-8")
    assert "BEFORE UPDATE OR DELETE ON trope_decisions" in source
    assert migration.APPEND_ONLY_TRIGGER == "trg_trope_decisions_append_only"
    assert migration.DISCARD_ENV == "TROPE_DOWNGRADE_DISCARD_DECISIONS"
    downgrade = source.split("def downgrade()")[1]
    assert "os.environ.get(DISCARD_ENV)" in downgrade
    assert "SELECT count(*) FROM trope_decisions" in downgrade and "(undecided or logged)" in downgrade
    # The migration is self-contained: it imports nothing from the application.
    assert "agentic_librarian" not in source.split('"""', 2)[2]
