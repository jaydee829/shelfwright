import asyncio
import json
from uuid import UUID

from agentic_librarian.chat import stream

_USER = UUID("00000000-0000-4000-8000-000000000001")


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


def _collect(message, recorded, conversation=_FakeConversation):
    async def run():
        out = []
        async for line in stream.sse_turn(
            message=message,
            conversation=conversation,
            on_persist=lambda role, content: recorded.append((role, content)),
            user_id=_USER,
        ):
            out.append(line)
        return out

    return asyncio.run(run())


def test_stream_emits_activity_then_text_then_done():
    recorded = []
    lines = _collect("hi", recorded)
    body = "".join(lines)
    assert body.index("Explorer") < body.index("reply to: hi")
    assert "event: activity" in body
    assert "event: text" in body
    assert body.rstrip().endswith("event: done\ndata: {}")


def test_stream_persists_user_then_assistant():
    recorded = []
    _collect("hi", recorded)
    assert recorded == [("user", "hi"), ("assistant", "reply to: hi")]


def test_stream_emits_error_and_no_done_on_failure():
    recorded = []
    body = "".join(_collect("hi", recorded, conversation=_FailingConversation))
    assert "event: activity" in body  # the activity that fired before the failure still streamed
    assert "event: error" in body
    assert "backend down" not in body  # internal detail is logged server-side, not streamed
    assert "event: done" not in body  # NO false success signal
    assert "event: text" not in body
    assert recorded == []  # asend raised before any persistence


# --- GH #163: turn context and the recommendations event ----------------------------------

from uuid import uuid4  # noqa: E402

from agentic_librarian.core import turn_context  # noqa: E402
from agentic_librarian.core.user_context import current_user_id  # noqa: E402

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


def _collect_turn(conversation=_FakeConversation, collect=None, recorded=None, **kwargs):
    recorded = [] if recorded is None else recorded

    async def run():
        out = []
        async for line in stream.sse_turn(
            message="hi",
            conversation=conversation,
            on_persist=lambda role, content: recorded.append((role, content)),
            user_id=_USER,
            conversation_id=_CONVERSATION,
            turn_id=_TURN,
            collect_recommendations=collect,
            **kwargs,
        ):
            out.append(line)
        return out

    return asyncio.run(run())


def _events(lines) -> list[str]:
    return [line.split("\n", 1)[0].removeprefix("event: ") for line in lines]


def test_stream_sets_turn_context_during_asend():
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


def test_stream_without_turn_ids_runs_with_no_turn():
    seen = {}

    class _Probe(_FakeConversation):
        async def asend(self, message):
            seen["turn"] = turn_context.get_turn()
            return "ok"

    _collect("hi", [], conversation=_Probe)
    assert seen["turn"] == (None, None)


def test_stream_emits_recommendations_between_text_and_done():
    calls = []

    def collect():
        calls.append((turn_context.get_turn(), current_user_id.get()))
        return _ITEMS

    recorded = []
    lines = _collect_turn(collect=collect, recorded=recorded)

    assert _events(lines) == ["activity", "activity", "text", "recommendations", "done"]
    rec_line = lines[3]
    assert json.loads(rec_line.split("data: ", 1)[1]) == {"items": _ITEMS}
    # collected once, as this user, in this turn, AFTER both messages were stored
    assert calls == [((_CONVERSATION, _TURN), _USER)]
    assert recorded == [("user", "hi"), ("assistant", "reply to: hi")]


def test_recommendations_are_collected_after_the_reply_is_stored():
    order = []

    def collect():
        order.append("collect")
        return _ITEMS

    async def run():
        async for _ in stream.sse_turn(
            message="hi",
            conversation=_FakeConversation,
            on_persist=lambda role, content: order.append(role),
            user_id=_USER,
            conversation_id=_CONVERSATION,
            turn_id=_TURN,
            collect_recommendations=collect,
        ):
            pass

    asyncio.run(run())
    assert order == ["user", "assistant", "collect"]


def test_stream_omits_recommendations_when_empty():
    lines = _collect_turn(collect=lambda: [])
    assert _events(lines) == ["activity", "activity", "text", "done"]
    assert _events(_collect_turn(collect=None)) == ["activity", "activity", "text", "done"]


def test_stream_survives_recommendations_failure():
    """Review Focus 4: the reply is stored but the lookup raises. The reader still gets
    the reply and a real `done`; only the rows are missing (a reload shows them)."""

    def collect():
        raise RuntimeError("db hiccup")

    recorded = []
    lines = _collect_turn(collect=collect, recorded=recorded)
    body = "".join(lines)

    assert _events(lines) == ["activity", "activity", "text", "done"]
    assert "reply to: hi" in body
    assert "db hiccup" not in body and "event: error" not in body
    assert recorded == [("user", "hi"), ("assistant", "reply to: hi")]


def test_stream_emits_no_recommendations_on_error():
    calls = []
    lines = _collect_turn(conversation=_FailingConversation, collect=lambda: calls.append(1) or _ITEMS)
    assert _events(lines) == ["activity", "error"]
    assert calls == []  # a failed turn stores no reply, so its pitches are never looked up


def test_stream_emits_no_recommendations_when_persisting_fails():
    calls = []

    async def run():
        out = []

        def _persist(role, content):
            raise RuntimeError("insert failed")

        async for line in stream.sse_turn(
            message="hi",
            conversation=_FakeConversation,
            on_persist=_persist,
            user_id=_USER,
            conversation_id=_CONVERSATION,
            turn_id=_TURN,
            collect_recommendations=lambda: calls.append(1) or _ITEMS,
        ):
            out.append(line)
        return out

    assert _events(asyncio.run(run())) == ["activity", "activity", "error"]
    assert calls == []
