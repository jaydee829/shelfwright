"""One whole turn on Claude, offline (GH #190 slice 3, step 4): the Claude chat backend on the offline proof's harness.

A real `ClaudeChatBackend` opens the turn; its two pinned clients (async for ADK, sync for the Explorer's helper) sit
on mock transports answered by `claude_wire`, and the real mesh runs through ADK's real runner. The rules measured
here are the ones a reader's key will rest on: one client of each kind per turn, closed after it however it ends,
never shared between turns; every call metered as Anthropic's; every failure a `ChatBackendError` that links to
nothing; and the key in nothing a turn leaves behind. No request leaves the process.
"""

from __future__ import annotations

import asyncio
import json
import logging
import traceback
from pathlib import Path
from uuid import UUID

import anthropic
import httpx2
import pytest
from google.adk.models.anthropic_llm import AnthropicLlm

from agentic_librarian.agents import claude_chat, claude_client, claude_helper, genre_list, services, style_tags
from agentic_librarian.agents.claude_chat import CLAUDE_APP_ROUTE, ClaudeChatBackend
from agentic_librarian.chat import backend as chat_backend
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, ChatBackendError, TurnRequest
from agentic_librarian.core.user_context import as_user
from test.unit import claude_wire as cw
from test.unit.adk_scripted import capture_usage, record_tool, row_tuples
from test.unit.test_claude_offline_proof import _patch_adk_tracer, _span_text
from test.unit.test_gemini_wire_requests import wire_env  # noqa: F401 - a fixture, used by pytestmark

pytestmark = pytest.mark.usefixtures("wire_env", "claude_settings")

USER = UUID("00000000-0000-4000-8000-0000000002b1")
CONVERSATION = UUID("00000000-0000-4000-8000-0000000002c1")
REPLY = "Try The Lantern Keeper, or Legends & Lattes."
SECRET = "after my sister's divorce I want something gentle"
TARGETS = {"tropes": ["found family"], "styles": [], "session_constraints": []}
FOUND = {"books": [{"title": "Legends & Lattes", "author": "Travis Baldree", "why": "A cozy found family."}]}
SRC = Path(__file__).resolve().parents[2] / "src" / "agentic_librarian"


@pytest.fixture
def claude_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    cw.scrub_anthropic_env(monkeypatch)
    for name, value in cw.MODEL_SETTINGS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(claude_chat.EXPLORER_MODEL_SETTING, cw.EXPLORER_MODEL)
    monkeypatch.delenv(claude_chat.KEY_SETTING, raising=False)
    monkeypatch.setattr(claude_client, "_PAUSE_SECONDS", 0.0)
    monkeypatch.setattr(claude_helper, "_PAUSE_SECONDS", 0.0)

    async def warmed() -> None:
        return None

    monkeypatch.setattr(style_tags, "awarm", warmed)
    monkeypatch.setattr(genre_list, "awarm", warmed)


@pytest.fixture
def wire() -> cw.ClaudeWire:
    return cw.ClaudeWire()


class Built:
    """Every client the turns built, and the task (the turn) each was built in."""

    def __init__(self) -> None:
        self.adk: list[tuple[object, anthropic.AsyncAnthropic]] = []
        self.helper: list[tuple[object, anthropic.Anthropic]] = []
        self.runners: list[tuple[object, object]] = []

    def open_after(self) -> list[object]:
        return [c for _, c in self.adk if not c.is_closed()] + [c for _, c in self.helper if not c.is_closed()]


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> Built:
    """The counting fixture: records each client as it is built, and each turn's runner."""
    seen = Built()
    make_async, make_sync, build_runner = (
        claude_client.make_async_client,
        claude_helper.make_client,
        claude_chat.build_runner,
    )

    async def counting_async(*args, **kwargs):
        client = await make_async(*args, **kwargs)
        seen.adk.append((asyncio.current_task(), client))
        return client

    def counting_sync(*args, **kwargs):
        client = make_sync(*args, **kwargs)
        seen.helper.append((asyncio.current_task(), client))
        return client

    def recording_runner(*args, **kwargs):
        runner = build_runner(*args, **kwargs)
        seen.runners.append((asyncio.current_task(), runner))
        return runner

    monkeypatch.setattr(claude_client, "make_async_client", counting_async)
    monkeypatch.setattr(claude_helper, "make_client", counting_sync)
    monkeypatch.setattr(claude_chat, "build_runner", recording_runner)
    return seen


