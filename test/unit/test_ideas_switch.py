"""`CHAT_IDEAS` off and on: what the chat's agents are built with, and whole turns on ADK (GH #347, ADR-124).

Off, nothing differs: the pinned declarations, prompt hashes and golden turns say so for every agent
(`test_adk_mesh_declarations.py`, `test_gemini_turn_golden.py`), and the tests here for what is not declared. On, the
Librarian has `find_books` in the place of two tools. The models are scripted; the search behind the tool runs over
the made-up world of `find_books_harness.py`.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import threading
from uuid import uuid4

import httpx
import pytest
from google import genai
from google.genai import types

from agentic_librarian.agents import gemini_helper, helpers, prompts, services
from agentic_librarian.agents.switches import (
    AGENT_BRIEF_SETTING,
    CYCLE_CRITIC_SETTING,
    GENRE_SEARCH_SETTING,
    IDEAS_SETTING,
    READER_PROFILE_SETTING,
    SERIES_ORDER_SETTING,
    cycle_critic_on,
    genre_search_on,
    ideas_on,
)
from agentic_librarian.agents.tool_registry import AGENT_TOOLS, FunctionToolSpec, agent_tools, declaration
from agentic_librarian.chat import transcript, turn
from agentic_librarian.chat.brief import BLOCK_FOOTER, BLOCK_HEADER
from agentic_librarian.chat.transcript import TurnContext
from agentic_librarian.core import turn_context
from agentic_librarian.ideas import names as catalog_names
from agentic_librarian.ideas.cycle import find_books
from test.unit import adk_scripted
from test.unit.adk_tools import adk_declaration
from test.unit.chat_conformance import (
    CONVERSATION,
    HISTORY_USER_FIRST,
    MESSAGE,
    NOTE,
    REPLY,
    TODAY,
    TURN,
    CallTools,
    Reply,
    TurnOutcome,
    drive_turn,
)
from test.unit.conformance_gemini import GeminiHarness
from test.unit.find_books_harness import SOURCE, THREE, FindBooks, Says, World, vault, wait_for, web_book
from test.unit.ideas_harness import READER, Library, key
from test.unit.test_adk_mesh_declarations import SNAPSHOT, capture_mesh_declarations

SNAPSHOT_IDEAS = SNAPSHOT.with_name("adk_mesh_declarations_ideas.json")
OTHERS = (
    READER_PROFILE_SETTING,
    GENRE_SEARCH_SETTING,
    AGENT_BRIEF_SETTING,
    SERIES_ORDER_SETTING,
    CYCLE_CRITIC_SETTING,
)
EVERY_POSITION = [
    tuple(itertools.compress(OTHERS, position)) for position in itertools.product((0, 1), repeat=len(OTHERS))
]


def write_ideas_snapshot() -> None:
    """Write the Librarian's entry with the switch on (run with the mesh's environment at its defaults)."""
    SNAPSHOT_IDEAS.write_text(
        json.dumps({"Librarian": capture_mesh_declarations()["Librarian"]}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


@pytest.fixture
def mesh(monkeypatch: pytest.MonkeyPatch) -> GeminiHarness:
    harness = GeminiHarness()
    harness.install(monkeypatch)
    return harness


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch, mesh: GeminiHarness) -> None:
    monkeypatch.setenv(IDEAS_SETTING, "on")


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, mesh: GeminiHarness) -> World:
    """One book of ours for the first idea, and one on the web for the second."""
    made = World(
        Library([vault(genres=("Thriller",))]),
        THREE,
        web={"siege story": [web_book("Walls")]},
        sources={"Walls": SOURCE},
    )
    FindBooks(monkeypatch).install(made)
    return made


# --- the switch -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("setting", "expected"), [(None, False), ("", False), ("true", False), (" ON ", True)])
def test_only_the_word_on_switches_it_on(monkeypatch, setting, expected) -> None:
    if setting is not None:
        monkeypatch.setenv(IDEAS_SETTING, setting)
    assert IDEAS_SETTING == "CHAT_IDEAS" and ideas_on() is expected


@pytest.mark.parametrize("critic", [None, "", "true", " ON "])
@pytest.mark.parametrize("ideas", [None, "on"])
def test_the_critic_is_a_step_only_with_the_ideas(monkeypatch, ideas, critic) -> None:
    for setting, value in ((IDEAS_SETTING, ideas), (CYCLE_CRITIC_SETTING, critic)):
        if value is not None:
            monkeypatch.setenv(setting, value)

    assert CYCLE_CRITIC_SETTING == "CHAT_CYCLE_CRITIC" and cycle_critic_on() is (ideas == "on" and critic == " ON ")
    if ideas is None:
        assert agent_tools() is AGENT_TOOLS and agent_tools(ideas=False, cycle_critic=True) is AGENT_TOOLS


def test_the_critics_switch_alone_changes_nothing_the_agents_are_built_with(monkeypatch, mesh) -> None:
    monkeypatch.setenv(CYCLE_CRITIC_SETTING, "on")

    assert capture_mesh_declarations() == json.loads(SNAPSHOT.read_text(encoding="utf-8"))


def test_off_a_turn_keeps_nothing_of_it_and_reads_nothing_more(monkeypatch, mesh) -> None:
    monkeypatch.setattr(transcript, "thread_items", lambda _id: pytest.fail("the books were read apart"))
    monkeypatch.setattr(transcript, "thread_note", lambda _id, _today: NOTE)
    monkeypatch.setattr(turn, "TurnState", lambda **_k: pytest.fail("a search was prepared"))
    monkeypatch.setattr(transcript, "get_or_create_active_conversation", lambda: TurnContext(CONVERSATION, []))
    mesh.script("Librarian", [Reply(REPLY, 10, 1)])

    plan = turn.plan_turn(READER)
    result = asyncio.run(turn.run_turn(plan, MESSAGE, READER, open_conversation=mesh.backend().open))

    assert (plan.offered, result.reply) == ((), REPLY) and agent_tools() is AGENT_TOOLS


@pytest.mark.parametrize("switched_on", [False, True])
def test_the_catalogs_names_are_loaded_at_start_up_only_with_the_switch_on(monkeypatch, switched_on) -> None:
    from fastapi.testclient import TestClient

    from agentic_librarian.api import main

    primed = []
    monkeypatch.setattr(main, "check_migrations", lambda _manager: None)
    monkeypatch.setattr(catalog_names, "prime", lambda: primed.append(1))
    if switched_on:
        monkeypatch.setenv(IDEAS_SETTING, "on")

    with TestClient(main.app):
        pass

    assert primed == [1] * switched_on


# --- what the agents are built with -----------------------------------------------------------------------------------


@pytest.mark.parametrize("others", EVERY_POSITION, ids=lambda others: "+".join(others) or "alone")
def test_the_registry_is_the_mesh_whatever_the_other_switches_say(monkeypatch, on, others) -> None:
    for setting in others:
        monkeypatch.setenv(setting, "on")
    agents = {agent.name: agent for agent in services.create_agent_mesh().values()}
    registry = agent_tools()

    assert set(registry) == set(agents) == set(AGENT_TOOLS)
    for name in ("Librarian", "Critic"):
        assert [tool.name for tool in agents[name].tools] == [spec.name for spec in registry[name]]
        for tool, spec in zip(agents[name].tools, registry[name], strict=True):
            ours, theirs = declaration(spec), adk_declaration(tool)
            assert (ours.name, ours.description) == (theirs.name, theirs.description)
            assert [p.name for p in ours.parameters] == [p.name for p in theirs.parameters]
    librarian = [spec.name for spec in registry["Librarian"]]
    a_step = CYCLE_CRITIC_SETTING in others
    assert librarian[:2] == ["find_books", "Explorer"] and librarian.count("Critic") == (0 if a_step else 1)
    assert not {"Analyst", "get_recommendation_candidates"} & set(librarian)
    assert registry["Librarian"][0] == FunctionToolSpec(find_books)
    assert agents["Librarian"].tools[0].func.__wrapped__ is find_books
    text = prompts.ADK_LIBRARIAN_IDEAS_CRITIC_INSTRUCTION if a_step else prompts.ADK_LIBRARIAN_IDEAS_INSTRUCTION
    assert agents["Librarian"].instruction == text
    assert agents["Critic"].instruction == prompts.CRITIC_INSTRUCTION
    presenting = next(tool for tool in agents["Librarian"].tools if tool.name == "present_recommendations")
    assert ("later_volume" in presenting.description) is (SERIES_ORDER_SETTING in others)


def test_on_only_the_librarian_differs_and_its_declaration_is_the_pinned_one(on) -> None:
    captured = capture_mesh_declarations()
    before = json.loads(SNAPSHOT.read_text(encoding="utf-8"))

    assert captured == {**before, **json.loads(SNAPSHOT_IDEAS.read_text(encoding="utf-8"))}
    entry = captured["Librarian"]
    assert {name for name in entry if entry[name] != before["Librarian"][name]} == {"instruction_sha256", "tools"}
    text = prompts.ADK_LIBRARIAN_IDEAS_INSTRUCTION
    assert entry["instruction_sha256"] == hashlib.sha256(text.encode()).hexdigest()
    kept = [tool for tool in before["Librarian"]["tools"] if tool["name"] in {t["name"] for t in entry["tools"]}]
    assert entry["tools"][1:] == kept
    given = entry["tools"][0]["declaration"]["parameters_json_schema"]
    assert set(given["properties"]) == {"request", "count", "avoid", "rereads"} and given["required"] == ["request"]


def test_with_the_critic_as_a_step_the_librarian_loses_that_tool_and_nothing_else(monkeypatch, on) -> None:
    before = capture_mesh_declarations()
    monkeypatch.setenv(CYCLE_CRITIC_SETTING, "on")

    after = capture_mesh_declarations()

    assert {name for name in after if after[name] != before[name]} == {"Librarian"}
    text = prompts.ADK_LIBRARIAN_IDEAS_CRITIC_INSTRUCTION
    assert after["Librarian"] == {
        **before["Librarian"],
        "tools": [tool for tool in before["Librarian"]["tools"] if tool["name"] != "Critic"],
        "instruction_sha256": hashlib.sha256(text.encode()).hexdigest(),
    }
    assert len(after["Librarian"]["tools"]) == len(before["Librarian"]["tools"]) - 1


def test_genre_search_has_no_effect_then(monkeypatch, on) -> None:
    monkeypatch.setenv(READER_PROFILE_SETTING, "on")
    without = capture_mesh_declarations()
    monkeypatch.setenv(GENRE_SEARCH_SETTING, "on")

    assert capture_mesh_declarations() == without and genre_search_on() is False
    assert agent_tools(genre_search=True) == agent_tools(genre_search=False)


# --- whole turns on ADK -----------------------------------------------------------------------------------------------

LOOK = CallTools((("find_books", {"request": "Something tense.", "avoid": ["romance"]}),), 10, 1)
DONE = Reply(REPLY, 10, 1)


def _drive(harness: GeminiHarness, outcome: TurnOutcome | None = None):
    return drive_turn(
        harness,
        user_id=READER,
        conversation_id=CONVERSATION,
        turn_id=TURN,
        history=HISTORY_USER_FIRST,
        note=NOTE,
        message=MESSAGE,
        outcome=outcome,
    )


def _told(harness: GeminiHarness) -> dict:
    """What the Librarian was told by its first search."""
    last = [call for call in harness.received() if call.agent == "Librarian"][-1]
    (part,) = (part for _role, parts in last.contents for part in parts if part.startswith("function_response find_"))
    return json.loads(part.removeprefix("function_response find_books "))


def test_a_turn_looks_for_books_with_the_readers_own_message(mesh, on, world) -> None:
    mesh.script("Librarian", [LOOK, DONE])

    outcome = asyncio.run(_drive(mesh))

    assert (outcome.error, outcome.reply) == (None, REPLY)
    told = _told(mesh)
    assert [book["title"] for book in told["books"]] == ["Vault", "Walls"]
    assert told["the_reader_wrote"] == MESSAGE and told["to_avoid"][0]["words"] == "romance"
    (request,) = world.requests_to("Analyst")
    assert request.text.endswith(f'READER\'S MESSAGE\n"{MESSAGE}"')
    assert turn_context.search_state() is None


def test_the_screen_hears_the_steps_on_the_event_loop_and_in_order(mesh, on, world) -> None:
    """The search runs in worker threads, and the stream's queue may only be filled from the loop."""
    mesh.script("Librarian", [LOOK, DONE])
    heard: list[tuple[str, str, bool]] = []

    async def run() -> None:
        loop_thread = threading.get_ident()
        plan = turn.TurnPlan(ctx=TurnContext(CONVERSATION, []), note=NOTE, turn_id=TURN, today=TODAY)
        await turn.run_turn(
            plan,
            MESSAGE,
            READER,
            open_conversation=mesh.backend().open,
            on_event=lambda kind, detail: heard.append((kind, detail, threading.get_ident() == loop_thread)),
        )

    asyncio.run(run())

    assert heard == [
        ("agent", "Librarian", True),
        ("tool", "find_books", True),
        ("tool", "Analyst", True),
        ("tool", "get_recommendation_candidates", True),
        ("tool", "Explorer", True),
        ("tool", "enrich_and_persist_work", True),
    ]


