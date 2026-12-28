"""The brief in whole turns on ADK, with scripted models (GH #182).

Off, a helper is told the date alone, and only the Explorer (`test_todays_date.py`): the pinned
declarations, prompt hashes and golden turns say so for the web chat's configuration, and the first
tests here for the rest. On,
the only thing a model is shown that it was not before is the block behind a helper's request, and
the only thing a tool is asked for is the Critic's searches with the turn's exclusions. No model,
network or database; the text of the block is pinned in `test_agent_brief.py`.
"""

from __future__ import annotations

import asyncio
import json
import threading
from uuid import UUID, uuid4

import pytest

from agentic_librarian.agents import candidates, services
from agentic_librarian.agents.switches import (
    AGENT_BRIEF_SETTING,
    GENRE_SEARCH_SETTING,
    READER_PROFILE_SETTING,
    agent_brief_on,
)
from agentic_librarian.agents.tool_registry import AGENT_TOOLS, FunctionToolSpec, agent_tools
from agentic_librarian.chat import brief as briefs
from agentic_librarian.chat import transcript, turn
from agentic_librarian.chat.brief import BLOCK_FOOTER, BLOCK_HEADER
from agentic_librarian.chat.thread_note import date_line
from agentic_librarian.chat.transcript import TurnContext
from agentic_librarian.core import turn_context
from agentic_librarian.core.user_context import get_required_user_id
from agentic_librarian.mcp import server
from test.unit import adk_scripted
from test.unit.chat_conformance import (
    CONVERSATION,
    HISTORY_USER_FIRST,
    MESSAGE,
    NOTE,
    REPLY,
    TODAY,
    TURN,
    USER,
    CallTools,
    Reply,
    TurnOutcome,
    drive_turn,
    full_mesh_script,
)
from test.unit.conformance_gemini import GeminiHarness
from test.unit.test_adk_mesh_declarations import (
    SNAPSHOT,
    SNAPSHOT_GENRE_SEARCH,
    SNAPSHOT_READER_PROFILE,
    capture_mesh_declarations,
)

USER_B = UUID("00000000-0000-4000-8000-0000000000b2")
SIGNAL = {"id": "11111111-aaaa-4aaa-8aaa-000000000001", "title": "The Quiet Signal", "authors": ["Ada Vane"]}
HARBOUR = {"id": "11111111-aaaa-4aaa-8aaa-000000000002", "title": "Harbour of Glass", "authors": ["Ben Okoro"]}
ANSWER = {"tropes": ["First Contact"], "styles": ["Weighty"], "session_constraints": ["high fantasy setting"]}
SEARCHES = ("get_recommendation_candidates", "search_internal_database")
LOOK_UP = "enrich_and_persist_work"


# --- the harness: the real mesh and the real tools, down to the catalog search ------------------------


@pytest.fixture
def mesh(monkeypatch: pytest.MonkeyPatch) -> GeminiHarness:
    harness = GeminiHarness()
    harness.install(monkeypatch)
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())
    monkeypatch.setattr(candidates, "get_read_status", lambda _ids: {})
    return harness


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """What each catalog search ran with, whichever tool it came through. Finds one book."""
    calls: list[dict] = []

    def search_catalog(
        target_tropes: list[str],
        target_styles: list[str] | None = None,
        limit: int = 10,
        exclude_tropes: list[str] | None = None,
        exclude_styles: list[str] | None = None,
        target_genres: list[str] | None = None,
    ) -> server.CatalogSearch:
        calls.append(
            {
                "for": target_tropes[0],
                "tropes": exclude_tropes,
                "styles": exclude_styles,
                "genres": target_genres,
                "user": get_required_user_id(),
            }
        )
        return server.CatalogSearch(rows=[dict(SIGNAL)], unknown_genres=[])

    monkeypatch.setattr(server, "search_catalog", search_catalog)
    monkeypatch.setattr(candidates, "search_catalog", search_catalog)
    return calls


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(AGENT_BRIEF_SETTING, "on")


def _call(name: str, **arguments: object) -> CallTools:
    return CallTools(((name, arguments),), 10, 1)


ASK_ANALYST = _call("Analyst", request="something like that")
SEARCH = _call("get_recommendation_candidates", target_tropes=["librarian"], exclude_tropes=["high fantasy setting"])
ASK_CRITIC = _call("Critic", request="Rank The Quiet Signal.")
ANSWERED = Reply(json.dumps(ANSWER), 10, 1)
DONE = Reply(REPLY, 10, 1)


