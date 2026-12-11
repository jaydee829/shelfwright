from uuid import UUID

import pytest
from sqlalchemy import inspect

from agentic_librarian.chat import transcript
from agentic_librarian.core.user_context import as_user
from agentic_librarian.db.models import User
from agentic_librarian.db.session import DatabaseManager

pytestmark = pytest.mark.db_integration

OTHER_USER = UUID("00000000-0000-4000-8000-0000000000ff")


@pytest.fixture
def store_db(db_url):
    """Point the transcript module at the isolated test DB (test_usage_db.py pattern)."""
    manager = DatabaseManager(db_url)
    original = transcript.db_manager
    transcript.set_db_manager(manager)
    yield manager
    transcript.set_db_manager(original)


def test_chat_tables_and_usage_fk_exist(db_url):
    engine = DatabaseManager(db_url).engine
    inspector = inspect(engine)
    names = set(inspector.get_table_names())
    assert {"conversations", "messages"} <= names
    fks = inspector.get_foreign_keys("usage")
    assert any(fk["referred_table"] == "conversations" for fk in fks)


def test_active_conversation_is_created_then_reused(store_db):
    first = transcript.get_or_create_active_conversation()
    second = transcript.get_or_create_active_conversation()
    assert first.conversation_id == second.conversation_id  # most-recent row reused
    assert first.history == []


def test_append_then_history_round_trips_in_order(store_db):
    ctx = transcript.get_or_create_active_conversation()
    transcript.append_message(ctx.conversation_id, "user", "hello")
    transcript.append_message(ctx.conversation_id, "assistant", "hi there")
    reloaded = transcript.get_or_create_active_conversation()
    assert reloaded.conversation_id == ctx.conversation_id
    assert reloaded.history == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi there"},
    ]


def test_new_conversation_becomes_the_active_one(store_db):
    first = transcript.get_or_create_active_conversation()
    transcript.append_message(first.conversation_id, "user", "old thread")
    fresh = transcript.start_new_conversation()
    assert fresh.conversation_id != first.conversation_id
    assert fresh.history == []
    assert transcript.get_or_create_active_conversation().conversation_id == fresh.conversation_id


def test_active_conversation_is_user_scoped(store_db):
    mine = transcript.get_or_create_active_conversation()  # default user (conftest context)
    with as_user(OTHER_USER):
        with store_db.get_session() as s:
            s.merge(User(id=OTHER_USER, email="other@example.com"))
        theirs = transcript.get_or_create_active_conversation()
        assert theirs.conversation_id != mine.conversation_id  # FAILS if scoping is dropped


def _seed_numbered_messages(store_db, conversation_id, count):
    """Insert messages 'm1'..'m{count}' with explicit, strictly-increasing created_at
    (the #147 flake lesson: same-timestamp rows are ordered by a UUID coin flip)."""
    from datetime import UTC, datetime, timedelta

    from agentic_librarian.db.models import Message

    base = datetime(2026, 1, 1, tzinfo=UTC)
    with store_db.get_session() as s:
        for i in range(1, count + 1):
            s.add(
                Message(
                    conversation_id=conversation_id,
                    role="user" if i % 2 else "assistant",
                    content=f"m{i}",
                    created_at=base + timedelta(seconds=i),
                )
            )


@pytest.mark.parametrize(
    "seeded,expected_contents",
    [
        (7, ["m4", "m5", "m6", "m7"]),  # over-cap: exactly the LAST 4, oldest-first
        (4, ["m1", "m2", "m3", "m4"]),  # exactly-at-cap: all 4
        (2, ["m1", "m2"]),  # under-cap: unchanged
    ],
)
def test_history_is_capped_to_last_n_oldest_first(store_db, monkeypatch, seeded, expected_contents):
    monkeypatch.setenv("CHAT_HISTORY_SEED_LIMIT", "4")
    ctx = transcript.get_or_create_active_conversation()
    _seed_numbered_messages(store_db, ctx.conversation_id, seeded)
    reloaded = transcript.get_or_create_active_conversation()
    assert [m["content"] for m in reloaded.history] == expected_contents


# --- GH #163: turn ids on stored messages -------------------------------------------------


def test_turn_ids_round_trip_aligned_with_history(store_db, monkeypatch):
    from uuid import uuid4

    monkeypatch.setenv("CHAT_HISTORY_SEED_LIMIT", "3")
    ctx = transcript.get_or_create_active_conversation()
    assert ctx.message_turn_ids == ()
    first_turn, second_turn = uuid4(), uuid4()
    transcript.append_message(ctx.conversation_id, "user", "q1")
    transcript.append_message(ctx.conversation_id, "assistant", "a1", turn_id=first_turn)
    transcript.append_message(ctx.conversation_id, "user", "q2")
    transcript.append_message(ctx.conversation_id, "assistant", "a2", second_turn)

    reloaded = transcript.get_or_create_active_conversation()

    # the capped window (last 3), each turn id beside ITS message
    assert reloaded.history == [
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "q2"},
        {"role": "assistant", "content": "a2"},
    ]
    assert reloaded.message_turn_ids == (first_turn, None, second_turn)
    assert transcript.start_new_conversation().message_turn_ids == ()


def test_thread_note_and_rows_refuse_another_users_conversation(store_db):
    """The read helpers are scoped by the context user, not by the ids handed to them."""
    from uuid import uuid4

    from agentic_librarian.core.user_context import DEFAULT_USER_ID
    from agentic_librarian.db.models import Suggestions, Work

    turn = uuid4()
    conversation_id = transcript.get_or_create_active_conversation().conversation_id
    transcript.append_message(conversation_id, "assistant", "reply", turn_id=turn)
    ctx = transcript.get_or_create_active_conversation()  # re-read: now holds the message
    assert ctx.message_turn_ids == (turn,)
    with store_db.get_session() as session:
        session.add(User(id=OTHER_USER, email="other@example.test"))
        work = Work(title="Mine Alone")
        session.add(work)
        session.flush()
        session.add(Suggestions(user_id=DEFAULT_USER_ID, work_id=work.id, status="Suggested", turn_id=turn))

    assert "Mine Alone" in transcript.thread_note(ctx.conversation_id)
    assert [i["title"] for i in transcript.turn_recommendations(turn)] == ["Mine Alone"]
    (mine,) = transcript.messages_with_recommendations(ctx)
    assert [i["title"] for i in mine["recommendations"]] == ["Mine Alone"]
    with as_user(OTHER_USER):
        assert transcript.thread_note(ctx.conversation_id) == ""
        assert transcript.turn_recommendations(turn) == []
        assert transcript.messages_with_recommendations(ctx) == [{"role": "assistant", "content": "reply"}]
