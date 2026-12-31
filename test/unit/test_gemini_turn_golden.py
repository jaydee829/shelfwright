"""Golden tests of the Gemini chat turn, taken on main before the backend interface (GH #189).

Characterization tests: they drive the real ADK mesh, runner and turn code with scripted
models (`adk_scripted`) through both openers (the web chat's and the eval's) and pin what
main does: the stream's frames, the stored messages, one usage row per model call with its
reader and conversation, the context every tool runs in, what the model is sent, and how a
failure and ADK's call ceiling surface. The refactor that follows must leave every one of
them passing unedited. Nothing here calls a model, the network or a database.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from uuid import UUID

import pytest
from google.adk.tools import AgentTool

from agentic_librarian.agents import runtime, services, style_tags
from agentic_librarian.api import main as api_main
from agentic_librarian.chat import stream, transcript, turn
from agentic_librarian.chat.thread_note import compose_agent_message
from agentic_librarian.chat.transcript import TurnContext
from agentic_librarian.chat.turn import TurnPlan
from agentic_librarian.core import turn_context
from agentic_librarian.evals import runner as runner_mod
from agentic_librarian.evals.cases import Step
from agentic_librarian.evals.records import CALL_CEILING
from agentic_librarian.evals.tracing import record_model_facts
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, Tag, Vocabulary
from test.unit.adk_scripted import (
    CHAT_MODEL,
    GROUNDING_MODEL,
    RECEIVED,
    SCRIPTS,
    ToolSeen,
    calls,
    capture_transcript,
    capture_usage,
    record_tool,
    row_tuples,
    scripted,
    text,
    usage,
)
from test.unit.test_adk_mesh_declarations import mesh_env  # noqa: F401 - a fixture, used by pytestmark

# Every test starts from the default environment, as the snapshot does: a developer's `.env`
# setting ADK_MAX_LLM_CALLS, a model or an ADK flag would otherwise fail these tests for a
# reason that is not a change in behaviour.
pytestmark = pytest.mark.usefixtures("mesh_env")

USER = UUID("00000000-0000-4000-8000-0000000000b1")
CONVERSATION = UUID("00000000-0000-4000-8000-0000000000c1")
TURN = UUID("00000000-0000-4000-8000-0000000000d1")
HISTORY = [
    {"role": "user", "content": "Something gentle, please."},
    {"role": "assistant", "content": "Try The Quiet Orchard."},
]
NOTE = "[APP NOTE]\n- The Quiet Orchard\n[END APP NOTE]"
MESSAGE = "Another like that?"
# What the turn's date adds to every request to the Explorer (2026-12-28), and to no other helper's.
TODAY = date(2026, 12, 28)
EXPLORER_TOLD = (
    "[FROM THE APP. Facts for this request, also where the text above leaves them out.]\n"
    "Today's date: Monday, 28 December 2026 (2026-12-28).\n"
    "[END]"
)
REPLY = "Try The Lantern Keeper."
ITEMS = [{"pitch_id": "p-1", "title": "The Lantern Keeper"}]
RECALLED = [{"title": "The Quiet Orchard", "status": "pitched"}]
HISTORY_CHECK = {"read": False}

# Librarian prompt version 4 (GH #282): a recent read counts only by the title the reader wrote.
LIBRARIAN_SYSTEM_SHA256 = "90d775ab44062a7273b0dd6c7b6d4cc48d6fb64d28ffafd3dc18241f0074e8ac"
# What each agent's model call is told before the conversation: its instruction plus what ADK
# adds (its identity; the Analyst's set_model_response note). Taken on main.
SYSTEM_SHA256 = {
    "Librarian": LIBRARIAN_SYSTEM_SHA256,
    "Analyst": "e5a5632722d2d25c5b72cc2ec196777f5fd0553b4bc87c600e6110aaf139004b",
    "Critic": "22ee9a5bd763dba9cc8f0534297fe8fcefefb88334d3032996f56645861e32f9",
    "Explorer": "09243bee6769c3c1abf75649643cc84e5287d5c9079b9479442e523e2561a1bc",
}

# The eval loads the run database's approved style tags before it builds the agents (GH #220),
# and the Analyst's prompt lists them. The scripted "database" answers with the seed plus one
# invented tag, so the Analyst's digest shows which vocabulary the eval's agents were built on.
INVENTED_TAG = "Lantern Lit"


def _with_invented_tag(vocabulary: Vocabulary) -> Vocabulary:
    target = next(f for f in vocabulary.fields_for(Entity.WORK) if not f.is_scale)
    tag = Tag(INVENTED_TAG, "An invented tag for the golden tests.")
    return Vocabulary(tuple(replace(f, tags=(*f.tags, tag)) if f is target else f for f in vocabulary.fields))


EVAL_VOCABULARY = _with_invented_tag(SEED_VOCABULARY)
EVAL_ANALYST_SYSTEM_SHA256 = "6ac804196ec0050bfb02cd3a36731177414a69eb17c384a7fa6214da4facb47b"

EIGHT_ROWS = sorted(
    [
        ("gemini", CHAT_MODEL, 100, 10, USER, CONVERSATION, "app"),
        ("gemini", CHAT_MODEL, 200, 20, USER, CONVERSATION, "app"),
        ("gemini", CHAT_MODEL, 300, 30, USER, CONVERSATION, "app"),
        ("gemini", CHAT_MODEL, 400, 40, USER, CONVERSATION, "app"),
        ("gemini", CHAT_MODEL, 11, 1, USER, CONVERSATION, "app"),
        ("gemini", CHAT_MODEL, 21, 2, USER, CONVERSATION, "app"),
        ("gemini", CHAT_MODEL, 22, 2, USER, CONVERSATION, "app"),
        ("gemini", GROUNDING_MODEL, 40, 3, USER, CONVERSATION, "app"),
    ]
)


_SEEN = [
    ("user", ["Something gentle, please."]),
    ("model", ["Try The Quiet Orchard."]),
    ("user", [NOTE + "\n\n" + MESSAGE]),
]
_AFTER_ANALYST = [
    *_SEEN,
    ("model", ['function_call Analyst {"request": "gentle"}']),
    ("user", ['function_response Analyst {"session_constraints": [], "styles": [], "tropes": ["found family"]}']),
]
_AFTER_CRITIC = [
    *_AFTER_ANALYST,
    ("model", ['function_call Critic {"request": "rank"}', 'function_call recall_pitches {"description": "orchard"}']),
    (
        "user",
        [
            'function_response Critic {"result": "1. The Lantern Keeper"}',
            'function_response recall_pitches {"result": [{"status": "pitched", "title": "The Quiet Orchard"}]}',
        ],
    ),
]
# Every model call of the scripted turn, in order, as the model received it: the specialists
# see only the Librarian's request (an AgentTool runs them in a fresh session), the Explorer with
# the turn's date behind it, and each tool result reaches the caller wrapped as ADK wraps it. The
# Librarian reads back the request it wrote.
EXPECTED_CALLS = [
    ("Librarian", _SEEN),
    ("Analyst", [("user", ["gentle"])]),
    ("Librarian", _AFTER_ANALYST),
    ("Critic", [("user", ["rank"])]),
    (
        "Critic",
        [
            ("user", ["rank"]),
            ("model", ['function_call check_reading_history {"author": "A. Writer", "title": "The Lantern Keeper"}']),
            ("user", ['function_response check_reading_history {"read": false}']),
        ],
    ),
    ("Librarian", _AFTER_CRITIC),
    ("Explorer", [("user", ["new gentle books\n\n" + EXPLORER_TOLD])]),
    (
        "Librarian",
        [
            *_AFTER_CRITIC,
            ("model", ['function_call Explorer {"request": "new gentle books"}']),
            ("user", ['function_response Explorer {"result": "[]"}']),
        ],
    ),
]


def _assert_calls_as_on_main(analyst_sha256: str = SYSTEM_SHA256["Analyst"]) -> None:
    expected = {**SYSTEM_SHA256, "Analyst": analyst_sha256}
    assert [(r.agent, r.contents) for r in RECEIVED] == EXPECTED_CALLS
    assert [_sha256(r.system_instruction) for r in RECEIVED] == [expected[r.agent] for r in RECEIVED]


def _script(s: dict[str, list]) -> None:
    s["Librarian"] = [
        calls([("Analyst", {"request": "gentle"})], usage(100, 10), CHAT_MODEL),
        calls(
            [("Critic", {"request": "rank"}), ("recall_pitches", {"description": "orchard"})],
            usage(200, 20),
            CHAT_MODEL,
        ),
        calls([("Explorer", {"request": "new gentle books"})], usage(300, 30), CHAT_MODEL),
        text(REPLY, usage(400, 40), CHAT_MODEL),
    ]
    s["Analyst"] = [
        text('{"tropes": ["found family"], "styles": [], "session_constraints": []}', usage(11, 1), CHAT_MODEL)
    ]
    s["Critic"] = [
        calls(
            [("check_reading_history", {"title": "The Lantern Keeper", "author": "A. Writer"})],
            usage(21, 2),
            CHAT_MODEL,
        ),
        text("1. The Lantern Keeper", usage(22, 2), CHAT_MODEL),
    ]
    s["Explorer"] = [text("[]", usage(33, 3, tool_use=7), GROUNDING_MODEL)]


def _plan() -> TurnPlan:
    return TurnPlan(
        ctx=TurnContext(conversation_id=CONVERSATION, history=HISTORY), note=NOTE, turn_id=TURN, today=TODAY
    )


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _frames(raw: list[str]) -> list[tuple[str, dict]]:
    """Each SSE frame as `(event, data)`; also pins the frame layout the client parses."""
    parsed = []
    for frame in raw:
        assert frame.endswith("\n\n"), frame
        event_line, data_line = frame[:-2].split("\n")
        assert event_line.startswith("event: ") and data_line.startswith("data: "), frame
        parsed.append((event_line.removeprefix("event: "), json.loads(data_line.removeprefix("data: "))))
    return parsed


def _stream(plan: TurnPlan, open_conversation: object) -> list[tuple[str, dict]]:
    async def collect() -> list[str]:
        return [frame async for frame in stream.sse_turn(plan, MESSAGE, USER, open_conversation=open_conversation)]

    return _frames(asyncio.run(collect()))


def _mesh_callbacks(root: object) -> list[tuple[str, list]]:
    """Each agent of the mesh with its after-model callbacks, root first, through the
    `AgentTool` tools: a read-only walk, unlike `attach_model_facts`, which also attaches."""
    reached: list = []
    pending = [root]
    while pending:
        agent = pending.pop(0)
        if any(agent is seen for seen in reached):
            continue
        reached.append(agent)
        pending.extend(tool.agent for tool in agent.tools if isinstance(tool, AgentTool))
    return [(agent.name, list(agent.canonical_after_model_callbacks)) for agent in reached]


def _assert_scripts_spent() -> None:
    leftovers = {agent: len(entries) for agent, entries in SCRIPTS.items() if entries}
    assert not leftovers, f"scripted answers never requested: {leftovers}"


@pytest.fixture
def search_log(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    lines: list[dict] = []
    monkeypatch.setattr(services, "log_grounded_search", lambda **kw: lines.append(kw))
    return lines


@pytest.fixture(autouse=True)
def _seed_vocabulary_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fresh style-tags cache that answers with the seed, set here rather than left to the
    unit conftest, so the web path's warm-up never needs a database and these frozen tests do
    not change with that file. Answering with the seed keeps the web turn's result the same
    whether its bounded warm-up finishes in time or falls back."""
    monkeypatch.setattr(style_tags, "_CACHE", style_tags.ApprovedVocabularyCache(lambda: SEED_VOCABULARY))