@pytest.fixture
def tools_recorded(monkeypatch: pytest.MonkeyPatch) -> dict:
    return {
        "recall_pitches": record_tool(monkeypatch, "recall_pitches", [{"title": "The Quiet Orchard", "status": "x"}]),
        "check_reading_history": record_tool(monkeypatch, "check_reading_history", {"read": False}),
    }


def _http_pair(handler) -> tuple[httpx2.AsyncClient, httpx2.Client]:
    transport = httpx2.MockTransport(handler)
    return httpx2.AsyncClient(transport=transport, trust_env=False), httpx2.Client(transport=transport, trust_env=False)


def _backend(handler) -> ClaudeChatBackend:
    """The backend with both of a turn's clients on `handler`, as the turn will build them."""
    return ClaudeChatBackend(api_key=cw.FAKE_KEY, http_clients=lambda: _http_pair(handler))


def _request(events: list | None = None, session: UUID = CONVERSATION) -> TurnRequest:
    on_event = None if events is None else (lambda kind, detail: events.append((kind, detail)))
    return TurnRequest(user_id=str(USER), session_id=session.hex, history=[], on_event=on_event, route=CLAUDE_APP_ROUTE)


async def _turn(backend: ClaudeChatBackend, request: TurnRequest | None = None, message: str = SECRET) -> str:
    with as_user(USER):
        conversation = await backend.open(request or _request())
        try:
            return await conversation.asend(message)
        finally:
            conversation.close()


def _search_reply(books: dict = FOUND) -> dict:
    """The Explorer helper's answer in the documented web-search shape: a search, its results, the JSON."""
    return cw.message(
        {"type": "server_tool_use", "id": "srvtoolu_01", "name": "web_search", "input": {"query": "new cozy fantasy"}},
        {
            "type": "web_search_tool_result",
            "tool_use_id": "srvtoolu_01",
            "content": [
                {
                    "type": "web_search_result",
                    "url": "https://reviews.example/1",
                    "title": "Review",
                    "encrypted_content": "EqgfCio",
                    "page_age": None,
                }
            ],
        },
        cw.text_block(json.dumps(books)),
        usage={**cw.usage(500, 60, cache_read=2000), "server_tool_use": {"web_search_requests": 1}},
    )


def _script_whole_turn(wire: cw.ClaudeWire) -> None:
    """The Librarian asks the Analyst and the Explorer in ONE reply, then the Critic, then answers."""
    wire.scripts["Librarian"] = [
        cw.message(
            cw.tool_use_block("toolu_L1a", "Analyst", {"request": "gentle"}),
            cw.tool_use_block("toolu_L1b", "Explorer", {"request": "new cozy fantasy"}),
            usage=cw.usage(100, 10, cache_read=1000, cache_write=50),
        ),
        cw.message(cw.tool_use_block("toolu_L2", "Critic", {"request": "rank"}), usage=cw.usage(200, 20)),
        cw.message(cw.text_block(REPLY), usage=cw.usage(300, 30)),
    ]
    wire.scripts["Analyst"] = [
        cw.message(cw.tool_use_block("toolu_A1", "set_model_response", TARGETS), usage=cw.usage(11, 1))
    ]
    wire.scripts[cw.HELPER_EXPLORER] = [_search_reply()]
    wire.scripts["Critic"] = [cw.message(cw.text_block("1. Legends & Lattes"), usage=cw.usage(22, 2))]


# --- 1. A whole turn completes on Claude, the Explorer included ----------------------------------------------------


def test_a_whole_turn_runs_on_claude_with_the_explorer_as_a_function_tool(
    wire: cw.ClaudeWire, built: Built, tools_recorded
) -> None:
    _script_whole_turn(wire)
    events: list = []

    reply = asyncio.run(_turn(_backend(wire.handle), _request(events)))

    assert reply == REPLY
    assert not wire.leftovers()
    assert sorted(s.agent for s in wire.sent) == sorted(
        ["Librarian", "Analyst", cw.HELPER_EXPLORER, "Librarian", "Critic", "Librarian"]
    )
    librarian = wire.bodies("Librarian")
    # The Explorer is declared to Claude as the agent was: the same name and its one `request` argument.
    explorer_tool = next(t for t in librarian[0]["tools"] if t["name"] == "Explorer")
    assert sorted(explorer_tool["input_schema"]["properties"]) == ["request"]
    results = {r["tool_use_id"]: r for r in librarian[1]["messages"][2]["content"]}
    assert json.loads(results["toolu_L1b"]["content"]) == FOUND
    assert json.loads(results["toolu_L1a"]["content"]) == TARGETS
    helper_body = wire.bodies(cw.HELPER_EXPLORER)[0]
    assert helper_body["model"] == cw.EXPLORER_MODEL
    assert helper_body["tools"][0]["name"] == "web_search"
    assert "new cozy fantasy" in helper_body["messages"][0]["content"]  # with the brief's facts (today's date) on it
    assert ("tool", "Explorer") in events and events[0] == ("agent", "Librarian")
    assert all(s.headers["authorization"] == f"Bearer {cw.FAKE_KEY}" for s in wire.sent)


