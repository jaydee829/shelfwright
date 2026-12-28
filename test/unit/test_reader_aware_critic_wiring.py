"""The agents behind `CHAT_READER_AWARE_CRITIC` (GH #334, ADR-115).

What the mesh is in each position is pinned whole by `test_adk_mesh_declarations.py`. Here: which
functions run behind the tool names, the Critic's answer in JSON, the one-shot pipeline, the
backend that ignores the switch, and one scripted turn in which the reader's record reaches both
rankers (no network, no key, no database).
"""

from __future__ import annotations

import asyncio
import json

import pytest

from agentic_librarian.agents import prompts
from agentic_librarian.agents.schemas import CriticVerdict, CriticVerdictWithSetAside
from agentic_librarian.agents.switches import (
    GENRE_SEARCH_SETTING,
    READER_AWARE_CRITIC_SETTING,
    READER_PROFILE_SETTING,
)
from agentic_librarian.mcp import server
from agentic_librarian.reader_profile.record import BookTags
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
from test.unit.test_genre_search_wiring import VARIANTS as GENRE_VARIANTS

VARIANTS = {
    **GENRE_VARIANTS,
    "get_recommendation_candidates": server.get_recommendation_candidates_with_reader_record,
    "get_work_details": server.get_work_details_with_reader_record,
}
ALL_ON = (READER_PROFILE_SETTING, GENRE_SEARCH_SETTING, READER_AWARE_CRITIC_SETTING)
HISTORY_BOOK, FANTASY_BOOK = (f"00000000-0000-4000-8000-00000000000{n}" for n in (1, 2))


@pytest.fixture
def adk_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "test-adk-key")


def _on(monkeypatch: pytest.MonkeyPatch, *settings: str) -> None:
    for setting in settings:
        monkeypatch.setenv(setting, "on")


def _mesh() -> dict:
    from agentic_librarian.agents.services import create_agent_mesh

    return create_agent_mesh()


def _functions(agent: object) -> dict:
    return {t.name: t.func.__wrapped__ for t in agent.tools if hasattr(t, "func")}


def test_with_the_switch_the_rankers_hold_the_tools_that_carry_the_record(monkeypatch, adk_key) -> None:
    _on(monkeypatch, *ALL_ON)
    mesh = _mesh()
    replaced = {}
    for agent in ("librarian", "critic", "analyst"):
        for name, function in _functions(mesh[agent]).items():
            assert function is VARIANTS.get(name, getattr(server, name)), f"{agent}.{name}"
            if name in VARIANTS:
                replaced.setdefault(agent, set()).add(name)
    assert replaced == {
        "librarian": {"get_recommendation_candidates"},
        "critic": {"search_internal_database", "get_recommendation_candidates", "get_work_details"},
        "analyst": {"get_reader_profile"},
    }
    assert mesh["critic"].instruction == prompts.CRITIC_GENRES_READER_INSTRUCTION
    assert mesh["critic"].output_schema is None
    assert mesh["librarian"].instruction == prompts.ADK_LIBRARIAN_GENRES_READER_INSTRUCTION
    # The tool that records what is presented is the one it was: a rating is never a refusal there.
    assert _functions(mesh["librarian"])["present_recommendations"] is server.present_recommendations


@pytest.mark.parametrize("others", [(), (READER_PROFILE_SETTING,), (GENRE_SEARCH_SETTING,)])
def test_without_genre_search_no_tool_or_schema_changes(monkeypatch, adk_key, others) -> None:
    _on(monkeypatch, *others, READER_AWARE_CRITIC_SETTING, "CHAT_CRITIC_VERDICT")
    critic = _mesh()["critic"]
    assert critic.output_schema is CriticVerdict
    assert critic.instruction == prompts.CRITIC_INSTRUCTION + prompts.CRITIC_VERDICT_INSTRUCTION
    assert all(function is getattr(server, name) for name, function in _functions(critic).items())


