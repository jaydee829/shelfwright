"""The provider-neutral chat backend contract: request, route, protocols and error type."""

import asyncio
import dataclasses
import subprocess
import sys
import typing

import pytest

from agentic_librarian.chat import backend as backend_mod
from agentic_librarian.chat.backend import (
    ERROR_KINDS,
    GEMINI_APP_ROUTE,
    ChatBackend,
    ChatBackendError,
    ChatConversation,
    ErrorKind,
    Route,
    TurnRequest,
    chat_backend_names,
    get_chat_backend,
    open_backend,
)


def test_the_gemini_app_route_names_gemini_on_the_apps_key() -> None:
    assert Route(provider="gemini", key_source="app") == GEMINI_APP_ROUTE


def test_a_request_and_a_route_are_frozen() -> None:
    request = TurnRequest(user_id="u", session_id="ab", history=[], on_event=None, route=GEMINI_APP_ROUTE)
    with pytest.raises(dataclasses.FrozenInstanceError):
        request.route = Route(provider="claude", key_source="reader")  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        GEMINI_APP_ROUTE.provider = "claude"  # type: ignore[misc]


def test_a_backend_error_carries_its_kind_whether_tools_ran_and_a_safe_message() -> None:
    error = ChatBackendError("rate_limited", "Anthropic is rate limiting this key.", tools_ran=False)
    assert (error.kind, error.tools_ran, error.message) == (
        "rate_limited",
        False,
        "Anthropic is rate limiting this key.",
    )
    assert error.args == ("Anthropic is rate limiting this key.",)
    assert str(error) == "Anthropic is rate limiting this key."
    assert repr(error) == (
        "ChatBackendError(kind='rate_limited', tools_ran=False, message='Anthropic is rate limiting this key.')"
    )


def test_a_backend_error_refuses_a_kind_outside_the_list() -> None:
    with pytest.raises(ValueError, match="unknown error kind"):
        ChatBackendError("oops", "x", tools_ran=False)  # type: ignore[arg-type]


def test_every_error_kind_is_listed_once() -> None:
    assert set(typing.get_args(ErrorKind)) == ERROR_KINDS
    assert len(typing.get_args(ErrorKind)) == len(set(typing.get_args(ErrorKind)))
    assert {"key_invalid", "no_credit", "spend_limit", "call_ceiling"} <= ERROR_KINDS


def test_the_protocols_accept_a_conforming_object_and_refuse_others() -> None:
    class Conversation:
        async def asend(self, message: str) -> str:
            return "ok"

        def close(self) -> None:
            pass

    class Backend:
        name = "x"

        async def open(self, request: TurnRequest) -> Conversation:
            return Conversation()

    assert isinstance(Conversation(), ChatConversation) and isinstance(Backend(), ChatBackend)
    assert not isinstance(object(), ChatConversation)
    assert not isinstance(object(), ChatBackend)


def test_importing_the_interface_loads_no_adk_and_no_agents() -> None:
    code = (
        "import sys\n"
        "import agentic_librarian.chat.backend\n"
        "loaded = sorted(m for m in sys.modules if m.startswith(('google.adk', 'agentic_librarian.agents')))\n"
        "print(loaded)\n"
        "sys.exit(1 if loaded else 0)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


def test_importing_the_web_app_loads_adk_and_the_gemini_backend_at_startup() -> None:
    """The registry imports a backend lazily, on the event loop. The web app must import it at
    startup instead: on a cold instance the first turn would otherwise block every request for
    the ADK import, and a broken import would surface per turn, not at deploy. A fresh process
    so that modules other tests loaded cannot make this pass."""
    code = (
        "import sys\n"
        "import agentic_librarian.api.main\n"
        "wanted = ('agentic_librarian.agents.gemini_chat', 'agentic_librarian.agents.runtime', 'google.adk')\n"
        "missing = [m for m in wanted if m not in sys.modules]\n"
        "print(missing)\n"
        "sys.exit(1 if missing else 0)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stdout + done.stderr


def test_gemini_and_claude_are_the_registered_backends() -> None:
    """`claude` since GH #190 slice 7: the API opens it only for a route its allow-list routing made
    (`test_claude_chat.py::test_the_web_app_reaches_the_claude_backend_only_through_its_allow_list_routing`)."""
    assert chat_backend_names() == ("gemini", "claude")


def test_the_gemini_backend_is_the_adk_adapter() -> None:
    backend = get_chat_backend("gemini")
    assert backend.name == "gemini" and type(backend).__name__ == "GeminiChatBackend"
    assert isinstance(backend, ChatBackend)
    assert get_chat_backend("gemini") is not backend  # nothing shared between turns


def test_an_unknown_provider_is_refused_by_name() -> None:
    with pytest.raises(ValueError, match=r"unknown chat provider 'claud' \(registered: gemini, claude\)"):
        get_chat_backend("claud")


def test_open_backend_opens_the_backend_the_route_names(monkeypatch: pytest.MonkeyPatch) -> None:
    opened = []
    asked = []

    class Fake:
        name = "gemini"

        async def open(self, request):
            opened.append(request)
            return "conversation"

    def fake_get(provider):
        asked.append(provider)
        return Fake()

    monkeypatch.setattr(backend_mod, "get_chat_backend", fake_get)
    request = TurnRequest(user_id="u", session_id="ab", history=[], on_event=None, route=GEMINI_APP_ROUTE)
    assert asyncio.run(open_backend(request)) == "conversation"
    assert opened == [request] and asked == ["gemini"]