def _drive(harness: GeminiHarness, user: UUID = USER, message: str = MESSAGE, turn_id: UUID = TURN) -> object:
    return drive_turn(
        harness,
        user_id=user,
        conversation_id=CONVERSATION,
        turn_id=turn_id,
        history=HISTORY_USER_FIRST,
        note=NOTE,
        message=message,
    )


def _run(harness: GeminiHarness) -> TurnOutcome:
    outcome = asyncio.run(_drive(harness))
    assert outcome.error is None and outcome.reply == REPLY
    leftovers = {agent: script for agent, script in adk_scripted.SCRIPTS.items() if script}
    assert not leftovers
    return outcome


def _request_to(harness: GeminiHarness, agent: str) -> list[str]:
    """The request each run of a helper opened with, in order."""
    return [
        call.contents[0][1][0]
        for call in harness.received()
        if call.agent == agent and len(call.contents) == 1 and call.contents[0][0] == "user"
    ]


# --- off: nothing differs -----------------------------------------------------------------------------


@pytest.mark.parametrize(("setting", "expected"), [(None, False), ("", False), ("true", False), (" ON ", True)])
def test_only_the_word_on_switches_it_on(monkeypatch, setting, expected) -> None:
    if setting is not None:
        monkeypatch.setenv(AGENT_BRIEF_SETTING, setting)
    assert AGENT_BRIEF_SETTING == "CHAT_AGENT_BRIEF" and agent_brief_on() is expected


@pytest.mark.parametrize("genres", [False, True])
def test_off_the_agents_hold_the_very_functions_they_held(monkeypatch, mesh, genres) -> None:
    if genres:
        monkeypatch.setenv(READER_PROFILE_SETTING, "on")
        monkeypatch.setenv(GENRE_SEARCH_SETTING, "on")
    monkeypatch.setattr(briefs, "librarians_search", lambda _fn: pytest.fail("a tool was wrapped"))
    monkeypatch.setattr(briefs, "critics_search", lambda _fn: pytest.fail("a tool was wrapped"))
    monkeypatch.setattr(briefs, "librarians_look_up", lambda _fn: pytest.fail("a tool was wrapped"))
    agents = services.create_agent_mesh()
    suffix = "_with_genres" if genres else ""
    for agent, names in (("librarian", SEARCHES[:1]), ("critic", SEARCHES)):
        functions = {t.name: t.func.__wrapped__ for t in agents[agent].tools if hasattr(t, "func")}
        for name in names:
            assert functions[name] is getattr(server, name + suffix)
        assert functions.get(LOOK_UP) is (server.enrich_and_persist_work if agent == "librarian" else None)
    # One callback stays: it hands the Explorer the date.
    assert {name: agent.before_tool_callback for name, agent in agents.items() if agent.before_tool_callback} == {
        "librarian": services._tell_the_helper
    }
    assert not [name for name, agent in agents.items() if agent.after_tool_callback]
    assert genres or agent_tools() is AGENT_TOOLS


def test_off_a_turn_keeps_no_brief_and_calls_nothing_of_it(monkeypatch, mesh, ran) -> None:
    for name in ("note_answer", "_run"):
        monkeypatch.setattr(briefs, name, lambda *_a, **_k: pytest.fail("the brief was used"))
    monkeypatch.setattr(turn, "Brief", lambda **_k: pytest.fail("a brief was started"))
    monkeypatch.setattr(transcript, "thread_items", lambda _id: pytest.fail("the books were read apart"))
    monkeypatch.setattr(transcript, "thread_note", lambda _id, _today: NOTE)
    monkeypatch.setattr(
        transcript, "get_or_create_active_conversation", lambda: TurnContext(conversation_id=CONVERSATION, history=[])
    )
    mesh.script("Librarian", [ASK_ANALYST, SEARCH, ASK_CRITIC, DONE])
    mesh.script("Analyst", [ANSWERED])
    mesh.script("Critic", [_call(SEARCHES[1], target_tropes=["critic"]), Reply("It.", 10, 1)])

    plan = turn.plan_turn(USER)
    result = asyncio.run(turn.run_turn(plan, MESSAGE, USER, open_conversation=mesh.backend().open))

    assert (plan.note, plan.offered, result.brief) == (NOTE, (), None)
    assert _request_to(mesh, "Critic") == ["Rank The Quiet Signal."]
    assert [(c["for"], c["tropes"]) for c in ran] == [("librarian", ["high fantasy setting"]), ("critic", None)]


