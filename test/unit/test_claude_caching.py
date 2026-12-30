# ruff: noqa: F811 - the fixtures of test_claude_chat are imported, then named as test arguments
"""Prompt caching on the Claude route (GH #190 slice 3, step 5).

What the docs say (the API's prompt-caching pages, read 2026-12-30): the prefix is read in the order tools, system,
messages; a breakpoint (`cache_control`) caches everything up to it; up to four breakpoints; the lookback for an earlier
breakpoint is twenty blocks; the minimum cacheable prefix is 512 tokens on the 5.x models; a cache read bills a tenth
of input, a five-minute write a quarter more; `cache_read_input_tokens` and `cache_creation_input_tokens` report them.
ADK 2.17.1 places three breakpoints when the app has a `ContextCacheConfig`: the last tool, the system instruction, the
end of the conversation so far, and hands the config to the agents it runs as tools.

A prefix that changes silently pays the write price on every call, so these tests render real turns and compare the
bytes of the cached prefix: across the calls of one turn, and across two turns of two readers on two dates.
"""

from __future__ import annotations

import asyncio
import copy
import json
from datetime import date
from uuid import UUID

import pytest

from agentic_librarian.agents import claude_chat
from agentic_librarian.chat import stream, transcript
from agentic_librarian.chat.thread_note import build_note
from agentic_librarian.chat.transcript import TurnContext
from agentic_librarian.chat.turn import TurnPlan
from test.unit import claude_wire as cw
from test.unit.adk_scripted import capture_usage
from test.unit.test_claude_chat import (  # noqa: F401 - fixtures
    REPLY,
    TARGETS,
    Built,
    _backend,
    _script_whole_turn,
    built,
    claude_settings,
    tools_recorded,
    wire,
)
from test.unit.test_gemini_wire_requests import wire_env  # noqa: F401 - a fixture, used by pytestmark

pytestmark = pytest.mark.usefixtures("wire_env", "claude_settings", "no_store")

READER_A = UUID("00000000-0000-4000-8000-0000000003a1")
READER_B = UUID("00000000-0000-4000-8000-0000000003b1")
EPHEMERAL = {"type": "ephemeral"}


@pytest.fixture
def no_store(monkeypatch: pytest.MonkeyPatch) -> None:
    capture_usage(monkeypatch)
    monkeypatch.setattr(transcript, "append_message", lambda *args, **kwargs: None)
    monkeypatch.setattr(transcript, "turn_recommendations", lambda turn_id: [])


def _turn_as(backend, reader: UUID, today: date, message: str, history: list[dict] | None = None) -> None:
    """A whole turn as the web chat runs it, for `reader` on `today`, with that day's app note and earlier turns."""
    conversation = UUID(int=reader.int + 1)
    plan = TurnPlan(
        ctx=TurnContext(conversation_id=conversation, history=history or []),
        note=build_note([], today),
        turn_id=UUID(int=reader.int + 2),
        route=claude_chat.CLAUDE_APP_ROUTE,
        today=today,
    )

    async def run() -> None:
        async for _ in stream.sse_turn(plan, message, reader, open_conversation=backend.open):
            pass

    asyncio.run(run())


def _uncached(value):
    """The request without its breakpoints: what the cache compares is the content, wherever the marks sit."""
    if isinstance(value, dict):
        return {k: _uncached(v) for k, v in value.items() if k != "cache_control"}
    if isinstance(value, list):
        return [_uncached(v) for v in value]
    return value


def _head(body: dict) -> str:
    """The cached head of a request, tools then system, as bytes on the wire (breakpoints included)."""
    return json.dumps({"tools": body.get("tools"), "system": body.get("system")}, sort_keys=True)


# --- 1. Where the breakpoints go ----------------------------------------------------------------------------------


