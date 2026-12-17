import asyncio
import json
import logging
from dataclasses import replace
from uuid import UUID, uuid4

import pytest

from agentic_librarian.agents import runtime
from agentic_librarian.api import main as api_main
from agentic_librarian.chat import stream, transcript
from agentic_librarian.chat.backend import Route
from agentic_librarian.chat.turn import TurnPlan
from agentic_librarian.core import turn_context
from agentic_librarian.core.user_context import current_user_id

_USER = UUID("00000000-0000-4000-8000-000000000001")
_CONVERSATION = uuid4()
_TURN = uuid4()
_ITEMS = [
    {
        "pitch_id": str(uuid4()),
        "work_id": str(uuid4()),
        "title": "Piranesi",
        "authors": ["Susanna Clarke"],
        "state": "none",
        "entry_id": None,
    }
]


class _FakeConversation:
    """Mimics a BackendConversation: fires on_event during asend, returns a final reply."""

    def __init__(self, on_event):
        self._on_event = on_event

    async def asend(self, message: str) -> str:
        self._on_event("agent", "Explorer")
        self._on_event("tool", "search_internal_database")
        return f"reply to: {message}"

    def close(self):
        pass


class _FailingConversation:
    """Fires one activity event, then the backend fails mid-turn."""

    def __init__(self, on_event):
        self._on_event = on_event

    async def asend(self, message: str) -> str:
        self._on_event("agent", "Explorer")
        raise RuntimeError("backend down")

    def close(self):
        pass


def _opener(conversation):
    async def _open(request):
        return conversation(request.on_event)

    return _open


@pytest.fixture
def store(monkeypatch):
    """The transcript as the turn sees it: `recorded` gets (role, content) per stored message;
    `collect` (None: no rows) stands in for the turn's book-row lookup."""
    state = {"recorded": [], "collect": None}

    def _append(conversation_id, role, content, turn_id=None):
        state["recorded"].append((role, content))

    def _turn_recommendations(turn_id):
        return [] if state["collect"] is None else state["collect"]()

    monkeypatch.setattr(transcript, "append_message", _append)
    monkeypatch.setattr(transcript, "turn_recommendations", _turn_recommendations)
    return state


def _plan() -> TurnPlan:
    return TurnPlan(ctx=transcript.TurnContext(conversation_id=_CONVERSATION, history=[]), note="", turn_id=_TURN)


def _collect(message, conversation=_FakeConversation):
    async def run():
        out = []
        async for line in stream.sse_turn(_plan(), message, _USER, open_conversation=_opener(conversation)):
            out.append(line)
        return out

    return asyncio.run(run())


def test_stream_emits_activity_then_text_then_done(store):
    lines = _collect("hi")
    body = "".join(lines)
    assert body.index("Explorer") < body.index("reply to: hi")
    assert "event: activity" in body
    assert "event: text" in body
    assert body.rstrip().endswith("event: done\ndata: {}")


def test_stream_persists_user_then_assistant(store):
    _collect("hi")
    assert store["recorded"] == [("user", "hi"), ("assistant", "reply to: hi")]


def test_stream_emits_error_and_no_done_on_failure(store):
    body = "".join(_collect("hi", conversation=_FailingConversation))
    assert "event: activity" in body  # the activity that fired before the failure still streamed
    assert "event: error" in body
    assert "backend down" not in body  # internal detail is logged server-side, not streamed
    assert "event: done" not in body  # NO false success signal
    assert "event: text" not in body
    assert store["recorded"] == []  # asend raised before any persistence