# --- on: what the models are shown of their tools and instructions --------------------------------------

_POSITIONS = {
    "off": ((), ()),
    "reader_profile": ((READER_PROFILE_SETTING,), (SNAPSHOT_READER_PROFILE,)),
    "genre_search": ((READER_PROFILE_SETTING, GENRE_SEARCH_SETTING), (SNAPSHOT_GENRE_SEARCH,)),
}


@pytest.mark.parametrize("position", _POSITIONS)
def test_on_every_instruction_and_tool_declaration_is_the_pinned_one(monkeypatch, mesh, on, position) -> None:
    settings, changed = _POSITIONS[position]
    for setting in settings:
        monkeypatch.setenv(setting, "on")
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    for file in changed:
        expected |= json.loads(file.read_text(encoding="utf-8"))
    assert capture_mesh_declarations() == expected


@pytest.mark.parametrize("position", _POSITIONS)
def test_on_the_registry_holds_the_functions_the_agents_hold(monkeypatch, mesh, position) -> None:
    for setting in _POSITIONS[position][0]:
        monkeypatch.setenv(setting, "on")
    unwrapped = agent_tools()
    monkeypatch.setenv(AGENT_BRIEF_SETTING, "on")
    agents = {agent.name: agent for agent in services.create_agent_mesh().values()}
    wrapped = []
    for name, specs in agent_tools().items():
        assert [s.name for s in specs if hasattr(s, "name")] == [s.name for s in unwrapped[name] if hasattr(s, "name")]
        for tool, spec, before in zip(agents[name].tools, specs, unwrapped[name], strict=True):
            if not isinstance(spec, FunctionToolSpec):
                assert spec == before
                continue
            if name == "Analyst" or spec.name not in ("recall_pitches", "get_to_read_list", "check_reading_history"):
                assert tool.func.__wrapped__ is spec.fn, f"{name}.{spec.name}"  # the harness records those three
            if spec != before:
                assert spec.fn.__wrapped__ is before.fn  # whichever variant the other switches chose
                wrapped.append((name, spec.name))
    assert sorted(wrapped) == [
        ("Critic", SEARCHES[0]),
        ("Critic", SEARCHES[1]),
        ("Librarian", LOOK_UP),
        ("Librarian", SEARCHES[0]),
    ]
    assert agent_tools(agent_brief=False) == unwrapped


def test_on_a_turn_shows_the_models_the_blocks_and_nothing_else(monkeypatch, mesh) -> None:
    """The scripted turn of the golden tests, off and on: every model call is compared whole. Off,
    the Explorer has a block with the date in it; on, it still has one block and one date."""
    dated = f"{BLOCK_HEADER}\n{date_line(TODAY)}\n"
    full_mesh_script(mesh)
    off = asyncio.run(_drive(mesh))
    before = mesh.received()
    adk_scripted.RECEIVED.clear()
    monkeypatch.setenv(AGENT_BRIEF_SETTING, "on")
    full_mesh_script(mesh)

    outcome = asyncio.run(_drive(mesh))

    assert (outcome.reply, outcome.error, outcome.events) == (off.reply, None, off.events)
    assert outcome.stored == off.stored and outcome.tool_seen == off.tool_seen
    assert adk_scripted.row_tuples(outcome.rows) == adk_scripted.row_tuples(off.rows)
    after = mesh.received()
    assert [r.agent for r in after] == [r.agent for r in before] and len(after) == 8
    told = []
    for old, new in zip(before, after, strict=True):
        assert new.system_instruction == old.system_instruction
        if new.contents == old.contents:
            continue
        (role, (request,)), *rest = new.contents
        (old_role, (old_request,)), *old_rest = old.contents
        assert (role, rest) == (old_role, old_rest)
        typed = old_request
        if new.agent == "Explorer":
            typed = old_request.removesuffix(f"\n\n{dated}{BLOCK_FOOTER}")
            assert typed != old_request and request.startswith(f"{typed}\n\n{dated}The reader wrote")
        assert request.startswith(f"{typed}\n\n{BLOCK_HEADER}\n") and request.endswith(f"\n{BLOCK_FOOTER}")
        assert (request.count(BLOCK_HEADER), request.count("Today's date")) == (1, int(new.agent == "Explorer"))
        told.append(new.agent)
    # The Critic answers in two calls. The Analyst has no offered book to hear of; the Librarian's
    # own history holds what it wrote, so it is among the calls that are equal.
    assert told == ["Critic", "Critic", "Explorer"]