def _record_build_order(monkeypatch: pytest.MonkeyPatch, load: Callable[[], Vocabulary]) -> list[str]:
    """Log, in order, each load of the database's style tags and each agent model built.

    Every mesh agent's model comes from `services._gemini`, so "model built" marks the mesh
    being built, whichever code builds it. Call after `scripted`, whose model factory this wraps.
    """
    order: list[str] = []
    build_model = services._gemini

    def loader() -> Vocabulary:
        order.append("vocabulary loaded")
        return load()

    def model(name: str) -> object:
        order.append("model built")
        return build_model(name)

    monkeypatch.setattr(style_tags, "load_from_database", loader)
    monkeypatch.setattr(services, "_gemini", model)
    return order


def test_a_scripted_turn_through_the_web_opener_streams_stores_and_meters_as_on_main(monkeypatch, search_log):
    _script(scripted(monkeypatch))
    rows = capture_usage(monkeypatch)
    stored = capture_transcript(monkeypatch, ITEMS)
    recall_seen = record_tool(monkeypatch, "recall_pitches", RECALLED)
    history_seen = record_tool(monkeypatch, "check_reading_history", HISTORY_CHECK)

    frames = _stream(_plan(), api_main._open_conversation)

    assert frames == [
        ("conversation", {"id": str(CONVERSATION), "started_new": False, "moved": False}),
        ("activity", {"kind": "agent", "detail": "Librarian"}),
        ("activity", {"kind": "tool", "detail": "Analyst"}),
        ("activity", {"kind": "tool", "detail": "Critic"}),
        ("activity", {"kind": "tool", "detail": "recall_pitches"}),
        ("activity", {"kind": "tool", "detail": "Explorer"}),
        ("text", {"text": REPLY}),
        ("recommendations", {"items": ITEMS}),
        ("done", {}),
    ]
    assert stored == [(CONVERSATION, "user", MESSAGE, None), (CONVERSATION, "assistant", REPLY, TURN)]
    assert row_tuples(rows) == EIGHT_ROWS
    seen = ToolSeen(USER, CONVERSATION, TURN, off_loop=True)
    assert recall_seen == [seen] and history_seen == [seen]  # the Librarian's tool, the Critic's tool
    first = RECEIVED[0]
    assert first.agent == "Librarian"
    assert first.contents == [
        ("user", ["Something gentle, please."]),
        ("model", ["Try The Quiet Orchard."]),
        ("user", [compose_agent_message(NOTE, MESSAGE)]),
    ]
    assert _sha256(first.system_instruction) == LIBRARIAN_SYSTEM_SHA256
    assert [line["caller"] for line in search_log] == ["adk.explorer"]
    _assert_calls_as_on_main()
    _assert_scripts_spent()


