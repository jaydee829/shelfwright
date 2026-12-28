"""The tool registry is kept in step with `agents/services.py` by comparison with live ADK (GH #189).

Nothing is copied from the code under test: ADK builds each tool at test time from the same
function objects and agent descriptions, so a docstring edit needs no edit here, while a tool
added, removed, renamed or reordered in `services.py` fails with the tool's name.

The comparison runs with `CHAT_READER_PROFILE` off and on (GH #258), and on together with
`CHAT_GENRE_SEARCH` and with `CHAT_READER_AWARE_CRITIC` too (GH #334): the registry a second
backend reads must describe the agents the mesh builds in each position.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_librarian.agents.services import create_agent_mesh
from agentic_librarian.agents.switches import (
    GENRE_SEARCH_SETTING,
    READER_AWARE_CRITIC_SETTING,
    READER_PROFILE_SETTING,
)
from agentic_librarian.agents.tool_registry import (
    AGENT_TOOLS,
    SPECIALIST_PARAMETERS,
    AgentToolSpec,
    FunctionToolSpec,
    WebSearchSpec,
    agent_tools,
    declaration,
)
from agentic_librarian.mcp.server import (
    get_reader_profile,
    get_reader_profile_with_genres,
    get_recommendation_candidates,
    get_recommendation_candidates_with_genres,
    get_recommendation_candidates_with_reader_record,
    get_user_trope_preferences,
    get_work_details,
    get_work_details_with_reader_record,
    search_internal_database,
    search_internal_database_with_genres,
)
from test.unit.adk_tools import adk_declaration
from test.unit.test_adk_mesh_declarations import SNAPSHOT, mesh_env  # noqa: F401 - a fixture

_REPO_ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.usefixtures("mesh_env")

AGENTS = {"Librarian": "librarian", "Analyst": "analyst", "Critic": "critic", "Explorer": "explorer"}
_ADK_CLASS = {FunctionToolSpec: "FunctionTool", AgentToolSpec: "AgentTool", WebSearchSpec: "GoogleSearchTool"}


def _label(tool: object) -> str:
    """A tool's name, with the built-in web search (which ADK names google_search) as one kind."""
    if isinstance(tool, WebSearchSpec) or type(tool).__name__ == "GoogleSearchTool":
        return "web search"
    return tool.name


@pytest.fixture(params=[False, True], ids=["reader_profile_off", "reader_profile_on"])
def reader_profile(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, mesh_env: None) -> bool:  # noqa: F811
    """Both positions of `CHAT_READER_PROFILE`; `mesh_env` has cleared it first."""
    if request.param:
        monkeypatch.setenv(READER_PROFILE_SETTING, "on")
    return request.param


@pytest.fixture(params=["off", "genres_alone", "critic_alone", "reader_profile", "genre_search", "reader_aware_critic"])
def position(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, mesh_env: None) -> str:  # noqa: F811
    """The positions of the three switches; `mesh_env` has cleared them first."""
    if request.param in ("reader_profile", "genre_search", "reader_aware_critic"):
        monkeypatch.setenv(READER_PROFILE_SETTING, "on")
    if request.param in ("genres_alone", "genre_search", "reader_aware_critic"):
        monkeypatch.setenv(GENRE_SEARCH_SETTING, "on")
    if request.param in ("critic_alone", "reader_aware_critic"):
        monkeypatch.setenv(READER_AWARE_CRITIC_SETTING, "on")
    return request.param


def test_the_registry_with_genre_search_swaps_the_search_tools_and_the_profile(position: str) -> None:
    switched_on = agent_tools(reader_profile=True, genre_search=True, reader_aware_critic=False)
    swapped = {
        get_recommendation_candidates: get_recommendation_candidates_with_genres,
        search_internal_database: search_internal_database_with_genres,
        get_reader_profile: get_reader_profile_with_genres,
    }
    profile_only = agent_tools(reader_profile=True, genre_search=False)
    assert switched_on == {
        agent: tuple(
            FunctionToolSpec(swapped.get(spec.fn, spec.fn)) if isinstance(spec, FunctionToolSpec) else spec
            for spec in tools
        )
        for agent, tools in profile_only.items()
    }
    assert switched_on != profile_only
    # Genre search counts only with the reader profile, as in the mesh.
    assert agent_tools(reader_profile=False, genre_search=True) is AGENT_TOOLS
    # With no argument it follows the environment.
    if position != "reader_aware_critic":
        expected = {"reader_profile": profile_only, "genre_search": switched_on}.get(position, AGENT_TOOLS)
        assert agent_tools() == expected