def test_the_claude_librarian_is_told_the_explorer_in_the_registrys_words(wire: cw.ClaudeWire, built: Built) -> None:
    """Rule 2 of `chat.backend` (one source): the Explorer function tool is declared to the Claude Librarian with the
    registry's name, description and parameters, as ADK's Explorer agent tool is to Gemini's. Before 31 Dec it declared
    its own docstring (bugs.md); the two smoke runs and the timing trial of 31 Dec ran on that older wording."""
    from agentic_librarian.agents.tool_registry import AgentToolSpec, agent_tools, declaration

    wire.scripts["Librarian"] = [cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1))]
    asyncio.run(_turn(_backend(wire.handle)))

    (sent,) = [t for t in wire.bodies("Librarian")[0]["tools"] if t["name"] == "Explorer"]
    (spec,) = [s for s in agent_tools()["Librarian"] if isinstance(s, AgentToolSpec) and s.name == "Explorer"]
    registry = declaration(spec)
    assert (
        sent["description"] == registry.description == "Discovers new/recent books from the web using grounded search."
    )
    assert sorted(sent["input_schema"]["properties"]) == [p.name for p in registry.parameters] == ["request"]
    assert sorted(sent["input_schema"].get("required", [])) == [p.name for p in registry.parameters if p.required]


def test_every_call_of_the_turn_is_a_usage_row_of_anthropics_on_the_apps_key(
    wire: cw.ClaudeWire, built: Built, tools_recorded, monkeypatch
) -> None:
    rows = capture_usage(monkeypatch)
    _script_whole_turn(wire)

    asyncio.run(_turn(_backend(wire.handle)))

    librarian, specialist, explorer = cw.LIBRARIAN_MODEL, cw.SPECIALIST_MODEL, cw.EXPLORER_MODEL
    assert row_tuples(rows) == sorted(
        [
            ("anthropic", librarian, 1150, 10, USER, CONVERSATION, "app"),  # input = uncached + cache read + written
            ("anthropic", librarian, 200, 20, USER, CONVERSATION, "app"),
            ("anthropic", librarian, 300, 30, USER, CONVERSATION, "app"),
            ("anthropic", specialist, 11, 1, USER, CONVERSATION, "app"),  # Analyst (nested)
            ("anthropic", specialist, 22, 2, USER, CONVERSATION, "app"),  # Critic (nested)
            ("anthropic", explorer, 2500, 60, USER, CONVERSATION, "app"),  # the Explorer's helper call
        ]
    )
    # Step 6: the cache reads and writes and the searches beside the input, which still counts every input token.
    counts = sorted(
        (r.model, r.input_tokens, r.cache_read_input_tokens, r.cache_creation_input_tokens, r.web_search_requests)
        for r in rows
    )
    assert counts == sorted(
        [
            (librarian, 1150, 1000, 50, None),
            (librarian, 200, None, None, None),  # the fake sent no cache counts: none reported, none stored
            (librarian, 300, None, None, None),
            (specialist, 11, None, None, None),
            (specialist, 22, None, None, None),
            (explorer, 2500, 2000, 0, 1),
        ]
    )


# --- 2. One client of each kind per turn, closed after it, never shared --------------------------------------------


def test_a_turn_builds_one_client_of_each_kind_and_closes_both(
    wire: cw.ClaudeWire, built: Built, tools_recorded
) -> None:
    _script_whole_turn(wire)

    asyncio.run(_turn(_backend(wire.handle)))

    assert len(built.adk) == 1 and len(built.helper) == 1
    assert built.open_after() == []
    (_, runner), (_, adk) = built.runners[0], built.adk[0]
    models = [runner.agent.model] + [t.agent.model for t in runner.agent.tools if hasattr(t, "agent")]
    assert models and all(isinstance(m, AnthropicLlm) and m.client is adk for m in models)


