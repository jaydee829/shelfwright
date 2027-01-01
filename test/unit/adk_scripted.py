"""Drive the real ADK chat mesh with scripted models instead of Gemini (GH #189).

The golden tests of the Gemini turn (`test_gemini_turn_golden.py`) and the later tests of
the provider-neutral turn share these helpers, so both halves of the proof drive the mesh
the same way. The pattern is the one `test_subagent_usage_metering.py` proved: every agent's
model is a `ScriptedGemini`, which answers each call from that agent's script and keeps what
the call received. Nothing here calls a model, the network or a database.

This file is frozen once the golden tests land (the plan's "files that do not change").
"""

from __future__ import annotations

import asyncio
import functools
import json
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from uuid import UUID

import pytest
from google.adk.models.google_llm import Gemini
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from agentic_librarian.agents import services
from agentic_librarian.chat import transcript
from agentic_librarian.core import usage as usage_mod
from agentic_librarian.core.turn_context import get_turn
from agentic_librarian.core.user_context import current_user_id

CHAT_MODEL = "gemini-3.1-flash-lite"
GROUNDING_MODEL = "gemini-3.5-flash-lite"

BLOCK = object()
"""A script entry that never answers: the call awaits an event nobody sets (for cancellation
and concurrency tests)."""


@dataclass(frozen=True)
class Received:
    """One model call as the model saw it.

    `contents` renders each part as a string (see `_part_text`), leaving out the ids ADK
    generates per call, so two runs of the same turn compare equal.
    """

    agent: str
    system_instruction: str
    contents: list[tuple[str, list[str]]]


@dataclass(frozen=True)
class ToolSeen:
    """The context one tool call ran in: whose turn, and whether it ran off the event loop."""

    user_id: UUID | None
    conversation_id: UUID | None
    turn_id: UUID | None
    off_loop: bool


SCRIPTS: dict[str, list] = {}
RECEIVED: list[Received] = []


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _part_text(part: types.Part) -> str:
    """A part as one string: text as is, a function call or response by name and payload.

    The call id is left out on purpose: ADK makes a fresh one per call.
    """
    if part.function_call is not None:
        return f"function_call {part.function_call.name} {_json(part.function_call.args)}"
    if part.function_response is not None:
        return f"function_response {part.function_response.name} {_json(part.function_response.response)}"
    if part.text is not None:
        return part.text
    kinds = sorted(k for k, v in part.model_dump(exclude_none=True).items() if v not in (None, "", [], {}))
    return f"<part {','.join(kinds)}>"


def _instruction_text(instruction: object) -> str:
    """The request's system instruction as text; ADK may hand it over as a str or a Content."""
    if instruction is None:
        return ""
    if isinstance(instruction, str):
        return instruction
    if isinstance(instruction, types.Content):
        return "".join(p.text or "" for p in instruction.parts or [])
    if isinstance(instruction, types.Part):
        return instruction.text or ""
    if isinstance(instruction, list):
        return "".join(_instruction_text(i) for i in instruction)
    return str(instruction)


class ScriptedGemini(Gemini):
    """A Gemini model whose answers come from `SCRIPTS[agent]` instead of the API.

    The agent is read from the request's `adk_agent_name` label, which ADK sets on every
    model call. A script entry is an `LlmResponse` (yielded), an `Exception` instance
    (raised) or `BLOCK` (never answers).
    """

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        """Record the request, then answer from the calling agent's script.

        Args:
            llm_request: The request ADK built for this call.
            stream: Ignored: the mesh runs in ADK's non-streaming mode.

        Yields:
            The scripted response.
        """
        agent = llm_request.config.labels["adk_agent_name"]
        RECEIVED.append(
            Received(
                agent=agent,
                system_instruction=_instruction_text(llm_request.config.system_instruction),
                contents=[(c.role, [_part_text(p) for p in c.parts or []]) for c in llm_request.contents],
            )
        )
        script = SCRIPTS.get(agent)
        if not script:
            raise AssertionError(f"no scripted answer left for {agent}")
        entry = script.pop(0)
        if entry is BLOCK:
            await asyncio.Event().wait()
        if isinstance(entry, BaseException):
            raise entry
        yield entry


def scripted(monkeypatch: pytest.MonkeyPatch) -> dict[str, list]:
    """Give every mesh agent a scripted model.

    Args:
        monkeypatch: The test's monkeypatch.

    Returns:
        `SCRIPTS`, emptied, for the test to fill per agent name.
    """
    monkeypatch.setenv("GOOGLE_API_KEY", "test-adk-key")
    monkeypatch.setattr(services, "_gemini", lambda name: ScriptedGemini(model=name))
    SCRIPTS.clear()
    RECEIVED.clear()
    return SCRIPTS


