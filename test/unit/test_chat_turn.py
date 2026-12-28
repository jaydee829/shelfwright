"""One chat turn, as the web chat and the eval runner both drive it (chat/turn.py, GH #193)."""

import asyncio
from dataclasses import replace
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest

from agentic_librarian.chat import transcript, turn
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, Route, TurnRequest
from agentic_librarian.chat.thread_note import build_note, compose_agent_message
from agentic_librarian.core import turn_context
from agentic_librarian.core.user_context import current_user_id

_USER = UUID("00000000-0000-4000-8000-000000000001")
_CONVERSATION = uuid4()
_TURN = uuid4()
_HISTORY = [{"role": "user", "content": "earlier"}, {"role": "assistant", "content": "earlier reply"}]
_NOTE = "[APP NOTE]\n- a book\n[END APP NOTE]"
_TODAY = date(2026, 12, 28)
_ITEMS = [{"pitch_id": str(uuid4()), "work_id": str(uuid4()), "title": "Piranesi"}]


def _plan(note: str = _NOTE) -> turn.TurnPlan:
    ctx = transcript.TurnContext(conversation_id=_CONVERSATION, history=_HISTORY)
    return turn.TurnPlan(ctx=ctx, note=note, turn_id=_TURN)


def _context() -> tuple:
    return current_user_id.get(), turn_context.get_turn()


class _Conv:
    """A mesh conversation that records what it was sent, the context it ran in, and close."""

    def __init__(self, on_event, *, fail: Exception | None = None):
        self.on_event = on_event
        self.fail = fail
        self.received: list[str] = []
        self.context_during_asend = None
        self.closed = 0

    async def asend(self, message: str) -> str:
        self.received.append(message)
        self.context_during_asend = _context()
        if self.on_event is not None:
            self.on_event("agent", "Librarian")
        if self.fail is not None:
            raise self.fail
        return "Here are some books."

    def close(self) -> None:
        self.closed += 1


@pytest.fixture
def store(monkeypatch):
    """Records every store call the turn makes, with the context each call ran in."""
    calls: dict = {"messages": [], "collect": [], "open": [], "conv": None, "collect_fails": False, "fail": None}

    def _append(conversation_id, role, content, turn_id=None):
        calls["messages"].append(((conversation_id, role, content, turn_id), _context()))

    def _collect(turn_id):
        calls["collect"].append((turn_id, _context()))
        if calls["collect_fails"]:
            raise RuntimeError("db hiccup")
        return _ITEMS

    async def _open(request):
        calls["open"].append((request, _context()))
        calls["conv"] = _Conv(request.on_event, fail=calls["fail"])
        return calls["conv"]

    monkeypatch.setattr(transcript, "append_message", _append)
    monkeypatch.setattr(transcript, "turn_recommendations", _collect)
    calls["open_conversation"] = _open
    return calls


def _run(store, message="save the second one", note=_NOTE, on_event=None) -> turn.TurnResult:
    return asyncio.run(
        turn.run_turn(_plan(note), message, _USER, open_conversation=store["open_conversation"], on_event=on_event)
    )


def test_run_turn_sends_note_and_stores_the_readers_own_text(store):
    events = []
    result = _run(store, on_event=lambda kind, detail: events.append((kind, detail)))

    assert store["conv"].received == [compose_agent_message(_NOTE, "save the second one")]
    assert store["conv"].received[0] != "save the second one"  # the note really was prefixed
    in_turn = (_USER, (_CONVERSATION, _TURN))
    assert store["messages"] == [
        ((_CONVERSATION, "user", "save the second one", None), in_turn),
        ((_CONVERSATION, "assistant", "Here are some books.", _TURN), in_turn),
    ]
    assert store["collect"] == [(_TURN, in_turn)]
    assert result == turn.TurnResult(
        reply="Here are some books.", items=_ITEMS, conversation_id=_CONVERSATION, turn_id=_TURN
    )
    assert events == [("agent", "Librarian")]
    assert store["conv"].closed == 1


def test_run_turn_opens_the_conversation_in_the_turn_with_the_stored_history(store):
    _run(store)
    ((request, context),) = store["open"]
    assert (request.user_id, request.session_id, request.history) == (str(_USER), _CONVERSATION.hex, _HISTORY)
    assert context == (_USER, (_CONVERSATION, _TURN))