def test_asked_for_a_verdict_the_critic_names_the_books_it_set_aside(monkeypatch, adk_key) -> None:
    from agentic_librarian.agents.pipeline import create_recommendation_pipeline

    def one_shot() -> object:
        return {agent.name: agent for agent in create_recommendation_pipeline().sub_agents}["Critic"]

    with_set_aside = prompts.CRITIC_GENRES_READER_INSTRUCTION + prompts.CRITIC_VERDICT_SET_ASIDE_INSTRUCTION
    without = prompts.CRITIC_GENRES_INSTRUCTION + prompts.CRITIC_VERDICT_INSTRUCTION
    _on(monkeypatch, *ALL_ON[:2], "CHAT_CRITIC_VERDICT")
    for critic in (one_shot(), _mesh()["critic"]):
        assert critic.output_schema is CriticVerdict and critic.instruction == without

    _on(monkeypatch, READER_AWARE_CRITIC_SETTING)
    for critic in (one_shot(), _mesh()["critic"]):
        assert critic.output_schema is CriticVerdictWithSetAside and critic.instruction == with_set_aside
    assert one_shot().output_key == "critic_verdict"


def test_a_schema_of_the_callers_own_is_kept(monkeypatch, adk_key) -> None:
    from pydantic import BaseModel

    from agentic_librarian.agents.services import CriticAgent

    class Other(BaseModel):
        """Not the Critic's verdict."""

    _on(monkeypatch, *ALL_ON)
    assert CriticAgent(output_schema=Other).output_schema is Other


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
    _on(monkeypatch, *ALL_ON)
    assert options() == before


# --- one turn -----------------------------------------------------------------------------------------


def test_the_record_reaches_both_rankers_and_the_critics_lines_reach_the_librarian(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentic_librarian.agents import candidates
    from agentic_librarian.reader_profile import reads

    harness = GeminiHarness()
    harness.install(monkeypatch)
    _on(monkeypatch, *ALL_ON)

    genres = {HISTORY_BOOK: ["History", "Adventure"], FANTASY_BOOK: ["Fantasy"]}
    rows = [{"id": wid, "title": f"Book {wid[-1]}", "genres": tags} for wid, tags in genres.items()]
    monkeypatch.setattr(candidates, "search_catalog", lambda **_: server.CatalogSearch(rows=rows, unknown_genres=[]))
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())
    monkeypatch.setattr(candidates, "get_read_status", lambda ids: {})
    monkeypatch.setattr(server, "get_work_details", lambda work_id: {"title": "Book 2", "genres": ["Fantasy"]})
    monkeypatch.setattr(server, "db_manager", adk_scripted._CapturingManager())
    readers: list[object] = []
    monkeypatch.setattr(reads, "load_inputs", lambda _session, user, **_: readers.append(user) or inputs(rare_kind()))
    monkeypatch.setattr(
        reads, "load_book_tags", lambda _session, ids: {wid: BookTags(genres=genres[str(wid)]) for wid in ids}
    )

    verdict = "Book 1.\nSet aside: Book 2 - Fantasy: 24 of 28 rated low, none liked."
    search = ("get_recommendation_candidates", {"target_tropes": ["schism"], "target_genres": ["History"]})
    harness.script(
        "Librarian",
        [
            CallTools((search,), 10, 1),
            CallTools((("Critic", {"request": "rank these; genres: History"}),), 10, 1),
            Reply(REPLY, 10, 1),
        ],
    )
    harness.script(
        "Critic",
        [CallTools((search, ("get_work_details", {"work_id": FANTASY_BOOK})), 10, 1), Reply(verdict, 10, 1)],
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
    # Once for each of the three calls, and always for the reader of the turn.
    assert readers == [USER] * 3
    calls = {agent: [c for c in harness.received() if c.agent == agent] for agent in ("Librarian", "Critic")}
    to_librarian, ranked = (" ".join(calls["Librarian"][n].contents[-1][1]) for n in (1, 2))
    to_critic = " ".join(calls["Critic"][1].contents[-1][1])
    for received in (to_librarian, to_critic):
        assert '"reader_record"' in received and '"basis": "ratings"' in received
        for entry in (
            {"name": "Fantasy", "books": 28, "liked": 0, "rated_low": 24},
            {"name": "Adventure", "books": 26, "liked": 3, "rated_low": 20},
            {"name": "History", "books": 21, "liked": 19, "rated_low": 1},
        ):
            assert json.dumps(entry, sort_keys=True) in received, entry
    # Fantasy is on one candidate, and once more in the details the Critic asked for.
    assert (to_librarian.count('"name": "Fantasy"'), to_critic.count('"name": "Fantasy"')) == (1, 2)
    assert "Set aside: Book 2 - Fantasy: 24 of 28 rated low, none liked." in ranked
