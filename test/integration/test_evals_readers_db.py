"""Seed a persona into a small eval template and clone it per case, on a local Postgres.

The test builds its own ``eval_test_readers`` database (migrated to head, every table then
emptied as the real template is) and drops it afterwards; it touches no other database.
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

from agentic_librarian.db.models import (
    Author,
    Base,
    Edition,
    ReadingHistory,
    Suggestions,
    ToRead,
    Trope,
    User,
    Work,
    WorkContributor,
    WorkTrope,
)
from agentic_librarian.evals.personas import Persona, template_email
from agentic_librarian.evals.readers import (
    UnresolvedHistoryError,
    clone_reader,
    read_seeded_on,
    seed_template_reader,
)
from alembic import command

pytestmark = pytest.mark.db_integration

DB_NAME = "eval_test_readers"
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
def template() -> Iterator[Engine]:
    """An engine on an eval template at head with no rows at all, like a restored one."""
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
        with engine.begin() as conn:
            tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
            conn.execute(text(f"TRUNCATE {tables} CASCADE"))
            conn.execute(text("CREATE TABLE eval_manifest (key text PRIMARY KEY, value jsonb NOT NULL)"))
        yield engine
    finally:
        engine.dispose()
        _drop_ours(admin)
        admin.dispose()


def _work(session: Session, title: str, author: Author, *formats: str | None, role: str = "Author") -> Work:
    work = Work(id=uuid4(), title=title)
    session.add(work)
    session.flush()
    session.add(WorkContributor(work_id=work.id, author_id=author.id, role=role))
    for fmt in formats:
        session.add(Edition(id=uuid4(), work_id=work.id, format=fmt))
    session.flush()
    return work


def _edition(session: Session, work_id: UUID, fmt: str | None) -> UUID:
    return session.execute(select(Edition.id).where(Edition.work_id == work_id, Edition.format == fmt)).scalar_one()


def _catalog(session: Session) -> dict[str, UUID]:
    """Work ids by short name (ids, not instances: a commit expires the instances)."""
    authors = {name: Author(id=uuid4(), name=name) for name in ("Mara Lind", "Ode Brannigan", "Pell Varga")}
    session.add_all(authors.values())
    session.flush()
    orchard = _work(session, "The Quiet Orchard", authors["Mara Lind"], "ebook", "audiobook")
    # Same title and author, fewer tropes: the resolver must prefer the first and report the tie.
    orchard_twin = _work(session, "The Quiet Orchard", authors["Mara Lind"], "audiobook")
    salt = _work(session, "Salt and Signal", authors["Ode Brannigan"], "paperback")
    lanterns = _work(session, "Lanterns Below", authors["Pell Varga"], "ebook")
    north = _work(session, "North of Nowhere", authors["Pell Varga"])
    grim = _work(session, "Grim Harvest", authors["Ode Brannigan"], "hardcover")
    # Credited only as a translator: not a match for "by Mara Lind".
    translated = _work(session, "Glass Rivers", authors["Mara Lind"], "ebook", role="Translator")
    tropes = [Trope(id=uuid4(), name=name) for name in ("Found Family", "Slow Burn")]
    session.add_all(tropes)
    session.flush()
    session.add_all(WorkTrope(work_id=orchard.id, trope_id=t.id) for t in tropes)
    session.add(WorkTrope(work_id=orchard_twin.id, trope_id=tropes[0].id))
    session.flush()
    named = {"orchard": orchard, "salt": salt, "lanterns": lanterns, "north": north, "grim": grim, "glass": translated}
    return {name: work.id for name, work in named.items()}


PERSONA = Persona.model_validate(
    {
        "key": "orchard_reader",
        "description": "Quiet literary fiction with a found-family core.",
        "likes": ["found family"],
        "dislikes": ["gore"],
        "history": [
            {"title": "The Quiet Orchard", "author": "Mara Lind", "rating": 5, "days_ago": 800, "format": "audiobook"},
            {"title": "salt and signal", "author": "ode  brannigan", "days_ago": 30},
            {"title": "Lanterns Below", "author": "Pell Varga", "rating": 3, "days_ago": 400},
            {"title": "Lanterns Below", "author": "Pell Varga", "rating": 4, "days_ago": 5},
        ],
        "to_read": [{"title": "North of Nowhere", "author": "Pell Varga"}],
        "dismissed": [{"title": "Grim Harvest", "author": "Ode Brannigan"}],
    }
)


def _read_order(row: tuple[Any, ...]) -> tuple[date, str]:
    return (row[2], str(row[0]))


def _history(session: Session, user_id: UUID) -> list[tuple[Any, ...]]:
    rows = session.execute(
        select(
            ReadingHistory.edition_id,
            ReadingHistory.date_started,
            ReadingHistory.date_completed,
            ReadingHistory.user_rating,
            ReadingHistory.user_notes,
        ).where(ReadingHistory.user_id == user_id)
    ).all()
    return sorted((tuple(r) for r in rows), key=_read_order)


def _pitches(session: Session, user_id: UUID) -> list[Suggestions]:
    return list(
        session.execute(select(Suggestions).where(Suggestions.user_id == user_id).order_by(Suggestions.work_id))
        .scalars()
        .all()
    )


def _to_read(session: Session, user_id: UUID) -> list[ToRead]:
    return list(
        session.execute(select(ToRead).where(ToRead.user_id == user_id).order_by(ToRead.work_id, ToRead.state))
        .scalars()
        .all()
    )


def _count(session: Session, model: Any, user_id: UUID) -> int:
    return len(session.execute(select(model.id).where(model.user_id == user_id)).all())


def _shift(value: Any, days: int) -> Any:
    return None if value is None else value + timedelta(days=days)


def test_seed_then_clone_twice_isolates_each_case(template: Engine) -> None:
    with Session(template) as session:
        books = _catalog(session)
        session.commit()

    with Session(template) as session:
        report = seed_template_reader(session, PERSONA, seeded_on=SEEDED_ON)
        session.commit()

    assert report.resolved == 4
    assert report.unresolved == []
    assert report.ambiguous == [("The Quiet Orchard", "Mara Lind")]

    with Session(template) as session:
        (user,) = session.execute(select(User)).scalars().all()
        assert (user.id, user.email) == (report.user_id, template_email("orchard_reader"))
        assert read_seeded_on(session) == SEEDED_ON
        assert _history(session, report.user_id) == sorted(
            [
                (_edition(session, books["orchard"], "audiobook"), None, date(2024, 9, 22), 5, None),
                # No ebook edition: the read is logged against the one edition the work has.
                (_edition(session, books["salt"], "paperback"), None, date(2026, 11, 1), None, None),
                (_edition(session, books["lanterns"], "ebook"), None, date(2025, 10, 27), 3, None),
                (_edition(session, books["lanterns"], "ebook"), None, date(2026, 11, 26), 4, None),
            ],
            key=_read_order,
        )
        seeded_at = datetime(2026, 12, 1, tzinfo=UTC)
        (saved,) = _to_read(session, report.user_id)
        assert (saved.work_id, saved.state, saved.source, saved.suggestion_id) == (
            books["north"],
            "saved",
            "reader",
            None,
        )
        assert saved.created_at == saved.updated_at == seeded_at
        (dismissed,) = _pitches(session, report.user_id)
        assert (dismissed.work_id, dismissed.status) == (books["grim"], "Dismissed")
        assert dismissed.suggested_at == dismissed.verdict_at == seeded_at
        # Seeding writes no catalog rows.
        assert session.execute(text("SELECT count(*) FROM works")).scalar() == 7
        assert session.execute(text("SELECT count(*) FROM editions")).scalar() == 7

        # A real reader's template (Task 4) also has a live pitch, a book being read from that
        # pitch, and a finished one: every date and timestamp column is set at least once.
        pitch = Suggestions(
            id=uuid4(),
            user_id=report.user_id,
            work_id=books["lanterns"],
            status="Suggested",
            suggested_at=datetime(2026, 11, 20, 9, 30, tzinfo=UTC),
            justification="Because of the lanterns.",
            because_tropes=["Found Family"],
        )
        session.add(pitch)
        session.flush()
        session.add_all(
            [
                ToRead(
                    id=uuid4(),
                    user_id=report.user_id,
                    work_id=books["salt"],
                    source="chat",
                    state="reading",
                    suggestion_id=pitch.id,
                    format="paperback",
                    started_at=datetime(2026, 11, 22, 8, 0, tzinfo=UTC),
                    created_at=datetime(2026, 11, 21, 8, 0, tzinfo=UTC),
                    updated_at=datetime(2026, 11, 22, 8, 0, tzinfo=UTC),
                ),
                ToRead(
                    id=uuid4(),
                    user_id=report.user_id,
                    work_id=books["orchard"],
                    source="reader",
                    state="finished",
                    started_at=datetime(2024, 9, 1, tzinfo=UTC),
                    resolved_at=datetime(2024, 9, 22, 18, 0, tzinfo=UTC),
                    created_at=datetime(2024, 8, 1, tzinfo=UTC),
                    updated_at=datetime(2024, 9, 22, 18, 0, tzinfo=UTC),
                ),
            ]
        )
        session.execute(
            select(ReadingHistory).where(
                ReadingHistory.user_id == report.user_id, ReadingHistory.date_completed == date(2026, 11, 26)
            )
        ).scalar_one().date_started = date(2026, 11, 10)
        session.commit()

    with Session(template) as session:
        template_history = _history(session, report.user_id)
        template_pitches = [
            (p.id, p.work_id, p.status, p.suggested_at, p.verdict_at) for p in _pitches(session, report.user_id)
        ]
        template_to_read = [
            (
                t.id,
                t.work_id,
                t.state,
                t.source,
                t.format,
                t.suggestion_id,
                t.started_at,
                t.resolved_at,
                t.created_at,
                t.updated_at,
            )
            for t in _to_read(session, report.user_id)
        ]
        # The run's clock is set past every shifted value: this test pins the shift itself
        # (test_a_clone_never_dates_a_row_in_the_future pins the clamp).
        later = datetime(2030, 1, 1, tzinfo=UTC)
        clone_a = clone_reader(session, report.user_id, shift_days=14, label="case_a", now=later)
        clone_b = clone_reader(session, report.user_id, shift_days=45, label="case-b", now=later)
        session.commit()

    assert len({report.user_id, clone_a, clone_b}) == 3
    with Session(template) as session:
        for clone, shift in ((clone_a, 14), (clone_b, 45)):
            email = session.execute(select(User.email).where(User.id == clone)).scalar_one()
            assert email.startswith(f"eval-case+{'case_a' if shift == 14 else 'case-b'}-")
            assert email.endswith("@example.invalid")

            history = _history(session, clone)
            assert len(history) == len(template_history) == 4
            assert history == sorted(
                (
                    (edition, _shift(started, shift), _shift(completed, shift), rating, notes)
                    for edition, started, completed, rating, notes in template_history
                ),
                key=_read_order,
            )

            pitches = _pitches(session, clone)
            assert [(p.work_id, p.status, p.suggested_at, p.verdict_at) for p in pitches] == [
                (work, status, _shift(at, shift), _shift(verdict, shift))
                for _, work, status, at, verdict in template_pitches
            ]
            assert not {p.id for p in pitches} & {p[0] for p in template_pitches}
            live = next(p for p in pitches if p.status == "Suggested")
            assert (live.justification, live.because_tropes) == ("Because of the lanterns.", ["Found Family"])

            to_read = _to_read(session, clone)
            assert [
                (t.work_id, t.state, t.source, t.format, t.started_at, t.resolved_at, t.created_at, t.updated_at)
                for t in to_read
            ] == [
                (work, state, source, fmt, _shift(s, shift), _shift(r, shift), _shift(c, shift), _shift(u, shift))
                for _, work, state, source, fmt, _, s, r, c, u in template_to_read
            ]
            assert not {t.id for t in to_read} & {t[0] for t in template_to_read}
            # The copied "reading" entry points at the clone's own copy of the pitch.
            reading = next(t for t in to_read if t.state == "reading")
            assert reading.suggestion_id == live.id

        # A pitch written in case A reaches neither case B nor the template.
        before_b = _count(session, Suggestions, clone_b)
        before_template = _count(session, Suggestions, report.user_id)
        session.add(
            Suggestions(id=uuid4(), user_id=clone_a, work_id=books["north"], status="Suggested", context="case")
        )
        session.commit()
        assert _count(session, Suggestions, clone_a) == 3
        assert _count(session, Suggestions, clone_b) == before_b == 2
        assert _count(session, Suggestions, report.user_id) == before_template == 2
        assert _history(session, report.user_id) == template_history
        assert session.execute(text("SELECT count(*) FROM users")).scalar() == 3


def test_seeding_with_too_many_missing_books_writes_nothing(template: Engine) -> None:
    with Session(template) as session:
        _catalog(session)
        session.commit()
    persona = PERSONA.model_copy(
        update={
            "key": "missing_reader",
            "history": [
                *PERSONA.history,
                # Only a translator credit: must not resolve.
                PERSONA.history[0].model_copy(update={"title": "Glass Rivers", "days_ago": 3}),
            ],
        }
    )

    with Session(template) as session:
        with pytest.raises(UnresolvedHistoryError) as caught:
            seed_template_reader(session, persona, seeded_on=SEEDED_ON)
        session.commit()

    assert caught.value.unresolved == [("Glass Rivers", "Mara Lind")]
    with Session(template) as session:
        for table in ("users", "reading_history", "to_read", "suggestions", "eval_manifest"):
            assert session.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 0, table


def test_seeding_refuses_a_database_not_named_eval() -> None:
    # The server's maintenance database: reachable, local, and not an eval database.
    from agentic_librarian.evals.guard import NotAnEvalDatabaseError

    engine = create_engine(_server_url("postgres"), poolclass=NullPool)
    try:
        with Session(engine) as session, pytest.raises(NotAnEvalDatabaseError):
            seed_template_reader(session, PERSONA, seeded_on=SEEDED_ON)
    finally:
        engine.dispose()


def test_a_clone_never_dates_a_row_in_the_future(template: Engine) -> None:
    """A real reader copied at 15:00 has rows from that afternoon; cloned a day later at 09:00
    with a one-day shift they would land six hours ahead of the run's clock."""
    with Session(template) as session:
        books = _catalog(session)
        user = User(id=uuid4(), email=template_email("late_reader"), display_name="t")
        session.add(user)
        session.flush()
        copied_at = datetime(2031, 3, 9, 15, tzinfo=UTC)
        session.add(
            Suggestions(id=uuid4(), user_id=user.id, work_id=books["salt"], status="Suggested", suggested_at=copied_at)
        )
        session.add(
            ReadingHistory(
                id=uuid4(),
                user_id=user.id,
                edition_id=_edition(session, books["lanterns"], "ebook"),
                date_completed=date(2031, 3, 9),
            )
        )
        session.commit()
        template_id = user.id

    now = datetime(2031, 3, 10, 9, tzinfo=UTC)
    with Session(template) as session:
        clone = clone_reader(session, template_id, shift_days=1, label="late", now=now)
        session.commit()

    with Session(template) as session:
        (pitch,) = _pitches(session, clone)
        assert pitch.suggested_at == now
        assert pitch.verdict_at is None  # NULL stays NULL, not the run's clock
        ((_edition_id, started, completed, _rating, _notes),) = _history(session, clone)
        assert completed == date(2031, 3, 10) and started is None