def test_no_request_of_a_whole_turn_is_streamed(wire: cw.ClaudeWire, built: Built, tools_recorded) -> None:
    """A stream's errors arrive past the guard, so the route never streams: ADK runs non-streaming here, and the
    guard refuses `stream=True` (test_claude_client)."""
    _script_whole_turn(wire)

    asyncio.run(_turn(_backend(wire.handle)))

    assert wire.sent and all("stream" not in s.body for s in wire.sent)


def test_a_client_that_is_not_the_guarded_one_is_refused_before_any_request(
    wire: cw.ClaudeWire, built: Built, monkeypatch
) -> None:
    """A plain client (or None, which ADK would replace with one built from the environment) never reaches a model."""
    real = claude_client.make_async_client

    async def plain(*args, **kwargs):
        guarded = await real(*args, **kwargs)
        await guarded.close()
        return anthropic.AsyncAnthropic(api_key=cw.FAKE_KEY, http_client=_http_pair(wire.handle)[0])

    monkeypatch.setattr(claude_client, "make_async_client", plain)
    wire.scripts["Librarian"] = [cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1))]

    with pytest.raises(ValueError, match="guarded client"):
        asyncio.run(_turn(_backend(wire.handle)))
    assert wire.sent == []


def test_clients_are_closed_when_the_turn_fails(wire: cw.ClaudeWire, built: Built) -> None:
    wire.scripts["Librarian"] = [cw.error(401, "authentication_error", "invalid x-api-key")]

    with pytest.raises(ChatBackendError):
        asyncio.run(_turn(_backend(wire.handle)))

    assert len(built.adk) == 1 and built.open_after() == []


def test_clients_are_closed_when_the_turn_is_cancelled_mid_call(built: Built) -> None:
    """The reader leaves while a model call is out (`chat.stream` cancels the turn's task)."""
    arrived = asyncio.Event()

    async def hang(request: httpx2.Request) -> httpx2.Response:
        arrived.set()
        await asyncio.sleep(60)
        raise AssertionError("cancelled before this")

    async def leave_mid_call() -> None:
        task = asyncio.create_task(_turn(_backend(hang)))
        await asyncio.wait_for(arrived.wait(), 30)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(leave_mid_call())

    assert len(built.adk) == 1 and built.open_after() == []


def test_two_concurrent_turns_share_no_client(built: Built, tools_recorded) -> None:
    """One backend object, as a server would hold it, and two readers' turns at once; each turn's transports answer
    from a wire of its own, so the two scripts cannot cross."""
    wires = [cw.ClaudeWire(), cw.ClaudeWire()]
    for each in wires:
        _script_whole_turn(each)
    handed = iter(wires)
    backend = ClaudeChatBackend(api_key=cw.FAKE_KEY, http_clients=lambda: _http_pair(next(handed).handle))

    async def both() -> list[str]:
        other = UUID("00000000-0000-4000-8000-0000000002c2")
        return await asyncio.gather(_turn(backend), _turn(backend, _request(session=other)))

    assert asyncio.run(both()) == [REPLY, REPLY]

    assert all(not each.leftovers() for each in wires)
    assert len(built.adk) == len(built.helper) == 2
    assert built.adk[0][1] is not built.adk[1][1] and built.helper[0][1] is not built.helper[1][1]
    assert built.adk[0][0] is not built.adk[1][0]  # each built inside its own turn's task
    for task, runner in built.runners:
        (adk,) = [client for t, client in built.adk if t is task]
        models = [runner.agent.model] + [t.agent.model for t in runner.agent.tools if hasattr(t, "agent")]
        assert all(m.client is adk for m in models)  # every agent of a turn holds that turn's client and no other
    assert built.open_after() == []


def test_parallel_calls_in_one_turn_use_its_one_client_of_each_kind(
    wire: cw.ClaudeWire, built: Built, tools_recorded
) -> None:
    """The Analyst (async client) and two Explorer calls (sync client, worker threads) at once, in one reply."""
    wire.scripts["Librarian"] = [
        cw.message(
            cw.tool_use_block("toolu_1", "Analyst", {"request": "gentle"}),
            cw.tool_use_block("toolu_2", "Explorer", {"request": "new cozy fantasy"}),
            cw.tool_use_block("toolu_3", "Explorer", {"request": "new quiet mysteries"}),
            usage=cw.usage(1, 1),
        ),
        cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1)),
    ]
    wire.scripts["Analyst"] = [
        cw.message(cw.tool_use_block("toolu_A1", "set_model_response", TARGETS), usage=cw.usage(1, 1))
    ]
    wire.scripts[cw.HELPER_EXPLORER] = [_search_reply(), _search_reply()]

    assert asyncio.run(_turn(_backend(wire.handle))) == REPLY

    assert len(built.adk) == len(built.helper) == 1
    results = {r["tool_use_id"]: r for r in wire.bodies("Librarian")[1]["messages"][2]["content"]}
    assert json.loads(results["toolu_2"]["content"]) == json.loads(results["toolu_3"]["content"]) == FOUND
    assert len(wire.bodies(cw.HELPER_EXPLORER)) == 2
    assert built.open_after() == []


