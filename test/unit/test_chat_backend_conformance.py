"""The chat backend conformance suite (GH #189, appendix H of the design).

One set of checks run on every chat backend through a harness that drives it with a scripted
fake model: no network, no key, no database. Stage 1 runs it on the Gemini backend; GH #190 slice 7 (S2)
adds the Claude harness (`conformance_claude.py`: the web route's backend on a fake Claude API).
Item numbers are appendix H's.

Items 1 and 2 run with `CHAT_READER_PROFILE` off and on (GH #258), and on together with
`CHAT_GENRE_SEARCH` (GH #334): the switches change the agents' tools and instructions, so a
backend must follow them in each position. Item 14 runs with `CHAT_AGENT_BRIEF` on (GH #182), item
15 with it off and on. Every other item runs with all of them off.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import traceback
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from agentic_librarian.agents import candidates
from agentic_librarian.agents.switches import AGENT_BRIEF_SETTING, GENRE_SEARCH_SETTING, READER_PROFILE_SETTING
from agentic_librarian.agents.tool_registry import WebSearchSpec, agent_tools, declaration
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, ChatBackendError, TurnRequest
from agentic_librarian.chat.brief import BLOCK_FOOTER, BLOCK_HEADER
from agentic_librarian.chat.thread_note import compose_agent_message, date_line
from agentic_librarian.core import usage as usage_mod
from agentic_librarian.evals.records import CaseRecord
from agentic_librarian.mcp import server
from test.unit.chat_conformance import (
    ANALYST_ANSWER,
    BLOCK,
    CONVERSATION,
    FOREVER,
    HISTORY_ASSISTANT_FIRST,
    HISTORY_USER_FIRST,
    MESSAGE,
    NOTE,
    RENDERED,
    RENDERED_GENRE_SEARCH,
    RENDERED_READER_PROFILE,
    REPLY,
    TODAY,
    TURN,
    USER,
    BackendHarness,
    CallTools,
    Fail,
    Reply,
    ToolSeen,
    TurnOutcome,
    drive_turn,
    full_mesh_script,
)
from test.unit.conformance_claude import CANARY_KEY, ClaudeHarness
from test.unit.conformance_gemini import GeminiHarness

HARNESSES = [GeminiHarness, ClaudeHarness]

_REPO_ROOT = Path(__file__).resolve().parents[2]
USER_B = UUID("00000000-0000-4000-8000-0000000000b2")
CONVERSATION_B = UUID("00000000-0000-4000-8000-0000000000c2")
TURN_B = UUID("00000000-0000-4000-8000-0000000000d2")
B_MESSAGE = "A different book, please."
RECORDED = ("recall_pitches", "get_to_read_list", "check_reading_history")


@pytest.fixture(params=HARNESSES, ids=lambda cls: cls.name)
def harness(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> BackendHarness:
    """A harness whose backend is installed for this test."""
    instance = request.param()
    instance.install(monkeypatch)
    return instance


# The settings of each switch position, and what every agent is then given.
_POSITIONS: dict[str, tuple[tuple[str, ...], dict[str, str]]] = {
    "off": ((), RENDERED),
    "reader_profile": ((READER_PROFILE_SETTING,), RENDERED_READER_PROFILE),
    "genre_search": ((READER_PROFILE_SETTING, GENRE_SEARCH_SETTING), RENDERED_GENRE_SEARCH),
}


@pytest.fixture(params=_POSITIONS)
def position(request: pytest.FixtureRequest, harness: BackendHarness, monkeypatch: pytest.MonkeyPatch) -> str:
    """Each position of the two switches, set once the harness is installed."""
    for setting in (READER_PROFILE_SETTING, GENRE_SEARCH_SETTING):
        monkeypatch.delenv(setting, raising=False)
    for setting in _POSITIONS[request.param][0]:
        monkeypatch.setenv(setting, "on")
    return request.param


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


def test_1_each_agents_tools_are_the_registrys(harness: BackendHarness, position: str) -> None:
    for agent, specs in agent_tools().items():
        expected = _shape([declaration(s) for s in specs if not isinstance(s, WebSearchSpec)])
        assert _shape(harness.declared_tools(agent)) == expected, agent
    # Guards against a vacuous pass: a registry and a mesh both emptied would still agree,
    # and so would a registry and a backend that both ignored the switch.
    assert harness.declared_tools("Librarian")
    analyst_tool = "get_user_trope_preferences" if position == "off" else "get_reader_profile"
    assert [d.name for d in harness.declared_tools("Analyst")] == [analyst_tool]
    takes_genres = {
        (agent, d.name)
        for agent in ("Librarian", "Critic")
        for d in harness.declared_tools(agent)
        if "target_genres" in {p.name for p in d.parameters}
    }
    assert takes_genres == (
        {
            ("Librarian", "get_recommendation_candidates"),
            ("Critic", "get_recommendation_candidates"),
            ("Critic", "search_internal_database"),
        }
        if position == "genre_search"
        else set()
    )


def test_2_each_agents_instruction_carries_its_prompt_file_text(harness: BackendHarness, position: str) -> None:
    rendered = _POSITIONS[position][1]
    full_mesh_script(harness)

    outcome = _turn(harness)

    assert outcome.error is None and outcome.reply == REPLY
    received = harness.received()
    assert {r.agent for r in received} == set(rendered)
    for call in received:
        assert rendered[call.agent] in call.system_instruction, call.agent
    # And not the text of another position.
    for call in received:
        for _settings, texts in _POSITIONS.values():
            if texts[call.agent] != rendered[call.agent]:
                assert texts[call.agent] not in call.system_instruction, call.agent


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
                    message=B_MESSAGE,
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
            (CONVERSATION_B, "user", B_MESSAGE, None),
            (CONVERSATION_B, "assistant", REPLY, TURN_B),
        ],
        key=lambda m: (str(m[0]), m[1]),
    )
    assert (first.closed, second.closed) == (1, 1)
    # A cross-wired callback or a history bleed would show in the events or in what B was sent.
    assert first.events == second.events == [("agent", "Librarian"), ("tool", "recall_pitches")]
    b_message = ("user", [compose_agent_message("", B_MESSAGE)])
    librarian_calls = [r for r in harness.received() if r.agent == "Librarian"]
    b_calls = [r for r in librarian_calls if r.contents[0] == b_message]
    assert [r.contents for r in b_calls][0] == [b_message]  # its first call holds its own message alone
    assert len(b_calls) == 2
    assert not any(
        B_MESSAGE in part
        for r in librarian_calls
        if r.contents[0] != b_message
        for _, parts in r.contents
        for part in parts
    )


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

    write_attempts: list[None] = []

    class UnwritableUsage:
        def get_session(self) -> None:
            write_attempts.append(None)
            raise RuntimeError("scripted: the usage table is unreachable")

    monkeypatch.setattr(usage_mod, "db_manager", UnwritableUsage())
    _librarian_only(harness)

    failing = _turn(harness)

    assert write_attempts, "the failing usage write was never attempted"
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
    if harness.name == "gemini":
        assert not isinstance(outcome.error, ChatBackendError)  # stage 1 wraps nothing: ADK's own error
    else:  # the web route's typed error, after the tool calls it made
        assert isinstance(outcome.error, ChatBackendError) and outcome.error.tools_ran
    assert 1 <= len([r for r in harness.received() if r.agent == "Librarian"]) <= 3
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
    """What it searches: the raised error (text, repr, args, attributes, chain, printed traceback) and the usage rows.
    Not log records: those are `test_api_chat_claude_fallback.py::
    test_the_key_and_the_readers_words_are_in_no_log_error_span_row_or_frame_of_a_failing_turn`'s."""
    if not harness.handed_a_credential:
        pytest.skip("this backend is handed no credential in this arc (appendix H, item 11)")
    # The provider's own error quotes the key (the Claude harness's `Fail` is a 401 whose message holds it).
    harness.script("Librarian", [Fail(RuntimeError("scripted failure"))])

    outcome = _turn(harness)

    error = outcome.error
    assert isinstance(error, ChatBackendError) and error.kind == "key_invalid"
    assert error.__cause__ is None and error.__context__ is None
    printed = [str(error), repr(error), repr(error.args), repr(vars(error)), *traceback.format_exception(error)]
    assert not [text for text in printed if CANARY_KEY in text]
    assert outcome.stored == [] and CANARY_KEY not in repr(outcome.rows)


