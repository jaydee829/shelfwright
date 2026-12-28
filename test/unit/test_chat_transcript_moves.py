"""Storing a reply also puts the rows its turn re-pitched under it (GH #293), in the same
transaction: a turn that never stores a reply never moves a row, so the card stays under the
reply that showed it. DB-free; executed against Postgres in
test/integration/test_transcript_store.py and test_chat_api.py."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from agentic_librarian.chat import transcript
from agentic_librarian.core import turn_context
from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.core.user_context import as_user

_USER = UUID("00000000-0000-4000-8000-000000000001")


@pytest.fixture
def store(monkeypatch):
    """The transcript store over a mocked session; `order` records what ran in it, in order."""
    db = MagicMock()
    session = db.get_session.return_value.__enter__.return_value
    order: list[str] = []
    session.add.side_effect = lambda _message: order.append("message")
    move = MagicMock(side_effect=lambda *_args, **_kwargs: order.append("move"))
    monkeypatch.setattr(transcript, "db_manager", db)
    monkeypatch.setattr(transcript.pitches, "move_to_reply", move)
    return SimpleNamespace(db=db, session=session, move=move, order=order)


def test_storing_the_reply_moves_the_turns_repitched_rows_in_the_same_transaction(store):
    conversation, turn = uuid4(), uuid4()
    first, second = uuid4(), uuid4()

    with as_user(_USER), as_turn(conversation, turn):
        turn_context.pending_moves().update({first: 0, second: 2})
        transcript.append_message(conversation, "assistant", "Here it is again.", turn_id=turn)

    store.move.assert_called_once_with(
        store.session, user_id=_USER, conversation_id=conversation, turn_id=turn, positions={first: 0, second: 2}
    )
    # one session, so one commit: no move is ever stored without the reply it moves to
    store.db.get_session.assert_called_once_with()
    assert store.order == ["message", "move"]
    store.session.begin_nested.assert_called_once_with()
    (message,) = (call.args[0] for call in store.session.add.call_args_list)
    assert (message.conversation_id, message.role, message.content, message.turn_id) == (
        conversation,
        "assistant",
        "Here it is again.",
        turn,
    )


@pytest.mark.parametrize(
    ("role", "stored_under_the_running_turn", "owes_a_move"),
    [
        ("user", True, True),  # the reader's message is not the reply
        ("assistant", False, True),  # a reply stored under some other turn id
        ("assistant", True, False),  # the turn re-pitched nothing
    ],
)
def test_nothing_moves_unless_the_running_turns_own_reply_is_stored(
    store, role, stored_under_the_running_turn, owes_a_move
):
    conversation, turn = uuid4(), uuid4()

    with as_user(_USER), as_turn(conversation, turn):
        if owes_a_move:
            turn_context.pending_moves()[uuid4()] = 0
        stored_turn = turn if stored_under_the_running_turn else uuid4()
        transcript.append_message(conversation, role, "text", turn_id=stored_turn)

    store.move.assert_not_called()
    assert store.order == ["message"]


@pytest.mark.parametrize("turn_id", [None, uuid4()])
def test_a_message_stored_outside_a_turn_moves_nothing(store, turn_id):
    with as_user(_USER):
        transcript.append_message(uuid4(), "assistant", "text", turn_id=turn_id)

    store.move.assert_not_called()


def test_a_conversation_that_is_not_the_readers_stores_and_moves_nothing(store):
    store.session.query.return_value.filter.return_value.first.return_value = None
    conversation, turn = uuid4(), uuid4()

    with as_user(_USER), as_turn(conversation, turn):
        turn_context.pending_moves()[uuid4()] = 0
        with pytest.raises(PermissionError):
            transcript.append_message(conversation, "assistant", "text", turn_id=turn)

    store.move.assert_not_called()
    assert store.order == []


def test_a_move_that_fails_costs_the_move_and_not_the_reply(store, caplog):
    """The move runs in a savepoint: the reader keeps the reply, the card stays where it was."""
    store.move.side_effect = RuntimeError("deadlock detected")
    conversation, turn = uuid4(), uuid4()

    with as_user(_USER), as_turn(conversation, turn), caplog.at_level("WARNING", logger=transcript.logger.name):
        turn_context.pending_moves()[uuid4()] = 0
        transcript.append_message(conversation, "assistant", "Here it is again.", turn_id=turn)

    store.session.begin_nested.assert_called_once_with()
    store.session.begin_nested.return_value.__exit__.assert_called_once()
    assert store.session.begin_nested.return_value.__exit__.call_args.args[0] is RuntimeError  # rolled back
    assert [call.args[0].content for call in store.session.add.call_args_list] == ["Here it is again."]
    assert [r.getMessage() for r in caplog.records] == [
        "could not move the turn's re-pitched rows; they stay under the earlier reply"
    ]