# --- 3. Failures: the kind, whether a tool had run, and nothing behind them ----------------------------------------


def _chain(error: BaseException) -> list[BaseException]:
    seen: list[BaseException] = []
    todo = [error]
    while todo:
        found = todo.pop()
        if found is None or any(found is s for s in seen):
            continue
        seen.append(found)
        todo += [found.__cause__, found.__context__]
    return seen


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (cw.error(401, "authentication_error", "invalid x-api-key"), "key_invalid"),
        (
            cw.error(400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API."),
            "no_credit",
        ),
        (cw.error(529, "overloaded_error", "Overloaded"), "provider_busy"),
    ],
)
def test_a_failed_first_call_is_a_backend_error_of_its_kind_before_any_tool(
    wire: cw.ClaudeWire, built: Built, answer, kind
) -> None:
    wire.scripts["Librarian"] = [answer, answer]

    with pytest.raises(ChatBackendError) as caught:
        asyncio.run(_turn(_backend(wire.handle)))

    error = caught.value
    assert (error.kind, error.tools_ran) == (kind, False)
    assert error.__cause__ is None and error.__context__ is None  # links to nothing, not even our own client error
    assert answer.body["error"]["message"] not in str(error) + repr(error)
    rendered = "".join(traceback.TracebackException.from_exception(error, capture_locals=True).format())
    assert cw.FAKE_KEY not in rendered


def test_a_call_that_fails_after_a_tool_ran_says_so(wire: cw.ClaudeWire, built: Built) -> None:
    """The Librarian called the Analyst, whose own call failed: a retry elsewhere could repeat what tools did."""
    wire.scripts["Librarian"] = [
        cw.message(cw.tool_use_block("toolu_L1", "Analyst", {"request": "gentle"}), usage=cw.usage(1, 1))
    ]
    wire.scripts["Analyst"] = [cw.error(403, "permission_error", "no")]

    with pytest.raises(ChatBackendError) as caught:
        asyncio.run(_turn(_backend(wire.handle)))

    assert (caught.value.kind, caught.value.tools_ran) == ("key_no_permission", True)
    assert not [e for e in _chain(caught.value) if isinstance(e, anthropic.APIError | httpx2.HTTPError)]


def test_a_failed_explorer_search_is_a_result_the_librarian_carries_on_from(
    wire: cw.ClaudeWire, built: Built, monkeypatch
) -> None:
    """The helper never raises: a refused search is the Explorer's 'no usable answer', and the turn goes on."""
    rows = capture_usage(monkeypatch)
    wire.scripts["Librarian"] = [
        cw.message(cw.tool_use_block("toolu_L1", "Explorer", {"request": "new cozy"}), usage=cw.usage(1, 1)),
        cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1)),
    ]
    wire.scripts[cw.HELPER_EXPLORER] = [cw.error(400, "invalid_request_error", "web search is not enabled")]

    assert asyncio.run(_turn(_backend(wire.handle))) == REPLY

    result = wire.bodies("Librarian")[1]["messages"][2]["content"][0]
    assert json.loads(result["content"]) == {"books": [], "problem": "The web search gave no usable answer (failed)."}
    assert [r.vendor for r in rows] == ["anthropic", "anthropic"]  # the refused helper call was not billed


# --- 4. The key, searched for in everything a whole turn leaves ----------------------------------------------------


