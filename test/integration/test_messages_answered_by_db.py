"""Who answered a reply (e8f9a0b1c2d3, GH #190 slice 7 S4, ADR-146) on a real database: up, down, and each side.

Rule 11 (CLAUDE.md): a path that can run before the migration must work on the schema before it. Here, with the four
columns dropped (downgraded to d7e8f9a0b1c2), a plain Gemini turn's writes and every read of a conversation run as the
new code runs them: the transcript's active conversation and history, the reply's INSERT, the messages a conversation
returns (whose read of who answered gives up quietly), the thread note and its items, the server's history select,
and the daily-limit count. After the migration: the previous image's INSERT, a plain reply's NULLs, and a Claude
reply's four values read back.

CI only (db_integration): never run on the build host.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from agentic_librarian.chat import transcript
from agentic_librarian.chat.transcript import AnsweredBy
from agentic_librarian.core import budgets
from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.mcp import server
from alembic import command

pytestmark = pytest.mark.db_integration

PRE = "d7e8f9a0b1c2"
COLUMNS = {"provider", "model", "key_source", "fallback_reason"}
_REPO = Path(__file__).resolve().parents[2]


def _alembic(db_url: str) -> Config:
    cfg = Config(str(_REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(_REPO / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.fixture
def manager(db_url, monkeypatch: pytest.MonkeyPatch) -> Iterator[DatabaseManager]:
    # An account on the allow-list, so that a conversation's load reads who answered (it does not with the list empty).
    monkeypatch.setenv("CLAUDE_WEB_ALLOWED_USERS", str(DEFAULT_USER_ID))
    monkeypatch.setenv("CLAUDE_CHAT_API_KEY", "not-a-key")
    made = DatabaseManager(db_url)
    originals = (transcript.db_manager, budgets.db_manager)
    transcript.set_db_manager(made)
    budgets.set_db_manager(made)
    try:
        yield made
    finally:
        transcript.set_db_manager(originals[0])
        budgets.set_db_manager(originals[1])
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
        return {c["name"] for c in inspect(engine).get_columns("messages")}
    finally:
        engine.dispose()


def _plain_turn() -> tuple[transcript.TurnContext, object]:
    """A plain Gemini turn's writes, as `run_turn` makes them: the reader's message, then the reply under its turn."""
    ctx = transcript.get_or_create_active_conversation()
    turn = uuid4()
    transcript.append_message(ctx.conversation_id, "user", "something gentle")
    transcript.append_message(ctx.conversation_id, "assistant", "Try The Quiet Orchard.", turn_id=turn)
    return ctx, turn


def test_upgrade_adds_the_columns_and_downgrade_takes_them_away(db_url, pre_migration) -> None:
    assert not COLUMNS & _columns(db_url)
    command.upgrade(_alembic(db_url), "head")
    assert _columns(db_url) >= COLUMNS
    command.downgrade(_alembic(db_url), PRE)
    assert not COLUMNS & _columns(db_url)


def test_a_plain_gemini_turn_and_every_read_of_its_conversation_work_before_the_migration(
    db_url, manager, pre_migration, caplog
) -> None:
    assert not COLUMNS & _columns(db_url)  # the schema before the migration
    caplog.set_level(logging.WARNING)

    ctx, turn = _plain_turn()
    again = transcript.get_or_create_active_conversation()
    view = transcript.current_conversation()
    messages = transcript.messages_with_recommendations(again)
    note = transcript.thread_note(ctx.conversation_id, date(2026, 12, 31))
    items = transcript.thread_items(ctx.conversation_id)
    with manager.get_session() as session:
        history = session.execute(server._reader_messages_select(DEFAULT_USER_ID, ctx.conversation_id)).all()
        today = budgets.chat_turns_today(session, DEFAULT_USER_ID)

    assert again.conversation_id == ctx.conversation_id and again.message_turn_ids == (None, turn)
    assert view.active is not None and view.active.conversation_id == ctx.conversation_id
    assert messages == [
        {"role": "user", "content": "something gentle"},
        {"role": "assistant", "content": "Try The Quiet Orchard."},
    ]  # no `answered_by`: its read gave up quietly on the missing columns...
    # ...and it did run (the list is in use, `manager`), rather than being skipped by the gate.
    assert "could not read who answered the replies" in caplog.text
    assert isinstance(note, str) and items == []
    assert len(history) == 2 and today == 1


def test_a_labelled_reply_before_the_migration_is_stored_plain_and_nothing_is_lost(
    db_url, manager, pre_migration, caplog
) -> None:
    """Only if this code met the schema before the migration (the start-up guard skipped): a Claude turn's reply and a
    fallback turn's reply are each stored, without who answered; the daily count is one per turn."""
    caplog.set_level(logging.WARNING)
    ctx = transcript.get_or_create_active_conversation()
    for content, who in (
        ("on claude", AnsweredBy("anthropic", "claude-haiku-5-5", "app")),
        ("fell back", AnsweredBy("gemini", "gemini-3.5-flash-lite", "app", "key_invalid")),
    ):
        transcript.append_message(ctx.conversation_id, "user", f"asked {content}")
        transcript.append_message(ctx.conversation_id, "assistant", content, turn_id=uuid4(), answered_by=who)

    engine = create_engine(db_url)
    try:
        with engine.connect() as connection:
            rows = connection.execute(text("SELECT role, content FROM messages")).all()
    finally:
        engine.dispose()
    assert sorted(tuple(r) for r in rows) == [
        ("assistant", "fell back"),
        ("assistant", "on claude"),
        ("user", "asked fell back"),
        ("user", "asked on claude"),
    ]
    with manager.get_session() as session:
        assert budgets.chat_turns_today(session, DEFAULT_USER_ID) == 2
    assert caplog.text.count("who answered a reply could not be stored") == 2


