"""The chat backend conformance suite's vocabulary: scripts, harness protocol, turn driver (GH #189).

A backend's harness turns the neutral script steps below into whatever its fake model needs,
so one set of tests (`test_chat_backend_conformance.py`) can run on every backend. This module
defines its own `Received`, `ToolSeen` and `BLOCK` and imports no ADK of its own (a fresh-process
test pins that `google.adk` stays unloaded); each harness translates to and from its fake.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

import pytest

from agentic_librarian.agents import prompts
from agentic_librarian.agents.tool_registry import ToolDeclaration
from agentic_librarian.chat.backend import ChatBackend, ChatConversation, Route, TurnRequest
from agentic_librarian.chat.transcript import TurnContext
from agentic_librarian.chat.turn import TurnPlan, run_turn

__all__ = [
    "CONVERSATION",
    "TURN",
    "USER",
    "BLOCK",
    "FOREVER",
    "HISTORY_ASSISTANT_FIRST",
    "HISTORY_USER_FIRST",
    "MESSAGE",
    "NOTE",
    "RENDERED",
    "RENDERED_GENRE_SEARCH",
    "RENDERED_READER_AWARE_CRITIC",
    "RENDERED_READER_PROFILE",
    "REPLY",
    "BackendHarness",
    "CallTools",
    "Fail",
    "Received",
    "Reply",
    "ToolSeen",
    "TurnOutcome",
    "drive_turn",
    "full_mesh_script",
]

BLOCK = object()
"""A script step that never answers: the call waits until it is cancelled."""


@dataclass(frozen=True)
class Received:
    """One model call as the model saw it: the agent, its system text, and its messages as
    `(role, [part text])` pairs (ids a backend generates per call are left out)."""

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


USER = UUID("00000000-0000-4000-8000-0000000000b1")
CONVERSATION = UUID("00000000-0000-4000-8000-0000000000c1")
TURN = UUID("00000000-0000-4000-8000-0000000000d1")

NOTE = "[APP NOTE]\n- The Quiet Orchard\n[END APP NOTE]"
MESSAGE = "Another like that?"
REPLY = "Try The Lantern Keeper."

HISTORY_USER_FIRST: list[dict] = [
    {"role": "user", "content": "Something gentle, please."},
    {"role": "assistant", "content": "Try The Quiet Orchard."},
]
# A stored window can start with an assistant message (the history is capped by count, so
# the cut can fall between a question and its answer).
HISTORY_ASSISTANT_FIRST: list[dict] = [
    {"role": "assistant", "content": "Welcome back."},
    {"role": "user", "content": "Something gentle, please."},
    {"role": "assistant", "content": "Try The Quiet Orchard."},
]

# Stage 2 gives the Claude harness its own Librarian rendering.
RENDERED: dict[str, str] = {
    "Librarian": prompts.render_librarian("adk"),
    "Analyst": prompts.ANALYST_INSTRUCTION,
    "Critic": prompts.CRITIC_INSTRUCTION,
    "Explorer": prompts.EXPLORER_INSTRUCTION,
}

# What each agent is given with CHAT_READER_PROFILE on (GH #258): only the Analyst's text differs.
RENDERED_READER_PROFILE: dict[str, str] = {**RENDERED, "Analyst": prompts.ANALYST_PROFILE_INSTRUCTION}

# What each agent is given with CHAT_GENRE_SEARCH on as well (GH #334).
RENDERED_GENRE_SEARCH: dict[str, str] = {
    **RENDERED,
    "Librarian": prompts.ADK_LIBRARIAN_GENRES_INSTRUCTION,
    "Analyst": prompts.ANALYST_PROFILE_GENRES_INSTRUCTION,
    "Critic": prompts.CRITIC_GENRES_INSTRUCTION,
}

# What each agent is given with CHAT_READER_AWARE_CRITIC on as well (GH #334).
RENDERED_READER_AWARE_CRITIC: dict[str, str] = {
    **RENDERED_GENRE_SEARCH,
    "Librarian": prompts.ADK_LIBRARIAN_GENRES_READER_INSTRUCTION,
    "Critic": prompts.CRITIC_GENRES_READER_INSTRUCTION,
}

ANALYST_ANSWER = '{"tropes": ["found family"], "styles": [], "session_constraints": []}'


@dataclass(frozen=True)
class Reply:
    """The model answers in prose."""

    text: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class CallTools:
    """The model asks for these tool calls at once, as `(name, arguments)` pairs in order."""

    calls: tuple[tuple[str, dict], ...]
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class Fail:
    """The model call raises this error."""

    error: Exception


@dataclass(frozen=True)
class FOREVER:  # noqa: N801 - named like the other step constants of the brief
    """Every further call of the agent asks for this one tool call; the model never stops."""

    call: tuple[str, dict]


@dataclass
class TurnOutcome:
    """What one driven turn did, filled in as it runs.

    The recorders belong to the harness, so turns that overlap in time see each other's
    rows, stored messages and tool calls here; a turn run after another sees only its own.

    Attributes:
        reply: The reply `run_turn` returned, or None when the turn raised.
        events: The `(kind, detail)` pairs `on_event` received, in order.
        stored: `(conversation_id, role, content, turn_id)` per stored message.
        rows: The usage rows written.
        tool_seen: What each recorded tool saw, by tool name.
        closed: How many times the turn closed its conversation.
        error: The exception the turn raised, if it raised an `Exception`.
    """

    reply: str | None = None
    events: list[tuple[str, str]] = field(default_factory=list)
    stored: list[tuple] = field(default_factory=list)
    rows: list = field(default_factory=list)
    tool_seen: dict[str, list[ToolSeen]] = field(default_factory=dict)
    closed: int = 0
    error: BaseException | None = None


class BackendHarness(Protocol):
    """One backend, driven by a scripted fake model, as the conformance tests see it.

    `rows`, `stored` and `tool_seen` are the harness's own recorders (usage rows, stored
    messages, and what the recorded tools saw), filled while `install` is in force.
    """

    name: str
    vendor: str
    assistant_role: str
    handed_a_credential: bool
    route: Route
    rows: list
    stored: list[tuple]
    tool_seen: dict[str, list[ToolSeen]]

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Fakes the model and records usage, stored messages and the three recorded tools."""
        ...

    def model_for(self, agent: str) -> str:
        """The model name a call of this agent is recorded under."""
        ...

    def backend(self) -> ChatBackend:
        """A fresh backend instance."""
        ...

    def script(self, agent: str, steps: list) -> None:
        """Sets the answers the agent's model gives, one step per call."""
        ...

    def received(self) -> list[Received]:
        """Every model call so far, as the model saw it, in order."""
        ...

    def declared_tools(self, agent: str) -> list[ToolDeclaration]:
        """The function and agent tools the agent's model call declares (not web search)."""
        ...

    def classify(self, error: BaseException) -> str | None:
        """The error kind this backend's classifier gives a turn's failure."""
        ...

    def set_call_ceiling(self, n: int) -> None:
        """Limits a turn to `n` model calls per agent run."""
        ...

    def rendezvous_tool_calls(self, parties: int) -> None:
        """Makes every recorded tool call wait until `parties` calls are waiting at once.

        Two turns that overlap use it to prove they were in flight together, which also
        pins the order their model calls happen in.
        """
        ...


