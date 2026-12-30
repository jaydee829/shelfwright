"""The usage cache-and-search columns (d7e8f9a0b1c2) on a real database: up, down, and the schema on each side.

Rule 11 (CLAUDE.md): between the migration and the deploy, the previous image writes usage rows on the new schema;
before the migration, nothing of the new image runs (the startup guard), but a Gemini row of the new code must still
write as before. Both are written here, on the schema they meet."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from agentic_librarian.core import usage
from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import Usage
from agentic_librarian.db.session import DatabaseManager
from alembic import command

pytestmark = pytest.mark.db_integration

PRE = "b4c5d6e7f8a9"
COLUMNS = {"cache_read_input_tokens", "cache_creation_input_tokens", "web_search_requests"}
_REPO = Path(__file__).resolve().parents[2]


def _alembic(db_url: str) -> Config:
    cfg = Config(str(_REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(_REPO / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.fixture
def manager(db_url) -> Iterator[DatabaseManager]:
    made = DatabaseManager(db_url)
    original = usage.db_manager
    usage.set_db_manager(made)
    try:
        yield made
    finally:
        usage.set_db_manager(original)
        made.engine.dispose()


@pytest.fixture
def pre_migration(db_url) -> Iterator[None]:
    cfg = _alembic(db_url)
    command.downgrade(cfg, PRE)
    try:
        yield
    finally:
        command.upgrade(cfg, "head")


def _columns(db_url: str) -> set[str]:
    engine = create_engine(db_url)
    try:
        return {c["name"] for c in inspect(engine).get_columns("usage")}
    finally:
        engine.dispose()


def test_upgrade_adds_the_columns_and_downgrade_takes_them_away(db_url, pre_migration) -> None:
    assert not COLUMNS & _columns(db_url)
    command.upgrade(_alembic(db_url), "head")
    assert _columns(db_url) >= COLUMNS
    command.downgrade(_alembic(db_url), PRE)
    assert not COLUMNS & _columns(db_url)


def test_a_gemini_row_of_the_new_code_writes_on_the_schema_before_the_migration(manager, pre_migration) -> None:
    usage.record_llm_call(vendor="gemini", model="gemini-x", input_tokens=10, output_tokens=4)

    with manager.engine.connect() as connection:
        rows = connection.execute(text("SELECT vendor, input_tokens FROM usage")).all()
    assert rows == [("gemini", 10)]


def test_the_previous_image_writes_its_rows_on_the_new_schema(db_url) -> None:
    """The old INSERT, naming the old columns only, between the migration and the deploy."""
    engine = create_engine(db_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO usage (id, user_id, key_source, vendor, model, input_tokens, output_tokens, created_at)"
                    " VALUES (:id, :user, 'app', 'gemini', 'gemini-x', 10, 4, now())"
                ),
                {"id": uuid4(), "user": DEFAULT_USER_ID},
            )
            row = connection.execute(text("SELECT cache_read_input_tokens, web_search_requests FROM usage")).one()
    finally:
        engine.dispose()
    assert tuple(row) == (None, None)


def test_a_claude_row_keeps_its_counts(manager) -> None:
    usage.record_llm_call(
        vendor="anthropic",
        model="claude-haiku-5-5",
        input_tokens=2500,
        output_tokens=60,
        cache_read_input_tokens=2000,
        cache_creation_input_tokens=0,
        web_search_requests=1,
    )

    with manager.get_session() as session:
        row = session.query(Usage).one()
        assert (row.input_tokens, row.cache_read_input_tokens, row.cache_creation_input_tokens) == (2500, 2000, 0)
        assert row.web_search_requests == 1
