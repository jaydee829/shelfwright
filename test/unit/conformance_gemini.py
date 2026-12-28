"""The Gemini backend's harness for the conformance suite: the real ADK mesh on scripted models (GH #189).

Stage 2 adds `conformance_claude.py` beside this file with a harness for the Claude backend;
the tests in `test_chat_backend_conformance.py` run on both.
"""

from __future__ import annotations

import functools
import os
import threading
from typing import Any

import pytest
from google.adk.tools.google_search_tool import GoogleSearchTool

from agentic_librarian.agents import services
from agentic_librarian.agents.tool_registry import ToolDeclaration
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, ChatBackend, get_chat_backend
from agentic_librarian.evals.runner import CALL_CEILING_ERROR
from test.unit import adk_scripted
from test.unit.adk_scripted import (
    CHAT_MODEL,
    GROUNDING_MODEL,
    calls,
    capture_transcript,
    capture_usage,
    record_tool,
    scripted,
    text,
    usage,
)
from test.unit.adk_tools import adk_declaration
from test.unit.chat_conformance import BLOCK, FOREVER, CallTools, Fail, Received, Reply, ToolSeen
from test.unit.test_adk_mesh_declarations import _MESH_SWITCHES, _MODEL_SETTINGS, _SETTING_PREFIXES

_MESH_KEYS = {"Librarian": "librarian", "Analyst": "analyst", "Critic": "critic", "Explorer": "explorer"}
_RECORDED_TOOLS: dict[str, object] = {
    "recall_pitches": [{"title": "The Quiet Orchard", "status": "pitched"}],
    "get_to_read_list": [],
    "check_reading_history": {"read": False},
}
# ADK stops a run at the ceiling long before a script of this length runs out.
_FOREVER_LENGTH = 60
_RENDEZVOUS_SECONDS = 10


class GeminiHarness:
    """The ADK mesh with every agent's model replaced by `adk_scripted.ScriptedGemini`."""

    name = "gemini"
    vendor = "gemini"
    assistant_role = "model"
    handed_a_credential = False
    route = GEMINI_APP_ROUTE

    def __init__(self) -> None:
        self.rows: list = []
        self.stored: list[tuple] = []
        self._recorded: dict[str, list[adk_scripted.ToolSeen]] = {}
        self._monkeypatch: pytest.MonkeyPatch | None = None
        self._rendezvous: threading.Barrier | None = None

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Script the models, capture usage and stored messages, record three tools.

        Args:
            monkeypatch: The test's monkeypatch.
        """
        self._monkeypatch = monkeypatch
        # The mesh at its defaults, as the declaration snapshot was taken: a developer's `.env`
        # may set any of these.
        for name in list(os.environ):
            if name.startswith(_SETTING_PREFIXES) or name in _MODEL_SETTINGS or name in _MESH_SWITCHES:
                monkeypatch.delenv(name)
        scripted(monkeypatch)
        # The Explorer's after-model callback logs its search; the logger writes to disk.
        monkeypatch.setattr(services, "log_grounded_search", lambda **kwargs: None)
        self.rows = capture_usage(monkeypatch)
        self.stored = capture_transcript(monkeypatch, [])
        for tool, returns in _RECORDED_TOOLS.items():
            self._recorded[tool] = record_tool(monkeypatch, tool, returns)
            monkeypatch.setattr(services, tool, self._waiting(getattr(services, tool)))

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
        """The model a scripted answer of this agent claims, which is the one metered."""
        return GROUNDING_MODEL if agent == "Explorer" else CHAT_MODEL

    def backend(self) -> ChatBackend:
        """A fresh Gemini backend, from the registry as the web chat gets it."""
        return get_chat_backend(self.name)

    def script(self, agent: str, steps: list) -> None:
        """Translate neutral steps into `ScriptedGemini` answers for the agent."""
        model = self.model_for(agent)
        answers: list = []
        for step in steps:
            if step is BLOCK:
                answers.append(adk_scripted.BLOCK)
            elif isinstance(step, Reply):
                answers.append(text(step.text, usage(step.input_tokens, step.output_tokens), model))
            elif isinstance(step, CallTools):
                answers.append(calls(list(step.calls), usage(step.input_tokens, step.output_tokens), model))
            elif isinstance(step, Fail):
                answers.append(step.error)
            elif isinstance(step, FOREVER):
                answers.extend(calls([step.call], usage(100 + i, 10), model) for i in range(_FOREVER_LENGTH))
            else:
                raise TypeError(f"not a script step: {step!r}")
        adk_scripted.SCRIPTS[agent] = answers

    def received(self) -> list[Received]:
        """Every scripted model call so far, in order."""
        return [Received(r.agent, r.system_instruction, r.contents) for r in adk_scripted.RECEIVED]

    def declared_tools(self, agent: str) -> list[ToolDeclaration]:
        """What ADK declares for the agent's tools, built from the live mesh; web search has none."""
        tools = services.create_agent_mesh()[_MESH_KEYS[agent]].tools
        return [adk_declaration(tool) for tool in tools if not isinstance(tool, GoogleSearchTool)]

    def classify(self, error: BaseException) -> str | None:
        """The eval's own rule: a class in the error's MRO named for ADK's call-ceiling error."""
        if any(cls.__name__ == CALL_CEILING_ERROR for cls in type(error).__mro__):
            return "call_ceiling"
        return None

    def set_call_ceiling(self, n: int) -> None:
        """ADK reads the limit from the environment when it builds the run."""
        assert self._monkeypatch is not None, "install the harness first"
        self._monkeypatch.setenv("ADK_MAX_LLM_CALLS", str(n))

    def rendezvous_tool_calls(self, parties: int) -> None:
        """Every recorded tool call blocks its worker thread until `parties` are blocked."""
        self._rendezvous = threading.Barrier(parties, timeout=_RENDEZVOUS_SECONDS)