def test_run_turn_opens_the_backend_with_one_request_carrying_the_plans_route(store):
    def on_event(kind, detail):
        return None

    _run(store, on_event=on_event)
    ((request, context),) = store["open"]
    assert request == TurnRequest(
        user_id=str(_USER), session_id=_CONVERSATION.hex, history=_HISTORY, on_event=on_event, route=GEMINI_APP_ROUTE
    )
    assert request.on_event is on_event and request.history is _HISTORY
    assert context == (_USER, (_CONVERSATION, _TURN))  # opened inside the turn, as before


def test_run_turn_passes_a_plans_own_route_through_unchanged(store):
    route = Route(provider="gemini", key_source="app")
    asyncio.run(turn.run_turn(replace(_plan(), route=route), "hi", _USER, open_conversation=store["open_conversation"]))
    assert store["open"][0][0].route is route


def test_run_turn_opens_the_plans_own_conversation_when_it_was_moved_or_continued(store):
    """Review Focus 2 (GH #264): the request carries the plan's conversation and its history,
    not the reader's newest, and the messages are stored there too."""
    other = uuid4()
    ctx = transcript.TurnContext(conversation_id=other, history=[{"role": "user", "content": "older"}], moved=True)
    asyncio.run(
        turn.run_turn(
            turn.TurnPlan(ctx=ctx, note="", turn_id=_TURN), "hi", _USER, open_conversation=store["open_conversation"]
        )
    )
    request = store["open"][0][0]
    assert (request.session_id, request.history) == (other.hex, [{"role": "user", "content": "older"}])
    assert [m[0][0] for m in store["messages"]] == [other, other]


def test_a_first_turn_sends_an_empty_history(store):
    ctx = transcript.TurnContext(conversation_id=_CONVERSATION, history=[], started_new=True)
    asyncio.run(
        turn.run_turn(
            turn.TurnPlan(ctx=ctx, note="", turn_id=_TURN), "hi", _USER, open_conversation=store["open_conversation"]
        )
    )
    assert store["open"][0][0].history == []


def test_a_plan_built_without_a_route_runs_on_gemini_on_the_apps_key():
    assert _plan().route == GEMINI_APP_ROUTE


def test_run_turn_sets_user_and_turn_during_asend_and_clears_them_after(store):
    token = current_user_id.set(None)
    try:
        _run(store)
        assert _context() == (None, (None, None))
    finally:
        current_user_id.reset(token)
    assert store["conv"].context_during_asend == (_USER, (_CONVERSATION, _TURN))


def test_run_turn_gives_the_tools_the_readers_own_text_not_the_note(store, monkeypatch):
    """GH #282: present_recommendations checks reader_asked against what the reader wrote.
    The message is stored only after the reply, so the turn hands it to the tools; the app
    note (which names pitched books) must not count as the reader's words."""
    seen = []
    original = _Conv.asend

    async def _asend(self, message):
        seen.append(turn_context.get_reader_message())
        return await original(self, message)

    monkeypatch.setattr(_Conv, "asend", _asend)
    _run(store, message="Tell me about Brass Meridian again")
    assert seen == ["Tell me about Brass Meridian again"]
    assert turn_context.get_reader_message() is None


def test_a_turn_keeps_its_plans_day_past_midnight_and_the_readers_words_stay_theirs(store, monkeypatch):
    """The Explorer is told the day later in the turn than the Librarian, from the turn's context."""
    seen = []
    original = _Conv.asend

    async def _asend(self, message):
        seen.append((turn_context.get_today(), turn_context.get_reader_message()))
        return await original(self, message)

    monkeypatch.setattr(_Conv, "asend", _asend)
    plan = replace(_plan(build_note([], _TODAY)), today=_TODAY)
    _on(monkeypatch, date(2026, 12, 29))

    asyncio.run(turn.run_turn(plan, "I finished it today", _USER, open_conversation=store["open_conversation"]))

    assert seen == [(_TODAY, "I finished it today")]
    assert "2026-12-28" in store["conv"].received[0]
    assert [call[0][1:3] for call in store["messages"]] == [
        ("user", "I finished it today"),
        ("assistant", "Here are some books."),
    ]
    assert turn_context.get_today() == date(2026, 12, 29)


def test_run_turn_without_a_note_sends_the_message_alone(store):
    _run(store, message="hello", note="")
    assert store["conv"].received == ["hello"]


