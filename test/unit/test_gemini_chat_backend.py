"""The Gemini chat backend is today's ADK path behind the provider-neutral interface."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agentic_librarian.agents import runtime, style_tags
from agentic_librarian.agents.gemini_chat import GeminiChatBackend
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, Route, TurnRequest

HISTORY = [
    {"role": "user", "content": "hello"},
    {"role": "assistant", "content": "hi there"},
]
FAKE_RUNNER = SimpleNamespace(name="fake runner")


def _on_event(kind: str, detail: str) -> None:
    return None


def _request(**changes) -> TurnRequest:
    base = TurnRequest(user_id="u1", session_id="ab12", history=HISTORY, on_event=_on_event, route=GEMINI_APP_ROUTE)
    return replace(base, **changes)


class _Spy:
    def __init__(self, raises: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self.returned = object()
        self._raises = raises

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self._raises is not None:
            raise self._raises
        return self.returned


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> _Spy:
    spy = _Spy()
    monkeypatch.setattr(runtime, "astart_conversation", spy)
    return spy


def test_open_passes_every_request_field_to_astart_conversation(spy: _Spy) -> None:
    conversation = asyncio.run(GeminiChatBackend(build_runner=lambda: FAKE_RUNNER).open(_request()))
    expected = {"user_id": "u1", "runner": FAKE_RUNNER, "session_id": "ab12", "history": HISTORY, "on_event": _on_event}
    assert spy.calls == [expected]
    assert spy.calls[0]["history"] is HISTORY and spy.calls[0]["on_event"] is _on_event
    assert conversation is spy.returned


def test_open_without_a_runner_builder_leaves_the_build_to_astart_conversation(
    spy: _Spy, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The web path: no runner is passed, so astart_conversation warms the style tags and
    builds the runner itself, exactly as the web opener called it before the interface."""
    monkeypatch.setattr(runtime, "build_runner", lambda: pytest.fail("the backend must not build the runner itself"))
    asyncio.run(GeminiChatBackend().open(_request()))
    expected = {"user_id": "u1", "runner": None, "session_id": "ab12", "history": HISTORY, "on_event": _on_event}
    assert spy.calls == [expected]


def _record_warm_and_build(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], object]:
    """Replace the style-tag warm-up and the runner build with recorders; the real
    astart_conversation then opens a session on the recorded runner."""
    from google.adk.sessions import InMemorySessionService

    order: list[str] = []
    runner = SimpleNamespace(session_service=InMemorySessionService(), agent=SimpleNamespace(name="Librarian"))

    async def warm(*args, **kwargs) -> None:
        order.append("vocabulary warmed")

    def build():
        order.append("runner built")
        return runner

    monkeypatch.setattr(style_tags, "awarm", warm)
    monkeypatch.setattr(runtime, "build_runner", build)
    return order, build


def test_the_default_open_warms_the_style_tags_once_before_building_the_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GH #220: the Analyst's prompt lists the database's style tags only if they were warmed
    before the mesh was built; skipping the warm-up would silently leave readers on the seed."""
    order, _ = _record_warm_and_build(monkeypatch)
    conversation = asyncio.run(GeminiChatBackend().open(_request()))
    assert order == ["vocabulary warmed", "runner built"]
    assert (conversation.user_id, conversation.session_id) == ("u1", "ab12")


def test_an_open_with_its_own_runner_builder_never_runs_the_web_warm_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """The eval passes its own builder after its strict load; the bounded warm-up, which
    falls back to the seed, must not run on that path."""
    order, build = _record_warm_and_build(monkeypatch)
    asyncio.run(GeminiChatBackend(build_runner=build).open(_request()))
    assert order == ["runner built"]


@pytest.mark.parametrize("route", [Route("claude", "app"), Route("gemini", "reader")])
def test_open_refuses_a_route_it_cannot_serve_before_building_anything(
    route: Route, spy: _Spy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime, "build_runner", lambda: pytest.fail("no runner may be built"))
    with pytest.raises(ValueError, match="cannot serve"):
        asyncio.run(GeminiChatBackend().open(_request(route=route)))
    assert spy.calls == []


def test_an_error_while_opening_is_not_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    boom = RuntimeError("session store down")
    monkeypatch.setattr(runtime, "astart_conversation", _Spy(raises=boom))
    with pytest.raises(RuntimeError) as raised:
        asyncio.run(GeminiChatBackend(build_runner=lambda: FAKE_RUNNER).open(_request()))
    assert raised.value is boom and raised.value.__cause__ is None


def test_an_error_building_the_runner_is_not_wrapped(spy: _Spy) -> None:
    boom = RuntimeError("no credentials")

    def build() -> None:
        raise boom

    with pytest.raises(RuntimeError) as raised:
        asyncio.run(GeminiChatBackend(build_runner=build).open(_request()))  # type: ignore[arg-type]
    assert raised.value is boom and raised.value.__cause__ is None
    assert spy.calls == []


def test_a_previous_interaction_id_is_passed_to_astart_conversation(spy: _Spy) -> None:
    """Eval only (CHAT_INTERACTIONS_API): the id is Gemini's, so it is the backend's keyword,
    never a TurnRequest field."""
    asyncio.run(GeminiChatBackend(build_runner=lambda: FAKE_RUNNER, previous_interaction_id="int-7").open(_request()))
    expected = {
        "user_id": "u1",
        "runner": FAKE_RUNNER,
        "session_id": "ab12",
        "history": HISTORY,
        "on_event": _on_event,
        "previous_interaction_id": "int-7",
    }
    assert spy.calls == [expected]


def test_without_a_previous_interaction_id_the_call_is_exactly_todays(spy: _Spy) -> None:
    asyncio.run(GeminiChatBackend(previous_interaction_id=None).open(_request()))
    assert "previous_interaction_id" not in spy.calls[0]
