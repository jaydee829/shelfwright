"""The dismiss-reason migration (c5d6e7f8a9b0, GH #372, ADR-138) against the model, without a database.
Executed in CI by the migration chain (test/integration/test_migrations.py compares the migrated schema with the
models) and by test/integration/test_dismiss_reason_db.py, which also takes it back down."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Text
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session
from sqlalchemy.schema import CheckConstraint

from agentic_librarian.db import models
from agentic_librarian.db.models import Suggestions
from agentic_librarian.etl import dedup_backfill
from agentic_librarian.pitches import service

REPO = Path(__file__).resolve().parents[2]
FILE = REPO / "alembic" / "versions" / "c5d6e7f8a9b0_suggestion_dismiss_reason.py"
PARENT = "a3b4c5d6e7f8"  # the rating screen's skip mark (ADR-121)
COLUMNS = ("dismiss_reason", "dismiss_about")


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("under_test_dismiss_reason", FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _body(part: str) -> str:
    upgrade, downgrade = FILE.read_text(encoding="utf-8").split("def upgrade()")[1].split("def downgrade()")
    return {"upgrade": upgrade, "downgrade": downgrade}[part]


def test_it_is_the_single_head_on_top_of_its_parent(migration):
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    assert ScriptDirectory.from_config(config).get_heads() == ["c5d6e7f8a9b0"]
    assert (migration.revision, migration.down_revision) == ("c5d6e7f8a9b0", PARENT)
    assert migration.revision == service.DISMISS_REASON_MIGRATION
    # The new code writes the columns (every ORM insert of a pitch names them), so migrate first (ADR-058).
    assert getattr(migration, "POST_DEPLOY", False) is False


def test_it_adds_two_columns_and_their_checks_and_touches_nothing_else():
    upgrade = _body("upgrade")
    assert re.findall(r"op\.add_column\(\"(\w+)\", sa\.Column\(\"(\w+)\"", upgrade) == [
        ("suggestions", "dismiss_reason"),
        ("suggestions", "dismiss_about"),
    ]
    assert re.findall(r"op\.(\w+)\(", upgrade) == ["execute", "add_column", "add_column", "create_check_constraint"]
    assert "for name, condition in CHECKS.items()" in upgrade
    for forbidden in (
        "alter_column", "drop_column", "drop_table", "create_table", "create_index", "bulk_insert",
        "UPDATE ", "INSERT ", "DELETE ", "TRUNCATE", "server_default", "nullable=False",
    ):  # fmt: skip
        assert forbidden not in upgrade, forbidden
    assert re.findall(r"op\.execute\((.+)\)", upgrade) == ["\"SET LOCAL lock_timeout = '5s'\""]


def test_the_downgrade_drops_the_checks_then_the_columns_and_nothing_else():
    downgrade = _body("downgrade")
    assert re.findall(r"op\.(\w+)\(", downgrade) == ["drop_constraint", "drop_column", "drop_column"]
    assert "for name in reversed(CHECKS)" in downgrade
    assert re.findall(r"op\.drop_column\((.+)\)", downgrade) == [
        '"suggestions", "dismiss_about"',
        '"suggestions", "dismiss_reason"',
    ]


def test_models_and_migration_declare_the_same_check_constraints(migration):
    declared = {c.name: str(c.sqltext) for c in Suggestions.__table__.constraints if isinstance(c, CheckConstraint)}
    assert declared == migration.CHECKS
    assert set(declared) == {
        "ck_suggestions_dismiss_reason",
        "ck_suggestions_dismiss_reason_only_dismissed",
        "ck_suggestions_dismiss_about_with_one_thing",
        "ck_suggestions_dismiss_about_shape",
    }
    assert migration.REASONS == models.DISMISS_REASONS == service.DISMISS_REASONS
    assert migration.ABOUT_KINDS == models.DISMISS_ABOUT_KINDS == service.DISMISS_ABOUT_KINDS


def test_the_checks_hold_the_designs_rules_in_sql():
    """Each condition must be TRUE or NULL to pass, so a rule that compares a NULL would let anything through: the
    conditions are written so that no operand of a deciding comparison can be NULL."""
    checks = {c.name: str(c.sqltext) for c in Suggestions.__table__.constraints if isinstance(c, CheckConstraint)}
    assert checks["ck_suggestions_dismiss_reason"] == (
        "dismiss_reason IS NULL OR dismiss_reason IN ('kind', 'one_thing', 'read_elsewhere')"
    )
    assert checks["ck_suggestions_dismiss_reason_only_dismissed"] == "dismiss_reason IS NULL OR status = 'Dismissed'"
    assert checks["ck_suggestions_dismiss_about_with_one_thing"] == (
        "(dismiss_about IS NOT NULL) = (dismiss_reason IS NOT DISTINCT FROM 'one_thing')"
    )
    shape = checks["ck_suggestions_dismiss_about_shape"]
    assert shape.startswith("dismiss_about IS NULL OR (")
    assert "jsonb_typeof(dismiss_about) = 'object'" in shape
    assert "COALESCE(dismiss_about ->> 'what', '') IN ('trope', 'author', 'narrator', 'length')" in shape
    assert "COALESCE(jsonb_typeof(dismiss_about -> 'name'), '') = 'string'" in shape
    assert "COALESCE(btrim(dismiss_about ->> 'name'), '') <> ''" in shape


def test_the_model_declares_the_columns_as_the_migration_adds_them():
    reason = Suggestions.__table__.c.dismiss_reason
    about = Suggestions.__table__.c.dismiss_about
    assert isinstance(reason.type, Text)
    assert isinstance(about.type, JSONB) and about.type.none_as_null
    for column in (reason, about):
        # NULL = no reason given: every existing dismissal keeps its meaning, nothing to backfill.
        assert column.nullable and column.server_default is None and column.default is None


def test_an_entity_load_of_a_pitch_does_not_name_the_columns():
    """CLAUDE.md rule 11: the works merge and the dedup gate run against a database that may not have this revision.
    Both load pitches only through `_SUGGESTION_PRE_STATE`; an entity load must not name the columns either."""
    sql = str(Session().query(Suggestions).statement.compile(dialect=postgresql.dialect()))
    assert "suggestions.status" in sql
    for column in COLUMNS:
        assert column not in sql
    pre_state = str(
        Session()
        .query(Suggestions)
        .options(dedup_backfill._SUGGESTION_PRE_STATE)
        .statement.compile(dialect=postgresql.dialect())
    )
    for column in COLUMNS:
        assert column not in pre_state