def test_failing_collect_costs_only_the_rows(store):
    store["collect_fails"] = True
    result = _run(store)

    assert result.reply == "Here are some books."
    assert result.items == []
    assert [call[0][1] for call in store["messages"]] == ["user", "assistant"]
    assert store["conv"].closed == 1


def test_asend_error_propagates_stores_nothing_and_closes(store):
    store["fail"] = RuntimeError("backend down")
    with pytest.raises(RuntimeError, match="backend down"):
        _run(store)

    assert store["messages"] == []
    assert store["collect"] == []
    assert store["conv"].closed == 1


def test_a_move_a_tool_notes_during_the_turn_is_there_when_the_reply_is_stored(store, monkeypatch):
    """GH #293: a re-pitched row moves under the reply only when the reply is stored. The
    tool notes the move off the event loop (asyncio.to_thread, as ADK runs it) and the store
    reads it off the loop too, so both must see the turn's own dict; and it ends with the turn."""
    pitch_id = uuid4()
    original = _Conv.asend
    seen = []

    async def _asend(self, message):
        await asyncio.to_thread(lambda: turn_context.pending_moves().__setitem__(pitch_id, 0))
        return await original(self, message)

    def _append(conversation_id, role, content, turn_id=None):
        seen.append((role, turn_id, dict(turn_context.pending_moves())))

    monkeypatch.setattr(_Conv, "asend", _asend)
    monkeypatch.setattr(transcript, "append_message", _append)
    _run(store)

    assert seen == [("user", None, {pitch_id: 0}), ("assistant", _TURN, {pitch_id: 0})]
    assert turn_context.pending_moves() is None


def test_a_turn_that_fails_after_a_tool_noted_a_move_stores_nothing(store, monkeypatch):
    """The interrupted re-pitch: with no reply stored there is nothing to move the row to."""
    original = _Conv.asend

    async def _asend(self, message):
        await asyncio.to_thread(lambda: turn_context.pending_moves().__setitem__(uuid4(), 0))
        return await original(self, message)

    monkeypatch.setattr(_Conv, "asend", _asend)
    store["fail"] = RuntimeError("the stream was cut")
    with pytest.raises(RuntimeError, match="the stream was cut"):
        _run(store)

    assert store["messages"] == []
    assert turn_context.pending_moves() is None


def test_persist_error_propagates_skips_collect_and_closes(store, monkeypatch):
    def _append(*args, **kwargs):
        raise RuntimeError("insert failed")

    monkeypatch.setattr(transcript, "append_message", _append)
    with pytest.raises(RuntimeError, match="insert failed"):
        _run(store)

    assert store["collect"] == []
    assert store["conv"].closed == 1


def test_open_error_propagates_and_stores_nothing(store):
    attempts = []

    async def _open(request):
        attempts.append(request.session_id)
        raise RuntimeError("could not open")

    store["open_conversation"] = _open
    with pytest.raises(RuntimeError, match="could not open"):
        _run(store)
    assert store["messages"] == []
    assert store["collect"] == []
    # The open was attempted once, and not retried. (No conversation object reached run_turn,
    # so there is nothing it could have sent to or closed.)
    assert attempts == [_CONVERSATION.hex]


# --- plan_turn ------------------------------------------------------------------------------


def test_plan_turn_uses_the_active_conversation_and_its_note(monkeypatch):
    ctx = transcript.TurnContext(conversation_id=_CONVERSATION, history=_HISTORY)
    seen = []

    def _active():
        seen.append(("active", current_user_id.get()))
        return ctx

    def _note(conversation_id, today):
        seen.append(("note", current_user_id.get(), conversation_id))
        return _NOTE

    monkeypatch.setattr(transcript, "get_or_create_active_conversation", _active)
    monkeypatch.setattr(transcript, "thread_note", _note)

    token = current_user_id.set(None)
    try:
        first = turn.plan_turn(_USER)
        second = turn.plan_turn(_USER)
        assert current_user_id.get() is None
    finally:
        current_user_id.reset(token)

    assert (first.ctx, first.note) == (ctx, _NOTE)
    assert isinstance(first.turn_id, UUID)
    assert first.turn_id != second.turn_id  # one id per turn
    assert seen[:2] == [("active", _USER), ("note", _USER, _CONVERSATION)]
    assert first.route == GEMINI_APP_ROUTE