def test_the_previous_image_writes_its_messages_on_the_new_schema(db_url, manager) -> None:
    """The old INSERT, naming the old columns only, between the migration and the deploy."""
    ctx = transcript.get_or_create_active_conversation()
    engine = create_engine(db_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO messages (id, conversation_id, role, content, created_at, turn_id)"
                    " VALUES (:id, :conversation, 'assistant', 'old image', now(), :turn)"
                ),
                {"id": uuid4(), "conversation": ctx.conversation_id, "turn": uuid4()},
            )
            row = connection.execute(text("SELECT provider, model, key_source, fallback_reason FROM messages")).one()
    finally:
        engine.dispose()
    assert tuple(row) == (None, None, None, None)


def test_a_plain_reply_stores_nulls_and_returns_no_answered_by_after_the_migration(db_url, manager) -> None:
    ctx, _turn = _plain_turn()

    engine = create_engine(db_url)
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                text("SELECT role, provider, model, key_source, fallback_reason FROM messages")
            ).all()
    finally:
        engine.dispose()
    # Sorted, not ordered by time: two writes in one instant tie (the same-timestamp lesson, bugs.md).
    assert sorted(tuple(r) for r in rows) == [("assistant", None, None, None, None), ("user", None, None, None, None)]
    messages = transcript.messages_with_recommendations(transcript.get_or_create_active_conversation())
    assert all("answered_by" not in m for m in messages)


def test_a_claude_reply_and_a_fallback_reply_read_back_who_answered(manager) -> None:
    ctx = transcript.get_or_create_active_conversation()
    on_claude, fell_back = uuid4(), uuid4()
    transcript.append_message(ctx.conversation_id, "user", "q1")
    transcript.append_message(
        ctx.conversation_id,
        "assistant",
        "a1",
        turn_id=on_claude,
        answered_by=AnsweredBy("anthropic", "claude-haiku-5-5", "app"),
    )
    transcript.append_message(ctx.conversation_id, "user", "q2")
    transcript.append_message(
        ctx.conversation_id,
        "assistant",
        "a2",
        turn_id=fell_back,
        answered_by=AnsweredBy("gemini", "gemini-3.5-flash-lite", "app", "key_invalid"),
    )

    messages = transcript.messages_with_recommendations(transcript.get_or_create_active_conversation())

    assert [m.get("answered_by") for m in messages] == [
        None,
        {"provider": "anthropic", "model": "claude-haiku-5-5", "key_source": "app", "fallback_reason": None},
        None,
        {"provider": "gemini", "model": "gemini-3.5-flash-lite", "key_source": "app", "fallback_reason": "key_invalid"},
    ]