# --- on: a whole turn -----------------------------------------------------------------------------------


def test_the_critic_is_told_and_its_searches_keep_to_the_turns_exclusions(mesh, ran, on) -> None:
    mesh.script("Librarian", [ASK_ANALYST, SEARCH, ASK_CRITIC, DONE])
    mesh.script("Analyst", [ANSWERED])
    mesh.script(
        "Critic",
        [
            CallTools(
                (
                    (SEARCHES[1], {"target_tropes": ["critic-1"]}),
                    (SEARCHES[0], {"target_tropes": ["critic-2"], "exclude_tropes": ["gore"]}),
                ),
                10,
                1,
            ),
            Reply("The Quiet Signal.", 10, 1),
        ],
    )

    _run(mesh)

    assert _request_to(mesh, "Critic") == [
        "\n".join(
            [
                "Rank The Quiet Signal.",
                "",
                BLOCK_HEADER,
                f'The reader wrote: "{MESSAGE}"',
                "Looking for: First Contact",
                "Style: Weighty",
                "Avoid (a book that matches one is out): high fantasy setting",
                "Books found this turn. Open one with get_work_details and its work_id:",
                f'- "The Quiet Signal" by Ada Vane | work_id={SIGNAL["id"]} | new',
                BLOCK_FOOTER,
            ]
        )
    ]
    by_target = {c["for"]: (c["tropes"], c["styles"]) for c in ran}
    assert by_target == {
        "librarian": (["high fantasy setting"], None),
        "critic-1": (["high fantasy setting"], None),
        "critic-2": (["gore", "high fantasy setting"], None),
    }
    # The Librarian reads its own call back, and the Critic its own: the block and the exclusions
    # were added behind both.
    librarian = [
        part for r in mesh.received() if r.agent == "Librarian" for _role, parts in r.contents for part in parts
    ]
    assert 'function_call Critic {"request": "Rank The Quiet Signal."}' in librarian
    assert not [part for part in librarian if BLOCK_HEADER in part]
    critic = [part for r in mesh.received() if r.agent == "Critic" for _role, parts in r.contents for part in parts]
    assert f'function_call {SEARCHES[1]} {{"target_tropes": ["critic-1"]}}' in critic


def test_the_next_turn_starts_with_an_empty_brief(mesh, ran, on) -> None:
    mesh.script("Librarian", [ASK_ANALYST, SEARCH, DONE, ASK_CRITIC, DONE])
    mesh.script("Analyst", [ANSWERED])
    mesh.script("Critic", [_call(SEARCHES[1], target_tropes=["critic"]), Reply("It.", 10, 1)])

    first = asyncio.run(_drive(mesh))
    second = asyncio.run(_drive(mesh, turn_id=uuid4(), message="And now?"))

    assert (first.error, second.error) == (None, None)
    assert _request_to(mesh, "Critic") == [
        f'Rank The Quiet Signal.\n\n{BLOCK_HEADER}\nThe reader wrote: "And now?"\n{BLOCK_FOOTER}'
    ]
    assert ran[-1]["for"] == "critic" and ran[-1]["tropes"] is None
    assert turn_context.current_brief.get() is None


def test_a_book_the_librarian_looks_up_is_listed_for_the_critic(monkeypatch, mesh, on) -> None:
    """The real tool, down to the look-up itself."""
    monkeypatch.setattr(server.two_phase, "enrich_fast", lambda *_args: (UUID(HARBOUR["id"]), False))
    mesh.script("Librarian", [_call(LOOK_UP, title=HARBOUR["title"], author=HARBOUR["authors"][0]), ASK_CRITIC, DONE])
    mesh.script("Critic", [Reply("It.", 10, 1)])
    _run(mesh)
    (request,) = _request_to(mesh, "Critic")
    assert (
        f'- "Harbour of Glass" by Ben Okoro | work_id={HARBOUR["id"]}'
        " | looked up by title, reading history not checked\n"
    ) in request


