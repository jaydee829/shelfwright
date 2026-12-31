"""The web chat's Claude route when it fails (GH #190 slice 7, S2): fall back to Gemini and say so, or stop with a kind.

Through the real endpoint, `chat.turn.run_turn`, `chat.stream` and the registry's backends: Gemini's on scripted models
(`conformance_gemini`), Claude's (`ClaudeWebChatBackend`) on the fake Claude API at the HTTP wire. The line the design
draws is "has any tool run": before it, a key failure, a rate limit the client's one retry did not clear, or a route
that could not start falls back to Gemini with a `notice` event; after it, or for any other kind, the turn stops with
an `error` event that names the kind. No request leaves the process; the key is a fake string.
"""

# ruff: noqa: F811 - the fixtures `client`, `mesh` and `opened` are imported from the slice-1 tests and taken as
# test arguments, which ruff reads as redefinitions.
from __future__ import annotations

import asyncio
import functools
import json
import logging
import threading
import traceback
from uuid import uuid4

import httpx2
import pytest

from agentic_librarian.agents import claude_chat, claude_client, services
from agentic_librarian.chat import routing, stream
from agentic_librarian.chat import turn as chat_turn
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, ChatBackendError
from agentic_librarian.chat.transcript import TurnContext
from test.unit import claude_wire as cw
from test.unit.chat_conformance import CONVERSATION, REPLY, USER, CallTools, Fail, Reply
from test.unit.test_api_chat_claude_route import (
    KEY,
    KEY_MARK,
    OTHER,
    _allow,
    _post,
    _walk_error,
    built,  # noqa: F401 - a fixture, read with `request.getfixturevalue`
    claude_ready,  # noqa: F401 - a fixture, used by pytestmark
    client,  # noqa: F401 - a fixture
    mesh,  # noqa: F401 - a fixture
    opened,  # noqa: F401 - a fixture
)
from test.unit.test_claude_offline_proof import _patch_adk_tracer, _span_text
from test.unit.test_gemini_wire_requests import wire_env  # noqa: F401 - a fixture, used by pytestmark

pytestmark = pytest.mark.usefixtures("wire_env", "claude_ready")

FAILED = "The Librarian hit a problem. Please try again."
# The reader's words, recognisable: they may be stored and sent to the model, and must reach nothing else.
PHRASE = "my-sisters-divorce-CANARY-PHRASE-41c7"
MESSAGE = f"Something gentle after {PHRASE}?"
NOTICE_FRAME = 'event: notice\ndata: {"answered_by": "standard_model"}\n\n'

