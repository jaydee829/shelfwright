"""The Analyst behind the `CHAT_READER_PROFILE` switch (GH #258).

Off (the default, and what production runs): the Analyst is built exactly as before, which
`test_adk_mesh_declarations.py` pins to the snapshot taken on main. On: it holds one tool, the
reader profile, and the `analyst_profile` prompt; nothing else in the mesh moves. The turns
below drive the real ADK mesh with scripted models (no network, no key, no database) through
the conformance suite's harness.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from uuid import uuid4

import pytest

from agentic_librarian.agents import prompts, style_tags, switches
from agentic_librarian.agents.style_tags import ApprovedVocabularyCache
from agentic_librarian.mcp import server
from agentic_librarian.style_vocab.service import vocabulary_from_rows
from test.reader_profile_fakes import DANA_PROFILE
from test.unit import adk_scripted
from test.unit.chat_conformance import (
    ANALYST_ANSWER,
    CONVERSATION,
    HISTORY_USER_FIRST,
    MESSAGE,
    NOTE,
    REPLY,
    TURN,
    USER,
    CallTools,
    Reply,
    TurnOutcome,
    drive_turn,
)
from test.unit.conformance_gemini import GeminiHarness
from test.unit.test_style_prompt_from_database import T0, Row, _rows

SETTING = "CHAT_READER_PROFILE"
OLD_TOOL = "get_user_trope_preferences"
NEW_TOOL = "get_reader_profile"


@pytest.fixture
def adk_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "test-adk-key")
    monkeypatch.delenv(SETTING, raising=False)


def _mesh() -> dict:
    from agentic_librarian.agents.services import create_agent_mesh

    return create_agent_mesh()


# --- the switch ---------------------------------------------------------------------------------------


def test_the_switch_is_named_as_the_design_names_it():
    assert switches.READER_PROFILE_SETTING == SETTING


@pytest.mark.parametrize(
    ("value", "on"),
    [
        (None, False),
        ("", False),
        ("off", False),
        ("0", False),
        ("1", False),
        ("true", False),
        ("yes", False),
        ("on", True),
        ("ON", True),
        (" on ", True),
    ],
)
def test_only_the_word_on_switches_the_profile_on(monkeypatch, value, on):
    if value is None:
        monkeypatch.delenv(SETTING, raising=False)
    else:
        monkeypatch.setenv(SETTING, value)
    assert switches.reader_profile_on() is on


# --- the mesh in both positions -----------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "off", "true"])
def test_switch_off_the_analyst_is_built_as_today(monkeypatch, adk_key, value):
    if value is not None:
        monkeypatch.setenv(SETTING, value)
    analyst = _mesh()["analyst"]
    assert [tool.name for tool in analyst.tools] == [OLD_TOOL]
    assert analyst.tools[0].func.__wrapped__ is server.get_user_trope_preferences
    assert analyst.instruction == prompts.ANALYST_INSTRUCTION
    assert NEW_TOOL not in analyst.instruction


def test_switch_on_the_analyst_has_exactly_one_tool_the_new_one_and_the_new_prompt(monkeypatch, adk_key):
    off = _mesh()
    monkeypatch.setenv(SETTING, "on")
    on = _mesh()

    analyst = on["analyst"]
    assert [tool.name for tool in analyst.tools] == [NEW_TOOL]
    assert analyst.tools[0].func.__wrapped__ is server.get_reader_profile
    assert analyst.instruction == prompts.ANALYST_PROFILE_INSTRUCTION
    assert prompts.chat_prompt_versions()["analyst_profile"].text == analyst.instruction
    assert f"'{NEW_TOOL}'" in analyst.instruction and OLD_TOOL not in analyst.instruction

    # Nothing else in the mesh moves: the Librarian's instruction does not grow (GH #259).
    for key in ("analyst", "librarian", "critic", "explorer"):
        before, after = off[key], on[key]
        assert (after.name, after.description, after.model.model) == (
            before.name,
            before.description,
            before.model.model,
        )
        assert (after.output_key, after.output_schema) == (before.output_key, before.output_schema)
        if key != "analyst":
            assert after.instruction == before.instruction
            assert [(type(t).__name__, t.name) for t in after.tools] == [
                (type(t).__name__, t.name) for t in before.tools
            ]


def test_the_switch_is_read_each_time_the_agents_are_built(monkeypatch, adk_key):
    assert [tool.name for tool in _mesh()["analyst"].tools] == [OLD_TOOL]
    monkeypatch.setenv(SETTING, "on")
    assert [tool.name for tool in _mesh()["analyst"].tools] == [NEW_TOOL]
    monkeypatch.setenv(SETTING, "off")
    assert [tool.name for tool in _mesh()["analyst"].tools] == [OLD_TOOL]


def test_switch_on_the_profile_prompt_lists_the_databases_style_tags(monkeypatch, adk_key):
    """GH #220 holds for the new prompt too: an accepted tag reaches it, a removed one leaves."""
    rows = [replace(r, status="rejected") if (r.field, r.name) == ("tone", "Grim") else r for r in _rows()]
    rows.append(Row(uuid4(), "book", "tone", "Wistful", "Gently longing.", "approved", None, None, T0))
    monkeypatch.setattr(style_tags, "_CACHE", ApprovedVocabularyCache(lambda: vocabulary_from_rows(rows)))
    style_tags.refresh()
    monkeypatch.setenv(SETTING, "on")

    instruction = _mesh()["analyst"].instruction

    tone = next(line.strip() for line in instruction.splitlines() if line.strip().startswith("tone: "))
    assert "Wistful" in tone.split(": ")[1].split(", ") and "Grim" not in tone.split(": ")[1].split(", ")
    assert f"'{NEW_TOOL}'" in instruction
    assert instruction != prompts.ANALYST_PROFILE_INSTRUCTION


