# ruff: noqa: F811 - the fixtures of test_claude_chat are imported, then named as test arguments
"""Thinking on the Claude route (GH #190 slice 3, step 5): kept out of everything a reader sees or we store, as off as
each model allows by default, and never allowed to take the whole answer.

What the docs say (the API's thinking pages, read 2026-12-30): on Claude 5.x models thinking runs when the request
has no `thinking` field; Haiku 5.5, Opus 5 and Sonnet 5 accept `disabled`, Sonnet 5.5 only `between_tools` (which ADK
2.17.1 cannot send), and Opus 5.5, Fable and Mythos always think. The text of a thinking block is omitted by default on
5.x models; ADK asks for it (`display: "summarized"`) only when an agent sets a negative thinking budget, which the
route refuses. So these tests feed thinking WITH text, under a recognisable marker, and search every output of a whole
turn for it: the worst case, whatever the API does by default.
"""

from __future__ import annotations

import asyncio
import json
import logging
from uuid import UUID

import pytest
from google.genai import types

from agentic_librarian.agents import claude_chat, services
from agentic_librarian.chat import stream, transcript
from agentic_librarian.chat.transcript import TurnContext
from agentic_librarian.chat.turn import TurnPlan
from test.unit import claude_wire as cw
from test.unit.adk_scripted import capture_usage
from test.unit.test_claude_chat import (  # noqa: F401 - fixtures
    CONVERSATION,
    REPLY,
    TARGETS,
    USER,
    Built,
    _backend,
    _request,
    _search_reply,
    _turn,
    built,
    claude_settings,
    tools_recorded,
    wire,
)
from test.unit.test_claude_offline_proof import _patch_adk_tracer, _span_text
from test.unit.test_gemini_wire_requests import wire_env  # noqa: F401 - a fixture, used by pytestmark

pytestmark = pytest.mark.usefixtures("wire_env", "claude_settings")

MARKER = "THINKING-MARKER-7c1e"
TURN = UUID("00000000-0000-4000-8000-0000000002d1")


def _thinking(n: int) -> dict:
    return cw.thinking_block(f"{MARKER} step {n}: the reader seems sad, be gentle.", f"sig-{n}")


def _script_thinking_turn(wire: cw.ClaudeWire) -> None:
    """A whole turn where every model call thinks, with text, under the marker."""
    wire.scripts["Librarian"] = [
        cw.message(
            _thinking(1),
            cw.tool_use_block("toolu_L1a", "Analyst", {"request": "gentle"}),
            cw.tool_use_block("toolu_L1b", "Explorer", {"request": "new cozy fantasy"}),
            usage=cw.usage(100, 10),
        ),
        cw.message(_thinking(2), cw.tool_use_block("toolu_L2", "Critic", {"request": "rank"}), usage=cw.usage(200, 20)),
        cw.message(_thinking(3), cw.text_block(REPLY), usage=cw.usage(300, 30)),
    ]
    wire.scripts["Analyst"] = [
        cw.message(_thinking(4), cw.tool_use_block("toolu_A1", "set_model_response", TARGETS), usage=cw.usage(11, 1))
    ]
    explorer = _search_reply()
    explorer["content"].insert(0, _thinking(5))
    wire.scripts[cw.HELPER_EXPLORER] = [explorer]
    wire.scripts["Critic"] = [cw.message(_thinking(6), cw.text_block("1. Legends & Lattes"), usage=cw.usage(22, 2))]


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    """What the turn stores as the conversation (the reader's message and the reply), in place of the database."""
    kept: list[tuple] = []
    monkeypatch.setattr(transcript, "append_message", lambda *args, **kwargs: kept.append((args, kwargs)))
    monkeypatch.setattr(transcript, "turn_recommendations", lambda turn_id: [])
    return kept


def _stream_turn(backend) -> list[str]:
    """The turn as the web chat streams it: `chat.stream.sse_turn` over `chat.turn.run_turn`, every frame kept."""
    plan = TurnPlan(
        ctx=TurnContext(conversation_id=CONVERSATION, history=[]),
        note="",
        turn_id=TURN,
        route=claude_chat.CLAUDE_APP_ROUTE,
    )

    async def frames() -> list[str]:
        return [
            frame async for frame in stream.sse_turn(plan, "something gentle", USER, open_conversation=backend.open)
        ]

    return asyncio.run(frames())


# --- 1. Thinking reaches nothing a reader sees, nothing stored, no row, no production log or trace ----------------


