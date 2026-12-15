"""Every model call of a turn gets exactly one usage row (GH #193).

The chat Librarian holds the Analyst, Explorer and Critic as AgentTools, and an AgentTool runs
its agent in a nested Runner whose events never reach the outer event stream. So metering from
the outer stream missed every sub-agent call. These tests drive REAL ADK runners (the
production builders, with scripted models in place of Gemini) and assert the exact rows written
to the usage table, on both entry points: the chat mesh and the one-shot pipeline."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from google.adk.models.google_llm import Gemini
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from agentic_librarian.agents import pipeline as pipeline_mod
from agentic_librarian.agents import runtime, services
from agentic_librarian.core import usage as usage_mod
from agentic_librarian.core.user_context import as_user

USER = UUID("00000000-0000-4000-8000-0000000000aa")
CHAT_MODEL = "gemini-3.1-flash-lite"
GROUNDING_MODEL = "gemini-3.5-flash-lite"


class _CapturingSession:
    def __init__(self, sink: list) -> None:
        self._sink = sink

    def __enter__(self) -> _CapturingSession:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def add(self, obj: object) -> None:
        self._sink.append(obj)

    def flush(self) -> None:
        pass


class _CapturingManager:
    """Stands in for the usage table: record_llm_call runs for real and its rows land here."""

    def __init__(self) -> None:
        self.rows: list = []

    def get_session(self) -> _CapturingSession:
        return _CapturingSession(self.rows)


def _usage(prompt: int, candidates: int, thoughts: int = 0, tool_use: int = 0):
    return types.GenerateContentResponseUsageMetadata(
        prompt_token_count=prompt,
        candidates_token_count=candidates,
        thoughts_token_count=thoughts,
        tool_use_prompt_token_count=tool_use,
    )


def _text(text: str, usage, model_version: str) -> LlmResponse:
    return LlmResponse(
        content=types.Content(role="model", parts=[types.Part(text=text)]),
        usage_metadata=usage,
        model_version=model_version,
    )


def _call(tool: str, args: dict, usage, model_version: str) -> LlmResponse:
    return LlmResponse(
        content=types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(name=tool, args=args))]),
        usage_metadata=usage,
        model_version=model_version,
    )


class _ScriptedGemini(Gemini):
    """A Gemini model whose answers come from a per-agent script instead of the API. The agent
    is read from the request's ``adk_agent_name`` label, which ADK sets on every model call."""

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        agent = llm_request.config.labels["adk_agent_name"]
        yield _SCRIPTS[agent].pop(0)


_SCRIPTS: dict[str, list[LlmResponse]] = {}


@pytest.fixture
def scripted(monkeypatch):
    """Every mesh/pipeline agent gets a scripted model; returns the script dict to fill."""
    monkeypatch.setenv("GOOGLE_API_KEY", "test-adk-key")
    monkeypatch.setattr(services, "_gemini", lambda name: _ScriptedGemini(model=name))
    _SCRIPTS.clear()
    yield _SCRIPTS
    leftovers = {agent: len(s) for agent, s in _SCRIPTS.items() if s}
    _SCRIPTS.clear()
    assert not leftovers, f"scripted model answers never requested: {leftovers}"


@pytest.fixture
def usage_rows(monkeypatch) -> list:
    manager = _CapturingManager()
    monkeypatch.setattr(usage_mod, "db_manager", manager)
    return manager.rows


@pytest.fixture
def search_log(monkeypatch) -> list:
    lines: list[dict] = []
    monkeypatch.setattr(services, "log_grounded_search", lambda **kw: lines.append(kw))
    return lines


def _row_tuples(rows: list) -> list[tuple]:
    return sorted(
        (r.vendor, r.model, r.input_tokens, r.output_tokens, r.user_id, r.conversation_id, r.key_source) for r in rows
    )