def test_12_the_spans_produce_the_expected_eval_records(harness: BackendHarness, tmp_path: Path) -> None:
    """On Claude: the eval record, the metered rows, and a key search of the record, the rows and the files under the
    probe's scratch folder (the trace store). Not log records."""
    if harness.name == "gemini":
        pytest.skip(
            "run in its own process by test_evals_runner.py::"
            "test_adk_spans_reach_the_case_trace_with_the_facts_record_model_facts_stamps"
        )
    if harness.name != "claude":
        pytest.fail(
            "item 12 is not written yet for this backend: run a scripted turn with tracing configured and assert the "
            "spans it emits produce the expected eval records (appendix A), in a process of its own"
        )
    # The eval's Claude route (`CHAT_PROVIDER=claude`), in a process of its own: tracing is process-wide.
    from test.unit.test_evals_runner import _own_source

    probe = _REPO_ROOT / "test" / "data" / "evals" / "claude_trace_probe.py"
    done = subprocess.run(
        [sys.executable, str(probe), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=360,
        env=_own_source(MLFLOW_DISABLE_AGENT_HINT="1"),
        check=False,
    )
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    result = json.loads(done.stdout.strip().splitlines()[-1])

    (step,) = CaseRecord.from_dict(result["record"]).steps
    assert step.error is None and step.reply == "the Librarian answers"
    model = "claude-haiku-5-5"
    assert [(c.agent, c.model, c.model_version, c.input_tokens, c.output_tokens) for c in step.model_calls] == [
        ("Librarian", model, model, 1000, 10),
        ("Critic", model, model, 300, 30),
        ("Librarian", model, model, 1200, 12),
    ]
    assert [(c.agent, c.name, c.tool_type) for c in step.tool_calls] == [("Librarian", "Critic", "AgentTool")]
    assert result["metered"] == [
        ["anthropic", "app", model, 1000, 10],
        ["anthropic", "app", model, 300, 30],
        ["anthropic", "app", model, 1200, 12],
    ]
    assert result["sent"] == ["Librarian", "Critic", "Librarian"]
    assert result["key_on_wire"] is True and result["key_seen"] is False


def test_items_11_and_12_fail_for_a_backend_that_does_not_meet_their_skip_condition() -> None:
    # Without this, a harness that is handed a credential or is not named "gemini" could pass both items with an
    # empty body. Item 11 is written (it runs on Claude); item 12 is written for Claude and fails for any other.
    unknown = SimpleNamespace(name="another", handed_a_credential=True)
    with pytest.raises(pytest.fail.Exception, match="item 12 is not written yet"):
        test_12_the_spans_produce_the_expected_eval_records(unknown, Path("."))  # type: ignore[arg-type]
    with pytest.raises(pytest.skip.Exception):
        test_11_a_provider_failure_carries_no_secret(SimpleNamespace(name="gemini", handed_a_credential=False))  # type: ignore[arg-type]
    with pytest.raises(pytest.skip.Exception):
        test_12_the_spans_produce_the_expected_eval_records(SimpleNamespace(name="gemini"), Path("."))  # type: ignore[arg-type]
    assert ClaudeHarness.handed_a_credential is True and ClaudeHarness.name == "claude"


def test_13_close_twice_is_harmless(harness: BackendHarness) -> None:
    request = TurnRequest(
        user_id=str(USER), session_id=CONVERSATION.hex, history=[], on_event=None, route=harness.route
    )

    conversation = asyncio.run(harness.backend().open(request))
    conversation.close()
    conversation.close()


def test_14_the_helpers_are_told_the_turns_facts_and_the_critic_searches_within_them(
    harness: BackendHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GH #182, rule 6 of the contract. The tools are the shared ones, so the catalog search is
    faked below them, where every backend's calls end up."""
    monkeypatch.setenv(AGENT_BRIEF_SETTING, "on")
    book = {"id": "11111111-aaaa-4aaa-8aaa-000000000001", "title": "The Lantern Keeper", "authors": ["A. Writer"]}
    left_out: dict[str, tuple] = {}

    def search_catalog(targets, _styles=None, _limit=10, exclude_tropes=None, exclude_styles=None, *_rest):
        left_out[targets[0]] = (exclude_tropes, exclude_styles)
        return server.CatalogSearch(rows=[dict(book)], unknown_genres=[])

    monkeypatch.setattr(server, "search_catalog", search_catalog)
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())
    monkeypatch.setattr(candidates, "get_read_status", lambda _ids: {})
    librarians = {"target_tropes": ["librarian"], "exclude_tropes": ["love triangle"], "exclude_styles": ["Bleak"]}
    harness.script(
        "Librarian",
        [
            CallTools((("Analyst", {"request": "gentle"}),), 10, 1),
            CallTools((("get_recommendation_candidates", librarians),), 10, 1),
            CallTools((("Critic", {"request": "rank"}), ("Explorer", {"request": "new ones"})), 10, 1),
            Reply(REPLY, 10, 1),
        ],
    )
    harness.script("Analyst", [Reply(ANALYST_ANSWER, 10, 1)])
    harness.script(
        "Critic",
        [
            CallTools((("search_internal_database", {"target_tropes": ["critic 1"]}),), 10, 1),
            CallTools(
                (("get_recommendation_candidates", {"target_tropes": ["critic 2"], "exclude_tropes": ["gore"]}),), 10, 1
            ),
            Reply("1. The Lantern Keeper", 10, 1),
        ],
    )
    harness.script("Explorer", [Reply("[]", 10, 1)])

    outcome = _turn(harness)

    assert outcome.error is None and outcome.reply == REPLY
    asked = {}
    for call in harness.received():
        asked.setdefault(call.agent, call.contents[-1][1][-1])  # what its first call ends with
    assert asked["Analyst"] == "gentle"  # nothing was offered in this chat yet
    for helper, request, told in (
        ("Critic", "rank", ("Looking for: found family", book["id"])),
        ("Explorer", "new ones", ()),
    ):
        assert asked[helper].startswith(f"{request}\n\n{BLOCK_HEADER}\n"), helper
        assert asked[helper].endswith(f"\n{BLOCK_FOOTER}"), helper
        for fact in (MESSAGE, "love triangle; Bleak", *told):
            assert fact in asked[helper], (helper, fact)
    assert left_out == {
        "librarian": (["love triangle"], ["Bleak"]),
        "critic 1": (["love triangle"], ["Bleak"]),
        "critic 2": (["gore", "love triangle"], ["Bleak"]),
    }
    # The Librarian is not told that anything was added to what it wrote.
    librarian = [
        part for r in harness.received() if r.agent == "Librarian" for _, parts in r.contents for part in parts
    ]
    assert not [part for part in librarian if BLOCK_HEADER in part]
    assert all(BLOCK_HEADER not in content for _, _, content, _ in outcome.stored)


@pytest.mark.parametrize("brief_on", [False, True])
def test_15_the_explorer_is_told_the_turns_date_on_every_request(
    harness: BackendHarness, monkeypatch: pytest.MonkeyPatch, brief_on: bool
) -> None:
    """Rule 6 again: no switch turns the date off, and the brief does not say it a second time."""
    if brief_on:
        monkeypatch.setenv(AGENT_BRIEF_SETTING, "on")
    asks = [CallTools(((helper, {"request": f"{helper}, go"}),), 10, 1) for helper in ("Critic", "Explorer")]
    harness.script("Librarian", [*asks, asks[1], Reply(REPLY, 10, 1)])
    harness.script("Critic", [Reply("1. The Lantern Keeper", 10, 1)])
    harness.script("Explorer", [Reply("[]", 10, 1), Reply("[]", 10, 1)])

    outcome = _turn(harness)

    assert outcome.error is None and outcome.reply == REPLY
    line = date_line(TODAY)
    explorer = [r.contents[-1][1][-1] for r in harness.received() if r.agent == "Explorer"]
    assert len(explorer) == 2
    for request in explorer:
        assert request.startswith(f"Explorer, go\n\n{BLOCK_HEADER}\n{line}\n") and request.count(line) == 1
    others = [r for r in harness.received() if r.agent != "Explorer"]
    assert not [part for r in others for _, parts in r.contents for part in parts if line in part]
    assert not [r.agent for r in harness.received() if line in r.system_instruction]


def test_the_shared_conformance_module_loads_no_adk() -> None:
    # A harness for a backend without ADK imports this module; it must not drag ADK in.
    code = "import sys, test.unit.chat_conformance; sys.exit(1 if 'google.adk' in sys.modules else 0)"
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, timeout=120, cwd=_REPO_ROOT
    )
    assert result.returncode == 0, result.stderr or "google.adk was loaded"


def test_a_turn_request_repr_carries_no_reader_text() -> None:
    request = TurnRequest(
        user_id=str(USER),
        session_id=CONVERSATION.hex,
        history=[{"role": "user", "content": "A private worry about my divorce."}],
        on_event=None,
        route=GEMINI_APP_ROUTE,
    )
    assert "divorce" not in repr(request) and "private" not in repr(request)
    assert repr(request.route) == "Route(provider='gemini', key_source='app')"
