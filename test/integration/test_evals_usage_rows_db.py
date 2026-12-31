"""The row-by-row usage check reads a kept run database for real (GH #190): the SELECT, and the read-only session.

The test builds its own ``eval_run_test_usage_rows`` database (named as a run database, which is the only kind the
check opens), migrated to head, with one made-up user and two usage rows, and drops it afterwards; it touches no other
database.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from agentic_librarian.db.models import Usage, User
from agentic_librarian.evals import usage_rows
from alembic import command

pytestmark = pytest.mark.db_integration

DB_NAME = "eval_run_test_usage_rows"
REPO_ROOT = Path(__file__).resolve().parents[2]
AT = datetime(2026, 12, 30, 14, 13, tzinfo=UTC)


def _server_url(db_name: str) -> str:
    user = os.getenv("POSTGRES_USER", "librarian")
    password = os.getenv("POSTGRES_PASSWORD", "librarian_secret_password")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    return f"postgresql://{user}:{password}@{host}:{port}/{db_name}"


def _drop_ours(admin: Engine) -> None:
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{DB_NAME}" WITH (FORCE)'))


@pytest.fixture()
def kept() -> Iterator[Engine]:
    """A run database at head holding two usage rows: a Claude call with every count, and a Gemini one with none."""
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool)
    _drop_ours(admin)
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{DB_NAME}"'))
    url = _server_url(DB_NAME)
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        cfg.set_main_option("sqlalchemy.url", url)
        command.upgrade(cfg, "head")
        with Session(engine) as session:
            user = User(id=uuid4(), email="usage-rows@example.invalid", display_name="Usage rows test")
            session.add(user)
            session.flush()
            session.add(
                Usage(
                    user_id=user.id,
                    vendor="anthropic",
                    model="claude-haiku-5-5",
                    input_tokens=11_422,
                    output_tokens=300,
                    created_at=AT,
                    cache_read_input_tokens=0,
                    cache_creation_input_tokens=11_398,
                    web_search_requests=2,
                )
            )
            session.add(
                Usage(
                    user_id=user.id,
                    vendor="gemini",
                    model="gemini-3.5-flash-lite",
                    input_tokens=400,
                    output_tokens=40,
                    created_at=AT.replace(second=1),
                )
            )
            session.commit()
        yield engine
    finally:
        engine.dispose()
        _drop_ours(admin)
        admin.dispose()


def test_the_check_reads_each_row_with_its_counts_and_null_stays_none(kept: Engine) -> None:
    with usage_rows.kept_session(_server_url("postgres"), DB_NAME) as session:
        rows = usage_rows.read_rows(session)

    assert [
        (r.vendor, r.model, r.input_tokens, r.output_tokens, r.cache_read, r.cache_write, r.searches) for r in rows
    ] == [
        ("anthropic", "claude-haiku-5-5", 11_422, 300, 0, 11_398, 2),
        ("gemini", "gemini-3.5-flash-lite", 400, 40, None, None, None),
    ]
    assert rows[0].created_at < rows[1].created_at


def test_the_checks_session_cannot_write(kept: Engine) -> None:
    with usage_rows.kept_session(_server_url("postgres"), DB_NAME) as session, pytest.raises(DBAPIError) as refused:
        session.execute(text("DELETE FROM usage"))

    assert "read-only" in str(refused.value.orig).lower()
    with kept.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM usage")).scalar_one() == 2