def test_every_agent_marks_its_last_tool_its_system_and_the_end_of_its_conversation(
    wire: cw.ClaudeWire, built: Built, tools_recorded
) -> None:
    _script_whole_turn(wire)

    _turn_as(_backend(wire.handle), READER_A, date(2026, 12, 30), "something gentle")

    for agent in ("Librarian", "Analyst", "Critic"):
        for body in wire.bodies(agent):
            assert body["tools"][-1]["cache_control"] == EPHEMERAL, agent
            assert all("cache_control" not in tool for tool in body["tools"][:-1]), agent
            assert isinstance(body["system"], list) and body["system"][-1]["cache_control"] == EPHEMERAL, agent
            marks = json.dumps(body["messages"]).count('"cache_control"')
            assert marks == 1, agent  # one at the end of the conversation so far: three breakpoints of four
    # The Explorer's helper call marks its own instructions (claude_helper), and its tool is the server's search.
    helper = wire.bodies(cw.HELPER_EXPLORER)[0]
    assert helper["system"][0]["cache_control"] == EPHEMERAL


def test_with_caching_off_no_request_carries_a_breakpoint_from_adk(
    wire: cw.ClaudeWire, built: Built, tools_recorded, monkeypatch
) -> None:
    monkeypatch.setenv(claude_chat.CACHE_SETTING, "off")
    _script_whole_turn(wire)

    _turn_as(_backend(wire.handle), READER_A, date(2026, 12, 30), "something gentle")

    for agent in ("Librarian", "Analyst", "Critic"):
        assert all("cache_control" not in json.dumps(body) for body in wire.bodies(agent)), agent
    # The Explorer's helper call too (Codex on #426): its instructions go as a plain string, unmarked.
    helper = wire.bodies(cw.HELPER_EXPLORER)[0]
    assert isinstance(helper["system"], str) and "cache_control" not in json.dumps(helper)


@pytest.mark.parametrize("value", ["yes", "1", "maybe"])
def test_an_unknown_cache_setting_is_refused(built: Built, monkeypatch, value: str) -> None:
    from test.unit.test_claude_chat import _request

    monkeypatch.setenv(claude_chat.CACHE_SETTING, value)

    with pytest.raises(ValueError, match=claude_chat.CACHE_SETTING):
        asyncio.run(_backend(lambda r: None).open(_request()))


# --- 2. The cached prefix does not move ---------------------------------------------------------------------------


def test_the_head_is_the_same_bytes_for_two_readers_on_two_dates(built: Built, tools_recorded) -> None:
    """Tools and system of every agent, as sent, are byte for byte the same in two readers' turns on two days with
    different messages: what differs (the date, the app note, the reader's words, the brief) sits after them."""
    wires = [cw.ClaudeWire(), cw.ClaudeWire()]
    for each in wires:
        _script_whole_turn(each)
    _turn_as(_backend(wires[0].handle), READER_A, date(2026, 12, 30), "something gentle after a hard year")
    _turn_as(_backend(wires[1].handle), READER_B, date(2027, 1, 2), "a heist with a found family")

    for agent in ("Librarian", "Analyst", "Critic"):
        first, second = wires[0].bodies(agent)[0], wires[1].bodies(agent)[0]
        assert _head(first) == _head(second), agent
    # The control: the turns did differ, in the Librarian's messages (the specialists were asked the same here).
    assert wires[0].bodies("Librarian")[0]["messages"] != wires[1].bodies("Librarian")[0]["messages"]
    assert "2026" in json.dumps(wires[0].bodies("Librarian")[0]["messages"])  # the date is in the messages


