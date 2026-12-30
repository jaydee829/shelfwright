"""The usage cache-and-search columns migration (c5d6e7f8a9b0, GH #190 slice 3 step 6, ADR-139), without a database.

Executed in CI by the migration chain (test/integration/test_migrations.py compares the migrated schema with the
models) and by test/integration/test_usage_cache_columns_db.py, which also takes it back down and writes rows on
the schema before it."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect

from agentic_librarian.core import usage as usage_mod
from agentic_librarian.db import models

REPO = Path(__file__).resolve().parents[2]
FILE = REPO / "alembic" / "versions" / "c5d6e7f8a9b0_usage_cache_and_search_counts.py"
COLUMNS = ("cache_read_input_tokens", "cache_creation_input_tokens", "web_search_requests")


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("under_test_usage_cache_columns", FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _body(part: str) -> str:
    upgrade, downgrade = FILE.read_text(encoding="utf-8").split("def upgrade()")[1].split("def downgrade()")
    return {"upgrade": upgrade, "downgrade": downgrade}[part]


def test_it_is_the_single_head_on_top_of_the_alternative_titles(migration) -> None:
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    assert ScriptDirectory.from_config(config).get_heads() == ["c5d6e7f8a9b0"]
    assert (migration.revision, migration.down_revision) == ("c5d6e7f8a9b0", "b4c5d6e7f8a9")
    assert getattr(migration, "POST_DEPLOY", False) is False  # migrate, then deploy (ADR-058)


def test_it_adds_three_nullable_columns_to_usage_and_nothing_else() -> None:
    upgrade = _body("upgrade")
    assert re.findall(r"op\.(\w+)\(", upgrade) == ["execute", "add_column", "add_column", "add_column"]
    assert re.findall(r'op\.add_column\(\s*"(\w+)"', upgrade) == ["usage"] * 3
    assert re.findall(r'sa\.Column\(\s*"(\w+)"', upgrade) == list(COLUMNS)
    assert upgrade.count("nullable=True") == 3 and "server_default" not in upgrade
    for forbidden in ("alter_column", "drop_column", "create_index", "UPDATE ", "INSERT ", "DELETE ", "CHECK"):
        assert forbidden not in upgrade, forbidden
    assert re.findall(r"op\.execute\((.+)\)", upgrade) == ["\"SET LOCAL lock_timeout = '5s'\""]


def test_downgrade_drops_exactly_those_columns() -> None:
    assert re.findall(r'op\.drop_column\("usage", "(\w+)"\)', _body("downgrade")) == list(reversed(COLUMNS))


def test_the_model_maps_them_nullable_and_deferred() -> None:
    """Deferred, so that an entity load of a usage row names none of them (CLAUDE.md rule 11)."""
    mapper = inspect(models.Usage)
    for name in COLUMNS:
        column = models.Usage.__table__.c[name]
        assert column.nullable and column.server_default is None, name
        assert mapper.attrs[name].deferred, name


class _Capture:
    def __init__(self) -> None:
        self.rows: list = []

    def get_session(self):
        capture = self

        class _Session:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def add(self, row):
                capture.rows.append(row)

            def flush(self):
                pass

        return _Session()


def test_a_row_without_the_counts_leaves_the_columns_unset(monkeypatch) -> None:
    """Unset, not None: the ORM's INSERT then names none of them, so a Gemini row is written as before, and works on
    the schema before this migration too (test_usage_cache_columns_db holds that against a database)."""
    capture = _Capture()
    monkeypatch.setattr(usage_mod, "db_manager", capture)
    monkeypatch.setattr(usage_mod, "get_required_user_id", lambda: models.uuid4())

    usage_mod.record_llm_call(vendor="gemini", model="gemini-x", input_tokens=10, output_tokens=2)

    (row,) = capture.rows
    state = inspect(row)
    assert all(name not in state.dict for name in COLUMNS)


def test_a_row_with_the_counts_sets_them(monkeypatch) -> None:
    capture = _Capture()
    monkeypatch.setattr(usage_mod, "db_manager", capture)
    monkeypatch.setattr(usage_mod, "get_required_user_id", lambda: models.uuid4())

    usage_mod.record_llm_call(
        vendor="anthropic",
        model="claude-haiku-5-5",
        input_tokens=1150,
        output_tokens=10,
        cache_read_input_tokens=1000,
        cache_creation_input_tokens=50,
        web_search_requests=0,
    )

    (row,) = capture.rows
    assert (row.cache_read_input_tokens, row.cache_creation_input_tokens, row.web_search_requests) == (1000, 50, 0)