def test_no_key_in_anything_a_whole_turn_produces(
    wire: cw.ClaudeWire, built: Built, tools_recorded, monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "SPAN_ONLY")
    _patch_adk_tracer(monkeypatch, provider.get_tracer("google.adk"))
    rows = capture_usage(monkeypatch)
    for name in ("", "anthropic", "httpx2", "google_adk", "google", "agentic_librarian"):
        caplog.set_level(logging.DEBUG, logger=name)
    backend = _backend(wire.handle)
    outputs = [repr(backend)]

    _script_whole_turn(wire)
    outputs.append(asyncio.run(_turn(backend)))
    for answer in (
        cw.error(401, "authentication_error", "invalid x-api-key"),
        cw.error(400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API."),
        cw.error(529, "overloaded_error", "Overloaded"),
    ):
        wire.scripts["Librarian"] = [answer, answer]
        with pytest.raises(ChatBackendError) as caught:
            asyncio.run(_turn(backend))
        logging.getLogger("agentic_librarian.chat.stream").warning("chat turn failed", exc_info=caught.value)
        outputs += [
            str(caught.value),
            repr(caught.value),
            "".join(traceback.TracebackException.from_exception(caught.value, capture_locals=True).format()),
        ]

    outputs.append(caplog.text + "\n".join(str(record.args) for record in caplog.records))
    outputs.append("\n".join(repr(vars(row)) for row in rows))
    spans = exporter.get_finished_spans()
    outputs.append(_span_text(spans))
    outputs += [repr(runner) for _, runner in built.runners]

    for text in outputs:
        assert cw.FAKE_KEY not in text and "OFFLINE-PROOF-NOT-A-KEY" not in text
    # The captures are real: DEBUG lines from the SDK, ADK's spans, a row for every call, the helper's request too.
    assert "Sending HTTP Request" in caplog.text
    assert any(s.instrumentation_scope.name == "google.adk" for s in spans)
    assert len(rows) == 6
    assert any(
        s.agent == cw.HELPER_EXPLORER and s.headers["authorization"] == f"Bearer {cw.FAKE_KEY}" for s in wire.sent
    )
    assert "Claude response:" not in caplog.text and SECRET not in caplog.text


# --- 5. What the backend refuses, and what selects it ---------------------------------------------------------------


def test_the_backend_serves_only_the_claude_route(built: Built) -> None:
    request = TurnRequest(
        user_id=str(USER), session_id=CONVERSATION.hex, history=[], on_event=None, route=GEMINI_APP_ROUTE
    )

    with pytest.raises(ValueError, match="cannot serve route"):
        asyncio.run(_backend(lambda r: None).open(request))
    assert built.adk == []


def test_a_model_that_is_not_claudes_is_refused_before_anything_is_built(built: Built, monkeypatch) -> None:
    monkeypatch.setenv("CRITIC_MODEL", "gemini-3.1-flash-lite")  # never sent to Claude, nor replaced by a default

    with pytest.raises(ValueError, match="critic"):
        asyncio.run(_backend(lambda r: None).open(_request()))
    assert built.adk == []


def test_without_a_key_the_route_is_refused(built: Built) -> None:
    with pytest.raises(ValueError, match=claude_chat.KEY_SETTING):
        asyncio.run(ClaudeChatBackend().open(_request()))
    assert built.adk == []


def test_the_key_comes_from_server_configuration(wire: cw.ClaudeWire, built: Built, monkeypatch) -> None:
    monkeypatch.setenv(claude_chat.KEY_SETTING, cw.FAKE_KEY)
    wire.scripts["Librarian"] = [cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1))]
    backend = ClaudeChatBackend(http_clients=_backend(wire.handle)._http_clients)

    assert asyncio.run(_turn(backend)) == REPLY
    assert wire.sent[0].headers["authorization"] == f"Bearer {cw.FAKE_KEY}"


def test_the_ideas_search_opens_on_this_route_now_that_its_helpers_ask_claude(built: Built, monkeypatch) -> None:
    """Turned round (GH #190): the search's helpers reach the turn's Claude client (test_claude_new_cycle)."""
    monkeypatch.setenv("CHAT_IDEAS", "on")
    monkeypatch.setenv("CHAT_CYCLE_CRITIC", "on")

    conversation = asyncio.run(_backend(lambda r: None).open(_request()))

    assert isinstance(conversation, claude_chat.ClaudeConversation) and built.adk == []  # nothing built before asend