def test_within_a_turn_each_call_starts_with_the_one_before(wire: cw.ClaudeWire, built: Built, tools_recorded) -> None:
    """Each later call of an agent repeats the earlier one unchanged and adds to its end (thinking blocks included,
    which the API requires anyway), so the earlier breakpoint's prefix is read from the cache, not written again."""
    _script_whole_turn(wire)
    wire.scripts["Librarian"][0]["content"].insert(0, cw.thinking_block("", "sig-omitted-text"))

    _turn_as(_backend(wire.handle), READER_A, date(2026, 12, 30), "something gentle")

    for agent in ("Librarian",):
        bodies = wire.bodies(agent)
        assert len(bodies) == 3
        for earlier, later in zip(bodies, bodies[1:], strict=False):
            assert _head(earlier) == _head(later)
            before = _uncached(earlier["messages"])
            assert _uncached(later["messages"])[: len(before)] == before
            assert len(later["messages"]) > len(before)
    assert wire.bodies("Librarian")[1]["messages"][1]["content"][0] == cw.thinking_block("", "sig-omitted-text")


def test_a_reader_profile_or_id_never_enters_the_head(built: Built, tools_recorded) -> None:
    """Nothing about a reader, by id or words, is in any agent's tools or system: the head cached across readers."""
    _wire = cw.ClaudeWire()
    _script_whole_turn(_wire)
    _turn_as(_backend(_wire.handle), READER_A, date(2026, 12, 30), "a quiet book about my late father")

    heads = "".join(_head(body) for s in _wire.sent for body in [s.body])
    assert str(READER_A) not in heads and READER_A.hex not in heads
    assert "late father" not in heads and "2026-12-30" not in heads and "December 30" not in heads


def test_caching_changes_nothing_but_the_marks(built: Built, tools_recorded, monkeypatch) -> None:
    """The same turn with caching on and off sends the same requests once the marks are taken out."""
    on, off = cw.ClaudeWire(), cw.ClaudeWire()
    for each in (on, off):
        _script_whole_turn(each)
    _turn_as(_backend(on.handle), READER_A, date(2026, 12, 30), "something gentle")
    monkeypatch.setenv(claude_chat.CACHE_SETTING, "off")
    _turn_as(_backend(off.handle), READER_A, date(2026, 12, 30), "something gentle")

    def normalised(sent):
        bodies = [copy.deepcopy(_uncached(s.body)) for s in sent]
        for body in bodies:
            if isinstance(body.get("system"), list):  # a marked system is a block list; unmarked, a string
                body["system"] = "".join(block["text"] for block in body["system"])
        return sorted(json.dumps(b, sort_keys=True) for b in bodies)

    assert normalised(on.sent) == normalised(off.sent)
    assert REPLY and TARGETS  # the scripted turn is the whole one (Analyst, Explorer, Critic, reply)


def test_one_readers_history_is_in_no_head_and_the_heads_match_across_histories(built: Built, tools_recorded) -> None:
    """The review's question for #426: two readers with different earlier turns. Their tools and system prompt are the
    same bytes; each reader's history is only in their own messages, after the head. The prompt cache matches exact
    prefixes only, so a messages breakpoint holding one reader's words can never be read by another's request."""
    histories = [
        [
            {"role": "user", "content": "I loved a book about grief and orchards"},
            {"role": "assistant", "content": "Try The Quiet Orchard."},
        ],
        [
            {"role": "user", "content": "Heists, please, nothing sad"},
            {"role": "assistant", "content": "Try Six of Crows."},
        ],
    ]
    wires = [cw.ClaudeWire(), cw.ClaudeWire()]
    for each in wires:
        _script_whole_turn(each)
    _turn_as(_backend(wires[0].handle), READER_A, date(2026, 12, 30), "more like that", histories[0])
    _turn_as(_backend(wires[1].handle), READER_B, date(2026, 12, 30), "more like that", histories[1])

    first, second = wires[0].bodies("Librarian")[0], wires[1].bodies("Librarian")[0]
    assert _head(first) == _head(second)
    assert "grief and orchards" in json.dumps(first["messages"]) and "grief and orchards" not in json.dumps(second)
    assert "Heists" in json.dumps(second["messages"]) and "Heists" not in json.dumps(first)
    for each in wires:
        heads = "".join(_head(s.body) for s in each.sent)
        assert "grief and orchards" not in heads and "Heists" not in heads