def test_client_disconnect_cancels_the_turn_and_closes_the_conversation(store):
    """The consumer goes away mid-turn: the mesh is cancelled (not left burning tokens),
    the conversation is closed, and nothing is stored."""
    state = {"cancelled": False, "closed": False}

    class _Slow(_FakeConversation):
        async def asend(self, message):
            self._on_event("agent", "Explorer")
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                state["cancelled"] = True
                raise
            return "never"

        def close(self):
            state["closed"] = True

    async def run():
        gen = stream.sse_turn(_plan(), "hi", _USER, open_conversation=_opener(_Slow))
        first = await gen.__anext__()
        second = await gen.__anext__()
        await gen.aclose()
        return first, second

    first, second = asyncio.run(run())
    assert first.startswith("event: conversation")
    assert "event: activity" in second
    assert state == {"cancelled": True, "closed": True}
    assert store["recorded"] == []


# --- GH #163: turn context and the recommendations event ----------------------------------


def _collect_turn(conversation=_FakeConversation):
    return _collect("hi", conversation=conversation)


def _events(lines) -> list[str]:
    return [line.split("\n", 1)[0].removeprefix("event: ") for line in lines]


def test_stream_sets_turn_context_during_asend(store):
    """The ADK run (and so every tool, via to_thread) inherits the context of the frame
    that awaits asend: the user AND the turn must both be set there, and gone after."""
    seen = {}

    class _Probe(_FakeConversation):
        async def asend(self, message):
            seen["turn"] = turn_context.get_turn()
            seen["user"] = current_user_id.get()
            seen["in_thread"] = await asyncio.to_thread(turn_context.get_turn)
            return "ok"

    token = current_user_id.set(None)
    try:
        _collect_turn(conversation=_Probe)
    finally:
        current_user_id.reset(token)
    assert seen == {"turn": (_CONVERSATION, _TURN), "user": _USER, "in_thread": (_CONVERSATION, _TURN)}
    assert turn_context.get_turn() == (None, None)


def test_stream_emits_recommendations_between_text_and_done(store):
    calls = []

    def collect():
        calls.append((turn_context.get_turn(), current_user_id.get()))
        return _ITEMS

    store["collect"] = collect
    lines = _collect_turn()

    assert _events(lines) == ["conversation", "activity", "activity", "text", "recommendations", "done"]
    rec_line = lines[4]
    assert json.loads(rec_line.split("data: ", 1)[1]) == {"items": _ITEMS}
    # collected once, as this user, in this turn, AFTER both messages were stored
    assert calls == [((_CONVERSATION, _TURN), _USER)]
    assert store["recorded"] == [("user", "hi"), ("assistant", "reply to: hi")]


def test_recommendations_are_collected_after_the_reply_is_stored(store):
    def collect():
        store["recorded"].append(("collect", None))
        return _ITEMS

    store["collect"] = collect
    _collect_turn()
    assert [role for role, _ in store["recorded"]] == ["user", "assistant", "collect"]


def test_stream_omits_recommendations_when_empty(store):
    store["collect"] = lambda: []
    assert _events(_collect_turn()) == ["conversation", "activity", "activity", "text", "done"]


def test_stream_survives_recommendations_failure(store):
    """Review Focus 4: the reply is stored but the lookup raises. The reader still gets
    the reply and a real `done`; only the rows are missing (a reload shows them)."""

    def collect():
        raise RuntimeError("db hiccup")

    store["collect"] = collect
    lines = _collect_turn()
    body = "".join(lines)

    assert _events(lines) == ["conversation", "activity", "activity", "text", "done"]
    assert "reply to: hi" in body
    assert "db hiccup" not in body and "event: error" not in body
    assert store["recorded"] == [("user", "hi"), ("assistant", "reply to: hi")]


def test_stream_emits_no_recommendations_on_error(store):
    calls = []
    store["collect"] = lambda: calls.append(1) or _ITEMS
    lines = _collect_turn(conversation=_FailingConversation)
    assert _events(lines) == ["conversation", "activity", "error"]
    assert calls == []  # a failed turn stores no reply, so its pitches are never looked up


def test_stream_emits_no_recommendations_when_persisting_fails(store, monkeypatch):
    calls = []
    store["collect"] = lambda: calls.append(1) or _ITEMS

    def _persist(conversation_id, role, content, turn_id=None):
        raise RuntimeError("insert failed")

    monkeypatch.setattr(transcript, "append_message", _persist)
    assert _events(_collect_turn()) == ["conversation", "activity", "activity", "error"]
    assert calls == []


