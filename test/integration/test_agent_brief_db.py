"""The brief on a real catalog (GH #182): what the Critic's own search leaves out for the Librarian's,
and the books of the app note as the brief lists them. The rules are pinned without a database in
`test_agent_brief.py`."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest

from agentic_librarian.agents.switches import AGENT_BRIEF_SETTING
from agentic_librarian.chat import brief, transcript, turn
from agentic_librarian.chat.brief import Brief
from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user
from agentic_librarian.db.models import Suggestions, User
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.mcp import server
from test.integration.seed_helpers import _FIXTURE, GRIMDARK, ROMANCE, _work

pytestmark = pytest.mark.db_integration

OTHER_USER = UUID("00000000-0000-4000-8000-0000000000ff")


@pytest.fixture
def manager(db_url, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    m = DatabaseManager(db_url)
    monkeypatch.setattr(server, "db_manager", m)
    monkeypatch.setattr(transcript, "db_manager", m)
    monkeypatch.setattr(server.TropeManager, "_get_embedding", lambda _self, text: _FIXTURE[text])
    yield m
    m.engine.dispose()


def _titles(found: list[dict]) -> set[str]:
    return {book["title"] for book in found}


def test_the_critics_search_drops_what_the_librarian_searched_away_from(manager):
    with manager.get_session() as session:
        war = str(_work(session, "The Long War", "Grimdark Author", GRIMDARK).id)
        love = str(_work(session, "A Courtship", "Romance Author", ROMANCE, read_on=date(2020, 1, 1)).id)
    librarian = brief.librarians_search(server.get_recommendation_candidates)
    critic = brief.critics_search(server.search_internal_database)
    asked = ["enemies to lovers"]

    with as_turn(uuid4(), uuid4(), reader_message="Nothing about war.", brief=Brief()):
        assert _titles(critic(asked)) == {"A Courtship", "The Long War"}  # the Librarian has not searched yet
        assert _titles(librarian(asked, exclude_tropes=["grimdark war"])["candidates"]) == {"A Courtship"}
        assert _titles(critic(asked)) == {"A Courtship"}
        told = brief.with_facts("Critic", "Rank them.")
    with as_turn(uuid4(), uuid4(), reader_message="Another turn.", brief=Brief()):
        assert _titles(critic(asked)) == {"A Courtship", "The Long War"}

    assert f'- "A Courtship" by Romance Author | work_id={love} | re-read, last read 2020' in told
    assert "Avoid (a book that matches one is out): grimdark war" in told and war not in told


def test_the_plan_lists_the_offered_books_of_the_readers_own_chat(manager, monkeypatch):
    monkeypatch.setenv(AGENT_BRIEF_SETTING, "on")
    shown = uuid4()
    conversation = transcript.get_or_create_active_conversation().conversation_id
    transcript.append_message(conversation, "assistant", "Two books.", turn_id=shown)
    with manager.get_session() as session:
        session.add(User(id=OTHER_USER, email="other@example.test"))
        for place, (title, status) in enumerate((("Dragons of Ash", "Dismissed"), ("The Tin Orchard", "Suggested"))):
            work = _work(session, title, f"Author of {title}", [])
            session.flush()
            session.add(
                Suggestions(
                    user_id=DEFAULT_USER_ID,
                    work_id=work.id,
                    status=status,
                    turn_id=shown,
                    turn_position=place,
                    verdict_at=datetime.now(UTC) if status == "Dismissed" else None,
                )
            )

    plan = turn.plan_turn(DEFAULT_USER_ID, continue_conversation=conversation)
    with as_user(DEFAULT_USER_ID), as_turn(conversation, plan.turn_id, brief=Brief(offered=plan.offered)):
        told = brief.with_facts("Analyst", "Something else.")

    assert '- "Dragons of Ash" by Author of Dragons of Ash | marked Not for me' in told
    assert '- "The Tin Orchard" by Author of The Tin Orchard | no response yet' in told
    assert [book["title"] for book in plan.offered] == ["Dragons of Ash", "The Tin Orchard"]
    with as_user(DEFAULT_USER_ID):
        assert plan.note == transcript.thread_note(conversation, plan.today)  # one read, the same note
    with as_user(OTHER_USER):
        assert transcript.thread_items(conversation) == []