def test_with_the_critic_as_a_step_a_turn_has_its_books_checked(monkeypatch, mesh, on, world) -> None:
    monkeypatch.setenv(CYCLE_CRITIC_SETTING, "on")
    world.critic = Says(out={"Vault": ("refused", "R1")})
    mesh.script("Librarian", [LOOK, DONE])

    outcome = asyncio.run(_drive(mesh))

    assert (outcome.error, outcome.reply) == (None, REPLY)
    told = _told(mesh)
    assert [(book["title"], book["why_it_suits"]) for book in told["books"]] == [("Walls", "Walls is one for you.")]
    assert told["left_out"] == {"the Critic: has something they want to avoid": 1}
    (request,) = world.requests_to("Critic")
    assert f'READER\'S MESSAGE\n"{MESSAGE}"' in request.text and "R1. romance" in request.text


def test_the_search_hears_of_the_books_offered_before(monkeypatch, mesh, on, world) -> None:
    item = {"work_id": str(uuid4()), "title": "Dragons of Ash", "authors": ["Fay Holt"], "outcome": "saved"}
    monkeypatch.setattr(transcript, "thread_items", lambda _conversation: [item])
    monkeypatch.setattr(transcript, "get_or_create_active_conversation", lambda: TurnContext(CONVERSATION, []))
    mesh.script("Librarian", [LOOK, DONE])

    plan = turn.plan_turn(READER, today=TODAY)
    asyncio.run(turn.run_turn(plan, MESSAGE, READER, open_conversation=mesh.backend().open))

    assert plan.offered == (item,) and "Dragons of Ash" in plan.note
    assert '- "Dragons of Ash" by Fay Holt | saved' in world.requests_to("Analyst")[0].text


