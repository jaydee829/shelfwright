"""The Gemini chat backend is today's ADK path behind the provider-neutral interface."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agentic_librarian.agents import runtime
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


def test_open_builds_the_runner_with_runtime_build_runner_by_default(
    spy: _Spy, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = []
    monkeypatch.setattr(runtime, "build_runner", lambda: built.append(1) or FAKE_RUNNER)
    asyncio.run(GeminiChatBackend().open(_request()))
    assert spy.calls[0]["runner"] is FAKE_RUNNER and built == [1]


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
