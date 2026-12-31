"""The Claude backend's harness for the conformance suite (GH #190 slice 7, S2): the web route's backend on a fake API.

The backend is the one the web chat's registry opens (`ClaudeWebChatBackend`), on the route an allow-listed account
gets (the economy preset: Claude Haiku 5.5 for every role), with the key from its setting. Its two pinned clients get
their HTTP clients from the SDK's own factories, which this harness points at a fake Claude API: an async handler for
ADK's client (so a step can wait without blocking the event loop) and a sync one for the Explorer's helper. Everything
above the socket is real: ADK's `AnthropicLlm`, the SDK, the guarded client, the helper, the metering.

The neutral script steps become Claude responses: `Reply` text (the Analyst's JSON answer through ADK's
`set_model_response` tool, as the route asks for it; the Explorer's list of books as the helper's `{"books": ...}`),
`CallTools` tool-use blocks, `Fail` an API error whose message carries the canary key, `BLOCK` a call that never
answers, `FOREVER` a model that never stops calling a tool.
"""

from __future__ import annotations

import asyncio
import functools
import itertools
import json
import os
import threading
from typing import Any

import httpx2
import pytest

from agentic_librarian.agents import claude_chat, claude_client, claude_helper, genre_list, services, style_tags
from agentic_librarian.agents.tool_registry import ToolDeclaration
from agentic_librarian.chat.backend import ChatBackend, ChatBackendError, Route, get_chat_backend
from agentic_librarian.core import claude_models
from test.unit import adk_scripted
from test.unit import claude_wire as cw
from test.unit.adk_scripted import capture_transcript, capture_usage, record_tool
from test.unit.adk_tools import adk_declaration
from test.unit.chat_conformance import BLOCK, FOREVER, CallTools, Fail, Received, Reply, ToolSeen
from test.unit.test_adk_mesh_declarations import _MESH_SWITCHES, _MODEL_SETTINGS, _SETTING_PREFIXES

# Recognisable and plainly not a key: item 11 searches every output of a failed turn for it.
CANARY_KEY = "sk-ant-api03-CONFORMANCE-CANARY-NOT-A-KEY-9b2e"
MODEL = claude_models.PRESETS["economy"]["librarian"]
_RECORDED_TOOLS: dict[str, object] = {
    "recall_pitches": [{"title": "The Quiet Orchard", "status": "pitched"}],
    "get_to_read_list": [],
    "check_reading_history": {"read": False},
}
_FOREVER_LENGTH = 60
_RENDEZVOUS_SECONDS = 10
_EXPLORER = "Explorer"


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _block_text(block: dict) -> str:
    """A Messages API content block as one string, in the Gemini harness's words (`adk_scripted._part_text`)."""
    kind = block.get("type")
    if kind == "text":
        return block["text"]
    if kind == "tool_use":
        return f"function_call {block['name']} {_json(block.get('input'))}"
    if kind == "tool_result":
        content = block.get("content")
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        return f"function_response {content}"
    return f"<block {kind}>"


def _contents(body: dict) -> list[tuple[str, list[str]]]:
    out = []
    for message in body.get("messages") or []:
        content = message["content"]
        parts = [content] if isinstance(content, str) else [_block_text(b) for b in content]
        out.append((message["role"], parts))
    return out