def test_the_web_app_reaches_the_claude_backend_only_through_its_allow_list_routing() -> None:
    """GH #190 slice 7. The registry names `claude`, but the API opens a turn on the route its routing chose
    (`chat.routing.web_route`, which makes Claude's only for an allow-listed account) and nothing else: a Claude route
    is built in the routing and the backend alone, `plan_turn`'s default is Gemini's, and the eval's switch is still
    read in the eval package alone, which no file of the API imports."""
    import re

    assert chat_backend.chat_backend_names() == ("gemini", "claude")
    readers = sorted(
        str(path.relative_to(SRC)).replace("\\", "/")
        for path in SRC.rglob("*.py")
        if "PROVIDER_SETTING" in path.read_text(encoding="utf-8")
        or '"CHAT_PROVIDER"' in path.read_text(encoding="utf-8")
    )
    # The eval package alone: its settings list, its configuration (the estimate's provider check) and its runner.
    assert readers == ["evals/config.py", "evals/constants.py", "evals/runner.py"]
    api_sources = "\n".join(path.read_text(encoding="utf-8") for path in (SRC / "api").rglob("*.py"))
    assert "agentic_librarian.evals" not in api_sources and "claude_chat" not in api_sources
    assert "CLAUDE_APP_ROUTE" not in api_sources
    builders = sorted(
        str(path.relative_to(SRC)).replace("\\", "/")
        for path in SRC.rglob("*.py")
        if re.search(r"(?<![A-Za-z_])Route\(", path.read_text(encoding="utf-8"))
    )
    assert builders == ["agents/claude_chat.py", "chat/backend.py", "chat/routing.py"]
    claude_route_users = sorted(
        str(path.relative_to(SRC)).replace("\\", "/")
        for path in SRC.rglob("*.py")
        if "CLAUDE_APP_ROUTE" in path.read_text(encoding="utf-8")
    )
    assert claude_route_users == ["agents/claude_chat.py", "evals/runner.py"]
    turn_source = (SRC / "chat" / "turn.py").read_text(encoding="utf-8")
    assert "route: Route = GEMINI_APP_ROUTE" in turn_source and "claude" not in turn_source.lower()
    main_source = (SRC / "api" / "main.py").read_text(encoding="utf-8")
    assert main_source.count("routing.web_route(user.id)") == 1 and "route=choice.route" in main_source


@pytest.mark.parametrize(("value", "claude"), [("", False), ("gemini", False), ("claude", True), (" Claude ", True)])
def test_the_eval_switch(monkeypatch, value: str, claude: bool) -> None:
    from agentic_librarian.evals import runner

    monkeypatch.setenv(runner.PROVIDER_SETTING, value)

    assert runner.claude_selected() is claude


def test_a_mistyped_provider_is_refused_by_the_eval(monkeypatch) -> None:
    from agentic_librarian.evals import runner

    monkeypatch.setenv(runner.PROVIDER_SETTING, "claud")

    from agentic_librarian.evals.errors import EvalInputError

    with pytest.raises(EvalInputError, match="claud"):
        runner.claude_selected()


def test_the_default_mesh_is_still_built_on_gemini_with_adks_explorer(monkeypatch) -> None:
    for name in cw.MODEL_SETTINGS:
        monkeypatch.delenv(name)

    mesh = services.create_agent_mesh()

    assert type(mesh["explorer"]).__name__ == "ExplorerAgent"
    assert {type(a.model).__name__ for a in mesh.values()} == {"Gemini"}


# --- 6. The review of #425 ---------------------------------------------------------------------------------------


def test_every_row_carries_the_key_source_it_was_built_with(wire: cw.ClaudeWire, tools_recorded, monkeypatch) -> None:
    """A reader's key (#192) will rest on this: the ADK plugin and the Explorer's meter both write the key source."""
    from google.adk.sessions import InMemorySessionService

    from agentic_librarian.agents import metering, runtime, services
    from agentic_librarian.core.user_context import as_user as user

    rows = capture_usage(monkeypatch)
    cw.seat_claude(monkeypatch, _pinned_on(wire))
    wire.scripts["Librarian"] = [
        cw.message(cw.tool_use_block("toolu_1", "Analyst", {"request": "gentle"}), usage=cw.usage(1, 1)),
        cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1)),
    ]
    wire.scripts["Analyst"] = [
        cw.message(cw.tool_use_block("toolu_A1", "set_model_response", TARGETS), usage=cw.usage(1, 1))
    ]
    runner = metering.metered_runner(
        services.create_agent_mesh()["librarian"],
        runtime.APP_NAME,
        InMemorySessionService(),
        vendor="anthropic",
        key_source="reader",
    )

    async def turn() -> str:
        with user(USER):
            conversation = await runtime.astart_conversation(user_id=str(USER), runner=runner)
            return await conversation.asend("hello")

    assert asyncio.run(turn()) == REPLY
    with user(USER):
        claude_chat._meter("reader")("claude-haiku-5-5", claude_helper.ClaudeUsage(input_tokens=5, output_tokens=1))

    assert len(rows) == 4  # the Librarian twice, the Analyst, the Explorer's meter
    assert {(r.vendor, r.key_source) for r in rows} == {("anthropic", "reader")}


