"""Copy a real reader between two local databases: a stand-in for prod and an eval template.

The test builds ``eval_test_real_src`` (the "prod" side) and clones it into
``eval_test_real_dst`` (the template), both migrated to head and emptied, and drops both
afterwards; it touches no other database. Every row is synthetic.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from agentic_librarian.db.models import Base, Edition, ReadingHistory, Suggestions, ToRead, User, Work
from agentic_librarian.evals.personas import template_email
from agentic_librarian.evals.readers import (
    CopyReport,
    RealReaderCopyError,
    copy_real_reader,
    read_seeded_on,
    seeded_on_statement,
)
from alembic import command

pytestmark = pytest.mark.db_integration

SRC = "eval_test_real_src"
DST = "eval_test_real_dst"
REPO_ROOT = Path(__file__).resolve().parents[2]
EMAIL = "synthetic-reader@example.org"
COPIED_ON = date(2026, 12, 15)
SEEDED_ON = date(2026, 12, 8)
SHIFT = timedelta(days=-7)


def _server_url(db_name: str) -> str:
    user = os.getenv("POSTGRES_USER", "librarian")
    password = os.getenv("POSTGRES_PASSWORD", "librarian_secret_password")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    return f"postgresql://{user}:{password}@{host}:{port}/{db_name}"


def _drop_ours(admin: Engine) -> None:
    with admin.connect() as conn:
        for name in (DST, SRC):
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture()
def databases() -> Iterator[tuple[Engine, Engine]]:
    """``(prod stand-in, template)`` engines, both at head with no rows and an eval_manifest."""
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool)
    _drop_ours(admin)
    engines: list[Engine] = []
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{SRC}"'))
        src = create_engine(_server_url(SRC), poolclass=NullPool)
        engines.append(src)
        with src.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        cfg.set_main_option("sqlalchemy.url", _server_url(SRC))
        command.upgrade(cfg, "head")
        with src.begin() as conn:
            tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
            conn.execute(text(f"TRUNCATE {tables} CASCADE"))
            conn.execute(text("CREATE TABLE eval_manifest (key text PRIMARY KEY, value jsonb NOT NULL)"))
        # Cloned rather than migrated twice: same schema, half the time.
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{DST}" TEMPLATE "{SRC}"'))
        dst = create_engine(_server_url(DST), poolclass=NullPool)
        engines.append(dst)
        yield src, dst
    finally:
        for engine in engines:
            engine.dispose()
        _drop_ours(admin)
        admin.dispose()


def _catalog(session: Session, ids: dict[str, UUID], *, missing: set[str]) -> None:
    for name in ("pitched", "reading", "finished", "new"):
        if name not in missing:
            session.add(Work(id=ids[name], title=f"Work {name}"))
    session.flush()
    for name in ("finished", "new"):
        if name not in missing:
            session.add(Edition(id=ids[f"{name}_edition"], work_id=ids[name], format="ebook"))
    session.flush()


def _seed_prod(session: Session, ids: dict[str, UUID]) -> None:
    reader, other = User(id=uuid4(), email=EMAIL), User(id=uuid4(), email="someone-else@example.org")
    session.add_all([reader, other])
    session.flush()
    pitch = Suggestions(
        id=uuid4(),
        user_id=reader.id,
        work_id=ids["pitched"],
        status="Suggested",
        suggested_at=datetime(2026, 12, 10, 9, 30, tzinfo=UTC),
        context="SYNTHETIC-CONTEXT",
        justification="SYNTHETIC-JUSTIFICATION",
        because_tropes=["Found Family"],
        because_title="SYNTHETIC-BECAUSE",
        conversation_id=uuid4(),
        turn_id=uuid4(),
        turn_position=1,
    )
    dismissed_new = Suggestions(
        id=uuid4(),
        user_id=reader.id,
        work_id=ids["new"],
        status="Dismissed",
        suggested_at=datetime(2026, 12, 1, tzinfo=UTC),
        verdict_at=datetime(2026, 12, 2, tzinfo=UTC),
    )
    session.add_all([pitch, dismissed_new])
    session.flush()
    session.add_all(
        [
            ToRead(
                id=uuid4(),
                user_id=reader.id,
                work_id=ids["reading"],
                source="chat",
                state="reading",
                suggestion_id=pitch.id,
                format="ebook",
                started_at=datetime(2026, 12, 12, 8, 0, tzinfo=UTC),
                created_at=datetime(2026, 12, 11, 8, 0, tzinfo=UTC),
                updated_at=datetime(2026, 12, 12, 8, 0, tzinfo=UTC),
            ),
            ReadingHistory(
                id=uuid4(),
                user_id=reader.id,
                edition_id=ids["finished_edition"],
                date_started=date(2026, 11, 1),
                date_completed=date(2026, 11, 20),
                user_rating=4,
                user_notes="SYNTHETIC-NOTE",
            ),
            ReadingHistory(
                id=uuid4(),
                user_id=reader.id,
                edition_id=ids["new_edition"],
                date_completed=date(2026, 12, 14),
            ),
            ReadingHistory(
                id=uuid4(),
                user_id=other.id,
                edition_id=ids["finished_edition"],
                date_completed=date(2026, 10, 1),
                user_notes="SYNTHETIC-OTHER",
            ),
        ]
    )
    session.flush()


def _counts(session: Session) -> dict[str, int]:
    tables = ("users", "reading_history", "suggestions", "to_read", "works", "editions")
    return {t: session.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() for t in tables}


def test_copy_lands_the_reader_in_the_template(databases: tuple[Engine, Engine]) -> None:
    src, dst = databases
    names = ("pitched", "reading", "finished", "new", "finished_edition", "new_edition")
    ids = {name: uuid4() for name in names}
    with Session(src) as session:
        _catalog(session, ids, missing=set())
        _seed_prod(session, ids)
        session.commit()
    with Session(dst) as session:
        # "new" was added to prod after the snapshot.
        _catalog(session, ids, missing={"new"})
        session.execute(seeded_on_statement(SEEDED_ON))
        session.commit()
    with Session(src) as session:
        prod_before = _counts(session)

    with Session(src) as prod, Session(dst) as template:
        report = copy_real_reader(
            prod, template, prod_email=" Synthetic-Reader@Example.org ", key="reader_a", copied_on=COPIED_ON
        )
        assert not prod.in_transaction()
        template.commit()

    assert report == CopyReport(key="reader_a", history=1, to_read=1, suggestions=1, skipped_missing_work=2)
    with Session(src) as session:
        assert _counts(session) == prod_before
    with Session(dst) as session:
        (user,) = session.execute(select(User)).scalars().all()
        assert (user.email, user.display_name, user.firebase_uid, user.subscriber_until) == (
            template_email("reader_a"),
            "Eval reader reader_a",
            None,
            None,
        )
        assert read_seeded_on(session) == SEEDED_ON
        assert _counts(session) == {
            "users": 1,
            "reading_history": 1,
            "suggestions": 1,
            "to_read": 1,
            "works": 3,
            "editions": 1,
        }
        (read,) = session.execute(select(ReadingHistory)).scalars().all()
        assert (read.user_id, read.edition_id, read.date_started, read.date_completed, read.user_rating) == (
            user.id,
            ids["finished_edition"],
            date(2026, 11, 1) + SHIFT,
            date(2026, 11, 20) + SHIFT,
            4,
        )
        assert read.user_notes is None
        (pitch,) = session.execute(select(Suggestions)).scalars().all()
        expected_pitch: tuple[Any, ...] = (
            user.id,
            ids["pitched"],
            "Suggested",
            datetime(2026, 12, 10, 9, 30, tzinfo=UTC) + SHIFT,
            None,
            "SYNTHETIC-JUSTIFICATION",
            ["Found Family"],
            "SYNTHETIC-BECAUSE",
            None,
            None,
            None,
            1,
        )
        assert (
            pitch.user_id,
            pitch.work_id,
            pitch.status,
            pitch.suggested_at,
            pitch.verdict_at,
            pitch.justification,
            pitch.because_tropes,
            pitch.because_title,
            pitch.context,
            pitch.conversation_id,
            pitch.turn_id,
            pitch.turn_position,
        ) == expected_pitch
        (entry,) = session.execute(select(ToRead)).scalars().all()
        assert (
            entry.user_id,
            entry.work_id,
            entry.source,
            entry.state,
            entry.suggestion_id,
            entry.format,
            entry.started_at,
            entry.resolved_at,
            entry.created_at,
            entry.updated_at,
        ) == (
            user.id,
            ids["reading"],
            "chat",
            "reading",
            pitch.id,
            "ebook",
            datetime(2026, 12, 12, 8, 0, tzinfo=UTC) + SHIFT,
            None,
            datetime(2026, 12, 11, 8, 0, tzinfo=UTC) + SHIFT,
            datetime(2026, 12, 12, 8, 0, tzinfo=UTC) + SHIFT,
        )

    # A second copy of the same key is refused and writes nothing.
    with Session(src) as prod, Session(dst) as template, pytest.raises(ValueError, match="reader_a"):
        copy_real_reader(prod, template, prod_email=EMAIL, key="reader_a", copied_on=COPIED_ON)
    with Session(dst) as session:
        assert _counts(session)["users"] == 1


def test_prod_must_be_read_from_a_fresh_transaction(databases: tuple[Engine, Engine]) -> None:
    # SET TRANSACTION is only valid first, so a prod session that already ran a query
    # cannot be read outside a read-only snapshot; the error must not carry the email.
    src, dst = databases
    with Session(src) as session:
        session.add(User(id=uuid4(), email=EMAIL))
        session.commit()

    with Session(src) as prod, Session(dst) as template:
        prod.execute(text("SELECT 1"))
        with pytest.raises(RealReaderCopyError) as caught:
            copy_real_reader(prod, template, prod_email=EMAIL, key="reader_b", copied_on=COPIED_ON)
        template.rollback()

    assert "reader_b" in str(caught.value) and "25001" in str(caught.value)
    assert EMAIL not in str(caught.value)
    with Session(dst) as session:
        assert _counts(session)["users"] == 0