def test_chat_mesh_meters_every_subagent_call_exactly_once(scripted, usage_rows, search_log):
    """One chat turn: the Librarian calls the Analyst, the Critic and the Explorer (each an
    AgentTool, so each runs in a nested Runner), then answers. Seven model calls -> seven rows,
    each with its own model and token counts, the turn's user and conversation id."""
    scripted["Librarian"] = [
        _call("Analyst", {"request": "cosy mystery"}, _usage(100, 10), CHAT_MODEL),
        _call("Critic", {"request": "rank these"}, _usage(200, 20, thoughts=5), CHAT_MODEL),
        _call("Explorer", {"request": "find new ones"}, _usage(300, 30), CHAT_MODEL),
        _text("Try The Thursday Murder Club.", _usage(400, 40), CHAT_MODEL),
    ]
    scripted["Analyst"] = [
        _text('{"tropes": ["cosy mystery"], "styles": [], "session_constraints": []}', _usage(11, 1), CHAT_MODEL)
    ]
    scripted["Critic"] = [_text("1. The Thursday Murder Club", _usage(22, 2, thoughts=3), CHAT_MODEL)]
    scripted["Explorer"] = [_text("[]", _usage(33, 3, tool_use=7), GROUNDING_MODEL)]

    async def turn() -> tuple[str, UUID]:
        with as_user(USER):
            conv = await runtime.astart_conversation(user_id=str(USER), runner=runtime.build_runner())
            return await conv.asend("something cosy"), conv.conversation_id

    reply, conversation_id = asyncio.run(turn())

    assert reply == "Try The Thursday Murder Club."
    app = "app"
    assert _row_tuples(usage_rows) == sorted(
        [
            ("gemini", CHAT_MODEL, 100, 10, USER, conversation_id, app),
            ("gemini", CHAT_MODEL, 200, 25, USER, conversation_id, app),
            ("gemini", CHAT_MODEL, 300, 30, USER, conversation_id, app),
            ("gemini", CHAT_MODEL, 400, 40, USER, conversation_id, app),
            ("gemini", CHAT_MODEL, 11, 1, USER, conversation_id, app),  # Analyst (nested)
            ("gemini", CHAT_MODEL, 22, 5, USER, conversation_id, app),  # Critic (nested)
            ("gemini", GROUNDING_MODEL, 40, 3, USER, conversation_id, app),  # Explorer (nested, grounded)
        ]
    )
    # The Explorer's own after_model_callback still logs its grounded search.
    assert len(search_log) == 1
    assert search_log[0]["caller"] == "adk.explorer"


def test_one_shot_pipeline_meters_each_call_once(scripted, usage_rows, search_log, monkeypatch):
    """The pipeline's sub-agents run in ONE runner, so their events reach the stream. Moving
    metering must not count them twice: three model calls -> exactly three rows, under the
    session id as conversation id (as before)."""
    monkeypatch.setattr(pipeline_mod, "extract_candidate_ids", lambda state: [])
    monkeypatch.setattr(pipeline_mod, "enrich_and_persist_work", lambda title, author: None)
    monkeypatch.setattr(pipeline_mod, "log_suggestion", lambda **kw: "ok")
    session_uuid = uuid4()
    from agentic_librarian.agents.backends import adk as adk_mod

    monkeypatch.setattr(adk_mod, "uuid", SimpleNamespace(uuid4=lambda: session_uuid))

    scripted["Analyst"] = [_text('{"tropes": ["heist"]}', _usage(10, 1), CHAT_MODEL)]
    scripted["Explorer"] = [_text("[]", _usage(20, 2, tool_use=4), GROUNDING_MODEL)]
    scripted["Critic"] = [_text('{"recommendation": "Read Six of Crows.", "picks": []}', _usage(30, 3), CHAT_MODEL)]

    async def run() -> str:
        with as_user(USER):
            return await adk_mod.ADKBackend().arun("a heist")

    assert asyncio.run(run()) == "Read Six of Crows."
    assert _row_tuples(usage_rows) == sorted(
        [
            ("gemini", CHAT_MODEL, 10, 1, USER, session_uuid, "app"),
            ("gemini", GROUNDING_MODEL, 24, 2, USER, session_uuid, "app"),
            ("gemini", CHAT_MODEL, 30, 3, USER, session_uuid, "app"),
        ]
    )
    assert [line["caller"] for line in search_log] == ["adk.explorer"]


# --- the plugin on its own: what it must skip, and that it never breaks a turn ---


def _callback_context(agent_model: object = CHAT_MODEL) -> SimpleNamespace:
    from google.adk.agents import LlmAgent

    agent = LlmAgent.model_construct(name="A", model=agent_model)
    return SimpleNamespace(_invocation_context=SimpleNamespace(agent=agent))


def _after_model(response: LlmResponse, context: object | None = None) -> object:
    from agentic_librarian.agents.metering import UsageMeteringPlugin

    return UsageMeteringPlugin().after_model_callback(
        callback_context=context or _callback_context(), llm_response=response
    )


def test_plugin_skips_partial_and_usage_less_responses(usage_rows):
    """Streaming calls the callback once per chunk; only the final response is the call."""
    partial = _text("Dun", _usage(5, 1), CHAT_MODEL)
    partial.partial = True
    no_usage = LlmResponse(content=types.Content(role="model", parts=[types.Part(text="x")]))

    async def run() -> list:
        with as_user(USER):
            return [await _after_model(partial), await _after_model(no_usage)]

    assert asyncio.run(run()) == [None, None]
    assert usage_rows == []