def test_a_specialist_that_answers_in_prose_costs_only_its_targets(mesh, ran, on) -> None:
    """GH #279: the error the Librarian gets for a prose answer is no answer of the Analyst's."""
    mesh.script("Librarian", [ASK_ANALYST, ASK_CRITIC, DONE])
    mesh.script("Analyst", [Reply("I would rather chat.", 10, 1)])
    mesh.script("Critic", [Reply("It.", 10, 1)])
    _run(mesh)
    (request,) = _request_to(mesh, "Critic")
    assert "Looking for" not in request and "rather chat" not in request and BLOCK_HEADER in request


def test_genre_search_moves_up_no_kind_the_reader_asked_to_avoid(monkeypatch, mesh, ran, on) -> None:
    monkeypatch.setenv(READER_PROFILE_SETTING, "on")
    monkeypatch.setenv(GENRE_SEARCH_SETTING, "on")
    wanted = {"target_genres": ["High Fantasy", "Science Fiction"]}
    mesh.script(
        "Librarian",
        [
            _call(
                SEARCHES[0],
                target_tropes=["librarian"],
                exclude_tropes=["high fantasy setting"],
                target_genres=wanted["target_genres"],
            ),
            ASK_CRITIC,
            DONE,
        ],
    )
    mesh.script("Critic", [_call(SEARCHES[1], target_tropes=["critic"], **wanted), Reply("It.", 10, 1)])
    _run(mesh)
    assert [(c["for"], c["tropes"], c["genres"]) for c in ran] == [
        ("librarian", ["high fantasy setting"], ["Science Fiction"]),
        ("critic", ["high fantasy setting"], ["Science Fiction"]),
    ]


@pytest.mark.parametrize("genres", [False, True])
def test_with_the_brief_off_genres_go_to_the_search_as_asked(monkeypatch, mesh, ran, genres) -> None:
    """Answer 7 comes with the brief: genre search alone is what the comparison of #334 measures."""
    monkeypatch.setenv(READER_PROFILE_SETTING, "on")
    monkeypatch.setenv(GENRE_SEARCH_SETTING, "on")
    asked = {"target_genres": ["High Fantasy"]} if genres else {}
    mesh.script(
        "Librarian", [_call(SEARCHES[0], target_tropes=["x"], exclude_tropes=["high fantasy setting"], **asked), DONE]
    )
    _run(mesh)
    assert [c["genres"] for c in ran] == [asked.get("target_genres")]


# --- on: calls at the same time ---------------------------------------------------------------------------


def test_two_hand_overs_at_once_each_get_their_own_block(mesh, ran, on) -> None:
    both = CallTools((("Critic", {"request": "Rank them."}), ("Explorer", {"request": "New ones."})), 10, 1)
    mesh.script("Librarian", [SEARCH, both, DONE])
    mesh.script("Critic", [Reply("It.", 10, 1)])
    mesh.script("Explorer", [Reply('{"books": []}', 10, 1)])
    _run(mesh)
    (critic,), (explorer,) = _request_to(mesh, "Critic"), _request_to(mesh, "Explorer")
    assert critic.startswith("Rank them.\n\n") and explorer.startswith("New ones.\n\n")
    assert "work_id=" in critic and "only compares with" not in critic
    assert "work_id=" not in explorer and "only compares with" in explorer
    assert all("Avoid (a book that matches one is out): high fantasy setting" in text for text in (critic, explorer))


def test_a_search_that_is_still_running_has_already_said_what_to_avoid(monkeypatch, mesh, ran, on) -> None:
    """The Librarian searches and calls the Critic in one step, and the Critic searches before the
    Librarian's search is back."""
    critic_searched = threading.Event()
    waiting = server.search_catalog

    def search_catalog(target_tropes: list[str], *args: object, **kwargs: object) -> server.CatalogSearch:
        if target_tropes == ["librarian"]:
            assert critic_searched.wait(timeout=10)
        found = waiting(target_tropes, *args, **kwargs)
        if target_tropes == ["critic"]:
            critic_searched.set()
        return found

    monkeypatch.setattr(server, "search_catalog", search_catalog)
    mesh.script("Librarian", [CallTools((*SEARCH.calls, *ASK_CRITIC.calls), 10, 1), DONE])
    mesh.script("Critic", [_call(SEARCHES[1], target_tropes=["critic"]), Reply("It.", 10, 1)])
    _run(mesh)
    assert [(c["for"], c["tropes"]) for c in ran] == [
        ("critic", ["high fantasy setting"]),
        ("librarian", ["high fantasy setting"]),
    ]