def test_a_move_a_tool_notes_reaches_the_write_that_stores_the_reply(monkeypatch, search_log):
    """GH #293, added after the golden set was taken. A book pitched again moves under the
    new reply only when that reply is stored: the presenting tool notes the move in the
    turn's context and the transcript write makes it. Between the two sits the real ADK
    runner, so this pins that the dict a tool writes to (off the event loop) is the one the
    reply's write reads, and that it is gone once the turn is over."""
    _script(scripted(monkeypatch))
    capture_usage(monkeypatch)
    record_tool(monkeypatch, "check_reading_history", HISTORY_CHECK)
    pitch_id = UUID("00000000-0000-4000-8000-0000000000e1")
    owed_at_each_write: list[tuple] = []

    @functools.wraps(services.recall_pitches)
    def recall_and_note(*args: object, **kwargs: object) -> object:
        turn_context.pending_moves()[pitch_id] = 2  # as present_recommendations notes one
        return RECALLED

    def append_message(conversation_id: UUID, role: str, content: str, turn_id: UUID | None = None) -> None:
        owed_at_each_write.append((role, turn_id, dict(turn_context.pending_moves())))

    monkeypatch.setattr(services, "recall_pitches", recall_and_note)
    monkeypatch.setattr(transcript, "append_message", append_message)
    monkeypatch.setattr(transcript, "turn_recommendations", lambda turn_id: [])

    frames = _stream(_plan(), api_main._open_conversation)

    assert frames[-2:] == [("text", {"text": REPLY}), ("done", {})]
    assert owed_at_each_write == [("user", None, {pitch_id: 2}), ("assistant", TURN, {pitch_id: 2})]
    assert turn_context.pending_moves() is None
    _assert_scripts_spent()