class ClaudeHarness:
    """The web route's Claude backend with the Claude API replaced by scripts."""

    name = "claude"
    vendor = "anthropic"
    assistant_role = "assistant"
    handed_a_credential = True
    route = Route("claude", "app", models=tuple(claude_models.PRESETS["economy"].items()))

    def __init__(self) -> None:
        self.rows: list = []
        self.stored: list[tuple] = []
        self._recorded: dict[str, list[adk_scripted.ToolSeen]] = {}
        self._monkeypatch: pytest.MonkeyPatch | None = None
        self._rendezvous: threading.Barrier | None = None
        self._scripts: dict[str, list[Any]] = {}
        self._received: list[Received] = []
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Script the API, capture usage and stored messages, record three tools, set the key.

        Args:
            monkeypatch: The test's monkeypatch.
        """
        import anthropic

        self._monkeypatch = monkeypatch
        for name in list(os.environ):
            if (
                name.startswith(_SETTING_PREFIXES)
                or name in _MODEL_SETTINGS
                or name in _MESH_SWITCHES
                or name.upper().startswith(("ANTHROPIC", "CLAUDE_"))
            ):
                monkeypatch.delenv(name)
        monkeypatch.setenv(claude_models.KEY_SETTING, CANARY_KEY)
        monkeypatch.setattr(claude_client, "_PAUSE_SECONDS", 0.0)
        monkeypatch.setattr(claude_helper, "_PAUSE_SECONDS", 0.0)
        monkeypatch.setattr(claude_helper, "log_grounded_search", lambda **kwargs: None)

        async def warmed() -> None:
            return None

        monkeypatch.setattr(style_tags, "awarm", warmed)
        monkeypatch.setattr(genre_list, "awarm", warmed)
        async_transport = httpx2.MockTransport(self._handle_async)
        sync_transport = httpx2.MockTransport(self._handle_sync)
        monkeypatch.setattr(
            anthropic,
            "DefaultAsyncHttpxClient",
            lambda **_kw: httpx2.AsyncClient(transport=async_transport, trust_env=False),
        )
        monkeypatch.setattr(
            anthropic, "DefaultHttpxClient", lambda **_kw: httpx2.Client(transport=sync_transport, trust_env=False)
        )
        self.rows = capture_usage(monkeypatch)
        self.stored = capture_transcript(monkeypatch, [])
        for tool, returns in _RECORDED_TOOLS.items():
            self._recorded[tool] = record_tool(monkeypatch, tool, returns)
            monkeypatch.setattr(services, tool, self._waiting(getattr(services, tool)))

    # --- the fake API -------------------------------------------------------------------------------------------

    def _take(self, request: httpx2.Request) -> tuple[str, Any]:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        agent = cw.agent_of(body)
        agent = _EXPLORER if agent == cw.HELPER_EXPLORER else agent
        with self._lock:
            self._received.append(Received(agent, cw.system_text(body), _contents(body)))
            script = self._scripts.get(agent)
            step = script.pop(0) if script else None
        return agent, (step, body)

    async def _handle_async(self, request: httpx2.Request) -> httpx2.Response:
        agent, (step, body) = self._take(request)
        if step is BLOCK:
            await asyncio.Event().wait()
        return self._answer(agent, step, body)

    def _handle_sync(self, request: httpx2.Request) -> httpx2.Response:
        agent, (step, body) = self._take(request)
        return self._answer(agent, step, body)

    def _answer(self, agent: str, step: Any, body: dict) -> httpx2.Response:
        if step is None:
            return httpx2.Response(500, json={"type": "error", "error": {"type": "api_error", "message": "unscripted"}})
        if isinstance(step, Fail):
            # An error whose message quotes the key, as a 401's can: item 11 shows it reaches nothing.
            return httpx2.Response(
                401,
                json={"type": "error", "error": {"type": "authentication_error", "message": f"bad key {CANARY_KEY}"}},
            )
        if isinstance(step, CallTools):
            blocks = [cw.tool_use_block(f"toolu_{next(self._ids)}", name, args) for name, args in step.calls]
            usage = cw.usage(step.input_tokens, step.output_tokens)
        elif isinstance(step, Reply):
            blocks = [self._reply_block(agent, step.text)]
            usage = cw.usage(step.input_tokens, step.output_tokens)
        else:
            raise TypeError(f"not a script step: {step!r}")
        served = {
            "id": f"msg_conformance_{next(self._ids):03d}",
            "type": "message",
            "role": "assistant",
            "model": body.get("model"),
            "stop_sequence": None,
            **cw.message(*blocks, usage=usage),
        }
        return httpx2.Response(200, json=served)

    def _reply_block(self, agent: str, text: str) -> dict:
        if agent == "Analyst":
            try:
                answer = json.loads(text)
            except ValueError:
                answer = None
            if isinstance(answer, dict):  # the route asks the Analyst for its answer through this tool (ADR-139)
                return cw.tool_use_block(f"toolu_{next(self._ids)}", "set_model_response", answer)
        if agent == _EXPLORER:
            try:
                answer = json.loads(text)
            except ValueError:
                answer = None
            if isinstance(answer, list):  # the helper's answer format (`schemas.Discoveries`)
                return cw.text_block(json.dumps({"books": answer}))
        return cw.text_block(text)

    # --- the harness protocol -------------------------------------------------------------------------------------

    @property
    def tool_seen(self) -> dict[str, list[ToolSeen]]:
        """What each recorded tool saw, translated from the ADK-side recorder's type."""
        return {
            name: [ToolSeen(s.user_id, s.conversation_id, s.turn_id, s.off_loop) for s in seen]
            for name, seen in self._recorded.items()
        }

    def _waiting(self, recorder: Any) -> Any:
        @functools.wraps(recorder)
        def wait_then_record(*args: object, **kwargs: object) -> object:
            barrier = self._rendezvous
            if barrier is not None:
                barrier.wait()
            return recorder(*args, **kwargs)

        return wait_then_record

    def model_for(self, agent: str) -> str:
        """Every role on the economy preset: the model a call is metered under is the one asked for."""
        return MODEL

    def backend(self) -> ChatBackend:
        """A fresh Claude backend, from the registry as the web chat gets it."""
        return get_chat_backend(self.name)

    def script(self, agent: str, steps: list) -> None:
        """Keep the agent's steps; each is turned into a Claude response when its request arrives."""
        expanded: list[Any] = []
        for step in steps:
            if isinstance(step, FOREVER):
                expanded.extend(CallTools((step.call,), 100 + i, 10) for i in range(_FOREVER_LENGTH))
            else:
                expanded.append(step)
        self._scripts[agent] = expanded

    def received(self) -> list[Received]:
        """Every request so far, as the model saw it, in order."""
        with self._lock:
            return list(self._received)

    def declared_tools(self, agent: str) -> list[ToolDeclaration]:
        """What the route declares for the agent's tools, from the mesh it builds for a turn; the Explorer's helper
        call declares only web search, which is no function tool."""
        if agent == _EXPLORER:
            return []

        async def mesh() -> list[ToolDeclaration]:
            transport = httpx2.MockTransport(self._handle_async)
            adk = await claude_client.make_async_client(
                CANARY_KEY, http_client=httpx2.AsyncClient(transport=transport, trust_env=False)
            )
            helper = claude_helper.make_client(
                CANARY_KEY,
                http_client=httpx2.Client(transport=httpx2.MockTransport(self._handle_sync), trust_env=False),
            )
            try:
                clients = claude_chat.TurnClients(adk=adk, helper=helper)
                runner = claude_chat.build_runner(clients, chosen=dict(self.route.models), key_source="app")
                librarian = runner.agent
                if agent == "Librarian":
                    tools = librarian.tools
                else:
                    tools = next(t.agent.tools for t in librarian.tools if getattr(t, "name", None) == agent)
                return [adk_declaration(tool) for tool in tools]
            finally:
                helper.close()
                await adk.close()

        return asyncio.run(mesh())

    def classify(self, error: BaseException) -> str | None:
        """The web route's typed error carries its kind."""
        return error.kind if isinstance(error, ChatBackendError) else None

    def set_call_ceiling(self, n: int) -> None:
        """The web route's model-call ceiling per ADK invocation."""
        assert self._monkeypatch is not None, "install the harness first"
        self._monkeypatch.setattr(claude_chat.ClaudeWebChatBackend, "limits", claude_chat.WebLimits(max_llm_calls=n))

    def rendezvous_tool_calls(self, parties: int) -> None:
        """Every recorded tool call blocks its worker thread until `parties` are blocked."""
        self._rendezvous = threading.Barrier(parties, timeout=_RENDEZVOUS_SECONDS)