def _on(monkeypatch, day: date) -> None:
    """The app's clock says this day."""
    monkeypatch.setattr(turn_context, "date", type("_Clock", (date,), {"today": classmethod(lambda _cls: day)}))


def test_plan_turn_tells_each_turn_its_own_day(monkeypatch):
    """The process serves turns for days: a date read once, at import or when the agents are first
    built, would go on being told after midnight."""
    ctx = transcript.TurnContext(conversation_id=_CONVERSATION, history=_HISTORY)
    book = {"work_id": "w1", "title": "Piranesi", "authors": ["Susanna Clarke"], "outcome": "no response yet"}
    monkeypatch.setattr(transcript, "get_or_create_active_conversation", lambda: ctx)
    monkeypatch.setattr(transcript, "thread_items", lambda conversation_id: [book])
    for day in (date(2026, 12, 31), date(2027, 1, 1)):
        _on(monkeypatch, day)
        plan = turn.plan_turn(_USER)
        assert (plan.today, plan.note) == (day, build_note([book], day))


def test_a_plan_reads_the_clock_once(monkeypatch):
    """Midnight can fall between two reads: the Librarian's note would then name one day and the turn,
    from which the Explorer is told, the next."""
    reads = []

    class Ticking(date):
        @classmethod
        def today(cls):
            reads.append(None)
            return date(2026, 12, 30) + timedelta(days=len(reads))

    monkeypatch.setattr(turn_context, "date", Ticking)
    monkeypatch.setattr(
        transcript,
        "get_or_create_active_conversation",
        lambda: transcript.TurnContext(conversation_id=_CONVERSATION, history=[]),
    )
    monkeypatch.setattr(transcript, "thread_items", lambda conversation_id: [])

    plan = turn.plan_turn(_USER)

    assert (len(reads), plan.today) == (1, date(2026, 12, 31))
    assert plan.note == build_note([], date(2026, 12, 31))


def test_plan_turn_without_the_books_tells_the_date_and_that_they_are_missing(monkeypatch):
    ctx = transcript.TurnContext(conversation_id=_CONVERSATION, history=[])
    _on(monkeypatch, _TODAY)

    def _boom(conversation_id, today):
        raise RuntimeError("note query failed")

    monkeypatch.setattr(transcript, "get_or_create_active_conversation", lambda: ctx)
    monkeypatch.setattr(transcript, "thread_note", _boom)

    plan = turn.plan_turn(_USER)
    assert (plan.ctx, plan.note, plan.today) == (ctx, build_note(None, _TODAY), _TODAY)


def test_plan_turn_continues_the_conversation_the_reader_asked_for(monkeypatch):
    """GH #264: a turn sent after Continue names the earlier conversation; the transcript
    decides whether it may still take the message (it is tested against the database)."""
    asked = uuid4()
    ctx = transcript.TurnContext(conversation_id=asked, history=_HISTORY)
    seen = []

    def _continue(conversation_id):
        seen.append(("continue", current_user_id.get(), conversation_id))
        return ctx

    def _active():
        raise AssertionError("a turn that names a conversation must not take the active-conversation path")

    def _note(conversation_id, today):
        seen.append(("note", current_user_id.get(), conversation_id))
        return _NOTE

    monkeypatch.setattr(transcript, "continue_conversation", _continue)
    monkeypatch.setattr(transcript, "get_or_create_active_conversation", _active)
    monkeypatch.setattr(transcript, "thread_note", _note)

    plan = turn.plan_turn(_USER, continue_conversation=asked)

    assert (plan.ctx, plan.note) == (ctx, _NOTE)
    assert seen == [("continue", _USER, asked), ("note", _USER, asked)]
    assert plan.route == GEMINI_APP_ROUTE


def test_plan_turn_without_a_conversation_takes_the_active_path(monkeypatch):
    """The eval runner calls plan_turn(user_id) alone: that must not touch the continue path."""
    ctx = transcript.TurnContext(conversation_id=_CONVERSATION, history=[])

    def _continue(conversation_id):
        raise AssertionError("no conversation was named")

    monkeypatch.setattr(transcript, "continue_conversation", _continue)
    monkeypatch.setattr(transcript, "get_or_create_active_conversation", lambda: ctx)
    monkeypatch.setattr(transcript, "thread_note", lambda conversation_id, today: "")

    assert turn.plan_turn(_USER, continue_conversation=None).ctx == ctx
    assert turn.plan_turn(_USER).ctx == ctx
