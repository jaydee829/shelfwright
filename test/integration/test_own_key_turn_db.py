"""The counts behind a turn on a reader's own key (GH #192 slice 3, ADR-151) on a real database, schema at head.

What only Postgres can show: a usage row on the reader's key stores its turn id and every other row stores none; the
own-key count is today's distinct turns of that reader on their key (calls of one turn count once, another reader's,
yesterday's and the app key's rows not at all); the free count leaves out the reader messages of own-key turns and still
counts a turn the reader chose the standard model for; the grounded budget still ignores `reader` rows.

CI only (db_integration): never run on the build host.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from agentic_librarian.chat import transcript
from agentic_librarian.chat.transcript import AnsweredBy
from agentic_librarian.core import budgets, tiers, usage
from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user
from agentic_librarian.db.session import DatabaseManager

pytestmark = pytest.mark.db_integration

OTHER = UUID("66666666-7777-4888-9999-aaaaaaaaaaab")


@pytest.fixture
def manager(db_url) -> Iterator[DatabaseManager]:
    made = DatabaseManager(db_url)
    with made.engine.begin() as connection:
        connection.execute(
            text("INSERT INTO users (id, email, display_name, created_at) VALUES (:id, :email, 'Other', now())"),
            {"id": OTHER, "email": "other-own-key@example.invalid"},
        )
    originals = (usage.db_manager, budgets.db_manager, transcript.db_manager)
    usage.set_db_manager(made)
    budgets.set_db_manager(made)
    transcript.set_db_manager(made)
    try:
        yield made
    finally:
        usage.set_db_manager(originals[0])
        budgets.set_db_manager(originals[1])
        transcript.set_db_manager(originals[2])
        made.engine.dispose()


def _call(user_id: UUID, turn_id: UUID | None, key_source: str, model: str = "claude-haiku-5-5") -> None:
    extra = {} if key_source == "app" else {"key_source": key_source}
    with as_user(user_id), as_turn(None, turn_id):
        usage.record_llm_call(vendor="anthropic", model=model, input_tokens=3, output_tokens=1, **extra)


def test_the_own_key_count_is_todays_distinct_turns_of_that_reader_on_their_key(manager) -> None:
    first, second, app_turn, others, yesterdays = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    _call(DEFAULT_USER_ID, first, "reader")
    _call(DEFAULT_USER_ID, first, "reader")  # two calls of one turn
    _call(DEFAULT_USER_ID, second, "reader")
    _call(DEFAULT_USER_ID, None, "reader")  # outside a turn: no turn id, not counted
    _call(DEFAULT_USER_ID, app_turn, "app")
    _call(OTHER, others, "reader")
    _call(DEFAULT_USER_ID, yesterdays, "reader")
    with manager.engine.begin() as connection:
        connection.execute(
            text("UPDATE usage SET created_at = now() - interval '2 days' WHERE turn_id = :t"), {"t": yesterdays}
        )
        stored = connection.execute(text("SELECT key_source, turn_id FROM usage ORDER BY created_at")).all()

    assert budgets.own_key_turn_ids_today(DEFAULT_USER_ID) == {first, second}
    assert budgets.own_key_turn_ids_today(OTHER) == {others}
    # Only rows on a reader's key hold a turn id: the app's row stored none, though it ran inside a turn.
    assert {turn for source, turn in stored if source == "app"} == {None}


def test_the_free_count_leaves_out_own_key_turns_and_counts_a_chosen_standard_turn(manager) -> None:
    with as_user(DEFAULT_USER_ID):
        ctx = transcript.get_or_create_active_conversation()
        conversation = ctx.conversation_id
        # A plain turn, an own-key turn, and a turn the reader chose the standard model for after a stop.
        transcript.append_message(conversation, "user", "plain")
        transcript.append_message(conversation, "assistant", "a", turn_id=uuid4())
        transcript.append_message(conversation, "user", "on my key", key_source="reader")
        own_reply = AnsweredBy("anthropic", "claude-sonnet-5-5", "reader")
        transcript.append_message(conversation, "assistant", "b", turn_id=uuid4(), answered_by=own_reply)
        transcript.append_message(conversation, "user", "the standard model, please")
        chosen = AnsweredBy("gemini", "gemini-3.5-flash-lite", "app", "daily_cap")
        transcript.append_message(conversation, "assistant", "c", turn_id=uuid4(), answered_by=chosen)

    with manager.get_session() as session:
        every = budgets.chat_turns_today(session, DEFAULT_USER_ID)
        free = budgets.free_chat_turns_today(session, DEFAULT_USER_ID)
    with manager.engine.begin() as connection:
        labels = connection.execute(
            text("SELECT content, key_source FROM messages WHERE role = 'user' ORDER BY created_at")
        ).all()

    assert (every, free) == (3, 2)
    assert [tuple(row) for row in labels] == [
        ("plain", None), ("on my key", "reader"), ("the standard model, please", None)
    ]  # fmt: skip


def test_the_grounded_budget_still_ignores_rows_on_a_readers_key(manager) -> None:
    grounded = sorted(tiers.grounded_model_names())[0]
    _call(DEFAULT_USER_ID, uuid4(), "reader", model=grounded)
    with manager.get_session() as session:
        before = budgets.grounded_calls_today(session, DEFAULT_USER_ID)
    _call(DEFAULT_USER_ID, uuid4(), "app", model=grounded)
    with manager.get_session() as session:
        after = budgets.grounded_calls_today(session, DEFAULT_USER_ID)
    assert (before, after) == (0, 1)