class _CountingConversation:
    """Passes everything through and counts `close` calls: the only thing it adds."""

    def __init__(self, inner: ChatConversation, outcome: TurnOutcome) -> None:
        self._inner = inner
        self._outcome = outcome

    async def asend(self, message: str) -> str:
        return await self._inner.asend(message)

    def close(self) -> None:
        self._outcome.closed += 1
        self._inner.close()


def full_mesh_script(harness: BackendHarness) -> None:
    """Script a turn that reaches all four agents, as the golden tests do.

    The Librarian asks the Analyst, then the Critic with `recall_pitches` in the same step,
    then the Explorer, then replies; the Critic checks the reading history once.

    Args:
        harness: The backend to script.
    """
    harness.script(
        "Librarian",
        [
            CallTools((("Analyst", {"request": "gentle"}),), 100, 10),
            CallTools((("Critic", {"request": "rank"}), ("recall_pitches", {"description": "orchard"})), 200, 20),
            CallTools((("Explorer", {"request": "new gentle books"}),), 300, 30),
            Reply(REPLY, 400, 40),
        ],
    )
    harness.script("Analyst", [Reply(ANALYST_ANSWER, 11, 1)])
    harness.script(
        "Critic",
        [
            CallTools((("check_reading_history", {"title": "The Lantern Keeper", "author": "A. Writer"}),), 21, 2),
            Reply("1. The Lantern Keeper", 22, 2),
        ],
    )
    harness.script("Explorer", [Reply("[]", 33, 3)])


async def drive_turn(
    harness: BackendHarness,
    *,
    user_id: UUID,
    conversation_id: UUID,
    turn_id: UUID,
    history: list[dict],
    note: str,
    message: str,
    outcome: TurnOutcome | None = None,
) -> TurnOutcome:
    """Run one turn through `run_turn` on the harness's backend.

    The opener is the backend's own `open`, wrapped only to count `close` calls. An
    `Exception` the turn raises lands in `outcome.error`; `CancelledError` propagates, so a
    test that cancels the turn passes its own `outcome` and reads it afterwards.

    Args:
        harness: The backend to drive.
        user_id: The reader.
        conversation_id: The conversation the turn goes into.
        turn_id: The turn's id.
        history: Prior messages, oldest first.
        note: The app note.
        message: The reader's message.
        outcome: Filled in as the turn runs; a new one when omitted.

    Returns:
        The outcome.
    """
    outcome = outcome if outcome is not None else TurnOutcome()
    backend = harness.backend()
    rows_before, stored_before = len(harness.rows), len(harness.stored)
    seen_before = {name: len(seen) for name, seen in harness.tool_seen.items()}

    async def opener(request: TurnRequest) -> ChatConversation:
        return _CountingConversation(await backend.open(request), outcome)

    plan = TurnPlan(
        ctx=TurnContext(conversation_id=conversation_id, history=history),
        note=note,
        turn_id=turn_id,
        route=harness.route,
    )

    def snapshot() -> None:
        outcome.rows = list(harness.rows[rows_before:])
        outcome.stored = list(harness.stored[stored_before:])
        outcome.tool_seen = {name: list(seen[seen_before.get(name, 0) :]) for name, seen in harness.tool_seen.items()}

    try:
        result = await run_turn(
            plan,
            message,
            user_id,
            open_conversation=opener,
            on_event=lambda kind, detail: outcome.events.append((kind, detail)),
        )
        outcome.reply = result.reply
    except asyncio.CancelledError:
        snapshot()
        raise
    except Exception as error:  # noqa: BLE001 - the tests inspect what a failed turn raised
        outcome.error = error
    snapshot()
    return outcome
