"""ADK's view of the chat mesh, pinned before the backend interface (GH #189).

Every agent's name, description, model, instruction, output settings and callbacks, and every
tool declaration ADK sends to Gemini, as taken on main. A refactor that changes what the model
is told about its tools fails here. The snapshot is frozen; regenerate it only when a change
to the mesh is the point of the work.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
from google.adk.tools import AgentTool, FunctionTool
from google.adk.tools.google_search_tool import GoogleSearchTool

from agentic_librarian.agents import services

SNAPSHOT = Path(__file__).resolve().parents[1] / "data" / "chat" / "adk_mesh_declarations.json"

# Settings that change the mesh: the per-agent models, and ADK's API variant and feature
# flags, which change how function declarations are rendered.
_MODEL_SETTINGS = (
    "LIBRARIAN_MODEL",
    "ANALYST_MODEL",
    "CRITIC_MODEL",
    "GEMINI_MODEL",
    "GROUNDING_MODEL",
    "EXPLORER_MODEL",
)
_SETTING_PREFIXES = ("ADK_", "GOOGLE_GENAI_")


@pytest.fixture
def mesh_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment at its defaults, as the snapshot was taken (a developer's `.env`,
    loaded by `agents.runtime`, may set any of these)."""
    for name in list(os.environ):
        if name.startswith(_SETTING_PREFIXES) or name in _MODEL_SETTINGS:
            monkeypatch.delenv(name)
    monkeypatch.setenv("GOOGLE_API_KEY", "test-adk-key")


def _tool_entry(tool: object) -> dict:
    if isinstance(tool, GoogleSearchTool):
        declaration: dict = {"bypass_multi_tools_limit": tool.bypass_multi_tools_limit}
    elif isinstance(tool, (FunctionTool, AgentTool)):
        declaration = tool._get_declaration().model_dump(mode="json", exclude_none=True)  # noqa: SLF001
    else:
        raise AssertionError(f"a tool kind the snapshot does not know: {type(tool).__name__}")
    return {"class": type(tool).__name__, "name": tool.name, "declaration": declaration}


def capture_mesh_declarations() -> dict:
    """ADK's description of every agent of the chat mesh, keyed by agent name.

    Returns:
        For the Librarian, Analyst, Explorer and Critic, in that order: name, description,
        model, the instruction's sha256, output key and schema, after-model callbacks, and
        each tool's class, name and declaration.
    """
    mesh = services.create_agent_mesh()
    captured: dict = {}
    for key in ("librarian", "analyst", "explorer", "critic"):
        agent = mesh[key]
        schema = agent.output_schema
        captured[agent.name] = {
            "name": agent.name,
            "description": agent.description,
            "model": agent.model.model,
            "instruction_sha256": hashlib.sha256(agent.instruction.encode("utf-8")).hexdigest(),
            "output_key": agent.output_key,
            "output_schema": schema.model_json_schema() if schema is not None else None,
            "after_model_callbacks": [cb.__qualname__ for cb in agent.canonical_after_model_callbacks],
            "tools": [_tool_entry(tool) for tool in agent.tools],
        }
    return captured


def write_snapshot() -> None:
    """Write the mesh's declarations to the snapshot file (run with `mesh_env`'s environment)."""
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(
        json.dumps(capture_mesh_declarations(), indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )


def test_every_agent_and_tool_declaration_matches_the_snapshot_taken_on_main(mesh_env: None) -> None:
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert capture_mesh_declarations() == expected


def test_the_snapshot_covers_every_agent_and_tool_of_the_mesh(mesh_env: None) -> None:
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    agents = ["Librarian", "Analyst", "Explorer", "Critic"]
    # sort_keys orders the file's agents alphabetically; the mesh's order is pinned live.
    assert sorted(snapshot) == sorted(agents)
    assert list(capture_mesh_declarations()) == agents
    assert [len(snapshot[a]["tools"]) for a in agents] == [13, 1, 1, 4]
    assert [t["name"] for t in snapshot["Librarian"]["tools"][:3]] == ["Analyst", "Explorer", "Critic"]
    assert all(t["declaration"] for a in snapshot for t in snapshot[a]["tools"])
