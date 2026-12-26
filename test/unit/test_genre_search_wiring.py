"""The agents behind `CHAT_GENRE_SEARCH` (GH #334).

What the mesh is in each position is pinned whole by `test_adk_mesh_declarations.py`. Here: which
functions run behind the tool names, the one-shot pipeline, the backend that ignores the switch,
and one scripted turn in which genres travel from the profile to both searches (no network, no
key, no database).
"""

from __future__ import annotations

import asyncio
import json

import pytest

from agentic_librarian.agents import genre_list, prompts, style_tags
from agentic_librarian.agents.schemas import CriticVerdict, Targets, TargetsWithGenres
from agentic_librarian.agents.switches import GENRE_SEARCH_SETTING, READER_PROFILE_SETTING
from agentic_librarian.mcp import server
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY
from test.reader_profile_fakes import inputs, rare_kind
from test.unit import adk_scripted
from test.unit.chat_conformance import (
    CONVERSATION,
    HISTORY_USER_FIRST,
    MESSAGE,
    NOTE,
    REPLY,
    TURN,
    USER,
    CallTools,
    Reply,
    drive_turn,
)
from test.unit.conformance_gemini import GeminiHarness

VARIANTS = {
    "search_internal_database": server.search_internal_database_with_genres,
    "get_recommendation_candidates": server.get_recommendation_candidates_with_genres,
    "get_reader_profile": server.get_reader_profile_with_genres,
}


def _switch(monkeypatch: pytest.MonkeyPatch, *, profile: bool, genres: bool) -> None:
    for setting, on in ((READER_PROFILE_SETTING, profile), (GENRE_SEARCH_SETTING, genres)):
        if on:
            monkeypatch.setenv(setting, "on")
        else:
            monkeypatch.delenv(setting, raising=False)


@pytest.fixture
def adk_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "test-adk-key")


def _mesh() -> dict:
    from agentic_librarian.agents.services import create_agent_mesh

    return create_agent_mesh()


def _functions(agent: object) -> dict:
    return {t.name: t.func.__wrapped__ for t in agent.tools if hasattr(t, "func")}


# --- which functions run ------------------------------------------------------------------------------


@pytest.mark.parametrize(("profile", "genres"), [(False, False), (False, True), (True, False)])
def test_without_both_switches_every_tool_is_the_one_it_was(monkeypatch, adk_key, profile, genres) -> None:
    _switch(monkeypatch, profile=profile, genres=genres)
    mesh = _mesh()
    for agent in ("librarian", "critic", "analyst"):
        for name, function in _functions(mesh[agent]).items():
            assert function is getattr(server, name), f"{agent}.{name}"
    assert mesh["analyst"].output_schema is Targets
    assert mesh["librarian"].instruction == prompts.ADK_LIBRARIAN_INSTRUCTION
    assert mesh["critic"].instruction == prompts.CRITIC_INSTRUCTION


def test_with_both_switches_the_search_tools_and_the_profile_are_the_ones_with_genres(monkeypatch, adk_key) -> None:
    _switch(monkeypatch, profile=True, genres=True)
    mesh = _mesh()
    replaced = {}
    for agent in ("librarian", "critic", "analyst"):
        for name, function in _functions(mesh[agent]).items():
            assert function is VARIANTS.get(name, getattr(server, name)), f"{agent}.{name}"
            if name in VARIANTS:
                replaced.setdefault(agent, set()).add(name)
    assert replaced == {
        "librarian": {"get_recommendation_candidates"},
        "critic": {"search_internal_database", "get_recommendation_candidates"},
        "analyst": {"get_reader_profile"},
    }
    assert mesh["analyst"].output_schema is TargetsWithGenres and mesh["analyst"].output_key == "targets"


def test_the_analysts_instruction_lists_the_catalogs_genres(monkeypatch, adk_key) -> None:
    _switch(monkeypatch, profile=True, genres=True)
    monkeypatch.setattr(genre_list, "current", lambda: ("Cryptids", "History"))
    assert _mesh()["analyst"].instruction == prompts.analyst_instruction(
        SEED_VOCABULARY, reader_profile=True, genre_tags=("Cryptids", "History")
    )


def test_the_list_is_not_asked_for_with_the_switch_off(monkeypatch, adk_key) -> None:
    monkeypatch.setattr(genre_list, "current", lambda: pytest.fail("the genre list was read"))
    for profile, genres in ((False, False), (False, True), (True, False)):
        _switch(monkeypatch, profile=profile, genres=genres)
        _mesh()


