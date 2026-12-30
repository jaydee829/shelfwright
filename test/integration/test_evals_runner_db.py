"""One case through the runner on a real eval database, with a fake conversation.

The fake conversation calls the real ``present_recommendations`` tool, so the pitch rows,
the turn's picks and the Save press all go through the app's own code. No model is called.
The test builds its own ``eval_test_runner`` database (migrated to head, then emptied as a
restored template is) and drops it afterwards; it touches no other database.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from agentic_librarian.chat.backend import TurnRequest
from agentic_librarian.db.models import (
    TROPE_APPROVED,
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
from agentic_librarian.evals import runner, suite
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.personas import template_email
from alembic import command

pytestmark = pytest.mark.db_integration

DB_NAME = "eval_test_runner"
REPO_ROOT = Path(__file__).resolve().parents[2]
# Handed to the runner as the day the re-read rule is judged on. Pitches are stamped, and the
# cooldown and the copy's clamp judged, on the app's own clock; no assertion sits on a day of it.
TODAY = date(2026, 12, 28)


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
    """An engine on an eval database at head with no rows, like a restored template."""
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool)
    _drop_ours(admin)
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{DB_NAME}"'))
    url = _server_url(DB_NAME)
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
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
        yield engine
    finally:
        engine.dispose()
        _drop_ours(admin)
        admin.dispose()


def _seed(engine: Engine) -> tuple[UUID, dict[str, UUID]]:
    """A template reader with one read book, and two unread catalog books with tropes."""
    with Session(engine) as session:
        template = User(id=uuid4(), email=template_email("cosy"), display_name="Eval persona cosy")
        author = Author(id=uuid4(), name="Ida Quill")
        works = {t: Work(id=uuid4(), title=t, genres=["Mystery"]) for t in ("Read Before", "First Pick", "Second Pick")}
        tropes = {n: Trope(id=uuid4(), name=n, status=TROPE_APPROVED) for n in ("Cosy Village", "Locked Room")}
        session.add_all([template, author, *works.values(), *tropes.values()])
        session.flush()
        session.add_all(WorkContributor(work_id=w.id, author_id=author.id, role="Author") for w in works.values())
        edition = Edition(id=uuid4(), work_id=works["Read Before"].id, format="ebook")
        session.add(edition)
        session.add(WorkTrope(work_id=works["First Pick"].id, trope_id=tropes["Cosy Village"].id))
        session.add(WorkTrope(work_id=works["Second Pick"].id, trope_id=tropes["Locked Room"].id))
        session.flush()
        session.add(
            ReadingHistory(user_id=template.id, edition_id=edition.id, date_completed=TODAY - timedelta(days=40))
        )
        session.commit()
        return template.id, {t: w.id for t, w in works.items()}


def test_message_then_save_press_records_picks_and_the_list_change(database: Engine) -> None:
    from agentic_librarian.mcp import server

    template_user, works = _seed(database)
    picks = [
        {"work_id": str(works["First Pick"]), "title": "First Pick", "justification": "A cosy village puzzle."},
        {"work_id": str(works["Second Pick"]), "title": "Second Pick", "justification": "A locked room."},
    ]
    sent: list[str] = []

    async def open_conversation(request: TurnRequest) -> Any:
        class Conversation:
            async def asend(self, message: str) -> str:
                sent.append(message)
                # As the mesh calls a sync tool (agents/services.make_async_tool).
                result = await asyncio.to_thread(server.present_recommendations, picks)
                assert result["refused"] == []
                return "Here are two mysteries: First Pick and Second Pick."

            def close(self) -> None:
                pass

        return Conversation()

    case = Case.model_validate(
        {
            "id": "runner-db",
            "reader": "cosy",
            "steps": [{"say": "A mystery please", "expect": {"move": "recommend"}}, {"press": "save", "pick": 2}],
        }
    )

    with suite.run_database(_server_url(DB_NAME)), suite.recording_enrichment() as recorder:
        record = runner.run_case(
            case, template_users={"cosy": template_user}, shift_days=3, today=TODAY, open_conversation=open_conversation
        )

    assert record.case_id == "runner-db" and record.reader == "cosy"
    message, press = record.steps
    assert message.error is None and press.error is None, (message.error, press.error)
    assert (message.index, message.kind, press.index, press.kind) == (1, "message", 2, "press")
    assert message.reply == "Here are two mysteries: First Pick and Second Pick."
    assert len(sent) == 1 and sent[0].endswith("A mystery please")
    assert [(p.title, p.position, p.tropes, p.genres) for p in message.picks] == [
        ("First Pick", 0, ("Cosy Village",), ("Mystery",)),
        ("Second Pick", 1, ("Locked Room",), ("Mystery",)),
    ]
    assert [p.justification for p in message.picks] == ["A cosy village puzzle.", "A locked room."]
    # The copy kept the template's history, moved by shift_days.
    assert message.state_before.history_titles == {"Read Before"}
    assert message.state_before.to_read_work_ids == frozenset()
    # Presenting holds the two books back (cooldown) but saves nothing.
    assert message.state_after.cooling_work_ids == {str(works["First Pick"]), str(works["Second Pick"])}
    assert message.state_after.to_read_work_ids == frozenset()
    assert press.applicable is True
    assert press.state_after.to_read_work_ids - press.state_before.to_read_work_ids == {str(works["Second Pick"])}
    assert len(press.state_after.to_read_work_ids) == 1
    assert recorder.calls == []

    with Session(database) as session:
        clone = session.execute(select(User).where(User.email.like("eval-case+runner-db-%"))).scalar_one()
        assert clone.id != template_user
        read = session.execute(
            select(ReadingHistory.date_completed).where(ReadingHistory.user_id == clone.id)
        ).scalar_one()
        assert read == TODAY - timedelta(days=40) + timedelta(days=3)
        # The template reader is untouched: no pitches, no list, the same single read.
        for model in (Suggestions, ToRead):
            count = session.execute(select(func.count()).where(model.user_id == template_user)).scalar_one()
            assert count == 0, model.__name__
        assert session.execute(select(func.count()).where(ReadingHistory.user_id == template_user)).scalar_one() == 1
        saved = session.execute(select(ToRead).where(ToRead.user_id == clone.id)).scalar_one()
        assert saved.work_id == works["Second Pick"] and saved.source == "chat"


def test_the_usage_check_reads_the_run_databases_usage_table(database: Engine) -> None:
    from agentic_librarian.db.models import Usage, WebFallbackSearch
    from agentic_librarian.evals.usage_check import read_usage

    with Session(database) as session:
        user = User(id=uuid4(), email="eval-case+usage@example.invalid", display_name="u")
        session.add(user)
        session.flush()
        for model, tokens_in, tokens_out in (("m-001", 100, 10), ("m-001", 50, 5), ("gemini-embedding-001", 7, 0)):
            session.add(
                Usage(user_id=user.id, vendor="gemini", model=model, input_tokens=tokens_in, output_tokens=tokens_out)
            )
        session.add(WebFallbackSearch(outcome="pending"))
        session.commit()

    with Session(database) as session:
        rows, searches = read_usage(session)

    assert rows == [("gemini-embedding-001", 7, 0, 1), ("m-001", 150, 15, 2)]
    assert searches == 1
