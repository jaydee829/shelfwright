"""A real reader's judge profile read through the judge pass's own loader, on a local Postgres.

The test builds its own ``eval_base_00000000_test_judging`` database (named like a template, so the
loader's name check passes; migrated to head, every table then emptied as the real template
is) with a made-up catalog and reader, points the loader at the test server through
``EVAL_ADMIN_URL`` as the command reads it, and drops the database afterwards; it touches no
other database.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from agentic_librarian.db.models import Author, Base, Edition, ReadingHistory, User, Work, WorkContributor
from agentic_librarian.evals import judging
from agentic_librarian.evals.personas import template_email
from agentic_librarian.evals.rubrics import PROFILE_READS
from alembic import command

pytestmark = pytest.mark.db_integration

# The zero id still matches the template name pattern but sorts before every dated template:
# list_templates orders by name and resolve_template takes the last, so a name sorting after
# them would be picked as the default template while this test runs.
DB_NAME = "eval_base_00000000_test_judging"
REPO_ROOT = Path(__file__).resolve().parents[2]
SEEDED_ON = date(2026, 12, 1)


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
def template(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """The URL of an eval template at head with no rows at all, the loader pointed at its server."""
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool)
    _drop_ours(admin)
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{DB_NAME}"'))
    url = _server_url(DB_NAME)
    engine = create_engine(url, poolclass=NullPool)
    monkeypatch.setenv("EVAL_ADMIN_URL", _server_url("postgres"))  # restored by monkeypatch
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        cfg.set_main_option("sqlalchemy.url", url)
        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
            conn.execute(text(f"TRUNCATE {tables} CASCADE"))
        yield url
    finally:
        engine.dispose()
        _drop_ours(admin)
        admin.dispose()


def _seed(url: str) -> None:
    """reader_a with 34 rated reads, an unrated newest read, notes on every read, a two-author work."""
    engine = create_engine(url, poolclass=NullPool)
    try:
        with Session(engine) as session:
            user = User(id=uuid4(), email=template_email("reader_a"), display_name="Eval reader reader_a")
            vale, orme = Author(id=uuid4(), name="Petra Vale"), Author(id=uuid4(), name="Jonas Orme")
            session.add_all([user, vale, orme])
            session.flush()
            for n in range(35):
                work = Work(id=uuid4(), title=f"Judging Marker {n:02d}")
                session.add(work)
                session.flush()
                session.add(WorkContributor(work_id=work.id, author_id=vale.id, role="Author"))
                if n == 1:
                    session.add(WorkContributor(work_id=work.id, author_id=orme.id, role="Author"))
                if n == 2:
                    session.add(WorkContributor(work_id=work.id, author_id=orme.id, role="Narrator"))
                edition = Edition(id=uuid4(), work_id=work.id, format="ebook")
                session.add(edition)
                session.flush()
                session.add(
                    ReadingHistory(
                        id=uuid4(),
                        edition_id=edition.id,
                        user_id=user.id,
                        date_completed=SEEDED_ON - timedelta(days=n),
                        # Work 0 is the newest read and unrated; works past 30 are too old to show.
                        user_rating=None if n == 0 else 1 + n % 5,
                        user_notes=f"private note {n}",
                    )
                )
            session.commit()
    finally:
        engine.dispose()


def test_the_loader_reads_the_newest_rated_reads_on_a_read_only_connection(template: str) -> None:
    _seed(template)

    profile = judging.template_profile_loader()(DB_NAME, "reader_a")

    lines = profile.splitlines()
    assert lines[0] == f"Recent rated reads, most recent first (up to {PROFILE_READS}):"
    assert len(lines) == 1 + PROFILE_READS
    assert lines[1] == "- Judging Marker 01 by Jonas Orme, Petra Vale: 2/5"
    assert lines[2] == "- Judging Marker 02 by Petra Vale: 3/5"  # a narrator is not an author
    assert lines[-1] == f"- Judging Marker {PROFILE_READS:02d} by Petra Vale: {1 + PROFILE_READS % 5}/5"
    assert "Judging Marker 00" not in profile and "note" not in profile

    # The loader's own connection refuses writes at the server.
    with judging.template_session(DB_NAME) as session, pytest.raises(DBAPIError) as refused:
        session.execute(text("CREATE TABLE judging_write_probe (x integer)"))
    assert "read-only" in str(refused.value.orig)


def test_the_loader_refuses_a_template_without_the_reader(template: str) -> None:
    with pytest.raises(judging.EvalInputError, match="reader_b"):
        judging.template_profile_loader()(DB_NAME, "reader_b")