def test_a_plan_whose_books_cannot_be_read_still_looks_for_books(monkeypatch, on) -> None:
    def fail(_conversation) -> None:
        raise RuntimeError("no database")

    monkeypatch.setattr(transcript, "thread_items", fail)
    monkeypatch.setattr(transcript, "get_or_create_active_conversation", lambda: TurnContext(CONVERSATION, []))

    plan = turn.plan_turn(READER, today=TODAY)

    assert (plan.note, plan.offered) == (transcript.build_note(None, TODAY), ())


@pytest.mark.parametrize("told", [False, True])
def test_the_critic_is_told_what_was_found_and_refused_only_with_the_brief(monkeypatch, mesh, on, world, told) -> None:
    """`CHAT_AGENT_BRIEF` took it from two tools that the Librarian no longer holds."""
    if told:
        monkeypatch.setenv(AGENT_BRIEF_SETTING, "on")
    searched: list[dict] = []
    monkeypatch.setattr(
        "agentic_librarian.mcp.server.search_catalog",
        lambda tropes, styles, limit, exclude_tropes, exclude_styles: (
            searched.append({"exclude_tropes": exclude_tropes}) or type("Found", (), {"rows": []})()
        ),
    )
    mesh.script("Librarian", [LOOK, CallTools((("Critic", {"request": "Does Walls suit?"}),), 10, 1), DONE])
    mesh.script(
        "Critic", [CallTools((("search_internal_database", {"target_tropes": ["x"]}),), 10, 1), Reply("Yes.", 10, 1)]
    )

    outcome = asyncio.run(_drive(mesh))

    assert outcome.error is None
    request = next(call.contents[0][1][0] for call in mesh.received() if call.agent == "Critic")
    if not told:
        assert request == "Does Walls suit?" and searched == [{"exclude_tropes": None}]
        return
    block = request.removeprefix("Does Walls suit?\n\n").splitlines()
    assert block[0] == BLOCK_HEADER and block[-1] == BLOCK_FOOTER
    assert "Avoid (a book that matches one is out): romance" in block
    assert f'- "Vault" by Ada Vane | work_id={key("Vault")} | new' in block
    assert f'- "Walls" by Wil Webb | work_id={key("Walls")} | new' in block
    assert next(line for line in block if line.startswith("Looking for: ")).startswith("Looking for: The Heist")
    assert "Genre: heist novel; siege story; garden memoir" in block
    assert searched == [{"exclude_tropes": ["romance"]}]