def test_two_readers_turns_at_once_do_not_mix(monkeypatch, mesh, on) -> None:
    """Both Librarians search away from something else, both Critics from nothing. The searches wait
    for each other, so both turns are in flight and the scripts are used up in step. Which reader
    gets which of the Librarian's two scripted searches is chance, so it is read off the search."""
    book = {USER: SIGNAL, USER_B: HARBOUR}
    together = {"librarian": threading.Barrier(2, timeout=10), "critic": threading.Barrier(2, timeout=10)}
    ran: dict[str, dict[UUID, list[str] | None]] = {"librarian": {}, "critic": {}}

    def search_catalog(targets, _styles, _limit, exclude_tropes, *_rest) -> server.CatalogSearch:
        together[targets[0]].wait()
        user = get_required_user_id()
        ran[targets[0]][user] = exclude_tropes
        return server.CatalogSearch(rows=[dict(book[user])], unknown_genres=[])

    monkeypatch.setattr(server, "search_catalog", search_catalog)
    searches = [
        _call(SEARCHES[0], target_tropes=["librarian"], exclude_tropes=[avoid]) for avoid in ("love triangle", "gore")
    ]
    mesh.script("Librarian", [*searches, ASK_CRITIC, ASK_CRITIC, DONE, DONE])
    mesh.script("Critic", [_call(SEARCHES[1], target_tropes=["critic"])] * 2 + [Reply("It.", 10, 1)] * 2)

    async def both() -> list[TurnOutcome]:
        return await asyncio.gather(
            _drive(mesh, USER, "Mine, please."), _drive(mesh, USER_B, "The other one.", uuid4())
        )

    outcomes = asyncio.run(both())

    assert [(o.error, o.reply) for o in outcomes] == [(None, REPLY)] * 2
    assert sorted(ran["librarian"].values()) == [["gore"], ["love triangle"]]
    assert ran["critic"] == ran["librarian"]
    requests = _request_to(mesh, "Critic")
    assert len(requests) == 2
    for user, other, words in ((USER, USER_B, "Mine, please."), (USER_B, USER, "The other one.")):
        (own,) = (text for text in requests if words in text)
        assert book[user]["id"] in own and book[other]["id"] not in own
        assert ran["librarian"][user][0] in own and ran["librarian"][other][0] not in own
    assert turn_context.current_brief.get() is None


# --- on: the Interactions API path of the eval ------------------------------------------------------------


def test_with_the_interactions_api_the_helpers_are_told_the_same(monkeypatch, mesh, ran, on) -> None:
    """The Librarian's model calls go another way (GH #193); its tools, the hand-overs among them,
    run in the same ADK flow. Scripted: the API itself is not called. What ADK would send to it is
    read with ADK's own function."""
    from google.adk.models import interactions_utils

    from agentic_librarian.chat.interactions import INTERACTIONS_API_SETTING, allow_interactions_api

    continued: list[tuple] = []

    class OnInteractions(adk_scripted.ScriptedGemini):
        async def generate_content_async(self, llm_request, stream=False):
            sent = llm_request.contents
            if llm_request.previous_interaction_id:
                sent = interactions_utils._get_latest_user_contents(sent)
            continued.append((llm_request.previous_interaction_id, repr(sent)))
            async for answer in super().generate_content_async(llm_request, stream):
                yield answer

    allow_interactions_api()
    monkeypatch.setenv(INTERACTIONS_API_SETTING, "on")
    monkeypatch.setattr(
        services, "_interactions_gemini", lambda name: OnInteractions(model=name, use_interactions_api=True)
    )
    mesh.script("Librarian", [ASK_ANALYST, SEARCH, ASK_CRITIC, DONE])
    for number, answer in enumerate(adk_scripted.SCRIPTS["Librarian"]):
        answer.interaction_id = f"int-{number}"
    mesh.script("Analyst", [ANSWERED])
    mesh.script("Critic", [_call(SEARCHES[1], target_tropes=["critic"]), Reply("It.", 10, 1)])

    _run(mesh)

    (request,) = _request_to(mesh, "Critic")
    assert "Looking for: First Contact" in request and SIGNAL["id"] in request
    assert ran[-1]["for"] == "critic" and ran[-1]["tropes"] == ["high fantasy setting"]
    # Each of the Librarian's calls went on from the one before, and none carries the block.
    assert [previous for previous, _sent in continued] == [None, "int-0", "int-1", "int-2"]
    assert not [sent for _previous, sent in continued if "FROM THE APP" in sent]


