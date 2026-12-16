"""The tool registry is kept in step with `agents/services.py` by comparison with live ADK (GH #189).

Nothing is copied from the code under test: ADK builds each tool at test time from the same
function objects and agent descriptions, so a docstring edit needs no edit here, while a tool
added, removed, renamed or reordered in `services.py` fails with the tool's name.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_librarian.agents.services import create_agent_mesh
from agentic_librarian.agents.tool_registry import (
    AGENT_TOOLS,
    SPECIALIST_PARAMETERS,
    AgentToolSpec,
    FunctionToolSpec,
    WebSearchSpec,
    declaration,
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


def test_the_registry_names_the_same_agents_as_the_mesh() -> None:
    assert set(AGENT_TOOLS) == {a.name for a in create_agent_mesh().values()}


@pytest.mark.parametrize("agent", AGENTS)
def test_each_agents_tools_match_adk_tool_by_tool(agent: str) -> None:
    adk_tools = create_agent_mesh()[AGENTS[agent]].tools
    specs = AGENT_TOOLS[agent]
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