# Each Claude failure as the API sends it, how many of them the client's one retry consumes, and its kind.
FAILURES: dict[str, tuple[list[cw.Http], str]] = {
    "key_invalid": ([cw.error(401, "authentication_error", f"invalid x-api-key {KEY}")], "key_invalid"),
    "key_no_permission": ([cw.error(403, "permission_error", "not allowed")], "key_no_permission"),
    "no_credit": (
        [cw.error(400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API.")],
        "no_credit",
    ),
    "no_credit_402": ([cw.error(402, "billing_error", "billing")], "no_credit"),
    "spend_limit": (
        [cw.error(400, "invalid_request_error", "You have reached your specified API usage limits.")],
        "spend_limit",
    ),
    "rate_limited": ([cw.error(429, "rate_limit_error", "slow down")] * 2, "rate_limited"),
    "provider_busy": ([cw.error(529, "overloaded_error", "overloaded")] * 2, "provider_busy"),
    "provider_error": ([cw.error(500, "api_error", "boom")] * 2, "provider_error"),
}
FALLS_BACK = ("key_invalid", "key_no_permission", "no_credit", "no_credit_402", "spend_limit", "rate_limited")
STOPS = ("provider_busy", "provider_error")


def frames_of(body: str) -> list[tuple[str, dict]]:
    """The SSE frames as `(event, data)` pairs, in order."""
    out = []
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


class Wire:
    """The fake Claude API for these tests: the Librarian's script (`claude_wire`), with an async handler for ADK's
    client so that a step can wait (a slow model) without blocking the event loop."""

    def __init__(self) -> None:
        self.claude = cw.ClaudeWire()
        self.slow_seconds: float = 0.0

    async def handle_async(self, request: httpx2.Request) -> httpx2.Response:
        if self.slow_seconds:
            await asyncio.sleep(self.slow_seconds)
        return self.claude.handle(request)

    def seat(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import anthropic

        async_transport = httpx2.MockTransport(self.handle_async)
        sync_transport = httpx2.MockTransport(self.claude.handle)
        monkeypatch.setattr(
            anthropic,
            "DefaultAsyncHttpxClient",
            lambda **_kw: httpx2.AsyncClient(transport=async_transport, trust_env=False),
        )
        monkeypatch.setattr(
            anthropic, "DefaultHttpxClient", lambda **_kw: httpx2.Client(transport=sync_transport, trust_env=False)
        )


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Wire:
    made = Wire()
    made.seat(monkeypatch)
    _allow(monkeypatch, USER)
    return made


def _tool_then(wire: Wire, failure: list[cw.Http]) -> None:
    """The Librarian calls a tool (which writes, as far as the turn knows), then its next model call fails."""
    wire.claude.scripts["Librarian"] = [
        cw.message(cw.tool_use_block("toolu_1", "recall_pitches", {"description": "orchard"}), usage=cw.usage(10, 1)),
        *failure,
    ]


def _gemini_answers(mesh) -> None:
    mesh.script("Librarian", [Reply(REPLY, 12, 2)])


def _claude_rows(mesh) -> list:
    return [r for r in mesh.rows if r.vendor == "anthropic"]


# --- 1. No fallback after a tool ran -----------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(FAILURES))
def test_a_failure_after_a_tool_ran_stops_with_its_kind_and_never_opens_gemini(
    client, mesh, opened, wire: Wire, name: str
) -> None:
    failure, kind = FAILURES[name]
    _tool_then(wire, failure)
    _gemini_answers(mesh)  # there to be taken, were Gemini opened

    frames = frames_of(_post(client, MESSAGE))

    assert frames[-1] == ("error", {"detail": FAILED, "kind": kind})
    assert ("notice", {"answered_by": "standard_model"}) not in frames
    assert [route.provider for route in opened.routes] == ["claude"]
    assert mesh.received() == []  # no Gemini model was asked
    assert mesh.stored == []  # nothing stored, so nothing stored twice
    assert len(mesh.tool_seen["recall_pitches"]) == 1  # the tool ran once and was not run again
    assert not wire.claude.leftovers()
    assert all(r.vendor == "anthropic" for r in mesh.rows) and len(mesh.rows) == 1  # the one billed call


# --- 2. Fallback, before any tool, for exactly the kinds the design names ---------------------------------------


@pytest.mark.parametrize("name", FALLS_BACK)
def test_a_key_failure_or_a_rate_limit_before_any_tool_falls_back_to_gemini_and_says_so(
    client, mesh, opened, wire: Wire, name: str
) -> None:
    failure, kind = FAILURES[name]
    wire.claude.scripts["Librarian"] = list(failure)
    _gemini_answers(mesh)

    body = _post(client, MESSAGE)
    frames = frames_of(body)

    events = [event for event, _data in frames]
    assert events.count("notice") == 1 and NOTICE_FRAME in body
    assert events.index("notice") < events.index("text")  # before the reply begins
    # Slice 4 adds `answered_by` after the reply on such a turn (test_api_chat_answered_by.py).
    assert [f for f in frames if f[0] != "answered_by"][-2:] == [("text", {"text": REPLY}), ("done", {})]
    assert [data for event, data in frames if event == "activity"].count({"kind": "agent", "detail": "Librarian"}) == 1
    assert [route.provider for route in opened.routes] == ["claude", "gemini"]
    assert opened.routes[1] == GEMINI_APP_ROUTE
    # The reply and its rows are Gemini's; the reader's message is stored once.
    assert [(role, content) for _c, role, content, _t in mesh.stored] == [("user", MESSAGE), ("assistant", REPLY)]
    assert {(r.vendor, r.key_source) for r in mesh.rows} == {("gemini", "app")}
    assert _claude_rows(mesh) == []  # a refused request is no response, and writes no row
    assert not wire.claude.leftovers()
    # The kind is the plan's business, not the reader's: the notice says nothing else.
    assert kind not in json.dumps([d for e, d in frames if e == "notice"])


def test_a_fallback_turn_with_the_new_cycle_on_asks_every_helper_of_find_books_on_gemini(
    mesh, opened, monkeypatch
) -> None:
    """The turn's search state names the provider its helpers ask (`TurnState.provider`). It was made for Claude; a
    fallback switches it to Gemini, or `find_books` would ask a Claude helper whose turn context is gone and quietly
    find nothing. Every helper behind it (the ideas Analyst, one web request for each idea, the cycle's Critic) is
    asked through Gemini's provider with Gemini's models; no Claude helper is asked; the rows are Gemini's."""
    from agentic_librarian.agents import helpers
    from test.unit.find_books_harness import SOURCE, THREE, FindBooks, World, siege, vault, web_book
    from test.unit.ideas_harness import READER, Library
    from test.unit.test_api_chat_claude_route import _client

    monkeypatch.setenv("CHAT_IDEAS", "on")
    monkeypatch.setenv("CHAT_CYCLE_CRITIC", "on")
    made = World(
        Library([vault(), siege()]), THREE, web={"garden memoir": [web_book("Roses")]}, sources={"Roses": SOURCE}
    )
    FindBooks(monkeypatch).install(made)
    providers: list[str] = []

    def claude_trap(request):
        raise AssertionError(f"a Claude helper was asked on a fallback turn: {request.helper}")

    def registered(provider: str):
        providers.append(provider)
        return made.run if provider == "gemini" else claude_trap

    monkeypatch.setattr(helpers, "_registered", registered)
    claude = Wire()
    claude.seat(monkeypatch)
    _allow(monkeypatch, READER)
    claude.claude.scripts["Librarian"] = list(FAILURES["key_invalid"][0])
    mesh.script(
        "Librarian",
        [
            CallTools((("find_books", {"request": "A heist with a crew.", "avoid": ["romance"]}),), 10, 1),
            Reply(REPLY, 12, 2),
        ],
    )

    body = _post(_client(monkeypatch, READER), MESSAGE)

    assert NOTICE_FRAME in body and [f for f in frames_of(body) if f[0] != "answered_by"][-2:] == [
        ("text", {"text": REPLY}),
        ("done", {}),
    ]
    assert [route.provider for route in opened.routes] == ["claude", "gemini"]
    asked = sorted(request.helper for request in made.asked)
    assert asked == ["Analyst", "Critic", "Explorer", "Explorer", "Explorer"]
    assert set(providers) == {"gemini"} and len(providers) == len(made.asked)
    assert not [request.model for request in made.asked if request.model and request.model.startswith("claude")]
    assert all(request.model for request in made.asked)
    assert {(r.vendor, r.key_source) for r in mesh.rows} == {("gemini", "app")}


@pytest.mark.parametrize("name", STOPS)
def test_a_busy_or_failing_provider_at_the_start_stops_with_its_kind(
    client, mesh, opened, wire: Wire, name: str
) -> None:
    failure, kind = FAILURES[name]
    wire.claude.scripts["Librarian"] = list(failure)
    _gemini_answers(mesh)

    frames = frames_of(_post(client, MESSAGE))

    assert frames[-1] == ("error", {"detail": FAILED, "kind": kind})
    assert "notice" not in [event for event, _ in frames]
    assert [route.provider for route in opened.routes] == ["claude"] and mesh.received() == []
    assert mesh.stored == []


@pytest.mark.parametrize("where", ["client_build", "open"])
def test_a_route_that_cannot_start_falls_back_as_unavailable(
    client, mesh, opened, wire: Wire, monkeypatch, where: str
) -> None:
    if where == "client_build":

        async def refused(*_args, **_kwargs):
            raise ValueError("ANTHROPIC_LOG is set: the SDK would log this route's requests; unset it")

        monkeypatch.setattr(claude_client, "make_async_client", refused)
    else:

        def refused_plan(_chosen):
            raise ValueError("CLAUDE_MAX_OUTPUT_TOKENS=1 leaves the answer too little room")

        monkeypatch.setattr(claude_chat, "thinking_plan", refused_plan)
    _gemini_answers(mesh)

    body = _post(client, MESSAGE)

    assert NOTICE_FRAME in body and body.count("event: notice") == 1
    assert [f for f in frames_of(body) if f[0] != "answered_by"][-2:] == [("text", {"text": REPLY}), ("done", {})]
    assert [route.provider for route in opened.routes] == ["claude", "gemini"]
    assert wire.claude.sent == []  # nothing was sent to Claude
    assert [(role, content) for _c, role, content, _t in mesh.stored] == [("user", MESSAGE), ("assistant", REPLY)]
    assert "ANTHROPIC_LOG" not in body and "CLAUDE_MAX_OUTPUT_TOKENS" not in body


def test_the_web_backend_with_no_fallback_route_on_its_plan_stays_failed(mesh, wire: Wire) -> None:
    """The registry's web backend, opened for a plan that names no fallback route: the failure is raised as it came."""
    from agentic_librarian.chat import backend as chat_backend

    wire.claude.scripts["Librarian"] = [cw.error(401, "authentication_error", "invalid")]
    _gemini_answers(mesh)
    choice = routing.web_route(USER)
    plan = chat_turn.TurnPlan(
        ctx=TurnContext(conversation_id=CONVERSATION, history=[]), note="", turn_id=uuid4(), route=choice.route
    )

    with pytest.raises(ChatBackendError) as raised:
        asyncio.run(chat_turn.run_turn(plan, MESSAGE, USER, open_conversation=chat_backend.open_backend))

    assert raised.value.kind == "key_invalid" and mesh.received() == [] and mesh.stored == []


def test_the_evals_own_opener_never_falls_back(mesh, wire: Wire, monkeypatch) -> None:
    """The eval's opener (`evals.runner.open_eval_conversation` with `CHAT_PROVIDER=claude`) on the eval's plan
    (`eval_plan`): a key failure before any tool stays failed, Gemini is never opened, nothing is stored."""
    from agentic_librarian.agents import style_tags
    from agentic_librarian.evals import runner as eval_runner

    monkeypatch.setenv(eval_runner.PROVIDER_SETTING, "claude")
    monkeypatch.setenv(claude_chat.KEY_SETTING, KEY)
    monkeypatch.setenv("LIBRARIAN_MODEL", "claude-haiku-5-5")  # an eval configuration names Claude's models
    monkeypatch.setattr(style_tags, "load_strict", lambda: None)
    wire.claude.scripts["Librarian"] = [cw.error(401, "authentication_error", "invalid")]
    _gemini_answers(mesh)
    made = chat_turn.TurnPlan(ctx=TurnContext(conversation_id=CONVERSATION, history=[]), note="", turn_id=uuid4())
    plan = eval_runner.eval_plan(made)
    assert plan.route.provider == "claude" and plan.fallback is None
    opened: list[str] = []

    async def opener(turn_request):
        conversation = await eval_runner.open_eval_conversation(turn_request)
        opened.append(type(conversation).__name__)
        return conversation

    with pytest.raises(ChatBackendError) as raised:
        asyncio.run(chat_turn.run_turn(plan, MESSAGE, USER, open_conversation=opener))

    assert raised.value.kind == "key_invalid"
    assert opened == ["ClaudeConversation"] and mesh.received() == [] and mesh.stored == []


def test_the_evals_backend_has_no_web_limits(monkeypatch) -> None:
    """Pinned directly, not by accident: the eval's `ClaudeChatBackend` has no ceilings, no turn deadline, and never
    turns a refusal into `unavailable` (its `ValueError` stays one)."""
    from agentic_librarian.agents import runtime
    from agentic_librarian.chat.backend import TurnRequest

    assert claude_chat.ClaudeChatBackend.limits is None
    assert claude_chat.ClaudeWebChatBackend.limits == claude_chat.WebLimits()
    monkeypatch.setenv(claude_chat.KEY_SETTING, KEY)
    request = TurnRequest(
        user_id=str(USER), session_id=CONVERSATION.hex, history=[], on_event=None, route=claude_chat.CLAUDE_APP_ROUTE
    )
    conversation = asyncio.run(claude_chat.ClaudeChatBackend().open(request))
    assert conversation._limits is None

    # A turn: no run_config is handed to the runner, and no deadline wraps it.
    seen: dict = {}

    async def no_turn(**kwargs):
        seen.update(kwargs)
        raise RuntimeError("stop here")

    timeouts: list = []
    real_timeout = asyncio.timeout
    monkeypatch.setattr(runtime, "astart_conversation", no_turn)
    monkeypatch.setattr(asyncio, "timeout", lambda *a, **k: timeouts.append(a) or real_timeout(*a, **k))
    with pytest.raises(RuntimeError, match="stop here"):
        asyncio.run(conversation.asend("hi"))
    assert "run_config" not in seen and seen["session_id"] == CONVERSATION.hex
    assert timeouts == []

    # A refusal of its settings, or a client that will not build, stays a ValueError.
    bad = TurnRequest(
        user_id=str(USER),
        session_id=CONVERSATION.hex,
        history=[],
        on_event=None,
        route=claude_chat.Route("claude", "app", models=(("librarian", "gemini-3.5-flash-lite"),)),
    )
    with pytest.raises(ValueError):
        asyncio.run(claude_chat.ClaudeChatBackend().open(bad))

    async def refused(*_args, **_kwargs):
        raise ValueError("ANTHROPIC_LOG is set")

    monkeypatch.setattr(claude_client, "make_async_client", refused)
    with pytest.raises(ValueError, match="ANTHROPIC_LOG"):
        asyncio.run(_asend_eval(request))


async def _asend_eval(request) -> str:
    conversation = await claude_chat.ClaudeChatBackend().open(request)
    return await conversation.asend("hi")


def test_a_typed_failure_on_a_gemini_route_turn_has_no_kind_on_its_frame() -> None:
    """The rule is the route's, not an accident of what Gemini raises: a Gemini-route turn whose backend raised a
    `ChatBackendError` (a fake: Gemini's raises none today) still ends with today's frame."""

    class Failing:
        async def asend(self, message: str) -> str:
            raise ChatBackendError("key_invalid", "scripted", tools_ran=False)

        def close(self) -> None:
            return None

    async def opener(_request):
        return Failing()

    plan = chat_turn.TurnPlan(ctx=TurnContext(conversation_id=CONVERSATION, history=[]), note="", turn_id=uuid4())
    assert plan.route == GEMINI_APP_ROUTE and plan.fallback is None

    async def frames() -> list[str]:
        return [frame async for frame in stream.sse_turn(plan, MESSAGE, USER, open_conversation=opener)]

    got = asyncio.run(frames())

    assert got[-1] == f'event: error\ndata: {{"detail": "{FAILED}"}}\n\n'


# --- 5. The ceilings --------------------------------------------------------------------------------------------


def test_the_thirty_first_model_call_ends_the_turn_as_call_ceiling(
    client, mesh, opened, wire: Wire, request: pytest.FixtureRequest
) -> None:
    clients = request.getfixturevalue("built")
    wire.claude.scripts["Librarian"] = [
        cw.message(cw.tool_use_block(f"toolu_{i}", "recall_pitches", {"description": "x"}), usage=cw.usage(10, 1))
        for i in range(40)
    ]
    _gemini_answers(mesh)

    frames = frames_of(_post(client, MESSAGE))

    assert frames[-1] == ("error", {"detail": FAILED, "kind": "call_ceiling"})
    assert len(wire.claude.bodies("Librarian")) == claude_chat.WEB_MAX_LLM_CALLS
    assert [route.provider for route in opened.routes] == ["claude"] and mesh.stored == []
    assert clients.open_after() == [] and len(clients.adk) == 1


@pytest.mark.parametrize("tool_first", [True, False], ids=["after_a_tool", "before_any_tool"])
def test_the_turns_deadline_ends_it_as_call_ceiling_and_never_falls_back(
    client, mesh, opened, wire: Wire, monkeypatch, request: pytest.FixtureRequest, tool_first: bool
) -> None:
    clients = request.getfixturevalue("built")
    monkeypatch.setattr(claude_chat.ClaudeWebChatBackend, "limits", claude_chat.WebLimits(turn_seconds=0.5))
    if tool_first:
        release = threading.Event()

        @functools.wraps(services.check_reading_history)
        def slow_tool(*args, **kwargs):  # the tool outlasts the turn's time
            release.wait(5)
            return {"read": False}

        monkeypatch.setattr(services, "check_reading_history", slow_tool)
        wire.claude.scripts["Librarian"] = [
            cw.message(
                cw.tool_use_block("toolu_1", "check_reading_history", {"title": "Vault", "author": "A. Writer"}),
                usage=cw.usage(10, 1),
            ),
            cw.message(cw.text_block(REPLY), usage=cw.usage(12, 2)),
        ]
    else:
        wire.slow_seconds = 5.0  # the first model call outlasts the turn's time
        wire.claude.scripts["Librarian"] = [cw.message(cw.text_block(REPLY), usage=cw.usage(12, 2))]
    _gemini_answers(mesh)

    try:
        frames = frames_of(_post(client, MESSAGE))
    finally:
        if tool_first:
            release.set()

    assert frames[-1] == ("error", {"detail": FAILED, "kind": "call_ceiling"})
    assert "notice" not in [event for event, _ in frames]
    assert [route.provider for route in opened.routes] == ["claude"] and mesh.received() == []
    assert mesh.stored == [] and clients.open_after() == []


def test_a_refusal_by_the_librarians_model_ends_the_turn_as_refused(client, mesh, opened, wire: Wire) -> None:
    wire.claude.scripts["Librarian"] = [cw.message(usage=cw.usage(10, 0), stop_reason="refusal")]
    _gemini_answers(mesh)

    frames = frames_of(_post(client, MESSAGE))

    assert frames[-1] == ("error", {"detail": FAILED, "kind": "refused"})
    assert [route.provider for route in opened.routes] == ["claude"] and mesh.stored == []


# --- 6. Cancellation is not an error ------------------------------------------------------------------------------


def test_the_reader_leaving_opens_no_fallback_stores_nothing_and_closes_the_clients(
    mesh, wire: Wire, monkeypatch, request: pytest.FixtureRequest
) -> None:
    from agentic_librarian.chat import backend as chat_backend

    clients = request.getfixturevalue("built")
    inside, release = threading.Event(), threading.Event()

    @functools.wraps(services.check_reading_history)
    def held(*args, **kwargs):
        inside.set()
        release.wait(5)
        return {"read": False}

    monkeypatch.setattr(services, "check_reading_history", held)
    wire.claude.scripts["Librarian"] = [
        cw.message(
            cw.tool_use_block("toolu_1", "check_reading_history", {"title": "Vault", "author": "A. Writer"}),
            usage=cw.usage(10, 1),
        ),
        cw.message(cw.text_block(REPLY), usage=cw.usage(12, 2)),
    ]
    _gemini_answers(mesh)
    choice = routing.web_route(USER)
    plan = chat_turn.TurnPlan(
        ctx=TurnContext(conversation_id=CONVERSATION, history=[]),
        note="",
        turn_id=uuid4(),
        route=choice.route,
        fallback=choice.fallback,
    )
    opens: list = []

    async def opener(turn_request):
        opens.append(turn_request.route)
        return await chat_backend.open_backend(turn_request)

    async def leave() -> list[str]:
        frames: list[str] = []
        gen = stream.sse_turn(plan, MESSAGE, USER, open_conversation=opener)
        frames.append(await gen.__anext__())  # the opening event
        reading = asyncio.ensure_future(_drain(gen, frames))
        assert await asyncio.to_thread(inside.wait, 10)
        reading.cancel()  # the reader closed the page
        with pytest.raises(asyncio.CancelledError):
            await reading
        await gen.aclose()
        release.set()
        return frames

    frames = asyncio.run(leave())

    assert [route.provider for route in opens] == ["claude"]
    assert mesh.stored == [] and mesh.received() == []
    assert clients.open_after() == []
    assert not any("event: error" in f or "event: notice" in f for f in frames)


async def _drain(gen, frames: list[str]) -> None:
    async for frame in gen:
        frames.append(frame)


# --- 7. The key and the reader's words in nothing a failing turn leaves ---------------------------------------------


def _script(wire: Wire, path: str, monkeypatch) -> None:
    if path == "fallback":
        wire.claude.scripts["Librarian"] = list(FAILURES["key_invalid"][0])
    elif path == "stop_after_tool":
        _tool_then(wire, FAILURES["provider_busy"][0])
    elif path == "unavailable":

        async def refused(*_args, **_kwargs):
            raise ValueError("refused")

        monkeypatch.setattr(claude_client, "make_async_client", refused)
    elif path == "ceiling":
        wire.claude.scripts["Librarian"] = [
            cw.message(cw.tool_use_block(f"toolu_{i}", "recall_pitches", {"description": "x"}), usage=cw.usage(10, 1))
            for i in range(40)
        ]
    elif path == "refused":
        wire.claude.scripts["Librarian"] = [cw.message(usage=cw.usage(10, 0), stop_reason="refusal")]


@pytest.mark.parametrize("path", ["fallback", "stop_after_tool", "unavailable", "ceiling", "refused"])
def test_the_key_and_the_readers_words_are_in_no_log_error_span_row_or_frame_of_a_failing_turn(
    client, mesh, opened, wire: Wire, monkeypatch, caplog, path: str
) -> None:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    _patch_adk_tracer(monkeypatch, provider.get_tracer("test"))
    caplog.set_level(logging.DEBUG)
    for name in ("", "anthropic", "httpx", "httpx2", "google_adk", "agentic_librarian"):
        caplog.set_level(logging.DEBUG, logger=name)
    _script(wire, path, monkeypatch)
    _gemini_answers(mesh)

    body = _post(client, MESSAGE)

    frames = frames_of(body)
    if path in ("fallback", "unavailable"):
        assert frames[-1] == ("done", {})
    else:
        (event, data) = frames[-1]
        assert event == "error" and set(data) == {"detail", "kind"} and data["detail"] == FAILED
    errors = [r.exc_info[1] for r in caplog.records if r.exc_info and r.exc_info[1] is not None]
    logged = caplog.text + repr([(r.msg, r.args, r.getMessage()) for r in caplog.records])
    # The key in nothing, frame locals included (an error reporter that dumps them); the reader's words in no error's
    # text, arguments, chain or printed traceback. A frame's locals do hold the message being sent (`asend`'s
    # argument), as on Gemini: no reporter in production renders them (ADR-139).
    for error in errors:
        walked = _walk_error(error)
        assert KEY not in walked and KEY_MARK not in walked
    left = {
        "logs": logged,
        "errors": "\n".join(_printed(e) for e in errors),
        "spans": _span_text(exporter.get_finished_spans()),
        "rows": repr([vars(r) for r in mesh.rows]),
        "frames": body,
        "plans": repr(opened.plans),
    }
    for place, text in left.items():
        assert KEY not in text and KEY_MARK not in text, place
        assert PHRASE not in text, place
    assert str(USER) not in logged and USER.hex not in logged


def _printed(error: BaseException) -> str:
    """What a logger prints of an error: text, repr, attributes, args, the chain and the formatted traceback."""
    parts: list[str] = []
    seen: set[int] = set()
    stack: list[BaseException | None] = [error]
    while stack:
        current = stack.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        parts += [str(current), repr(current), repr(vars(current)), repr(current.args)]
        parts += traceback.format_exception(current)
        stack += [current.__cause__, current.__context__]
    return "\n".join(parts)


# --- 8. Gemini's own failure is what it has always been ------------------------------------------------------------


@pytest.mark.parametrize(
    "allowed", [None, f"{USER},not-an-account", str(OTHER)], ids=["no_list", "malformed", "another_account"]
)
def test_a_gemini_turns_error_event_is_byte_for_byte_todays(client, mesh, opened, monkeypatch, allowed) -> None:
    """With the reader not on a valid list, the turn has no fallback and its failure ends as it always has."""
    monkeypatch.setenv(routing.KEY_SETTING, KEY)
    if allowed is not None:
        monkeypatch.setenv(routing.ALLOW_SETTING, allowed)
    mesh.script("Librarian", [Fail(RuntimeError("scripted: the Gemini call failed"))])

    body = _post(client, MESSAGE)

    assert body.endswith(f'event: error\ndata: {{"detail": "{FAILED}"}}\n\n')
    assert opened.routes == [GEMINI_APP_ROUTE] and opened.plans[-1].fallback is None
    assert "event: notice" not in body


def test_an_allow_listed_turn_that_fell_back_and_then_failed_on_gemini_has_no_kind(
    client, mesh, opened, wire: Wire
) -> None:
    """A failure of the fallback itself is Gemini's raw error: one fixed sentence, as any failed turn."""
    wire.claude.scripts["Librarian"] = list(FAILURES["key_invalid"][0])
    mesh.script("Librarian", [Fail(RuntimeError("scripted: the Gemini call failed"))])

    frames = frames_of(_post(client, MESSAGE))

    assert ("notice", {"answered_by": "standard_model"}) in frames
    assert frames[-1] == ("error", {"detail": FAILED})
    assert mesh.stored == []