# --- on: a failure costs the block, never the turn ----------------------------------------------------------


@pytest.mark.parametrize("broken", ["_block", "_texts", "_standing", "_arguments"])
def test_a_failure_anywhere_leaves_the_turn_as_it_is_today(monkeypatch, caplog, mesh, ran, on, broken) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise ValueError(f"about {MESSAGE}")

    monkeypatch.setattr(briefs, broken, fail)
    mesh.script("Librarian", [ASK_ANALYST, SEARCH, ASK_CRITIC, DONE])
    mesh.script("Analyst", [ANSWERED])
    mesh.script("Critic", [_call(SEARCHES[1], target_tropes=["critic"]), Reply("It.", 10, 1)])

    outcome = _run(mesh)

    assert outcome.stored[-1][2] == REPLY
    assert [c["for"] for c in ran] == ["librarian", "critic"]
    assert ran[0]["tropes"] == ["high fantasy setting"]
    (request,) = _request_to(mesh, "Critic")
    assert request.startswith("Rank The Quiet Signal.")
    if broken == "_block":
        assert request == "Rank The Quiet Signal."
    lines = [r.getMessage() for r in caplog.records if r.name == briefs.__name__]
    assert lines and all("ValueError" in line and MESSAGE not in line for line in lines)
    assert not [r for r in caplog.records if r.name == briefs.__name__ and r.exc_info]


# --- the plan and the result --------------------------------------------------------------------------------

ITEM = {"work_id": SIGNAL["id"], "title": "Dragons of Ash", "authors": ["Fay Holt"], "outcome": "marked Not for me"}
OLDER = {"work_id": HARBOUR["id"], "title": "The Tin Orchard", "authors": ["Gus Penn"], "outcome": "no response yet"}


def test_the_plan_reads_the_note_and_the_brief_from_the_same_books(monkeypatch, on) -> None:
    reads = []
    monkeypatch.setattr(transcript, "thread_items", lambda conversation: reads.append(conversation) or [ITEM, OLDER])
    monkeypatch.setattr(
        transcript, "get_or_create_active_conversation", lambda: TurnContext(conversation_id=CONVERSATION, history=[])
    )
    plan = turn.plan_turn(USER)
    assert reads == [CONVERSATION] and plan.offered == (ITEM, OLDER)
    assert "Dragons of Ash" in plan.note and plan.note == transcript.build_note([ITEM, OLDER], plan.today)


def test_a_plan_whose_books_cannot_be_read_still_runs(monkeypatch, on) -> None:
    def fail(_conversation: UUID) -> None:
        raise RuntimeError("no database")

    monkeypatch.setattr(transcript, "thread_items", fail)
    monkeypatch.setattr(
        transcript, "get_or_create_active_conversation", lambda: TurnContext(conversation_id=CONVERSATION, history=[])
    )
    plan = turn.plan_turn(USER)
    assert (plan.note, plan.offered) == (transcript.build_note(None, plan.today), ())


def test_every_helper_hears_of_the_offered_books_and_the_result_carries_the_brief(mesh, ran, on) -> None:
    asks = [_call(agent, request="Go.") for agent in ("Analyst", "Explorer", "Critic")]
    mesh.script("Librarian", [*asks, DONE])
    mesh.script("Analyst", [ANSWERED])
    mesh.script("Explorer", [Reply('{"books": []}', 10, 1)])
    mesh.script("Critic", [_call(SEARCHES[1], target_tropes=["critic"], exclude_styles=["Bleak"]), Reply("It.", 10, 1)])
    plan = turn.TurnPlan(
        ctx=TurnContext(conversation_id=CONVERSATION, history=[]), note=NOTE, turn_id=TURN, offered=(ITEM,)
    )

    result = asyncio.run(turn.run_turn(plan, MESSAGE, USER, open_conversation=mesh.backend().open))

    for agent in ("Analyst", "Explorer", "Critic"):
        (request,) = _request_to(mesh, agent)
        assert '- "Dragons of Ash" by Fay Holt | marked Not for me' in request, agent
    assert result.brief.offered == (ITEM,) and result.brief.targets.tropes == ("First Contact",)
    assert result.brief.searches == [briefs.Search("Critic", SEARCHES[1], (), ("Bleak",), ())]