def test_the_registry_with_the_reader_aware_critic_swaps_the_tools_that_carry_the_record(position: str) -> None:
    genres = agent_tools(reader_profile=True, genre_search=True, reader_aware_critic=False)
    switched_on = agent_tools(reader_profile=True, genre_search=True, reader_aware_critic=True)
    changed = {
        (agent, old.fn, new.fn)
        for agent in genres
        for old, new in zip(genres[agent], switched_on[agent], strict=True)
        if new != old
    }
    candidates = (get_recommendation_candidates_with_genres, get_recommendation_candidates_with_reader_record)
    assert changed == {
        ("Librarian", *candidates),
        ("Critic", *candidates),
        ("Critic", get_work_details, get_work_details_with_reader_record),
    }
    # It counts only with genre search, as in the mesh.
    assert agent_tools(reader_profile=False, genre_search=True, reader_aware_critic=True) is AGENT_TOOLS
    assert agent_tools(reader_profile=True, genre_search=False, reader_aware_critic=True) == agent_tools(
        reader_profile=True, genre_search=False
    )
    # With no argument it follows the environment.
    assert (agent_tools() == switched_on) is (position == "reader_aware_critic")
    assert position != "critic_alone" or agent_tools() is AGENT_TOOLS


def test_the_registry_names_the_same_agents_as_the_mesh(reader_profile: bool) -> None:
    assert set(agent_tools()) == set(AGENT_TOOLS) == {a.name for a in create_agent_mesh().values()}


def test_the_default_registry_is_the_mesh_with_the_switch_off(reader_profile: bool) -> None:
    assert AGENT_TOOLS["Analyst"] == (FunctionToolSpec(get_user_trope_preferences),)
    assert agent_tools(reader_profile=False) is AGENT_TOOLS
    switched_on = agent_tools(reader_profile=True)
    assert switched_on["Analyst"] == (FunctionToolSpec(get_reader_profile),)
    assert {agent: tools for agent, tools in switched_on.items() if agent != "Analyst"} == {
        agent: tools for agent, tools in AGENT_TOOLS.items() if agent != "Analyst"
    }
    # With no argument it follows the environment, as the mesh does.
    assert agent_tools() == (switched_on if reader_profile else AGENT_TOOLS)
    assert [s.name for s in agent_tools()["Analyst"]] == [
        "get_reader_profile" if reader_profile else "get_user_trope_preferences"
    ]


@pytest.mark.parametrize("agent", AGENTS)
def test_each_agents_tools_match_adk_tool_by_tool(agent: str, position: str) -> None:
    adk_tools = create_agent_mesh()[AGENTS[agent]].tools
    specs = agent_tools()[agent]
    adk_names = [_label(t) for t in adk_tools]
    spec_names = [_label(s) for s in specs]
    assert spec_names == adk_names, f"{agent}: the registry lists {spec_names}, services.py has {adk_names}"
    assert [type(t).__name__ for t in adk_tools] == [_ADK_CLASS[type(s)] for s in specs]
    for tool, spec in zip(adk_tools, specs, strict=True):
        if isinstance(spec, FunctionToolSpec):
            assert tool.func.__wrapped__ is spec.fn, f"{agent}.{spec.name} wraps a different function"
        if isinstance(spec, WebSearchSpec):
            continue
        ours, theirs = declaration(spec), adk_declaration(tool)
        assert (ours.name, ours.description) == (theirs.name, theirs.description), f"{agent}.{ours.name}"
        assert [(p.name, p.required) for p in ours.parameters] == [(p.name, p.required) for p in theirs.parameters], (
            f"{agent}.{ours.name} parameters"
        )


def test_the_explorer_holds_web_search_and_nothing_else() -> None:
    assert AGENT_TOOLS["Explorer"] == (WebSearchSpec(),)


def test_the_specialist_parameters_are_what_adk_declares() -> None:
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    analyst_tool = snapshot["Librarian"]["tools"][0]
    assert analyst_tool["name"] == "Analyst"
    schema = analyst_tool["declaration"].get("parameters") or analyst_tool["declaration"]["parameters_json_schema"]
    required = set(schema.get("required", []))
    assert [(p.name, p.required) for p in SPECIALIST_PARAMETERS] == [(n, n in required) for n in schema["properties"]]


def test_importing_the_registry_loads_no_adk() -> None:
    code = (
        "import sys, agentic_librarian.agents.tool_registry; "
        "bad = sorted(m for m in sys.modules if m == 'google.adk' or m.startswith('google.adk.')); "
        "print(bad); sys.exit(1 if bad else 0)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, timeout=120, cwd=_REPO_ROOT
    )
    assert result.returncode == 0, result.stdout + result.stderr