def test_the_one_shot_pipelines_agents_follow_the_switch(monkeypatch, adk_key) -> None:
    from agentic_librarian.agents.pipeline import create_recommendation_pipeline

    def agents() -> dict:
        return {agent.name: agent for agent in create_recommendation_pipeline().sub_agents}

    _switch(monkeypatch, profile=True, genres=False)
    assert agents()["Critic"].instruction == prompts.CRITIC_INSTRUCTION + prompts.CRITIC_VERDICT_INSTRUCTION
    _switch(monkeypatch, profile=True, genres=True)
    on = agents()
    assert on["Critic"].instruction == prompts.CRITIC_GENRES_INSTRUCTION + prompts.CRITIC_VERDICT_INSTRUCTION
    assert on["Critic"].output_schema is CriticVerdict
    assert _functions(on["Critic"])["search_internal_database"] is server.search_internal_database_with_genres
    assert on["Analyst"].output_schema is TargetsWithGenres


def test_the_command_line_claude_backend_ignores_the_switch(monkeypatch, adk_key) -> None:
    pytest.importorskip("claude_agent_sdk")
    from agentic_librarian.agents.backends import claude

    def options() -> dict:
        built = claude._conversation_options()
        return {
            "librarian": built.system_prompt,
            **{name: (a.prompt, tuple(a.tools or ())) for name, a in built.agents.items()},
        }

    before = options()
    _switch(monkeypatch, profile=True, genres=True)
    assert options() == before


# --- one turn -----------------------------------------------------------------------------------------


def test_genres_travel_from_the_profile_to_both_searches(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentic_librarian.agents import candidates
    from agentic_librarian.reader_profile import reads

    harness = GeminiHarness()
    harness.install(monkeypatch)
    _switch(monkeypatch, profile=True, genres=True)
    assert style_tags.current() is SEED_VOCABULARY

    searched: list[dict] = []

    def search(**arguments: object) -> server.CatalogSearch:
        searched.append(arguments)
        row = {"id": "w1", "title": "A History", "in_wanted_genres": True}
        return server.CatalogSearch(rows=[row], unknown_genres=["Cryptozoology"])

    monkeypatch.setattr(candidates, "search_catalog", search)
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())
    monkeypatch.setattr(candidates, "get_read_status", lambda ids: {})
    direct: list[tuple] = []
    monkeypatch.setattr(
        server, "search_catalog", lambda *a: direct.append(a) or server.CatalogSearch(rows=[], unknown_genres=[])
    )
    monkeypatch.setattr(server, "db_manager", adk_scripted._CapturingManager())
    monkeypatch.setattr(reads, "load_inputs", lambda _session, _user: inputs(rare_kind()))

    answer = {"tropes": ["schism"], "styles": [], "genres": ["History"], "session_constraints": []}
    harness.script(
        "Librarian",
        [
            CallTools((("Analyst", {"request": "what next?"}),), 10, 1),
            CallTools(
                (
                    (
                        "get_recommendation_candidates",
                        {"target_tropes": ["schism"], "target_genres": ["History", "Cryptozoology"]},
                    ),
                ),
                10,
                1,
            ),
            CallTools((("Critic", {"request": "rank these; genres: History"}),), 10, 1),
            Reply(REPLY, 10, 1),
        ],
    )
    harness.script("Analyst", [CallTools((("get_reader_profile", {}),), 10, 1), Reply(json.dumps(answer), 10, 1)])
    harness.script(
        "Critic",
        [
            CallTools(
                (("search_internal_database", {"target_tropes": ["schism"], "target_genres": ["History"]}),), 10, 1
            ),
            Reply("A History.", 10, 1),
        ],
    )

    outcome = asyncio.run(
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

    assert outcome.error is None and outcome.reply == REPLY
    assert [s["target_genres"] for s in searched] == [["History", "Cryptozoology"]]
    assert [arguments[-1] for arguments in direct] == [["History"]]

    calls = {agent: [c for c in harness.received() if c.agent == agent] for agent in ("Librarian", "Analyst")}
    profile = calls["Analyst"][1].contents[-1][1][0]
    assert '"genre": "History", "liked": 19, "rated_low": 1' in profile
    # The Analyst's genres reach the Librarian, and so do the marks and the unknown genres.
    targets, found = (calls["Librarian"][n].contents[-1][1][0] for n in (1, 2))
    assert '"genres": ["History"]' in targets
    assert '"in_wanted_genres": true' in found and '"unknown_genres": ["Cryptozoology"]' in found