# --- GH #264: the stream says which conversation took the message ---------------------------


@pytest.mark.parametrize("started_new", [False, True])
def test_stream_opens_with_the_conversation_that_took_the_message(store, started_new):
    """First frame, before any activity: the client needs it to show the right thread when
    a resume arrived too late and the server started a new conversation instead."""
    ctx = transcript.TurnContext(conversation_id=_CONVERSATION, history=[], started_new=started_new)
    plan = TurnPlan(ctx=ctx, note="", turn_id=_TURN)

    async def run():
        return [line async for line in stream.sse_turn(plan, "hi", _USER, open_conversation=_opener(_FakeConversation))]

    lines = asyncio.run(run())

    assert _events(lines) == ["conversation", "activity", "activity", "text", "done"]
    assert json.loads(lines[0].split("data: ", 1)[1]) == {
        "id": str(_CONVERSATION),
        "started_new": started_new,
        "moved": False,
    }
    assert store["recorded"] == [("user", "hi"), ("assistant", "reply to: hi")]


def test_a_failed_turn_still_names_its_conversation_first(store):
    lines = _collect_turn(conversation=_FailingConversation)
    assert _events(lines) == ["conversation", "activity", "error"]
    assert json.loads(lines[0].split("data: ", 1)[1]) == {
        "id": str(_CONVERSATION),
        "started_new": False,
        "moved": False,
    }


def test_a_moved_turn_carries_the_thread_it_moved_into(store):
    """Review F1: the id the client sent named an older conversation and the reader's newest is
    active, so the turn went there; the event carries that thread as it stood before the turn."""
    prior = [{"role": "user", "content": "from the other device"}, {"role": "assistant", "content": "a reply"}]
    ctx = transcript.TurnContext(conversation_id=_CONVERSATION, history=prior, moved=True)
    plan = TurnPlan(ctx=ctx, note="", turn_id=_TURN)

    async def run():
        gen = stream.sse_turn(plan, "hi", _USER, open_conversation=_opener(_FakeConversation), prior_messages=prior)
        return [line async for line in gen]

    lines = asyncio.run(run())

    assert _events(lines) == ["conversation", "activity", "activity", "text", "done"]
    assert json.loads(lines[0].split("data: ", 1)[1]) == {
        "id": str(_CONVERSATION),
        "started_new": False,
        "moved": True,
        "messages": prior,
    }
    assert store["recorded"] == [("user", "hi"), ("assistant", "reply to: hi")]


# --- GH #189: the turn opens its backend through the route --------------------------------


def test_a_route_to_an_unknown_provider_ends_the_stream_with_the_generic_error(store, monkeypatch, caplog):
    """Review Focus 3: a provider nobody registered (a typo) fails before any runner or model,
    stores nothing, and ends the stream exactly as any other failed turn does."""
    monkeypatch.setattr(runtime, "build_runner", lambda: pytest.fail("no runner may be built"))
    plan = replace(_plan(), route=Route(provider="claud", key_source="app"))

    async def run():
        return [
            line async for line in stream.sse_turn(plan, "hi", _USER, open_conversation=api_main._open_conversation)
        ]

    with caplog.at_level(logging.WARNING, logger="agentic_librarian.chat.stream"):
        lines = asyncio.run(run())

    assert _events(lines) == ["conversation", "error"]
    assert json.loads(lines[-1].split("data: ", 1)[1]) == {"detail": "The Librarian hit a problem. Please try again."}
    assert store["recorded"] == []
    # The registry's refusal, not the Gemini adapter's own route check (also a ValueError).
    assert any(
        r.getMessage() == "chat turn failed"
        and r.exc_info[0] is ValueError
        and "unknown chat provider" in str(r.exc_info[1])
        for r in caplog.records
    )