def usage(
    prompt: int, candidates: int, thoughts: int = 0, tool_use: int = 0
) -> types.GenerateContentResponseUsageMetadata:
    """Token counts for one scripted response.

    Args:
        prompt: Prompt tokens.
        candidates: Answer tokens.
        thoughts: Thinking tokens (billed as output).
        tool_use: Search-result tokens a grounded call reads back (billed as input).

    Returns:
        The usage metadata.
    """
    return types.GenerateContentResponseUsageMetadata(
        prompt_token_count=prompt,
        candidates_token_count=candidates,
        thoughts_token_count=thoughts,
        tool_use_prompt_token_count=tool_use,
    )


def text(text: str, usage: types.GenerateContentResponseUsageMetadata, model_version: str) -> LlmResponse:
    """A scripted answer in prose.

    Args:
        text: The answer.
        usage: Its token counts.
        model_version: The model the response claims answered.

    Returns:
        The response.
    """
    return LlmResponse(
        content=types.Content(role="model", parts=[types.Part(text=text)]),
        usage_metadata=usage,
        model_version=model_version,
    )


def calls(
    pairs: list[tuple[str, dict]], usage: types.GenerateContentResponseUsageMetadata, model_version: str
) -> LlmResponse:
    """A scripted response asking for tool calls: one `function_call` part per pair, in order.

    Args:
        pairs: `(tool name, arguments)` per call.
        usage: The response's token counts.
        model_version: The model the response claims answered.

    Returns:
        The response.
    """
    parts = [types.Part(function_call=types.FunctionCall(name=name, args=args)) for name, args in pairs]
    return LlmResponse(
        content=types.Content(role="model", parts=parts), usage_metadata=usage, model_version=model_version
    )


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


def capture_usage(monkeypatch: pytest.MonkeyPatch) -> list:
    """Swap the usage table for a list.

    Args:
        monkeypatch: The test's monkeypatch.

    Returns:
        The list the turn's `Usage` rows are added to.
    """
    manager = _CapturingManager()
    monkeypatch.setattr(usage_mod, "db_manager", manager)
    return manager.rows


def row_tuples(rows: list) -> list[tuple]:
    """Usage rows as sorted `(vendor, model, input_tokens, output_tokens, user_id,
    conversation_id, key_source)` tuples: the rows' order follows thread scheduling."""
    return sorted(
        (r.vendor, r.model, r.input_tokens, r.output_tokens, r.user_id, r.conversation_id, r.key_source) for r in rows
    )


def record_tool(monkeypatch: pytest.MonkeyPatch, name: str, returns: object) -> list[ToolSeen]:
    """Replace the mesh tool `services.<name>` with a recorder that returns `returns`.

    Patch before the mesh is built: `create_agent_mesh` reads the module attribute then.
    `functools.wraps` keeps the original's signature and docstring, so ADK declares the
    same tool to the model.

    Args:
        monkeypatch: The test's monkeypatch.
        name: The tool function's name in `agents.services`.
        returns: What every call returns.

    Returns:
        One `ToolSeen` per call, in call order.
    """
    original: Callable = getattr(services, name)
    seen: list[ToolSeen] = []

    @functools.wraps(original)
    def recorder(*args: object, **kwargs: object) -> object:
        try:
            asyncio.get_running_loop()
            off_loop = False
        except RuntimeError:
            off_loop = True
        conversation_id, turn_id = get_turn()
        seen.append(ToolSeen(current_user_id.get(), conversation_id, turn_id, off_loop))
        return returns

    monkeypatch.setattr(services, name, recorder)
    return seen


class StoredMessages(list):
    """The stored messages as `(conversation_id, role, content, turn_id)`, with `answered_by`: what each stored
    assistant message was given (GH #190 slice 7, S4), None for a plain Gemini turn's."""

    def __init__(self) -> None:
        super().__init__()
        self.answered_by: list = []
        # GH #192: what each stored reader message was given as `key_source` ("not passed" when it was not).
        self.key_source: list = []


def capture_transcript(monkeypatch: pytest.MonkeyPatch, items: list[dict]) -> StoredMessages:
    """Replace the transcript writes and the turn's book rows.

    Args:
        monkeypatch: The test's monkeypatch.
        items: What `transcript.turn_recommendations` returns.

    Returns:
        One `(conversation_id, role, content, turn_id)` per stored message, in order; its `answered_by` holds what each
        assistant message was stored with.
    """
    stored = StoredMessages()

    def append_message(
        conversation_id: UUID, role: str, content: str, turn_id: UUID | None = None, **kwargs: object
    ) -> None:
        unexpected = set(kwargs) - {"answered_by", "key_source"}
        assert not unexpected, f"append_message was given {sorted(unexpected)}"
        stored.append((conversation_id, role, content, turn_id))
        if role == "assistant":
            assert "key_source" not in kwargs, "only a reader message is stored with a key source"
            stored.answered_by.append(kwargs.get("answered_by", "not passed"))
        else:
            assert "answered_by" not in kwargs
            stored.key_source.append(kwargs.get("key_source", "not passed"))

    monkeypatch.setattr(transcript, "append_message", append_message)
    monkeypatch.setattr(transcript, "turn_recommendations", lambda turn_id: items)
    return stored