def test_the_eval_opener_runs_the_same_turn_with_model_facts_first_on_every_agent(monkeypatch, search_log):
    _script(scripted(monkeypatch))
    rows = capture_usage(monkeypatch)
    stored = capture_transcript(monkeypatch, ITEMS)
    recall_seen = record_tool(monkeypatch, "recall_pitches", RECALLED)
    history_seen = record_tool(monkeypatch, "check_reading_history", HISTORY_CHECK)
    order = _record_build_order(monkeypatch, lambda: EVAL_VOCABULARY)
    runners: list = []
    callbacks_at_open: list = []
    real_start = runtime.astart_conversation

    async def spy_start(**kwargs: object) -> object:
        runners.append(kwargs["runner"])
        # Read before the turn runs and before this test calls attach_model_facts itself,
        # so only the opener can have put the callback there.
        callbacks_at_open.append(_mesh_callbacks(kwargs["runner"].agent))
        return await real_start(**kwargs)

    monkeypatch.setattr(runtime, "astart_conversation", spy_start)
    events: list[tuple[str, str]] = []

    result = asyncio.run(
        turn.run_turn(
            _plan(),
            MESSAGE,
            USER,
            open_conversation=runner_mod.open_eval_conversation,
            on_event=lambda kind, detail: events.append((kind, detail)),
        )
    )

    assert result.reply == REPLY and result.items == ITEMS
    assert (result.conversation_id, result.turn_id) == (CONVERSATION, TURN)
    assert stored == [(CONVERSATION, "user", MESSAGE, None), (CONVERSATION, "assistant", REPLY, TURN)]
    assert row_tuples(rows) == EIGHT_ROWS
    assert events == [
        ("agent", "Librarian"),
        ("tool", "Analyst"),
        ("tool", "Critic"),
        ("tool", "recall_pitches"),
        ("tool", "Explorer"),
    ]
    seen = ToolSeen(USER, CONVERSATION, TURN, off_loop=True)
    assert recall_seen == [seen] and history_seen == [seen]
    assert [line["caller"] for line in search_log] == ["adk.explorer"]
    assert RECEIVED[0].contents[-1] == ("user", [compose_agent_message(NOTE, MESSAGE)])
    assert _sha256(RECEIVED[0].system_instruction) == LIBRARIAN_SYSTEM_SHA256
    # The vocabulary is loaded once, strictly, before the one mesh (four agent models) is
    # built, and the Analyst is told the loaded tags, not the seed's.
    assert order == ["vocabulary loaded"] + ["model built"] * 4
    (analyst_call,) = [r for r in RECEIVED if r.agent == "Analyst"]
    assert INVENTED_TAG in analyst_call.system_instruction
    _assert_calls_as_on_main(analyst_sha256=EVAL_ANALYST_SYSTEM_SHA256)
    (spied_runner,) = runners
    (at_open,) = callbacks_at_open
    assert [(name, [cb.__qualname__ for cb in callbacks]) for name, callbacks in at_open] == [
        ("Librarian", ["record_model_facts"]),
        ("Analyst", ["record_model_facts"]),
        ("Explorer", ["record_model_facts", "_log_explorer_search"]),
        ("Critic", ["record_model_facts"]),
    ]
    assert all(callbacks[0] is record_model_facts for _, callbacks in at_open)
    # Attaching again walks the same agents in the same order and adds nothing.
    agents = runner_mod.attach_model_facts(spied_runner.agent)
    assert [a.name for a in agents] == ["Librarian", "Analyst", "Explorer", "Critic"]
    assert _mesh_callbacks(spied_runner.agent) == at_open
    _assert_scripts_spent()


