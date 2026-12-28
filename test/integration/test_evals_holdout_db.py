"""Make a hold-out variant of a template reader on a local Postgres.

The test builds its own ``eval_test_holdout`` database (migrated to head, every table then
emptied as the real template is) with a made-up catalog, and drops it afterwards; it touches
no other database.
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
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from agentic_librarian.db.models import (
    TROPE_APPROVED,
    Author,
    Base,
    Edition,
    ReadingHistory,
    Suggestions,
    ToRead,
    Trope,
    Usage,
    User,
    Work,
    WorkContributor,
    WorkTrope,
)
from agentic_librarian.evals import holdout
from agentic_librarian.evals.personas import template_email
from alembic import command

pytestmark = pytest.mark.db_integration

DB_NAME = "eval_test_holdout"
REPO_ROOT = Path(__file__).resolve().parents[2]
SEEDED_ON = date(2026, 12, 1)
KEY = "holdout_reader"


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


def _work_id(n: int) -> UUID:
    # Fixed ids so the tie at the boundary (works 10 and 11) has a known winner.
    return UUID(f"00000000-0000-4000-8000-{n:012d}")


def _user(session: Session, key: str) -> UUID:
    user = User(id=uuid4(), email=template_email(key), display_name=f"Eval persona {key}")
    session.add(user)
    session.flush()
    return user.id


def _read(
    session: Session, user: UUID, edition: UUID, days_ago: int, rating: int | None, notes: str | None = None
) -> None:
    session.add(
        ReadingHistory(
            id=uuid4(),
            edition_id=edition,
            user_id=user,
            date_completed=SEEDED_ON - timedelta(days=days_ago),
            user_rating=rating,
            date_started=SEEDED_ON - timedelta(days=days_ago + 7),
            user_notes=notes,
        )
    )


def _catalog(session: Session) -> dict[int, UUID]:
    """Seventeen made-up works, one edition each; edition ids by work number."""
    author = Author(id=uuid4(), name="Ilse Vantongeren")
    session.add(author)
    session.flush()
    editions: dict[int, UUID] = {}
    for n in range(1, 18):
        session.add(Work(id=_work_id(n), title=f"Holdout Marker {n:02d}"))
        session.flush()
        session.add(WorkContributor(work_id=_work_id(n), author_id=author.id, role="Author"))
        editions[n] = uuid4()
        session.add(Edition(id=editions[n], work_id=_work_id(n), format="ebook"))
    tropes = {
        name: Trope(id=uuid4(), name=name, status=status)
        for name, status in (
            ("Lighthouse Keepers", TROPE_APPROVED),
            ("Tidal Magic", TROPE_APPROVED),
            ("Drafty", "proposed"),
        )
    }
    session.add_all(tropes.values())
    session.flush()
    for n, names in ((1, ("Lighthouse Keepers", "Tidal Magic", "Drafty")), (2, ("Drafty",))):
        session.add_all(WorkTrope(work_id=_work_id(n), trope_id=tropes[name].id) for name in names)
    session.flush()
    return editions


# Twelve rated reads: work n finished n*10 days ago, rated 5 except work 3 (rated 3, so it
# never qualifies) and works 10 and 11, finished the same day (the lower id wins the tie).
RATINGS = dict.fromkeys(range(1, 13), 5) | {3: 3}
DAYS_AGO = {n: n * 10 for n in range(1, 13)} | {11: 100}
# Qualifying, newest first: 1, 2, 4..9, then 10 and 11 tie on day 100 (10 first), then 12.
EXPECTED_HELD = [_work_id(n) for n in (1, 2, 4, 5, 6, 7, 8, 9, 10, 11)]


def _seed_reader(session: Session, editions: dict[int, UUID]) -> UUID:
    user = _user(session, KEY)
    # A sign-in the variant must not inherit.
    session.get(User, user).firebase_uid = "fixture-uid-holdout-reader"
    for n in range(1, 13):
        # Notes on every read; one names a held-out book. The variant's reads carry none.
        _read(session, user, editions[n], DAYS_AGO[n], RATINGS[n], notes=f"Reminded me of Holdout Marker 0{n % 9 + 1}")
    # An older, unrated read of held work 1: it goes with its work.
    _read(session, user, editions[1], 900, None)
    # An unrated read of work 13: never qualifies, always kept.
    _read(session, user, editions[13], 5, None)
    at = datetime(2026, 11, 1, tzinfo=UTC)
    pitches = {
        # A pitch of held work 2 that the list entry below came from: both go.
        "held_saved": Suggestions(id=uuid4(), user_id=user, work_id=_work_id(2), status="Suggested", suggested_at=at),
        # A recent pitch of held work 4 (cooldown would hide it): goes.
        "held_cooling": Suggestions(id=uuid4(), user_id=user, work_id=_work_id(4), status="Suggested", suggested_at=at),
        # A dismissal of kept work 14, and a pitch of kept work 15 its list entry came from: kept.
        "kept_dismissed": Suggestions(
            id=uuid4(),
            user_id=user,
            work_id=_work_id(14),
            status="Dismissed",
            suggested_at=at,
            verdict_at=at,
            justification="Close to Holdout Marker 02 in mood.",
            context="dismissed from chat",
        ),
        # Its reasons name held-out work 1 by title: the variant's copy must not.
        "kept_saved": Suggestions(
            id=uuid4(),
            user_id=user,
            work_id=_work_id(15),
            status="Suggested",
            suggested_at=at,
            because_tropes=["Lighthouse Keepers"],
            because_title="Holdout Marker 01",
            justification="If you loved Holdout Marker 01, this is its quieter cousin.",
            context="recommendation turn",
            turn_position=1,
        ),
    }
    session.add_all(pitches.values())
    session.flush()
    for work, pitch in ((2, pitches["held_saved"]), (15, pitches["kept_saved"]), (12, None)):
        session.add(
            ToRead(
                id=uuid4(),
                user_id=user,
                work_id=_work_id(work),
                source="chat" if pitch else "reader",
                state="saved",
                suggestion_id=pitch.id if pitch else None,
                created_at=at,
                updated_at=at,
            )
        )
    session.flush()
    return user


def _rows(session: Session, user: UUID) -> dict[str, list[tuple[Any, ...]]]:
    """Every copied-table row of a user, all columns, sorted: to compare before and after."""
    out: dict[str, list[tuple[Any, ...]]] = {}
    for model in (ReadingHistory, Suggestions, ToRead):
        table = model.__table__
        out[table.name] = sorted(
            (tuple(str(v) for v in row) for row in session.execute(select(table).where(table.c.user_id == user))),
        )
    return out


def _history_works(session: Session, user: UUID) -> list[UUID]:
    return list(
        session.execute(
            select(Edition.work_id)
            .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
            .where(ReadingHistory.user_id == user)
        ).scalars()
    )


def _manifest(session: Session) -> dict[str, Any]:
    return dict(session.execute(text("SELECT key, value FROM eval_manifest")).all())


def test_holdout_reader_removes_history_list_and_pitches(template: Engine) -> None:
    with Session(template) as session:
        editions = _catalog(session)
        original = _seed_reader(session, editions)
        session.commit()

    with Session(template) as session:
        owned_before = holdout.owned_row_counts(session, original)
        rows_before = _rows(session, original)
        users_before = session.execute(select(User.__table__).where(User.id == original)).one()
        pitch_columns = (
            Suggestions.work_id,
            Suggestions.status,
            Suggestions.because_tropes,
            Suggestions.suggested_at,
            Suggestions.verdict_at,
            Suggestions.turn_position,
        )
        original_pitches = {
            row.work_id: row for row in session.execute(select(*pitch_columns).where(Suggestions.user_id == original))
        }
        assert owned_before["reading_history"] == 14 and owned_before["to_read"] == 3

    with Session(template) as session:
        report = holdout.make_holdout_reader(session, KEY)
        session.commit()

    assert report == holdout.HoldoutReport(
        key=KEY, held_out=10, history_left=3, history_removed=11, to_read_removed=1, pitches_removed=2
    )

    with Session(template) as session:
        variant = session.execute(select(User.id).where(User.email == template_email(KEY + "__holdout"))).scalar_one()
        # History: exactly the ten newest works rated 4+ are gone, with every read of them.
        assert sorted(_history_works(session, variant)) == sorted([_work_id(3), _work_id(12), _work_id(13)])
        assert not set(_history_works(session, variant)) & set(EXPECTED_HELD)
        # Kept reads keep their dates and ratings (no shift: the variant sits beside the original).
        kept = {
            work: (completed, rating)
            for work, completed, rating in session.execute(
                select(Edition.work_id, ReadingHistory.date_completed, ReadingHistory.user_rating)
                .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
                .where(ReadingHistory.user_id == variant)
            )
        }
        assert kept[_work_id(3)] == (SEEDED_ON - timedelta(days=30), 3)
        assert kept[_work_id(13)] == (SEEDED_ON - timedelta(days=5), None)
        # To Read: the held work's entry is gone; the others stay, a saved pitch re-pointed at the variant's copy.
        to_read = dict(
            session.execute(select(ToRead.work_id, ToRead.suggestion_id).where(ToRead.user_id == variant)).all()
        )
        assert set(to_read) == {_work_id(12), _work_id(15)}
        variant_pitches = {
            work: (pitch_id, status)
            for pitch_id, work, status in session.execute(
                select(Suggestions.id, Suggestions.work_id, Suggestions.status).where(Suggestions.user_id == variant)
            )
        }
        # Pitches: the held works' are gone (so neither cooldown nor the list hides them); the rest stay.
        assert set(variant_pitches) == {_work_id(14), _work_id(15)}
        assert variant_pitches[_work_id(14)][1] == "Dismissed"
        assert to_read[_work_id(15)] == variant_pitches[_work_id(15)][0]
        assert to_read[_work_id(12)] is None
        # Kept pitches keep their verdict, reasons-by-trope, times and position.
        variant_pitch_rows = {
            row.work_id: row for row in session.execute(select(*pitch_columns).where(Suggestions.user_id == variant))
        }
        for work in (_work_id(14), _work_id(15)):
            assert tuple(variant_pitch_rows[work]) == tuple(original_pitches[work])
        assert variant_pitch_rows[_work_id(15)].because_tropes == ["Lighthouse Keepers"]
        # No free text that could name a book: the variant's pitches and reads are blank there...
        scrubbed = session.execute(
            select(Suggestions.because_title, Suggestions.justification, Suggestions.context).where(
                Suggestions.user_id == variant
            )
        ).all()
        assert len(scrubbed) == 2 and all(row == (None, None, None) for row in scrubbed)
        notes = session.execute(select(ReadingHistory.user_notes).where(ReadingHistory.user_id == variant)).scalars()
        assert list(notes) == [None, None, None]
        # ...while the original's are not (and are unchanged: _rows below).
        assert session.execute(
            select(Suggestions.because_title, Suggestions.justification, Suggestions.context).where(
                Suggestions.user_id == original, Suggestions.work_id == _work_id(15)
            )
        ).one() == (
            "Holdout Marker 01",
            "If you loved Holdout Marker 01, this is its quieter cousin.",
            "recommendation turn",
        )
        assert all(
            session.execute(
                select(ReadingHistory.user_notes).where(
                    ReadingHistory.user_id == original, ReadingHistory.user_rating.is_not(None)
                )
            ).scalars()
        )
        # The variant's own user row: the original's name, no sign-in, its own address.
        variant_user = session.execute(select(User.__table__).where(User.id == variant)).one()
        assert variant_user.display_name == users_before.display_name == f"Eval persona {KEY}"
        assert variant_user.firebase_uid is None and users_before.firebase_uid == "fixture-uid-holdout-reader"
        assert variant_user.email == template_email(KEY + "__holdout")
        # Nothing in the tables the copy skips.
        owned_variant = holdout.owned_row_counts(session, variant)
        assert all(owned_variant[name] == 0 for name in holdout.SKIPPED_TABLES)
        assert owned_variant["reading_history"] == 3

        # The manifest lists the held works, newest first, and the rule they were chosen under.
        assert _manifest(session)[f"holdout.{KEY}"] == {
            "work_ids": [str(w) for w in EXPECTED_HELD],
            "min_rating": 4,
            "rule": 1,
        }

        # The original is unchanged: every user-owned table's count, every copied row, its user row.
        assert holdout.owned_row_counts(session, original) == owned_before
        assert _rows(session, original) == rows_before
        assert session.execute(select(User.__table__).where(User.id == original)).one() == users_before

        # What a hold-out case is graded against: the held works and their approved tropes only.
        truth = holdout.read_holdout_truth(session, KEY)
        assert truth.work_ids == tuple(str(w) for w in EXPECTED_HELD)
        assert truth.tropes[str(_work_id(1))] == ("Lighthouse Keepers", "Tidal Magic")
        assert truth.tropes[str(_work_id(2))] == ()

    # No re-roll: a second variant is refused and nothing changes.
    with Session(template) as session:
        with pytest.raises(holdout.HoldoutRefusedError, match="already has a hold-out variant"):
            holdout.make_holdout_reader(session, KEY)
        session.rollback()
        assert holdout.owned_row_counts(session, original) == owned_before
        variants = session.execute(select(User.id).where(User.email.endswith("__holdout@example.invalid"))).all()
        assert len(variants) == 1

    # The refusals that need a database, each before anything is written.
    with Session(template) as session:
        sparse = _user(session, "sparse_reader")
        _read(session, sparse, editions[14], 3, 4)
        _read(session, sparse, editions[15], 9, 5)
        _read(session, sparse, editions[13], 1, 2)
        # Rated 5, then re-read and rated 2: the latest rating is the verdict, so not a favourite.
        _read(session, sparse, editions[16], 20, 5)
        _read(session, sparse, editions[16], 10, 2)
        # An old favourite re-read yesterday without a rating: it sorts by its rated finish
        # (50 days ago), after 14 and 15, not first.
        _read(session, sparse, editions[17], 50, 5)
        _read(session, sparse, editions[17], 1, None)
        # A favourite once, re-rated 3 since: no favourite left.
        low = _user(session, "low_rater")
        _read(session, low, editions[14], 30, 5)
        _read(session, low, editions[14], 3, 3)
        chatty = _user(session, "chatty_reader")
        _read(session, chatty, editions[14], 3, 5)
        session.add(Usage(id=uuid4(), user_id=chatty, vendor="gemini", model="m", input_tokens=1, output_tokens=1))
        session.commit()

    for key, match in (
        ("nobody_here", "no reader 'nobody_here'"),
        ("low_rater", "no work whose latest rating is 4 or more"),
        ("chatty_reader", r"rows in tables the hold-out copy does not copy: usage \(1\)"),
    ):
        with Session(template) as session:
            users = session.execute(select(func.count(User.id))).scalar_one()
            with pytest.raises(holdout.HoldoutRefusedError, match=match):
                holdout.make_holdout_reader(session, key)
            session.rollback()
            assert session.execute(select(func.count(User.id))).scalar_one() == users
            assert f"holdout.{key}" not in _manifest(session)

    # Fewer than ten qualifying works: what there is is held out, and counted.
    with Session(template) as session:
        sparse_report = holdout.make_holdout_reader(session, "sparse_reader")
        session.commit()
    # Held: 14, 15, 17 (by rated finish); left: work 13 and both reads of work 16.
    assert (sparse_report.held_out, sparse_report.history_left, sparse_report.history_removed) == (3, 3, 4)
    with Session(template) as session:
        assert _manifest(session)["holdout.sparse_reader"]["work_ids"] == [
            str(_work_id(14)),
            str(_work_id(15)),
            str(_work_id(17)),
        ]
