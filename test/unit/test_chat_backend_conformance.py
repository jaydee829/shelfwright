"""The chat backend conformance suite (GH #189, appendix H of the design).

One set of checks run on every chat backend through a harness that drives it with a scripted
fake model: no network, no key, no database. Stage 1 runs it on the Gemini backend; stage 2
adds the Claude harness to `HARNESSES`. Item numbers are appendix H's.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections import Counter
from uuid import UUID

import pytest

from agentic_librarian.agents.tool_registry import AGENT_TOOLS, WebSearchSpec, declaration
from agentic_librarian.chat.backend import ChatBackendError, TurnRequest
from agentic_librarian.chat.thread_note import compose_agent_message
from agentic_librarian.core import usage as usage_mod
from test.unit.chat_conformance import (
    BLOCK,
    CONVERSATION,
    FOREVER,
    HISTORY_ASSISTANT_FIRST,
    HISTORY_USER_FIRST,
    MESSAGE,
    NOTE,
    RENDERED,
    REPLY,
    TURN,
    USER,
    BackendHarness,
    CallTools,
    Reply,
    ToolSeen,
    TurnOutcome,
    drive_turn,
    full_mesh_script,
)
from test.unit.conformance_gemini import GeminiHarness

HARNESSES = [GeminiHarness]

USER_B = UUID("00000000-0000-4000-8000-0000000000b2")
CONVERSATION_B = UUID("00000000-0000-4000-8000-0000000000c2")
TURN_B = UUID("00000000-0000-4000-8000-0000000000d2")
RECORDED = ("recall_pitches", "get_to_read_list", "check_reading_history")


@pytest.fixture(params=HARNESSES, ids=lambda cls: cls.name)
def harness(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> BackendHarness:
    """A harness whose backend is installed for this test."""
    instance = request.param()
    instance.install(monkeypatch)
    return instance


def _turn(harness: BackendHarness, history: list[dict] | None = None, **overrides: object) -> TurnOutcome:
    arguments: dict = {
        "user_id": USER,
        "conversation_id": CONVERSATION,
        "turn_id": TURN,
        "history": HISTORY_USER_FIRST if history is None else history,
        "note": NOTE,
        "message": MESSAGE,
    }
    arguments.update(overrides)
    return asyncio.run(drive_turn(harness, **arguments))


def _librarian_only(harness: BackendHarness) -> None:
    harness.script("Librarian", [Reply(REPLY, 100, 10)])


def _shape(declarations: list) -> list[tuple]:
    return [(d.name, d.description, [(p.name, p.required) for p in d.parameters]) for d in declarations]


def test_1_each_agents_tools_are_the_registrys(harness: BackendHarness) -> None:
    for agent, specs in AGENT_TOOLS.items():
        expected = _shape([declaration(s) for s in specs if not isinstance(s, WebSearchSpec)])
        assert _shape(harness.declared_tools(agent)) == expected, agent
    # Guards against a vacuous pass: a registry and a mesh both emptied would still agree.
    assert harness.declared_tools("Librarian")


def test_2_each_agents_instruction_carries_its_prompt_file_text(harness: BackendHarness) -> None:
    full_mesh_script(harness)

    outcome = _turn(harness)

    assert outcome.error is None and outcome.reply == REPLY
    received = harness.received()
    assert {r.agent for r in received} == set(RENDERED)
    for call in received:
        assert RENDERED[call.agent] in call.system_instruction, call.agent


def test_3_tools_see_the_reader_conversation_and_turn_everywhere(harness: BackendHarness) -> None:
    harness.script(
        "Librarian",
        [
            CallTools(
                (("recall_pitches", {"description": "orchard"}), ("get_to_read_list", {"target_tropes": []})), 10, 1
            ),
            CallTools((("Critic", {"request": "rank"}),), 20, 2),
            Reply(REPLY, 30, 3),
        ],
    )
    harness.script(
        "Critic",
        [
            CallTools((("check_reading_history", {"title": "The Lantern Keeper", "author": "A. Writer"}),), 4, 1),
            Reply("1. The Lantern Keeper", 5, 1),
        ],
    )

    outcome = _turn(harness)

    assert outcome.error is None and outcome.reply == REPLY
    assert outcome.tool_seen == {name: [ToolSeen(USER, CONVERSATION, TURN, off_loop=True)] for name in RECORDED}


def test_two_turns_at_once_keep_their_own_context_and_rows(harness: BackendHarness) -> None:
    # Review Focus 1. Each turn's Librarian asks for recall_pitches, then replies. The two
    # tool calls wait for each other, so the turns were in flight together, and the script
    # (two tool-call answers before two replies) is then consumed in a fixed order.
    harness.rendezvous_tool_calls(2)
    harness.script(
        "Librarian",
        [
            CallTools((("recall_pitches", {"description": "a"}),), 10, 1),
            CallTools((("recall_pitches", {"description": "b"}),), 20, 2),
            Reply(REPLY, 30, 3),
            Reply(REPLY, 40, 4),
        ],
    )

    async def both() -> list[TurnOutcome]:
        return list(
            await asyncio.gather(
                drive_turn(
                    harness,
                    user_id=USER,
                    conversation_id=CONVERSATION,
                    turn_id=TURN,
                    history=HISTORY_USER_FIRST,
                    note=NOTE,
                    message=MESSAGE,
                ),
                drive_turn(
                    harness,
                    user_id=USER_B,
                    conversation_id=CONVERSATION_B,
                    turn_id=TURN_B,
                    history=[],
                    note="",
                    message="A different book, please.",
                ),
            )
        )

    first, second = asyncio.run(both())

    assert first.error is None and second.error is None
    assert (first.reply, second.reply) == (REPLY, REPLY)
    seen = harness.tool_seen["recall_pitches"]
    assert sorted(seen, key=lambda s: str(s.user_id)) == [
        ToolSeen(USER, CONVERSATION, TURN, True),
        ToolSeen(USER_B, CONVERSATION_B, TURN_B, True),
    ]
    assert Counter((r.user_id, r.conversation_id) for r in harness.rows) == {
        (USER, CONVERSATION): 2,
        (USER_B, CONVERSATION_B): 2,
    }
    assert len(harness.received()) == 4
    assert sorted(harness.stored, key=lambda m: (str(m[0]), m[1])) == sorted(
        [
            (CONVERSATION, "user", MESSAGE, None),
            (CONVERSATION, "assistant", REPLY, TURN),
            (CONVERSATION_B, "user", "A different book, please.", None),
            (CONVERSATION_B, "assistant", REPLY, TURN_B),
        ],
        key=lambda m: (str(m[0]), m[1]),
    )
    assert (first.closed, second.closed) == (1, 1)


def test_4_the_app_note_reaches_the_model_and_no_stored_message(harness: BackendHarness) -> None:
    _librarian_only(harness)

    outcome = _turn(harness)

    librarian_first = [r for r in harness.received() if r.agent == "Librarian"][0]
    assert librarian_first.contents[-1] == ("user", [compose_agent_message(NOTE, MESSAGE)])
    assert outcome.stored == [(CONVERSATION, "user", MESSAGE, None), (CONVERSATION, "assistant", REPLY, TURN)]
    assert all(NOTE not in content for _, _, content, _ in outcome.stored)


@pytest.mark.parametrize(
    "history", [HISTORY_USER_FIRST, HISTORY_ASSISTANT_FIRST], ids=["user_first", "assistant_first"]
)
def test_5_history_arrives_in_order(harness: BackendHarness, history: list[dict]) -> None:
    _librarian_only(harness)

    outcome = _turn(harness, history)

    assert outcome.error is None
    librarian_first = [r for r in harness.received() if r.agent == "Librarian"][0]
    expected = [("user" if m["role"] == "user" else harness.assistant_role, [m["content"]]) for m in history]
    assert librarian_first.contents[:-1] == expected


def test_6_events_name_the_librarian_once_and_each_of_its_tools(harness: BackendHarness) -> None:
    full_mesh_script(harness)

    outcome = _turn(harness)

    # Nothing from inside a specialist: the Critic's own check_reading_history is absent.
    assert outcome.events == [
        ("agent", "Librarian"),
        ("tool", "Analyst"),
        ("tool", "Critic"),
        ("tool", "recall_pitches"),
        ("tool", "Explorer"),
    ]


def test_7_one_usage_row_per_model_call_and_a_failed_write_keeps_the_turn(
    harness: BackendHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    full_mesh_script(harness)

    outcome = _turn(harness)

    received = harness.received()
    assert len(received) == 8
    assert sorted((r.vendor, r.model, r.key_source, r.conversation_id, r.user_id) for r in outcome.rows) == sorted(
        (harness.vendor, harness.model_for(r.agent), "app", CONVERSATION, USER) for r in received
    )

    class UnwritableUsage:
        def get_session(self) -> None:
            raise RuntimeError("scripted: the usage table is unreachable")

    monkeypatch.setattr(usage_mod, "db_manager", UnwritableUsage())
    _librarian_only(harness)

    failing = _turn(harness)

    assert failing.reply == REPLY and failing.error is None
    assert failing.rows == []
    assert failing.stored == [(CONVERSATION, "user", MESSAGE, None), (CONVERSATION, "assistant", REPLY, TURN)]


def test_8_the_reply_is_the_librarians_final_text_or_the_placeholder(harness: BackendHarness) -> None:
    full_mesh_script(harness)
    outcome = _turn(harness)
    assert outcome.reply == REPLY
    assert outcome.stored[-1] == (CONVERSATION, "assistant", REPLY, TURN)

    harness.script("Librarian", [Reply("", 100, 0)])

    empty = _turn(harness)

    assert empty.error is None and empty.reply == "(no response)"
    assert empty.stored[-1] == (CONVERSATION, "assistant", "(no response)", TURN)


def test_9_a_model_that_never_stops_is_cut_off_at_the_call_ceiling(harness: BackendHarness) -> None:
    harness.set_call_ceiling(3)
    harness.script("Librarian", [FOREVER(("recall_pitches", {"description": "x"}))])

    outcome = _turn(harness)

    assert outcome.error is not None
    assert harness.classify(outcome.error) == "call_ceiling"
    assert not isinstance(outcome.error, ChatBackendError)  # stage 1 wraps nothing: ADK's own error
    assert len([r for r in harness.received() if r.agent == "Librarian"]) <= 3
    assert outcome.stored == []
    assert outcome.reply is None and outcome.closed == 1


def test_10_cancelling_the_turn_stops_further_model_calls(harness: BackendHarness) -> None:
    harness.script("Librarian", [BLOCK])
    outcome = TurnOutcome()

    async def cancelled() -> None:
        task = asyncio.create_task(
            drive_turn(
                harness,
                user_id=USER,
                conversation_id=CONVERSATION,
                turn_id=TURN,
                history=HISTORY_USER_FIRST,
                note=NOTE,
                message=MESSAGE,
                outcome=outcome,
            )
        )
        for _ in range(1000):
            if harness.received():
                break
            await asyncio.sleep(0.01)
        assert len(harness.received()) == 1, "the model was never called"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for _ in range(10):
            await asyncio.sleep(0)

    asyncio.run(cancelled())

    assert len(harness.received()) == 1
    assert outcome.closed == 1
    assert outcome.stored == [] and outcome.reply is None


def test_11_a_provider_failure_carries_no_secret(harness: BackendHarness) -> None:
    if not harness.handed_a_credential:
        pytest.skip("this backend is handed no credential in this arc (appendix H, item 11)")


def test_12_the_spans_produce_the_expected_eval_records(harness: BackendHarness) -> None:
    if harness.name == "gemini":
        pytest.skip(
            "run in its own process by test_evals_runner.py::"
            "test_adk_spans_reach_the_case_trace_with_the_facts_record_model_facts_stamps"
        )


def test_13_close_twice_is_harmless(harness: BackendHarness) -> None:
    request = TurnRequest(
        user_id=str(USER), session_id=CONVERSATION.hex, history=[], on_event=None, route=harness.route
    )

    conversation = asyncio.run(harness.backend().open(request))
    conversation.close()
    conversation.close()


def test_the_shared_conformance_module_loads_no_adk() -> None:
    # A harness for a backend without ADK imports this module; it must not drag ADK in.
    code = "import sys, test.unit.chat_conformance; sys.exit(1 if 'google.adk' in sys.modules else 0)"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr or "google.adk was loaded"