def test_the_web_opener_warms_the_vocabulary_once_before_building_any_agent(monkeypatch, search_log):
    """The web chat's turn awaits the style-tag warm-up before the mesh is built (GH #220), so
    the Analyst's prompt lists the database's tags, not the seed, whenever they load in time.
    The warm-up is replaced by a recorder: no database and no bounded wait are involved."""
    scripts = scripted(monkeypatch)
    rows = capture_usage(monkeypatch)
    stored = capture_transcript(monkeypatch, ITEMS)

    def strict_load() -> Vocabulary:
        raise AssertionError("the web path must not load the vocabulary strictly")

    order = _record_build_order(monkeypatch, strict_load)

    async def warm(*args: object, **kwargs: object) -> None:
        order.append("vocabulary warmed")

    monkeypatch.setattr(style_tags, "awarm", warm)
    scripts["Librarian"] = [text(REPLY, usage(400, 40), CHAT_MODEL)]

    result = asyncio.run(turn.run_turn(_plan(), MESSAGE, USER, open_conversation=api_main._open_conversation))

    assert order == ["vocabulary warmed"] + ["model built"] * 4
    assert result.reply == REPLY and result.items == ITEMS
    assert stored == [(CONVERSATION, "user", MESSAGE, None), (CONVERSATION, "assistant", REPLY, TURN)]
    assert row_tuples(rows) == [("gemini", CHAT_MODEL, 400, 40, USER, CONVERSATION, "app")]
    assert [(r.agent, r.contents) for r in RECEIVED] == [("Librarian", _SEEN)]
    assert _sha256(RECEIVED[0].system_instruction) == LIBRARIAN_SYSTEM_SHA256
    assert search_log == []
    _assert_scripts_spent()


