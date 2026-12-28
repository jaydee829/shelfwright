from datetime import date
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
    (the #147 flake lesson: same-timestamp rows are ordered by a UUID coin flip). They start
    just after the conversation was created, as in production: GH #264 judges a conversation
    by its newest message, so messages dated long ago would make it expired."""
    from datetime import UTC, datetime, timedelta

    from agentic_librarian.db.models import Message

    base = datetime.now(UTC)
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
    today = date(2026, 12, 28)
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

    assert "Mine Alone" in transcript.thread_note(ctx.conversation_id, today)
    assert [i["title"] for i in transcript.turn_recommendations(turn)] == ["Mine Alone"]
    (mine,) = transcript.messages_with_recommendations(ctx)
    assert [i["title"] for i in mine["recommendations"]] == ["Mine Alone"]
    with as_user(OTHER_USER):
        assert transcript.thread_note(ctx.conversation_id, today) == transcript.build_note([], today)
        assert transcript.turn_recommendations(turn) == []
        assert transcript.messages_with_recommendations(ctx) == [{"role": "assistant", "content": "reply"}]


# --- GH #293: storing a reply moves the rows its turn re-pitched ---------------------------------


def _shown_pitch(store_db, conversation_id, turn_id, title="Asked Again"):
    """A catalog work pitched under `turn_id`; returns (work id, pitch id)."""
    from agentic_librarian.core.user_context import DEFAULT_USER_ID
    from agentic_librarian.db.models import Suggestions, Work

    with store_db.get_session() as session:
        work = Work(title=title)
        session.add(work)
        session.flush()
        pitch = Suggestions(
            user_id=DEFAULT_USER_ID,
            work_id=work.id,
            status="Suggested",
            conversation_id=conversation_id,
            turn_id=turn_id,
            turn_position=0,
        )
        session.add(pitch)
        session.flush()
        return work.id, pitch.id


def _shown_under(store_db, pitch_id) -> tuple:
    from agentic_librarian.db.models import Suggestions

    with store_db.get_session() as session:
        row = session.get(Suggestions, pitch_id)
        return row.turn_id, row.conversation_id, row.turn_position


def test_storing_the_reply_moves_the_rows_its_turn_repitched(store_db):
    from uuid import uuid4

    from agentic_librarian.core import turn_context
    from agentic_librarian.core.turn_context import as_turn

    old_turn, turn = uuid4(), uuid4()
    conversation_id = transcript.get_or_create_active_conversation().conversation_id
    transcript.append_message(conversation_id, "assistant", "first reply", turn_id=old_turn)
    work_id, pitch_id = _shown_pitch(store_db, conversation_id, old_turn)

    with as_turn(conversation_id, turn):
        turn_context.pending_moves()[pitch_id] = 3
        transcript.append_message(conversation_id, "user", "that one again please")
        # the reader's message is not the reply: the card has not moved
        assert _shown_under(store_db, pitch_id) == (old_turn, conversation_id, 0)
        transcript.append_message(conversation_id, "assistant", "second reply", turn_id=turn)

    assert _shown_under(store_db, pitch_id) == (turn, conversation_id, 3)
    assert transcript.turn_recommendations(old_turn) == []
    assert [i["work_id"] for i in transcript.turn_recommendations(turn)] == [str(work_id)]
    messages = transcript.messages_with_recommendations(transcript.get_or_create_active_conversation())
    assert [m["content"] for m in messages] == ["first reply", "that one again please", "second reply"]
    assert [[i["work_id"] for i in m.get("recommendations", [])] for m in messages] == [[], [], [str(work_id)]]


def test_a_reply_that_is_not_stored_moves_nothing(store_db):
    """The reply and the moves are one transaction: a refused write leaves the card where it is."""
    from uuid import uuid4

    from agentic_librarian.core import turn_context
    from agentic_librarian.core.turn_context import as_turn
    from agentic_librarian.db.models import Conversation, Message

    old_turn, turn = uuid4(), uuid4()
    conversation_id = transcript.get_or_create_active_conversation().conversation_id
    transcript.append_message(conversation_id, "assistant", "first reply", turn_id=old_turn)
    _work_id, pitch_id = _shown_pitch(store_db, conversation_id, old_turn)
    with store_db.get_session() as session:
        session.add(User(id=OTHER_USER, email="other@example.test"))
        session.flush()
        theirs = Conversation(user_id=OTHER_USER)
        session.add(theirs)
        session.flush()
        their_conversation = theirs.id

    with as_turn(their_conversation, turn):
        turn_context.pending_moves()[pitch_id] = 0
        with pytest.raises(PermissionError):
            transcript.append_message(their_conversation, "assistant", "not mine to write", turn_id=turn)

    assert _shown_under(store_db, pitch_id) == (old_turn, conversation_id, 0)
    with store_db.get_session() as session:
        assert session.query(Message).filter(Message.conversation_id == their_conversation).count() == 0


def test_a_move_that_fails_is_taken_back_alone_and_the_reply_is_stored(store_db, monkeypatch):
    """The move runs in a savepoint: a failure after its UPDATE ran rolls back the UPDATE and
    nothing else. The reader keeps the reply; the card stays under the reply that showed it."""
    from uuid import uuid4

    from agentic_librarian.core import turn_context
    from agentic_librarian.core.turn_context import as_turn

    old_turn, turn = uuid4(), uuid4()
    conversation_id = transcript.get_or_create_active_conversation().conversation_id
    transcript.append_message(conversation_id, "assistant", "first reply", turn_id=old_turn)
    work_id, pitch_id = _shown_pitch(store_db, conversation_id, old_turn)
    real_move = transcript.pitches.move_to_reply

    def _move_then_fail(session, **kwargs):
        real_move(session, **kwargs)
        raise RuntimeError("failed after the row was updated")

    monkeypatch.setattr(transcript.pitches, "move_to_reply", _move_then_fail)

    with as_turn(conversation_id, turn):
        turn_context.pending_moves()[pitch_id] = 3
        transcript.append_message(conversation_id, "assistant", "second reply", turn_id=turn)

    assert _shown_under(store_db, pitch_id) == (old_turn, conversation_id, 0)
    messages = transcript.messages_with_recommendations(transcript.get_or_create_active_conversation())
    assert [m["content"] for m in messages] == ["first reply", "second reply"]
    assert [[i["work_id"] for i in m.get("recommendations", [])] for m in messages] == [[str(work_id)], []]


def test_a_presenting_lock_held_elsewhere_does_not_hold_back_the_reply(store_db, monkeypatch, caplog):
    """PR #297 review. Storing a reply took no lock before GH #293; the move now takes the
    reader's presenting lock, and a lock WAIT is not an error. With that lock held by another
    transaction that never lets go (a stuck presenting call in another tab), the reply must
    still be stored after a bounded wait: the move is given up, the card stays under the
    reply that showed it, and a warning says so.

    This is also what pins that `lock_timeout` cancels a wait for an ADVISORY lock, which
    the manual does not state. If it did not, the write would still be waiting when this
    test stops waiting for it."""
    import threading
    import time
    from uuid import uuid4

    from sqlalchemy.orm import Session

    from agentic_librarian.core import turn_context
    from agentic_librarian.core.turn_context import as_turn
    from agentic_librarian.core.user_context import DEFAULT_USER_ID
    from agentic_librarian.db.get_or_create import advisory_xact_lock
    from agentic_librarian.pitches import service as pitches

    monkeypatch.setattr(pitches, "MOVE_LOCK_TIMEOUT_MS", 300)
    old_turn, turn = uuid4(), uuid4()
    conversation_id = transcript.get_or_create_active_conversation().conversation_id
    transcript.append_message(conversation_id, "assistant", "first reply", turn_id=old_turn)
    work_id, pitch_id = _shown_pitch(store_db, conversation_id, old_turn)
    outcome: dict = {}

    def _store_the_reply():
        # a new thread starts with an empty context: the reader and the turn are set here
        with as_user(DEFAULT_USER_ID), as_turn(conversation_id, turn):
            turn_context.pending_moves()[pitch_id] = 3
            started = time.monotonic()
            try:
                transcript.append_message(conversation_id, "assistant", "second reply", turn_id=turn)
            except Exception as error:  # noqa: BLE001 - reported by the assertions below
                outcome["error"] = error
            outcome["seconds"] = time.monotonic() - started

    holder = Session(store_db.engine)
    thread = threading.Thread(target=_store_the_reply)
    try:
        assert advisory_xact_lock(holder, pitches.PRESENT_LOCK_NAMESPACE, str(DEFAULT_USER_ID)) is True
        with caplog.at_level("WARNING", logger=transcript.logger.name):
            thread.start()
            thread.join(timeout=10)
            stored_while_the_lock_was_held = not thread.is_alive()
    finally:
        holder.rollback()
        holder.close()
        thread.join(timeout=15)

    assert stored_while_the_lock_was_held, "storing the reply waited for the presenting lock without limit"
    assert "error" not in outcome
    assert 0.25 <= outcome["seconds"] < 10  # it did wait, for about the limit
    assert _shown_under(store_db, pitch_id) == (old_turn, conversation_id, 0)
    messages = transcript.messages_with_recommendations(transcript.get_or_create_active_conversation())
    assert [m["content"] for m in messages] == ["first reply", "second reply"]
    assert [[i["work_id"] for i in m.get("recommendations", [])] for m in messages] == [[str(work_id)], []]
    (record,) = [r for r in caplog.records if r.name == transcript.logger.name]
    assert record.getMessage() == "could not move the turn's re-pitched rows; they stay under the earlier reply"
    assert getattr(record.exc_info[1].orig, "pgcode", None) == "55P03"  # lock_not_available


# --- GH #264: dormant and expired conversations --------------------------------------------
#
# The clock is injected (`now=`). Seeded rows sit before _NOW; rows the store creates itself
# carry the real time, which is later, so "most recent" ordering matches production.

from datetime import UTC, datetime, timedelta  # noqa: E402

from sqlalchemy import func, select  # noqa: E402

from agentic_librarian.core.user_context import DEFAULT_USER_ID  # noqa: E402
from agentic_librarian.db.models import Conversation, Message  # noqa: E402

_NOW = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
_SECOND = timedelta(seconds=1)
_HOURS_12 = timedelta(hours=12)
_DAYS_7 = timedelta(days=7)


@pytest.fixture(autouse=True)
def _default_limits(monkeypatch):
    monkeypatch.delenv("CHAT_DORMANT_AFTER_HOURS", raising=False)
    monkeypatch.delenv("CHAT_RESUMABLE_DAYS", raising=False)


def _seed_conversation(store_db, *, idle, user_id=DEFAULT_USER_ID, messages=2, created_before=timedelta(hours=1)):
    """A conversation whose newest message is `idle` before _NOW (or, with no messages,
    created `idle` before _NOW). Messages are a minute apart, oldest first, and never older
    than the conversation. Returns (conversation id, newest activity time)."""
    newest = _NOW - idle
    created = newest - created_before - timedelta(minutes=messages)
    with store_db.get_session() as s:
        if messages == 0:
            created = newest
        conv = Conversation(user_id=user_id, created_at=created, updated_at=created)
        s.add(conv)
        s.flush()
        for i in range(messages):
            s.add(
                Message(
                    conversation_id=conv.id,
                    role="user" if i % 2 == 0 else "assistant",
                    content=f"seeded {i + 1}",
                    created_at=newest - timedelta(minutes=messages - 1 - i),
                )
            )
        return conv.id, newest


def _counts(store_db, user_id=DEFAULT_USER_ID):
    """(conversations the reader has, messages in them)."""
    with store_db.get_session() as s:
        conversations = s.execute(select(func.count()).where(Conversation.user_id == user_id)).scalar_one()
        messages = s.execute(
            select(func.count())
            .select_from(Message)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(Conversation.user_id == user_id)
        ).scalar_one()
    return conversations, messages


def _contents(store_db, conversation_id):
    with store_db.get_session() as s:
        return list(
            s.execute(
                select(Message.content)
                .where(Message.conversation_id == conversation_id)
                .order_by(Message.created_at, Message.id)
            ).scalars()
        )


_SEEDED_HISTORY = [{"role": "user", "content": "seeded 1"}, {"role": "assistant", "content": "seeded 2"}]


def test_current_view_for_a_reader_with_no_conversation_creates_an_active_one(store_db):
    view = transcript.current_conversation(now=_NOW)
    assert view.resumable is None
    assert view.active is not None
    assert view.active.history == []
    assert view.active.started_new is True
    assert _counts(store_db) == (1, 0)
    # opening again reuses it rather than adding rows
    assert transcript.current_conversation().active.conversation_id == view.active.conversation_id
    assert _counts(store_db) == (1, 0)


@pytest.mark.parametrize(
    "idle,state",
    [
        (_HOURS_12 - _SECOND, "active"),
        (_HOURS_12, "dormant"),
        (_HOURS_12 + _SECOND, "dormant"),
        (_DAYS_7 - _SECOND, "dormant"),
        (_DAYS_7, "expired"),
        (_DAYS_7 + _SECOND, "expired"),
    ],
    ids=["12h-minus-1s", "12h-exactly", "12h-plus-1s", "7d-minus-1s", "7d-exactly", "7d-plus-1s"],
)
def test_current_view_at_each_boundary(store_db, idle, state):
    seeded, newest = _seed_conversation(store_db, idle=idle)

    view = transcript.current_conversation(now=_NOW)

    if state == "active":
        assert view.active is not None and view.resumable is None
        assert view.active.conversation_id == seeded
        assert view.active.history == _SEEDED_HISTORY
        assert view.active.started_new is False
    elif state == "dormant":
        assert view.active is None
        assert view.resumable is not None
        assert view.resumable.ctx.conversation_id == seeded
        assert view.resumable.ctx.history == _SEEDED_HISTORY
        assert view.resumable.last_active_at == newest
    else:
        assert view.active is None and view.resumable is None
    # Opening chat writes nothing, whatever the state: no row is created or retired.
    assert _counts(store_db) == (1, 2)
    assert _contents(store_db, seeded) == ["seeded 1", "seeded 2"]


def test_last_activity_is_the_newest_message_not_the_conversation_row(store_db):
    """A month-old conversation with a message an hour ago is active."""
    seeded, _ = _seed_conversation(store_db, idle=timedelta(hours=1), created_before=timedelta(days=30))
    assert transcript.current_conversation(now=_NOW).active.conversation_id == seeded


def test_updated_at_is_not_last_activity(store_db):
    """Nothing updates conversations.updated_at on a turn, so a fresh value there must not
    keep a conversation whose newest message is 13 hours old active."""
    seeded, _ = _seed_conversation(store_db, idle=timedelta(hours=13))
    with store_db.get_session() as s:
        s.get(Conversation, seeded).updated_at = _NOW
    view = transcript.current_conversation(now=_NOW)
    assert view.active is None
    assert view.resumable.ctx.conversation_id == seeded


def test_a_conversation_with_no_messages_ages_from_its_creation(store_db):
    fresh, _ = _seed_conversation(store_db, idle=timedelta(hours=1), messages=0)
    view = transcript.current_conversation(now=_NOW)
    assert view.active.conversation_id == fresh
    assert view.active.history == []


def test_an_idle_empty_conversation_is_not_offered(store_db):
    """There is nothing to continue: the chat opens blank with no offer."""
    _seed_conversation(store_db, idle=timedelta(hours=13), messages=0)
    view = transcript.current_conversation(now=_NOW)
    assert view.active is None and view.resumable is None
    assert _counts(store_db) == (1, 0)


def test_only_the_most_recent_conversation_is_offered(store_db):
    _seed_conversation(store_db, idle=timedelta(days=2))
    newer, _ = _seed_conversation(store_db, idle=timedelta(days=1))
    assert transcript.current_conversation(now=_NOW).resumable.ctx.conversation_id == newer


def test_another_readers_conversation_is_never_offered(store_db):
    with store_db.get_session() as s:
        s.add(User(id=OTHER_USER, email="other@example.test"))
    mine, _ = _seed_conversation(store_db, idle=timedelta(days=2))
    # The other reader's conversation is more recent than mine, and dormant.
    _seed_conversation(store_db, idle=timedelta(days=1), user_id=OTHER_USER)
    assert transcript.current_conversation(now=_NOW).resumable.ctx.conversation_id == mine
    assert _counts(store_db, OTHER_USER) == (1, 2)


def test_a_reader_with_none_is_not_offered_another_readers_conversation(store_db):
    with store_db.get_session() as s:
        s.add(User(id=OTHER_USER, email="other@example.test"))
    _seed_conversation(store_db, idle=timedelta(days=1), user_id=OTHER_USER)

    view = transcript.current_conversation(now=_NOW)

    assert view.resumable is None
    assert view.active.history == []
    with store_db.get_session() as s:
        assert s.get(Conversation, view.active.conversation_id).user_id == DEFAULT_USER_ID
    assert _counts(store_db) == (1, 0)
    assert _counts(store_db, OTHER_USER) == (1, 2)


# --- a turn without a named conversation (the web blank chat, and the eval runner) ----------


def test_a_turn_reuses_an_active_conversation(store_db):
    seeded, _ = _seed_conversation(store_db, idle=_HOURS_12 - _SECOND)
    ctx = transcript.get_or_create_active_conversation(now=_NOW)
    assert ctx.conversation_id == seeded
    assert ctx.history == _SEEDED_HISTORY
    assert ctx.started_new is False
    assert _counts(store_db) == (1, 2)


@pytest.mark.parametrize(
    "idle", [_HOURS_12, _DAYS_7 - _SECOND, _DAYS_7], ids=["dormant", "dormant-last-second", "expired"]
)
def test_a_turn_from_the_blank_chat_starts_a_new_conversation_and_keeps_the_old(store_db, idle):
    seeded, _ = _seed_conversation(store_db, idle=idle)

    ctx = transcript.get_or_create_active_conversation(now=_NOW)

    assert ctx.conversation_id != seeded
    assert ctx.history == []
    assert ctx.started_new is True
    assert _counts(store_db) == (2, 2)
    assert _contents(store_db, seeded) == ["seeded 1", "seeded 2"]  # never deleted
    # The earlier conversation is no longer the most recent, so it is no longer offered.
    view = transcript.current_conversation(now=_NOW)
    assert view.active.conversation_id == ctx.conversation_id
    assert view.resumable is None


def test_a_turn_with_no_conversation_at_all_creates_one(store_db):
    ctx = transcript.get_or_create_active_conversation(now=_NOW)
    assert ctx.history == [] and ctx.started_new is True
    assert _counts(store_db) == (1, 0)


# --- a turn sent after Continue ----------------------------------------------------------------


@pytest.mark.parametrize(
    "idle",
    [_HOURS_12 - _SECOND, _HOURS_12, _HOURS_12 + _SECOND, _DAYS_7 - _SECOND],
    ids=["active", "12h", "12h+1s", "7d-1s"],
)
def test_continue_takes_the_most_recent_conversation_until_it_expires(store_db, idle):
    seeded, _ = _seed_conversation(store_db, idle=idle)

    ctx = transcript.continue_conversation(seeded, now=_NOW)

    assert ctx.conversation_id == seeded
    assert ctx.history == _SEEDED_HISTORY
    assert ctx.message_turn_ids == (None, None)
    assert ctx.started_new is False
    assert _counts(store_db) == (1, 2)


def test_once_the_continued_conversation_has_a_new_message_it_is_active_again(store_db):
    seeded, _ = _seed_conversation(store_db, idle=timedelta(days=3))
    ctx = transcript.continue_conversation(seeded, now=_NOW)
    transcript.append_message(ctx.conversation_id, "user", "picking this back up")
    view = transcript.current_conversation()  # real clock: the message was just written
    assert view.active.conversation_id == seeded
    assert view.active.history[-1] == {"role": "user", "content": "picking this back up"}
    assert view.resumable is None


@pytest.mark.parametrize("idle", [_DAYS_7, _DAYS_7 + _SECOND], ids=["7d", "7d+1s"])
def test_continue_after_expiry_starts_a_new_conversation(store_db, idle):
    seeded, _ = _seed_conversation(store_db, idle=idle)

    ctx = transcript.continue_conversation(seeded, now=_NOW)

    assert ctx.conversation_id != seeded
    assert ctx.history == []
    assert ctx.started_new is True
    assert _counts(store_db) == (2, 2)
    assert _contents(store_db, seeded) == ["seeded 1", "seeded 2"]


def test_continue_an_older_conversation_starts_a_new_one_when_the_newest_is_dormant(store_db):
    """Another tab started a conversation since, and it has gone quiet too: a new one starts."""
    older, _ = _seed_conversation(store_db, idle=timedelta(days=2))
    newer, _ = _seed_conversation(store_db, idle=timedelta(days=1))

    ctx = transcript.continue_conversation(older, now=_NOW)

    assert ctx.conversation_id not in (older, newer)
    assert ctx.started_new is True
    assert ctx.moved is False
    assert _counts(store_db) == (3, 4)
    assert _contents(store_db, older) == ["seeded 1", "seeded 2"]
    assert _contents(store_db, newer) == ["seeded 1", "seeded 2"]


def test_continue_another_readers_conversation_never_reaches_it(store_db):
    with store_db.get_session() as s:
        s.add(User(id=OTHER_USER, email="other@example.test"))
    theirs, _ = _seed_conversation(store_db, idle=timedelta(days=1), user_id=OTHER_USER)

    ctx = transcript.continue_conversation(theirs, now=_NOW)

    assert ctx.conversation_id != theirs
    assert ctx.history == []
    assert ctx.started_new is True
    with store_db.get_session() as s:
        assert s.get(Conversation, ctx.conversation_id).user_id == DEFAULT_USER_ID
    assert _counts(store_db) == (1, 0)
    assert _counts(store_db, OTHER_USER) == (1, 2)


def test_continue_an_unknown_conversation_starts_a_new_one(store_db):
    from uuid import uuid4

    mine, _ = _seed_conversation(store_db, idle=timedelta(days=1))
    ctx = transcript.continue_conversation(uuid4(), now=_NOW)
    assert ctx.conversation_id != mine
    assert ctx.started_new is True
    assert _counts(store_db) == (2, 2)


# --- review F1: two devices showing different conversations -----------------------------------


def test_two_devices_alternating_share_the_newest_active_conversation(store_db):
    """The laptop was left on X; the phone opens the blank chat next day. Four sends, alternating:
    every one lands in the phone's new conversation P, and no further rows are created."""
    x, _ = _seed_conversation(store_db, idle=timedelta(days=1))

    phone_1 = transcript.get_or_create_active_conversation(now=_NOW)  # blank chat: no id
    assert phone_1.started_new is True and phone_1.moved is False
    p = phone_1.conversation_id
    transcript.append_message(p, "user", "phone one")

    laptop_1 = transcript.continue_conversation(x, now=_NOW)  # still showing X
    assert laptop_1.conversation_id == p
    assert (laptop_1.started_new, laptop_1.moved) == (False, True)
    assert laptop_1.history == [{"role": "user", "content": "phone one"}]
    transcript.append_message(p, "user", "laptop one")

    phone_2 = transcript.continue_conversation(p, now=_NOW)
    assert (phone_2.conversation_id, phone_2.started_new, phone_2.moved) == (p, False, False)
    transcript.append_message(p, "user", "phone two")

    laptop_2 = transcript.continue_conversation(p, now=_NOW)  # the laptop now shows P
    assert (laptop_2.conversation_id, laptop_2.started_new, laptop_2.moved) == (p, False, False)

    assert _counts(store_db) == (2, 5)
    assert _contents(store_db, x) == ["seeded 1", "seeded 2"]
    assert _contents(store_db, p) == ["phone one", "laptop one", "phone two"]


def test_new_chat_in_another_tab_moves_the_next_message_there(store_db):
    shown, _ = _seed_conversation(store_db, idle=timedelta(hours=1))
    fresh = transcript.start_new_conversation()  # New chat pressed in another tab

    ctx = transcript.continue_conversation(shown, now=_NOW)

    assert ctx.conversation_id == fresh.conversation_id
    assert (ctx.started_new, ctx.moved) == (False, True)
    assert ctx.history == []
    assert _counts(store_db) == (2, 2)


def test_continue_an_older_conversation_starts_a_new_one_when_the_newest_is_expired(store_db):
    older, _ = _seed_conversation(store_db, idle=timedelta(days=9))
    newer, _ = _seed_conversation(store_db, idle=timedelta(days=8))

    ctx = transcript.continue_conversation(older, now=_NOW)

    assert ctx.conversation_id not in (older, newer)
    assert (ctx.started_new, ctx.moved) == (True, False)
    assert _counts(store_db) == (3, 4)


def test_an_unknown_id_starts_a_new_conversation_even_beside_an_active_one(store_db):
    from uuid import uuid4

    active, _ = _seed_conversation(store_db, idle=timedelta(hours=1))
    ctx = transcript.continue_conversation(uuid4(), now=_NOW)
    assert ctx.conversation_id != active
    assert (ctx.started_new, ctx.moved) == (True, False)
    assert ctx.history == []
    assert _counts(store_db) == (2, 2)


def test_another_readers_id_starts_a_new_conversation_even_beside_an_active_one(store_db):
    with store_db.get_session() as s:
        s.add(User(id=OTHER_USER, email="other@example.test"))
    active, _ = _seed_conversation(store_db, idle=timedelta(hours=1))
    theirs, _ = _seed_conversation(store_db, idle=timedelta(hours=2), user_id=OTHER_USER)

    ctx = transcript.continue_conversation(theirs, now=_NOW)

    assert ctx.conversation_id not in (active, theirs)
    assert (ctx.started_new, ctx.moved) == (True, False)
    assert ctx.history == []
    assert _counts(store_db) == (2, 2)
    assert _counts(store_db, OTHER_USER) == (1, 2)