def test_thinking_text_is_in_no_output_of_a_whole_turn(
    wire: cw.ClaudeWire, built: Built, tools_recorded, stored, monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    _patch_adk_tracer(monkeypatch, provider.get_tracer("google.adk"))  # production: no message content captured
    rows = capture_usage(monkeypatch)
    caplog.set_level(logging.INFO)  # production's level
    _script_thinking_turn(wire)

    frames = _stream_turn(_backend(wire.handle))

    text_frames = [f for f in frames if f.startswith("event: text")]
    assert len(text_frames) == 1 and json.loads(text_frames[0].split("data: ", 1)[1]) == {"text": REPLY}
    outputs = {
        "stream (reply and activity)": "".join(frames),
        "stored conversation": repr(stored),
        "usage rows": "\n".join(repr(vars(row)) for row in rows),
        "spans": _span_text(exporter.get_finished_spans()),
        "logs": caplog.text + "\n".join(str(record.args) for record in caplog.records),
    }
    for where, text in outputs.items():
        assert MARKER not in text, where
    assert [args[2] for args, _ in stored] == ["something gentle", REPLY]
    assert "event: activity" in outputs["stream (reply and activity)"]
    assert len(rows) == 6 and exporter.get_finished_spans()
    # Positive controls: the marker was served, and went back to Claude unchanged within the turn, as the API requires.
    assert MARKER in json.dumps(wire.bodies("Librarian")[1]["messages"][1]["content"])
    assert wire.bodies("Librarian")[1]["messages"][1]["content"][0] == _thinking(1)


def test_the_search_for_the_marker_would_find_it_in_a_trace_that_captures_content(
    wire: cw.ClaudeWire, built: Built, tools_recorded, stored, monkeypatch
) -> None:
    """The control for the spans: with message content captured (as the eval may run), ADK's spans do carry thinking
    text. That is the eval's own trace, never production's; it says the probe above can see thinking in a span."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "SPAN_ONLY")
    _patch_adk_tracer(monkeypatch, provider.get_tracer("google.adk"))
    _script_thinking_turn(wire)

    _stream_turn(_backend(wire.handle))

    assert MARKER in _span_text(exporter.get_finished_spans())


def test_a_reply_that_comes_with_thinking_is_the_text_alone(wire: cw.ClaudeWire, built: Built) -> None:
    wire.scripts["Librarian"] = [cw.message(_thinking(1), cw.text_block(REPLY), usage=cw.usage(1, 1))]

    assert asyncio.run(_turn(_backend(wire.handle))) == REPLY


# --- 2. As off as each model allows by default; one setting to let it think ----------------------------------------


def _first_bodies(wire: cw.ClaudeWire) -> dict[str, dict]:
    return {agent: wire.bodies(agent)[0] for agent in ("Librarian", "Analyst")}


def _librarian_and_analyst_turn(wire: cw.ClaudeWire) -> None:
    wire.scripts["Librarian"] = [
        cw.message(cw.tool_use_block("toolu_L1", "Analyst", {"request": "gentle"}), usage=cw.usage(1, 1)),
        cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1)),
    ]
    wire.scripts["Analyst"] = [
        cw.message(cw.tool_use_block("toolu_A1", "set_model_response", TARGETS), usage=cw.usage(1, 1))
    ]


def test_by_default_a_model_that_can_stop_thinking_is_told_to(wire: cw.ClaudeWire, built: Built) -> None:
    """Haiku 5.5 (the Analyst here) accepts `disabled`; Sonnet 5.5 (the Librarian) does not, and ADK cannot send its
    `between_tools`, so it is sent no `thinking` field: it thinks, and the API omits the text by default."""
    _librarian_and_analyst_turn(wire)

    asyncio.run(_turn(_backend(wire.handle)))

    bodies = _first_bodies(wire)
    assert bodies["Analyst"]["thinking"] == {"type": "disabled"}
    assert "thinking" not in bodies["Librarian"]


def test_with_thinking_on_no_model_is_told_to_stop_and_none_is_asked_for_the_text(
    wire: cw.ClaudeWire, built: Built, monkeypatch
) -> None:
    monkeypatch.setenv(claude_chat.THINKING_SETTING, "on")
    _librarian_and_analyst_turn(wire)

    asyncio.run(_turn(_backend(wire.handle)))

    assert all("thinking" not in body for body in _first_bodies(wire).values())
    assert all("summarized" not in json.dumps(s.body) for s in wire.sent)


@pytest.mark.parametrize(
    ("model", "can_stop"),
    [
        ("claude-haiku-5-5", True),
        ("claude-opus-5", True),
        ("claude-sonnet-5", True),
        ("claude-sonnet-4-6", True),
        ("claude-sonnet-5-5", False),  # between_tools only
        ("claude-opus-5-5", False),  # always thinks
        ("claude-fable-5-2", False),
        ("claude-mythos-5-1", False),
        ("claude-some-future-model", False),  # unknown: never sent a value it may refuse
    ],
)
def test_which_models_are_told_to_stop_thinking(model: str, can_stop: bool) -> None:
    assert claude_chat.accepts_disabled_thinking(model) is can_stop


@pytest.mark.parametrize("value", ["yes", "summarized", "1"])
def test_an_unknown_thinking_setting_is_refused(built: Built, monkeypatch, value: str) -> None:
    monkeypatch.setenv(claude_chat.THINKING_SETTING, value)

    with pytest.raises(ValueError, match=claude_chat.THINKING_SETTING):
        asyncio.run(_backend(lambda r: None).open(_request()))
    assert built.adk == []


def test_an_agent_set_to_ask_for_thinking_text_is_refused(wire: cw.ClaudeWire, built: Built, monkeypatch) -> None:
    """ADK maps a negative thinking budget to adaptive thinking WITH its text (`display: "summarized"`): the route
    refuses to run a mesh in which any agent is so set, before any request."""
    make_mesh = services.create_agent_mesh

    def mesh_with_thinking_text(*args, **kwargs):
        mesh = make_mesh(*args, **kwargs)
        mesh["librarian"].generate_content_config = types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_budget=-1)
        )
        return mesh

    monkeypatch.setattr(services, "create_agent_mesh", mesh_with_thinking_text)

    with pytest.raises(ValueError, match="thinking"):
        asyncio.run(_turn(_backend(wire.handle)))
    assert wire.sent == [] and built.open_after() == []


# --- 2b. Which models, and the named default ----------------------------------------------------------------------


def test_with_no_model_set_every_agent_runs_on_the_named_default_and_does_not_think(
    wire: cw.ClaudeWire, built: Built, tools_recorded, monkeypatch
) -> None:
    """Nobody gets a thinking model by leaving a setting unset: the default is `CLAUDE_DEFAULT_MODEL`, unset Haiku 5.5,
    which is told not to think."""
    for name in (*cw.MODEL_SETTINGS, claude_chat.EXPLORER_MODEL_SETTING, claude_chat.DEFAULT_MODEL_SETTING):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.1-flash-lite")  # as production sets it: never sent to Claude
    _script_thinking_turn(wire)

    asyncio.run(_turn(_backend(wire.handle)))

    assert claude_chat.DEFAULT_MODEL == "claude-haiku-5-5"
    assert {s.body["model"] for s in wire.sent} == {"claude-haiku-5-5"}
    adk_bodies = [s.body for s in wire.sent if s.agent != cw.HELPER_EXPLORER]
    assert adk_bodies and all(body["thinking"] == {"type": "disabled"} for body in adk_bodies)
    assert {body["max_tokens"] for body in adk_bodies} == {claude_chat.ANSWER_FLOOR}  # no ADK agent may think


def test_the_default_model_is_the_named_setting(wire: cw.ClaudeWire, built: Built, monkeypatch) -> None:
    monkeypatch.delenv("LIBRARIAN_MODEL")
    monkeypatch.setenv(claude_chat.DEFAULT_MODEL_SETTING, "claude-opus-5-5")
    _librarian_and_analyst_turn(wire)

    asyncio.run(_turn(_backend(wire.handle)))

    assert wire.bodies("Librarian")[0]["model"] == "claude-opus-5-5"
    assert "thinking" not in wire.bodies("Librarian")[0]  # always thinks: sent no field, text omitted by the API


@pytest.mark.parametrize(
    "model", ["claude-fable-5-2", "claude-mythos-5-1", "claude-sonnet-4-6", "claude-opus-4-7", "claude-some-new-model"]
)
@pytest.mark.parametrize("setting", ["CRITIC_MODEL", "CLAUDE_DEFAULT_MODEL", "CLAUDE_EXPLORER_MODEL"])
def test_a_model_the_route_does_not_accept_is_refused_by_name(
    built: Built, monkeypatch, model: str, setting: str
) -> None:
    if setting == "CLAUDE_DEFAULT_MODEL":
        monkeypatch.delenv("CRITIC_MODEL")
    monkeypatch.setenv(setting, model)

    with pytest.raises(ValueError, match=model):
        asyncio.run(_backend(lambda r: None).open(_request()))
    assert built.adk == []


def test_an_agent_set_to_a_gemini_model_is_refused_not_replaced(built: Built, monkeypatch) -> None:
    monkeypatch.setenv("CRITIC_MODEL", "gemini-3.1-flash-lite")

    with pytest.raises(ValueError, match="gemini-3.1-flash-lite"):
        asyncio.run(_backend(lambda r: None).open(_request()))


def test_the_accepted_models_are_exactly_these() -> None:
    assert (
        frozenset({"claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5"})
        == claude_chat.ACCEPTED_MODELS
    )


# --- 3. The answer's share of the output limit ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("thinking_may_run", "limit", "allowed"),
    [
        (False, 8191, False),
        (False, 8192, True),
        (True, 16383, False),
        (True, 16384, True),
        (True, 64000, True),
    ],
)
def test_the_output_limit_has_a_floor_that_leaves_the_answer_room(
    thinking_may_run: bool, limit: int, allowed: bool
) -> None:
    if allowed:
        assert claude_chat.output_limit(str(limit), thinking_may_run=thinking_may_run) == limit
    else:
        with pytest.raises(ValueError, match=claude_chat.OUTPUT_LIMIT_SETTING):
            claude_chat.output_limit(str(limit), thinking_may_run=thinking_may_run)


@pytest.mark.parametrize("value", ["lots", "16384.5", "-1"])
def test_an_output_limit_that_is_no_whole_number_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match=claude_chat.OUTPUT_LIMIT_SETTING):
        claude_chat.output_limit(value, thinking_may_run=True)


def test_by_default_the_limit_is_the_floor_and_every_request_carries_it(wire: cw.ClaudeWire, built: Built) -> None:
    _librarian_and_analyst_turn(wire)

    asyncio.run(_turn(_backend(wire.handle)))

    assert {s.body["max_tokens"] for s in wire.sent} == {claude_chat.THINKING_FLOOR}


def test_a_turn_whose_thinking_may_run_is_refused_an_output_limit_below_its_floor(built: Built, monkeypatch) -> None:
    monkeypatch.setenv(claude_chat.OUTPUT_LIMIT_SETTING, "8192")  # the Librarian on Sonnet 5.5 always may think

    with pytest.raises(ValueError, match=claude_chat.OUTPUT_LIMIT_SETTING):
        asyncio.run(_backend(lambda r: None).open(_request()))


# --- 4. A cut-off answer, as the Gemini path has it ----------------------------------------------------------------


def test_an_answer_cut_off_after_some_text_is_that_text(wire: cw.ClaudeWire, built: Built) -> None:
    """Neither path treats a cut-off answer specially (our code reads no finish reason): the text that came is the
    reply, as a Gemini answer that hit its limit is."""
    wire.scripts["Librarian"] = [
        cw.message(_thinking(1), cw.text_block("Try The Lan"), usage=cw.usage(1, 1), stop_reason="max_tokens")
    ]

    assert asyncio.run(_turn(_backend(wire.handle))) == "Try The Lan"


def test_an_answer_cut_off_inside_its_thinking_is_no_reply(wire: cw.ClaudeWire, built: Built) -> None:
    """Thinking took the whole limit and no text came: the reply is the house's '(no response)', as on Gemini when a
    response holds no text, and none of the thinking is shown in its place."""
    wire.scripts["Librarian"] = [cw.message(_thinking(1), usage=cw.usage(1, 8192), stop_reason="max_tokens")]

    reply = asyncio.run(_turn(_backend(wire.handle)))

    assert reply == "(no response)" and MARKER not in reply


def test_an_agent_with_a_planner_that_sets_thinking_is_refused(wire: cw.ClaudeWire, built: Built, monkeypatch) -> None:
    """The review of #426: an ADK planner applies its own ThinkingConfig past the agent's config."""
    from google.adk.planners import BuiltInPlanner

    make_mesh = services.create_agent_mesh

    def mesh_with_a_planner(*args, **kwargs):
        mesh = make_mesh(*args, **kwargs)
        mesh["critic"].planner = BuiltInPlanner(thinking_config=types.ThinkingConfig(thinking_budget=-1))
        return mesh

    monkeypatch.setattr(services, "create_agent_mesh", mesh_with_a_planner)

    with pytest.raises(ValueError, match="planner"):
        asyncio.run(_turn(_backend(wire.handle)))
    assert wire.sent == [] and built.open_after() == []