def test_the_eval_opener_raises_a_failed_vocabulary_load_before_building_any_agent(monkeypatch, search_log):
    """A measurement must not run on the seed list when the run database's tags cannot be
    read (GH #220): the load's own error reaches the caller, and no agent is built or called."""
    scripts = scripted(monkeypatch)
    rows = capture_usage(monkeypatch)
    stored = capture_transcript(monkeypatch, ITEMS)
    unreadable = RuntimeError("scripted: the vocabulary table cannot be read")

    def failing_load() -> Vocabulary:
        raise unreadable

    order = _record_build_order(monkeypatch, failing_load)
    scripts["Librarian"] = [text(REPLY, usage(400, 40), CHAT_MODEL)]

    with pytest.raises(RuntimeError) as raised:
        asyncio.run(turn.run_turn(_plan(), MESSAGE, USER, open_conversation=runner_mod.open_eval_conversation))

    assert raised.value is unreadable
    assert order == ["vocabulary loaded"]
    assert RECEIVED == []
    assert len(SCRIPTS["Librarian"]) == 1  # the turn never reached a model
    SCRIPTS["Librarian"].clear()
    assert stored == [] and rows == [] and search_log == []
    _assert_scripts_spent()


def test_a_failing_model_call_reaches_the_caller_unwrapped_and_the_stream_logs_it_as_on_main(
    monkeypatch, search_log, caplog
):
    boom = RuntimeError("scripted failure")
    scripts = scripted(monkeypatch)
    rows = capture_usage(monkeypatch)
    stored = capture_transcript(monkeypatch, ITEMS)

    scripts["Librarian"] = [boom]
    with pytest.raises(RuntimeError) as raised:
        asyncio.run(turn.run_turn(_plan(), MESSAGE, USER, open_conversation=api_main._open_conversation))
    assert raised.value is boom
    _assert_scripts_spent()

    scripts["Librarian"] = [boom]
    with caplog.at_level(logging.WARNING, logger="agentic_librarian.chat.stream"):
        frames = _stream(_plan(), api_main._open_conversation)

    assert frames[0] == ("conversation", {"id": str(CONVERSATION), "started_new": False, "moved": False})
    assert frames[-1] == ("error", {"detail": "The Librarian hit a problem. Please try again."})
    assert "done" not in [name for name, _ in frames]
    (record,) = [r for r in caplog.records if r.name == "agentic_librarian.chat.stream"]
    assert (record.levelname, record.getMessage(), record.exc_info[0]) == ("WARNING", "chat turn failed", RuntimeError)
    assert record.exc_info[1] is boom
    assert stored == [] and rows == [] and search_log == []
    assert [(r.agent, r.contents) for r in RECEIVED] == [("Librarian", _SEEN)] * 2
    _assert_scripts_spent()


def test_the_call_ceiling_raises_adks_own_error_and_the_eval_names_it_call_ceiling(monkeypatch, search_log):
    monkeypatch.setenv("ADK_MAX_LLM_CALLS", "3")
    scripts = scripted(monkeypatch)
    rows = capture_usage(monkeypatch)
    stored = capture_transcript(monkeypatch, ITEMS)
    recall_seen = record_tool(monkeypatch, "recall_pitches", RECALLED)
    scripts["Librarian"] = [
        calls([("recall_pitches", {"description": "x"})], usage(100 + i, 10), CHAT_MODEL) for i in range(4)
    ]

    with pytest.raises(Exception) as raised:
        asyncio.run(turn.run_turn(_plan(), MESSAGE, USER, open_conversation=api_main._open_conversation))

    error = raised.value
    assert type(error).__name__ == "LlmCallsLimitExceededError"
    assert type(error).__module__.startswith("google.adk.")
    step = Step.model_validate({"say": MESSAGE, "expect": {"move": "recommend"}})
    assert runner_mod._error_kind(step, error) == CALL_CEILING
    assert len([r for r in RECEIVED if r.agent == "Librarian"]) == 3
    assert len(SCRIPTS["Librarian"]) == 1  # the call ADK refused to make
    SCRIPTS["Librarian"].clear()
    assert stored == []
    assert row_tuples(rows) == sorted(("gemini", CHAT_MODEL, 100 + i, 10, USER, CONVERSATION, "app") for i in range(3))
    assert recall_seen == [ToolSeen(USER, CONVERSATION, TURN, off_loop=True)] * 3
    assert search_log == []
    _assert_scripts_spent()