def test_plugin_names_the_agents_model_when_the_response_names_none(usage_rows):
    """The Explorer's rows must carry the grounding model, not the chat default, or the
    grounded budgets could not see them."""
    response = _text("[]", _usage(3, 1), model_version=None)
    conversation = uuid4()

    async def run() -> None:
        from agentic_librarian.agents.metering import metering_conversation

        with as_user(USER), metering_conversation(conversation):
            assert await _after_model(response, _callback_context(Gemini(model=GROUNDING_MODEL))) is None

    asyncio.run(run())
    assert _row_tuples(usage_rows) == [("gemini", GROUNDING_MODEL, 3, 1, USER, conversation, "app")]


def test_critic_row_carries_critic_model_when_the_response_names_none(monkeypatch, usage_rows):
    """With a per-agent model, the fallback row name must be the Critic's own setting, not
    GEMINI_MODEL: the plugin reads it from the calling agent, so runtime.py needs no change."""
    monkeypatch.setenv("GEMINI_MODEL", "shared-model")
    monkeypatch.setenv("CRITIC_MODEL", "critic-model")
    critic = services.CriticAgent()
    context = SimpleNamespace(_invocation_context=SimpleNamespace(agent=critic))
    response = _text("ranked", _usage(4, 2), model_version=None)
    conversation = uuid4()

    async def run() -> None:
        from agentic_librarian.agents.metering import metering_conversation

        with as_user(USER), metering_conversation(conversation):
            assert await _after_model(response, context) is None

    asyncio.run(run())
    assert _row_tuples(usage_rows) == [("gemini", "critic-model", 4, 2, USER, conversation, "app")]


def test_plugin_writes_off_the_event_loop_and_never_raises(monkeypatch):
    """The insert is synchronous: it must run in a worker thread that still sees the user.
    A failing insert must not reach ADK, which would turn it into a failed turn."""
    import threading

    from agentic_librarian.agents import metering
    from agentic_librarian.core.user_context import get_required_user_id

    seen: list[tuple[int, UUID]] = []

    def failing_record(**kwargs: object) -> None:
        seen.append((threading.get_ident(), get_required_user_id()))
        raise RuntimeError("db down")

    monkeypatch.setattr(metering, "record_llm_call", failing_record)

    async def run() -> tuple[object, int]:
        with as_user(USER):
            return await _after_model(_text("hi", _usage(1, 1), CHAT_MODEL)), threading.get_ident()

    result, loop_thread = asyncio.run(run())
    assert result is None
    assert len(seen) == 1
    assert seen[0][0] != loop_thread
    assert seen[0][1] == USER


def test_conversation_loop_does_not_meter_events(usage_rows):
    """The plugin is the only meter. An event carrying usage that reaches the conversation
    loop must not be metered there too (the old mechanism; both together would count the
    Librarian's calls twice)."""

    class FakeEvent:
        usage_metadata = _usage(10, 4)
        model_version = CHAT_MODEL
        author = None
        content = None

        def is_final_response(self) -> bool:
            return False

    class FakeRunner:
        async def run_async(self, **kwargs):
            yield FakeEvent()

    with as_user(USER):
        convo = runtime.LibrarianConversation(FakeRunner(), "local", uuid4().hex)
        assert convo.send("hi") == "(no response)"
    assert usage_rows == []


def test_conversation_and_pipeline_set_the_metering_conversation(monkeypatch):
    """Both drivers attribute their run to a conversation: the chat conversation's id, and the
    one-shot pipeline's session id (as before the plugin)."""
    from agentic_librarian.agents import metering
    from agentic_librarian.agents.backends.adk import ADKBackend

    seen: list[UUID | None] = []

    class FakeSessionService:
        async def create_session(self, **kwargs):
            self.session_id = kwargs["session_id"]

        async def get_session(self, **kwargs):
            return SimpleNamespace(state={"recommendation": "read this"})

    class FakeRunner:
        session_service = FakeSessionService()

        async def run_async(self, **kwargs):
            seen.append(metering._current_conversation_id.get())
            return
            yield

    convo = runtime.LibrarianConversation(FakeRunner(), "local", uuid4().hex)
    convo.send("hi")
    backend = ADKBackend()
    monkeypatch.setattr(backend, "build_runner", lambda: FakeRunner())
    assert asyncio.run(backend.arun("hi")) == "read this"

    assert seen == [convo.conversation_id, UUID(FakeRunner.session_service.session_id)]
    assert metering._current_conversation_id.get() is None  # reset after each run
