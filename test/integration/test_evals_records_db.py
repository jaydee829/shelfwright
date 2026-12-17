"""Reader state and a turn's picks, read from a real eval database.

The test builds its own ``eval_test_records`` database (migrated to head, so the style
vocabulary is seeded) and drops it afterwards; it touches no other database.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from agentic_librarian.db.models import (
    TROPE_PROPOSED,
    Author,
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
from agentic_librarian.evals.records import Pick, ReaderState, picks_for_turn, reader_state
from agentic_librarian.style_vocab import merge, service
from agentic_librarian.style_vocab.service import ScoutEvidence
from agentic_librarian.style_vocab.vocabulary import Entity
from alembic import command

pytestmark = pytest.mark.db_integration

DB_NAME = "eval_test_records"
REPO_ROOT = Path(__file__).resolve().parents[2]
# Far from the real date, so a rule that read the clock instead of `today` (or the `now`
# given for the cooldown) would fail.
TODAY = date(2031, 3, 10)


def _ago(days: int) -> date:
    return TODAY - timedelta(days=days)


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
def database() -> Iterator[Engine]:
    """An engine on a fresh database at head."""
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
        yield engine
    finally:
        engine.dispose()
        _drop_ours(admin)
        admin.dispose()


def _at(day: date, hour: int = 9) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=UTC)


def _evidence() -> ScoutEvidence:
    return ScoutEvidence(
        search_fired=True,
        search_queries=("invented query",),
        research_attempts=1,
        source_count=3,
        verified=True,
        shortfall=None,
        research_note="An invented note.",
        prompt_versions={"research_work": 1, "classify": 1},
    )


def test_reader_state_and_picks_follow_the_app_rules(database: Engine) -> None:
    turn_id, other_turn = uuid4(), uuid4()
    with Session(database) as session:
        user = User(id=uuid4(), email="eval-records@example.invalid")
        other = User(id=uuid4(), email="eval-records-other@example.invalid")
        author = Author(id=uuid4(), name="Ida Quill")
        session.add_all([user, other, author])
        session.flush()
        titles = (
            "Old Favourite",
            "Recent Read",
            "Just Eligible",
            "Not Yet Eligible",
            "On The List",
            "Taken Off The List",
            "Not For Me",
            "Cooling Down",
            "Long Ago Pitch",
            "Tagged Pick",
            "Bare Pick",
            "Other Turn",
        )
        works = {t: Work(id=uuid4(), title=t) for t in titles}
        works["Tagged Pick"].genres = ["Mystery", "Historical"]
        session.add_all(works.values())
        session.flush()
        session.add_all(WorkContributor(work_id=w.id, author_id=author.id, role="Author") for w in works.values())
        editions = {t: Edition(id=uuid4(), work_id=w.id, format="ebook") for t, w in works.items()}
        session.add_all(editions.values())
        session.flush()
        session.add_all(
            [
                ReadingHistory(user_id=user.id, edition_id=editions["Old Favourite"].id, date_completed=_ago(1500)),
                # Read long ago and again recently: the latest read decides.
                ReadingHistory(user_id=user.id, edition_id=editions["Recent Read"].id, date_completed=_ago(2000)),
                ReadingHistory(user_id=user.id, edition_id=editions["Recent Read"].id, date_completed=_ago(200)),
                # Either side of "more than 2.0 years" (730.5 days).
                ReadingHistory(user_id=user.id, edition_id=editions["Just Eligible"].id, date_completed=_ago(731)),
                ReadingHistory(user_id=user.id, edition_id=editions["Not Yet Eligible"].id, date_completed=_ago(730)),
                # Another reader's history is not this reader's.
                ReadingHistory(user_id=other.id, edition_id=editions["Bare Pick"].id, date_completed=_ago(3000)),
            ]
        )
        approved = Trope(id=uuid4(), name="Slow Burn")
        cosy = Trope(id=uuid4(), name="Cosy Village")
        proposed = Trope(id=uuid4(), name="Invisible Proposal", status=TROPE_PROPOSED)
        session.add_all([approved, cosy, proposed])
        session.flush()
        tagged = works["Tagged Pick"].id
        session.add_all(WorkTrope(work_id=tagged, trope_id=t.id) for t in (approved, cosy, proposed))
        # Only a proposed trope: nothing a reader may see is known yet.
        session.add(WorkTrope(work_id=works["Bare Pick"].id, trope_id=proposed.id))

        def pitch(title: str, status: str, at: datetime, **extra: object) -> Suggestions:
            row = Suggestions(
                id=uuid4(), user_id=user.id, work_id=works[title].id, status=status, suggested_at=at, **extra
            )
            session.add(row)
            session.flush()
            return row

        pitch("Not For Me", "Dismissed", _at(_ago(280)), verdict_at=_at(_ago(279)))
        # Inside and outside the 60-day cooldown, counted back from TODAY.
        pitch("Cooling Down", "Suggested", _at(_ago(25)))
        pitch("Long Ago Pitch", "Suggested", _at(_ago(136)))
        # Written out of order: the rows' turn_position decides what the reader sees first.
        bare = pitch("Bare Pick", "Suggested", _at(TODAY, 10), turn_id=turn_id, turn_position=1)
        tagged_pitch = pitch(
            "Tagged Pick",
            "Suggested",
            _at(TODAY, 10),
            turn_id=turn_id,
            turn_position=0,
            justification="A slow burn in a quiet village.",
            because_tropes=["Slow Burn"],
            because_title="Old Favourite",
        )
        pitch("Other Turn", "Suggested", _at(TODAY, 10), turn_id=other_turn, turn_position=0)
        # Finished four years ago and offered again: its row marks it as a re-read (GH #282).
        reread = pitch("Old Favourite", "Suggested", _at(TODAY, 10), turn_id=turn_id, turn_position=2)
        now = _at(TODAY, 11)
        session.add_all(
            [
                ToRead(
                    user_id=user.id, work_id=works["On The List"].id, source="reader", state="saved", created_at=now
                ),
                ToRead(
                    user_id=user.id,
                    work_id=works["Taken Off The List"].id,
                    source="reader",
                    state="removed",
                    created_at=now,
                    resolved_at=now,
                ),
                ToRead(
                    user_id=user.id,
                    work_id=tagged,
                    source="chat",
                    state="saved",
                    suggestion_id=tagged_pitch.id,
                    created_at=now,
                ),
            ]
        )
        session.flush()
        service.store_scout(
            session,
            Entity.WORK,
            tagged,
            merge.combine({"pacing": ["Slow-Burn"], "prose_density": ["Lean"]}, {}, None, Entity.WORK),
            _evidence(),
        )
        session.commit()
        user_id = user.id
        ids = {t: str(w.id) for t, w in works.items()}
        bare_id, tagged_id, reread_id = str(bare.id), str(tagged_pitch.id), str(reread.id)

    with Session(database) as session:
        # The cooldown is judged on the clock given here, as the app judges it on its own.
        state = reader_state(session, user_id, today=TODAY, now=_at(TODAY, 12))
        picks = picks_for_turn(session, user_id, turn_id)
        # Another reader asking about this turn sees none of its books.
        assert picks_for_turn(session, UUID(int=0), turn_id) == ()
        assert picks_for_turn(session, user_id, uuid4()) == ()

    def by_title(*names: str) -> frozenset[str]:
        return frozenset(ids[n] for n in names)

    assert state == ReaderState(
        read_work_ids=by_title("Old Favourite", "Recent Read", "Just Eligible", "Not Yet Eligible"),
        reread_eligible_work_ids=by_title("Old Favourite", "Just Eligible"),
        to_read_work_ids=by_title("On The List", "Tagged Pick"),
        dismissed_work_ids=by_title("Not For Me"),
        cooling_work_ids=by_title("Cooling Down", "Bare Pick", "Tagged Pick", "Other Turn", "Old Favourite"),
        history_titles=frozenset({"Old Favourite", "Recent Read", "Just Eligible", "Not Yet Eligible"}),
        to_read_titles=frozenset({"On The List", "Tagged Pick"}),
        history_authors=frozenset({"Ida Quill"}),
    )
    assert picks == (
        Pick(
            pitch_id=tagged_id,
            work_id=ids["Tagged Pick"],
            title="Tagged Pick",
            position=0,
            state="saved",
            justification="A slow burn in a quiet village.",
            because_tropes=("Slow Burn",),
            because_title="Old Favourite",
            tropes=("Cosy Village", "Slow Burn"),
            styles={"pacing": ("Slow-Burn",), "prose_density": ("Lean",)},
            genres=("Mystery", "Historical"),
            authors=("Ida Quill",),
            formats=("ebook",),
            reread_marked=False,
        ),
        Pick(
            pitch_id=bare_id,
            work_id=ids["Bare Pick"],
            title="Bare Pick",
            position=1,
            state="none",
            justification=None,
            because_tropes=(),
            because_title=None,
            tropes=None,
            styles=None,
            genres=(),
            authors=("Ida Quill",),
            formats=("ebook",),
            # another reader's history is not this reader's
            reread_marked=False,
        ),
        Pick(
            pitch_id=reread_id,
            work_id=ids["Old Favourite"],
            title="Old Favourite",
            position=2,
            state="none",
            justification=None,
            because_tropes=(),
            because_title=None,
            tropes=None,
            styles=None,
            genres=(),
            authors=("Ida Quill",),
            formats=("ebook",),
            reread_marked=True,
        ),
    )


def _catalog_with_formats(session: Session) -> tuple[UUID, UUID, dict[str, str]]:
    """A reader who read one two-author work; one pick with two formats, one with no edition.

    Returns the reader id, the turn id and each title's work id.
    """
    user = User(id=uuid4(), email="eval-records-formats@example.invalid")
    first, second, narrator = (
        Author(id=uuid4(), name="Ida Quill"),
        Author(id=uuid4(), name="Jo Marsh"),
        Author(id=uuid4(), name="Nan Voice"),
    )
    session.add_all([user, first, second, narrator])
    session.flush()
    works = {t: Work(id=uuid4(), title=t) for t in ("Shared Read", "Dual Format Pick", "No Edition Pick")}
    session.add_all(works.values())
    session.flush()
    session.add_all(
        [
            WorkContributor(work_id=works["Shared Read"].id, author_id=first.id, role="Author"),
            WorkContributor(work_id=works["Shared Read"].id, author_id=second.id, role="Author"),
            # Contributors with another role are not authors.
            WorkContributor(work_id=works["Shared Read"].id, author_id=narrator.id, role="Narrator"),
            WorkContributor(work_id=works["Dual Format Pick"].id, author_id=first.id, role="Author"),
            WorkContributor(work_id=works["Dual Format Pick"].id, author_id=second.id, role="Author"),
            WorkContributor(work_id=works["Dual Format Pick"].id, author_id=narrator.id, role="Narrator"),
            WorkContributor(work_id=works["No Edition Pick"].id, author_id=second.id, role="Author"),
        ]
    )
    read_edition = Edition(id=uuid4(), work_id=works["Shared Read"].id, format="ebook")
    session.add_all(
        [
            read_edition,
            Edition(id=uuid4(), work_id=works["Dual Format Pick"].id, format="ebook"),
            Edition(id=uuid4(), work_id=works["Dual Format Pick"].id, format="audiobook"),
            # An edition with no format is not a format.
            Edition(id=uuid4(), work_id=works["Dual Format Pick"].id, format=None),
        ]
    )
    session.flush()
    session.add(ReadingHistory(user_id=user.id, edition_id=read_edition.id, date_completed=_ago(40)))
    turn_id = uuid4()
    for position, title in enumerate(("Dual Format Pick", "No Edition Pick")):
        session.add(
            Suggestions(
                id=uuid4(),
                user_id=user.id,
                work_id=works[title].id,
                status="Suggested",
                suggested_at=_at(TODAY, 10),
                turn_id=turn_id,
                turn_position=position,
            )
        )
    session.commit()
    return user.id, turn_id, {t: str(w.id) for t, w in works.items()}


def test_picks_carry_authors_and_formats(database: Engine) -> None:
    with Session(database) as session:
        user_id, turn_id, ids = _catalog_with_formats(session)

    with Session(database) as session:
        picks = picks_for_turn(session, user_id, turn_id)

    assert [(p.work_id, p.title, p.position) for p in picks] == [
        (ids["Dual Format Pick"], "Dual Format Pick", 0),
        (ids["No Edition Pick"], "No Edition Pick", 1),
    ]
    dual, bare = picks
    # Authors only (the narrator is left out), sorted so records compare the same run to run.
    assert dual.authors == ("Ida Quill", "Jo Marsh")
    assert dual.formats == ("audiobook", "ebook")
    assert bare.authors == ("Jo Marsh",)
    assert bare.formats is None


def test_reader_state_carries_history_authors(database: Engine) -> None:
    with Session(database) as session:
        user_id, _turn_id, _ids = _catalog_with_formats(session)

    with Session(database) as session:
        state = reader_state(session, user_id, today=TODAY, now=_at(TODAY, 12))
        nobody = reader_state(session, UUID(int=0), today=TODAY, now=_at(TODAY, 12))

    # Both authors of the one work read, as the catalog names them; no narrator, and no
    # author of a book only pitched.
    assert state.history_authors == frozenset({"Ida Quill", "Jo Marsh"})
    assert state.history_titles == frozenset({"Shared Read"})
    assert nobody.history_authors == frozenset()
