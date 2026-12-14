"""The decisions-log migration (c9d0e1f2a3b4) and the performance_type migration
(d0e1f2a3b4c5), against the models and the service, without a database (GH #72, ADR-085).
Executed in test/integration/test_style_vocabulary_decisions_db.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CheckConstraint, CreateTable

from agentic_librarian.db import models
from agentic_librarian.style_vocab import service

REPO = Path(__file__).resolve().parents[2]
VERSIONS = REPO / "alembic" / "versions"


def _load(file_name: str):
    spec = importlib.util.spec_from_file_location(f"under_test_{file_name[:-3]}", VERSIONS / file_name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def decisions():
    return _load("c9d0e1f2a3b4_style_vocabulary_decisions.py")


@pytest.fixture(scope="module")
def performance_type():
    return _load("d0e1f2a3b4c5_performance_type_tags.py")


def test_the_two_revisions_sit_on_the_prompt_versions_migration_on_the_single_line_of_history(
    decisions, performance_type
):
    """d0e1f2a3b4c5 was the head until the web-fallback migration (test_web_fallback_migration.py
    pins the head now); both must stay ancestors of whatever the one head is."""
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    script = ScriptDirectory.from_config(config)
    (head,) = script.get_heads()
    assert {"c9d0e1f2a3b4", "d0e1f2a3b4c5"} <= {rev.revision for rev in script.iterate_revisions(head, "base")}
    assert (decisions.revision, decisions.down_revision) == ("c9d0e1f2a3b4", "b8c9d0e1f2a3")
    assert (performance_type.revision, performance_type.down_revision) == ("d0e1f2a3b4c5", "c9d0e1f2a3b4")


def _model_checks(table: str) -> dict[str, str]:
    return {
        c.name: str(c.sqltext) for c in models.Base.metadata.tables[table].constraints if isinstance(c, CheckConstraint)
    }


@pytest.mark.parametrize("table", ["style_vocabulary_decisions", "style_vocabulary_digests"])
def test_models_and_migration_declare_the_same_check_constraints(decisions, table):
    assert _model_checks(table) == decisions.CHECKS[table]


def test_allowed_values_agree_between_the_migration_the_models_and_the_service(decisions):
    assert decisions.DECISIONS == models.STYLE_DECISIONS == service.DECISIONS
    assert decisions.LOGGED_DECIDERS == models.STYLE_LOGGED_DECIDERS == (service.DISCRIMINATOR, service.OWNER)
    assert decisions.STATUSES == models.STYLE_STATUSES


def test_the_decisions_table_points_only_at_vocabulary_rows_and_holds_no_reader_column():
    ddl = str(CreateTable(models.StyleVocabularyDecision.__table__).compile(dialect=postgresql.dialect()))
    assert "FOREIGN KEY(vocabulary_id) REFERENCES style_vocabulary (id)" in ddl
    assert "FOREIGN KEY(alias_to) REFERENCES style_vocabulary (id)" in ddl
    columns = {c.name for c in models.StyleVocabularyDecision.__table__.columns}
    assert columns == {
        "id",
        "vocabulary_id",
        "decision",
        "decided_by",
        "decided_at",
        "reason",
        "alias_to",
        "definition",
        "previous_status",
        "evidence",
    }
    # No user, no work: a decision is about a tag.
    assert not any("user" in name or "work" in name for name in columns)


def test_the_decisions_table_is_append_only_by_trigger(decisions):
    source = (VERSIONS / "c9d0e1f2a3b4_style_vocabulary_decisions.py").read_text(encoding="utf-8")
    assert "BEFORE UPDATE OR DELETE ON style_vocabulary_decisions" in source
    assert decisions.APPEND_ONLY_TRIGGER == "trg_style_vocabulary_decisions_append_only"
    assert 'f"DROP TRIGGER {APPEND_ONLY_TRIGGER} ON style_vocabulary_decisions"' in source


def test_neither_migration_touches_an_existing_table_but_the_vocabulary_rows(decisions, performance_type):
    for name in ("c9d0e1f2a3b4_style_vocabulary_decisions.py", "d0e1f2a3b4c5_performance_type_tags.py"):
        body = (VERSIONS / name).read_text(encoding="utf-8").split("def upgrade()", 1)[1].split("def downgrade()")[0]
        for forbidden in ("add_column", "alter_column", "drop_column", '"styles"', "work_style_tags", "DELETE FROM"):
            assert forbidden not in body, (name, forbidden)
        assert "agentic_librarian" not in (VERSIONS / name).read_text(encoding="utf-8").split('"""', 2)[2]


def test_the_performance_type_upgrade_approves_a_proposed_row_in_place_and_leaves_a_rejected_one():
    source = (VERSIONS / "d0e1f2a3b4c5_performance_type_tags.py").read_text(encoding="utf-8")
    assert "ON CONFLICT (entity, field, match_key) DO UPDATE" in source
    assert "WHERE style_vocabulary.status = 'proposed'" in source
