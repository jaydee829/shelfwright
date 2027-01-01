"""The counts behind a turn on a reader's own key (GH #192 slice 3, ADR-151) on a real database, schema at head.

What only Postgres can show: the place under the cap is exact when many sessions ask at once (the reader's advisory
lock, held to the end of each transaction and released on every path); a turn counts once by its placeholder and its
real rows; giving a place back deletes the placeholder and never a real row; a usage row on the reader's key stores its
turn id and every other row stores none; another reader's, yesterday's and the app key's rows are not counted; the free
count leaves out the reader messages of own-key turns and still counts a chosen standard turn; the grounded budget and
today's chat count are unchanged by placeholders.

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


def _turns(manager: DatabaseManager, user_id: UUID) -> int:
    with manager.get_session() as session:
        return session.execute(budgets.own_key_turns_statement(user_id)).scalar_one()


def test_the_count_is_todays_distinct_turns_of_that_reader_on_their_key(manager) -> None:
    first, second, app_turn, others, yesterdays = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    for user_id, turn in ((DEFAULT_USER_ID, first), (DEFAULT_USER_ID, second), (OTHER, others),
                          (DEFAULT_USER_ID, yesterdays)):  # fmt: skip
        assert budgets.hold_own_key_turn(user_id, turn, 10)
    _call(DEFAULT_USER_ID, first, "reader")
    _call(DEFAULT_USER_ID, first, "reader")  # its placeholder and two calls: one turn
    _call(DEFAULT_USER_ID, None, "reader")  # outside a turn: no turn id, not counted
    _call(DEFAULT_USER_ID, app_turn, "app")
    _call(DEFAULT_USER_ID, yesterdays, "reader")  # a call of yesterday's turn that returned after midnight
    with manager.engine.begin() as connection:
        connection.execute(
            text("UPDATE usage SET created_at = now() - interval '2 days' WHERE turn_id = :t AND vendor = :v"),
            {"t": yesterdays, "v": budgets.PLACEHOLDER_VENDOR},
        )
        stored = connection.execute(text("SELECT key_source, turn_id FROM usage")).all()

    # Today: first and second. Yesterday's turn counts on its own day only, though one of its rows is today's.
    assert _turns(manager, DEFAULT_USER_ID) == 2 and _turns(manager, OTHER) == 1
    assert {turn for source, turn in stored if source == "app"} == {None}  # the app's row names no turn


def test_many_sessions_at_once_at_the_cap_never_let_through_more_than_the_cap(manager, db_url) -> None:
    """Two instances are two connection pools; each thread here holds its own connection from one of two managers."""
    import threading

    other_instance = DatabaseManager(db_url)
    instances = [manager, other_instance]
    let_through: list[bool] = []
    start = threading.Barrier(8)

    def message(index: int) -> None:
        start.wait()
        instance = instances[index % 2]  # as two processes would each have their own pool
        let_through.append(budgets.hold_own_key_turn(DEFAULT_USER_ID, uuid4(), 3, manager=instance))

    threads = [threading.Thread(target=message, args=(i,), daemon=True) for i in range(8)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        assert not [thread for thread in threads if thread.is_alive()], "a hold hung"
    finally:
        other_instance.engine.dispose()

    assert sorted(let_through) == [False] * 5 + [True] * 3
    assert _turns(manager, DEFAULT_USER_ID) == 3


def test_the_readers_lock_is_released_when_each_hold_ends_at_the_cap_or_under_it(manager) -> None:
    assert budgets.hold_own_key_turn(DEFAULT_USER_ID, uuid4(), 1) is True
    assert budgets.hold_own_key_turn(DEFAULT_USER_ID, uuid4(), 1) is False
    with manager.engine.begin() as connection:
        held = connection.execute(text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'")).scalar_one()
        # And another transaction can take it at once.
        connection.execute(budgets.own_key_lock_statement(DEFAULT_USER_ID))
    assert held == 0


def test_a_hold_waiting_on_the_readers_lock_fails_at_the_lock_timeout_instead_of_hanging(manager) -> None:
    """Bounded whatever happens: the waiting holds run on a thread joined with a deadline, and the holder has a lock
    timeout of its own, so a lock timeout that did not fire fails this test instead of hanging the suite."""
    import threading
    import time

    from agentic_librarian.chat import routing

    outcome: dict[str, object] = {}

    def wait_for_the_lock() -> None:
        started = time.monotonic()
        try:
            budgets.hold_own_key_turn(DEFAULT_USER_ID, uuid4(), 5)
            outcome["raised"] = None
        except Exception as error:  # noqa: BLE001 - recorded and checked below
            outcome["raised"] = error
        outcome["waited"] = time.monotonic() - started
        outcome["stopped"] = routing.take_place(routing.TurnHold(user_id=DEFAULT_USER_ID, turn_id=uuid4(), limit=5))

    with manager.engine.connect() as holder:
        transaction = holder.begin()
        holder.execute(text("SET LOCAL lock_timeout = '10s'"))
        holder.execute(budgets.own_key_lock_statement(DEFAULT_USER_ID))  # another message holds the reader's lock
        waiter = threading.Thread(target=wait_for_the_lock, daemon=True)
        waiter.start()
        waiter.join(timeout=3 * budgets.LOCK_TIMEOUT_MS / 1000 + 10)
        hung = waiter.is_alive()
        transaction.rollback()  # lets a hung waiter go, so the suite goes on either way
    waiter.join(timeout=30)

    assert not hung, "a hold waited on the reader's lock past the lock timeout"
    raised = outcome["raised"]
    assert getattr(getattr(raised, "orig", None), "pgcode", None) == "55P03", repr(raised)  # lock_not_available
    assert budgets.LOCK_TIMEOUT_MS / 1000 - 0.5 <= outcome["waited"] < budgets.LOCK_TIMEOUT_MS / 1000 + 5
    assert outcome["stopped"] == ("key_state", "unavailable")
    assert _turns(manager, DEFAULT_USER_ID) == 0  # nothing written by either


def test_giving_a_place_back_deletes_only_the_placeholder(manager) -> None:
    sent_nothing, sent = uuid4(), uuid4()
    budgets.hold_own_key_turn(DEFAULT_USER_ID, sent_nothing, 5)
    budgets.hold_own_key_turn(DEFAULT_USER_ID, sent, 5)
    _call(DEFAULT_USER_ID, sent, "reader")
    budgets.drop_own_key_turn_hold(DEFAULT_USER_ID, sent_nothing)
    # The statement's scope (give_back never calls it for a turn that sent a request): a real row is never deleted.
    budgets.drop_own_key_turn_hold(DEFAULT_USER_ID, sent)
    with manager.engine.begin() as connection:
        left = connection.execute(text("SELECT turn_id, vendor FROM usage ORDER BY vendor")).all()
    assert [tuple(row) for row in left] == [(sent, "anthropic")]
    assert _turns(manager, DEFAULT_USER_ID) == 0  # only placeholders count


def test_placeholders_change_no_count_of_todays(manager) -> None:
    grounded = sorted(tiers.grounded_model_names())[0]
    with manager.get_session() as session:
        before = (
            budgets.grounded_calls_today(session, DEFAULT_USER_ID),
            budgets.grounded_calls_today(session, None),
            budgets.chat_turns_today(session, DEFAULT_USER_ID),
        )
    for _ in range(3):
        budgets.hold_own_key_turn(DEFAULT_USER_ID, uuid4(), 10)
    with manager.get_session() as session:
        after = (
            budgets.grounded_calls_today(session, DEFAULT_USER_ID),
            budgets.grounded_calls_today(session, None),
            budgets.chat_turns_today(session, DEFAULT_USER_ID),
        )
    with manager.engine.begin() as connection:
        sums = connection.execute(
            text("SELECT sum(input_tokens), sum(output_tokens), count(*) FROM usage WHERE vendor = 'anthropic'")
        ).one()
    assert before == after == (0, 0, 0) and tuple(sums) == (None, None, 0) and grounded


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