def _pinned_on(wire: cw.ClaudeWire):
    return asyncio.run(claude_client.make_async_client(cw.FAKE_KEY, http_client=_http_pair(wire.handle)[0]))


def test_the_web_app_loads_nothing_of_the_claude_route_in_a_fresh_process() -> None:
    """The measurement, not the source text: the API imported in a fresh process, with the eval's switch set and no
    allow-list, holds no eval module, no Claude module of ours and no Anthropic SDK. (With a list and a key the
    start-up warm-up loads the route: `test_api_chat_claude_route.py` measures both.)"""
    import os
    import subprocess
    import sys

    code = "; ".join(
        [
            "import os, sys",
            "[os.environ.pop(n) for n in list(os.environ) if n.upper().startswith(('CLAUDE_', 'ANTHROPIC'))]",
            "os.environ['CHAT_PROVIDER'] = 'claude'",
            "import agentic_librarian.api.main",
            "print(sorted(m for m in sys.modules if m.startswith(('agentic_librarian.evals', 'anthropic',"
            " 'agentic_librarian.agents.claude'))))",
        ]
    )
    # This checkout's code, whichever one the interpreter's own path points at.
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(SRC.parent), os.environ.get("PYTHONPATH", "")])}
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=300, check=False, env=env
    )

    assert done.returncode == 0, done.stderr[-3000:]
    assert done.stdout.strip().splitlines()[-1] == "[]"


def test_the_claude_eval_runner_gets_the_after_model_clock_too(monkeypatch) -> None:
    """Codex on PR #425: the Claude route's runner is instrumented as the Gemini one is."""
    from agentic_librarian.evals import runner as eval_runner

    made: list[dict] = []

    class Capturing:
        def __init__(self, **kwargs) -> None:
            made.append(kwargs)

        async def open(self, request):
            return request

    monkeypatch.setattr(claude_chat, "ClaudeChatBackend", Capturing)
    monkeypatch.setenv(eval_runner.PROVIDER_SETTING, "claude")
    from agentic_librarian.agents import style_tags as tags

    monkeypatch.setattr(tags, "load_strict", lambda: None)

    asyncio.run(eval_runner.open_eval_conversation(_request()))

    assert made == [{"on_runner": eval_runner.instrument}]


def test_the_claude_explorer_is_a_tool_the_eval_knows_by_name(wire: cw.ClaudeWire, built: Built) -> None:
    """The eval's scorers key on tool names (`evals.cases.KNOWN_TOOL_NAMES`): the Claude Explorer's tool is named as
    ADK's Explorer agent is, and the mesh holds it as given."""
    from agentic_librarian.evals.cases import KNOWN_TOOL_NAMES

    wire.scripts["Librarian"] = [cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1))]
    asyncio.run(_turn(_backend(wire.handle)))

    (_, runner) = built.runners[0]
    names = [getattr(tool, "name", None) for tool in runner.agent.tools]
    assert "Explorer" in names and "Explorer" in KNOWN_TOOL_NAMES
    explorer = next(tool for tool in runner.agent.tools if getattr(tool, "name", None) == "Explorer")
    assert type(explorer).__name__ == "FunctionTool"


@pytest.mark.parametrize(("vendor", "counts_passed"), [("gemini", False), ("anthropic", True)])
def test_only_a_claude_runner_hands_cache_counts_to_the_usage_row(
    monkeypatch, vendor: str, counts_passed: bool
) -> None:
    """The review of #427: a Gemini row must pass no cache arguments (Gemini reports cached tokens too)."""
    from google.adk.models.llm_response import LlmResponse
    from google.genai import types as genai_types

    from agentic_librarian.agents import metering

    seen: list[dict] = []
    monkeypatch.setattr(metering, "record_llm_call", lambda **kwargs: seen.append(kwargs))
    usage = genai_types.GenerateContentResponseUsageMetadata(
        prompt_token_count=100, candidates_token_count=5, cached_content_token_count=60
    )
    response = LlmResponse(usage_metadata=usage, model_version="m-1")

    class Context:
        _invocation_context = None

    asyncio.run(
        metering.UsageMeteringPlugin(vendor=vendor).after_model_callback(
            callback_context=Context(), llm_response=response
        )
    )

    (kwargs,) = seen
    assert ("cache_read_input_tokens" in kwargs) is counts_passed
    assert ("cache_creation_input_tokens" in kwargs) is counts_passed
    if counts_passed:
        assert kwargs["cache_read_input_tokens"] == 60