def test_the_one_shot_pipelines_analyst_follows_the_switch(monkeypatch, adk_key):
    from agentic_librarian.agents.pipeline import create_recommendation_pipeline

    def analyst_tools() -> list[str]:
        analyst = next(a for a in create_recommendation_pipeline().sub_agents if a.name == "Analyst")
        return [tool.name for tool in analyst.tools]

    assert analyst_tools() == [OLD_TOOL]
    monkeypatch.setenv(SETTING, "on")
    assert analyst_tools() == [NEW_TOOL]


def test_the_command_line_claude_backend_keeps_the_old_tool_and_text_with_the_switch_on(monkeypatch, adk_key):
    pytest.importorskip("claude_agent_sdk")
    from agentic_librarian.agents.backends import claude
    from agentic_librarian.agents.backends.claude_tools import _TOOL_SCHEMAS

    monkeypatch.setenv(SETTING, "on")

    analyst = claude._conversation_options().agents["analyst"]
    assert analyst.prompt == prompts.ANALYST_INSTRUCTION
    assert analyst.tools == [f"mcp__librarian__{OLD_TOOL}"]
    assert NEW_TOOL not in {short for short, _description, _schema, _fn in _TOOL_SCHEMAS}


# --- turns with the switch on ---------------------------------------------------------------------------


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> GeminiHarness:
    instance = GeminiHarness()
    instance.install(monkeypatch)
    monkeypatch.setenv(SETTING, "on")
    return instance


def _turn(harness: GeminiHarness) -> TurnOutcome:
    return asyncio.run(
        drive_turn(
            harness,
            user_id=USER,
            conversation_id=CONVERSATION,
            turn_id=TURN,
            history=HISTORY_USER_FIRST,
            note=NOTE,
            message=MESSAGE,
        )
    )


def _librarian_asks_the_analyst(harness: GeminiHarness) -> None:
    harness.script("Librarian", [CallTools((("Analyst", {"request": "what next?"}),), 100, 10), Reply(REPLY, 200, 20)])


def _analyst_calls(harness: GeminiHarness) -> list:
    return [call for call in harness.received() if call.agent == "Analyst"]


def test_switch_on_the_profile_call_runs_as_the_reader_off_the_loop_and_reaches_the_analyst(harness, monkeypatch):
    seen = adk_scripted.record_tool(monkeypatch, NEW_TOOL, DANA_PROFILE)
    _librarian_asks_the_analyst(harness)
    harness.script("Analyst", [CallTools(((NEW_TOOL, {}),), 11, 1), Reply(ANALYST_ANSWER, 12, 1)])

    outcome = _turn(harness)

    assert outcome.error is None and outcome.reply == REPLY
    assert seen == [adk_scripted.ToolSeen(USER, CONVERSATION, TURN, off_loop=True)]
    first, second = _analyst_calls(harness)
    assert prompts.ANALYST_PROFILE_INSTRUCTION in first.system_instruction
    # The profile, whole, is what the Analyst's next model call reads.
    assert second.contents[-1] == ("user", [f"function_response {NEW_TOOL} {json.dumps(DANA_PROFILE, sort_keys=True)}"])
    # The Librarian receives the Analyst's targets, never the profile.
    librarian_second = [call for call in harness.received() if call.agent == "Librarian"][1]
    assert librarian_second.contents[-1] == (
        "user",
        ['function_response Analyst {"session_constraints": [], "styles": [], "tropes": ["found family"]}'],
    )
    assert not any(
        "rated_low" in part
        for call in harness.received()
        if call.agent == "Librarian"
        for _, parts in call.contents
        for part in parts
    )
    assert outcome.events == [("agent", "Librarian"), ("tool", "Analyst")]
    assert len(outcome.rows) == 4
    assert harness.tool_seen == {name: [] for name in harness.tool_seen}


def test_switch_on_a_profile_that_cannot_be_read_still_completes_the_turn(harness, monkeypatch):
    """The real tool, with a database that cannot be reached: its error result is what the
    Analyst reads, and the turn goes on."""

    class Unreachable:
        def get_session(self) -> None:
            raise RuntimeError("scripted: the database is unreachable")

    monkeypatch.setattr(server, "db_manager", Unreachable())
    _librarian_asks_the_analyst(harness)
    harness.script("Analyst", [CallTools(((NEW_TOOL, {}),), 11, 1), Reply(ANALYST_ANSWER, 12, 1)])

    outcome = _turn(harness)

    assert outcome.error is None and outcome.reply == REPLY
    _first, second = _analyst_calls(harness)
    assert second.contents[-1] == (
        "user",
        [
            f"function_response {NEW_TOOL} "
            '{"error": "The reader\'s profile could not be read. Work from the reader\'s request alone."}'
        ],
    )
    assert outcome.stored[-1] == (CONVERSATION, "assistant", REPLY, TURN)


def test_switch_on_an_analyst_that_skips_the_profile_or_is_never_asked_changes_nothing(harness, monkeypatch):
    seen = adk_scripted.record_tool(monkeypatch, NEW_TOOL, DANA_PROFILE)
    _librarian_asks_the_analyst(harness)
    harness.script("Analyst", [Reply(ANALYST_ANSWER, 11, 1)])

    skipped = _turn(harness)

    assert skipped.error is None and skipped.reply == REPLY and seen == []

    harness.script("Librarian", [Reply(REPLY, 100, 10)])

    never_asked = _turn(harness)

    assert never_asked.error is None and never_asked.reply == REPLY and seen == []
    assert never_asked.events == [("agent", "Librarian")]