@pytest.mark.parametrize("critic", [False, True])
def test_every_call_of_the_turn_is_metered_for_the_reader_and_the_conversation(
    monkeypatch, mesh, on, world, critic
) -> None:
    """The provider's own function this time, on Google's library with a fake connection."""
    if critic:
        monkeypatch.setenv(CYCLE_CRITIC_SETTING, "on")

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        text = '{"books": []}' if "tools" in body else THREE.model_dump_json()
        if "best_first" in request.content.decode():  # the format of the Critic's answer
            text = Says().answer(body["contents"][0]["parts"][0]["text"]).model_dump_json()
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": text}], "role": "model"}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3},
                "modelVersion": "gemini-3.5-flash-lite",
            },
        )

    client = genai.Client(
        api_key="not-a-key",
        http_options=types.HttpOptions(httpx_client=httpx.Client(transport=httpx.MockTransport(answer))),
    )
    monkeypatch.setattr(gemini_helper, "_client", lambda: client)
    monkeypatch.setattr(helpers, "_registered", lambda _provider: gemini_helper.run)
    mesh.script("Librarian", [LOOK, DONE])

    outcome = asyncio.run(_drive(mesh))

    assert outcome.error is None and [book["title"] for book in _told(mesh)["books"]] == ["Vault"]
    rows = adk_scripted.row_tuples(outcome.rows)
    assert len(rows) == 2 + 1 + 3 + critic  # the Librarian's two calls, the Analyst's one, the web's three
    assert ("why_it_suits" in _told(mesh)["books"][0]) is critic
    assert {(user, conversation) for *_rest, user, conversation, _key in rows} == {(READER, CONVERSATION)}
    assert [row[1:4] for row in rows].count(("gemini-3.5-flash-lite", 7, 3)) == 4 + critic


def test_a_reader_who_leaves_stops_the_search_behind_the_tool(mesh, on, world) -> None:
    released = threading.Event()
    world.before = lambda what, _detail: released.wait(20) if what == "analyst" else None
    mesh.script("Librarian", [LOOK, DONE])
    outcome = TurnOutcome()

    async def leave() -> None:
        task = asyncio.create_task(_drive(mesh, outcome))
        while not world.asked:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(asyncio.wait_for(leave(), timeout=20))
    released.set()

    assert wait_for(lambda: not [t for t in threading.enumerate() if t.name.startswith(("find-books", "helper-"))])
    assert len(world.asked) == 1 and world.stored == [] and outcome.stored == [] and outcome.closed == 1
