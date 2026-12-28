"""ADK's view of the chat mesh, pinned before the backend interface (GH #189).

Every agent's name, description, model, instruction, output settings and callbacks, and every
tool declaration ADK sends to Gemini, as taken on main. A refactor that changes what the model
is told about its tools fails here. The snapshot is frozen; regenerate it only when a change
to the mesh is the point of the work.

`CHAT_READER_PROFILE` (GH #258) is off in that snapshot. Switched on, only
the Analyst changes; its entry is pinned by a second file beside the first. `CHAT_GENRE_SEARCH`
(GH #334) switched on as well changes the Librarian, the Analyst and the Critic, pinned by a
third; without the reader profile it changes nothing. `CHAT_READER_AWARE_CRITIC` (GH #334) on top
of both changes the Librarian and the Critic again, pinned by a fourth; without genre search it
changes nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
from google.adk.tools import AgentTool, FunctionTool
from google.adk.tools.google_search_tool import GoogleSearchTool

from agentic_librarian.agents import prompts, services
from agentic_librarian.agents.switches import (
    GENRE_SEARCH_SETTING,
    READER_AWARE_CRITIC_SETTING,
    READER_PROFILE_SETTING,
)

SNAPSHOT = Path(__file__).resolve().parents[1] / "data" / "chat" / "adk_mesh_declarations.json"
# The Analyst's entry with CHAT_READER_PROFILE on; every other agent is as in SNAPSHOT.
SNAPSHOT_READER_PROFILE = SNAPSHOT.with_name("adk_mesh_declarations_reader_profile.json")
# The Librarian, Analyst and Critic with CHAT_GENRE_SEARCH on too; the Explorer is as in SNAPSHOT.
SNAPSHOT_GENRE_SEARCH = SNAPSHOT.with_name("adk_mesh_declarations_genre_search.json")
# The Librarian and Critic with CHAT_READER_AWARE_CRITIC on too; the rest is as with genre search.
SNAPSHOT_READER_AWARE_CRITIC = SNAPSHOT.with_name("adk_mesh_declarations_reader_aware_critic.json")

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
# Off-by-default switches that change which tools and prompt an agent is built with.
_MESH_SWITCHES = (READER_PROFILE_SETTING, GENRE_SEARCH_SETTING, READER_AWARE_CRITIC_SETTING)


@pytest.fixture
def mesh_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment at its defaults, as the snapshot was taken (a developer's `.env`,
    loaded by `agents.runtime`, may set any of these)."""
    for name in list(os.environ):
        if name.startswith(_SETTING_PREFIXES) or name in _MODEL_SETTINGS or name in _MESH_SWITCHES:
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


def write_reader_profile_snapshot() -> None:
    """Write the switched-on Analyst's entry (run with `mesh_env`'s environment and the switch on)."""
    SNAPSHOT_READER_PROFILE.write_text(
        json.dumps({"Analyst": capture_mesh_declarations()["Analyst"]}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def write_genre_search_snapshot() -> None:
    """Write the three entries genre search changes (run with `mesh_env`'s environment and both
    switches on)."""
    captured = capture_mesh_declarations()
    SNAPSHOT_GENRE_SEARCH.write_text(
        json.dumps({name: captured[name] for name in ("Librarian", "Analyst", "Critic")}, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
        newline="\n",
    )


def write_reader_aware_critic_snapshot() -> None:
    """Write the two entries the reader-aware Critic changes (run with `mesh_env`'s environment and
    the three switches on)."""
    captured = capture_mesh_declarations()
    SNAPSHOT_READER_AWARE_CRITIC.write_text(
        json.dumps({name: captured[name] for name in ("Librarian", "Critic")}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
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


def test_with_the_reader_profile_on_only_the_analysts_tool_and_instruction_change(
    mesh_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    off = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    pinned = json.loads(SNAPSHOT_READER_PROFILE.read_text(encoding="utf-8"))
    assert list(pinned) == ["Analyst"]
    monkeypatch.setenv(READER_PROFILE_SETTING, "on")

    captured = capture_mesh_declarations()

    assert captured == {**off, "Analyst": pinned["Analyst"]}
    analyst = captured["Analyst"]
    assert {key for key in analyst if analyst[key] != off["Analyst"][key]} == {"instruction_sha256", "tools"}
    assert analyst["instruction_sha256"] == hashlib.sha256(prompts.ANALYST_PROFILE_INSTRUCTION.encode()).hexdigest()
    (tool,) = analyst["tools"]
    assert (tool["class"], tool["name"]) == ("FunctionTool", "get_reader_profile")
    # No parameter at all: the model can name no reader and lift no cap.
    assert set(tool["declaration"]) == {"name", "description"}
    assert "rated_low" in tool["declaration"]["description"]


@pytest.mark.parametrize("profile", [None, "off", "true"])
def test_genre_search_without_the_reader_profile_changes_nothing(
    mesh_env: None, monkeypatch: pytest.MonkeyPatch, profile: str | None
) -> None:
    monkeypatch.setenv(GENRE_SEARCH_SETTING, "on")
    if profile is not None:
        monkeypatch.setenv(READER_PROFILE_SETTING, profile)
    assert capture_mesh_declarations() == json.loads(SNAPSHOT.read_text(encoding="utf-8"))


def test_with_genre_search_on_the_mesh_is_the_pinned_one(mesh_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    off = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    pinned = json.loads(SNAPSHOT_GENRE_SEARCH.read_text(encoding="utf-8"))
    assert sorted(pinned) == ["Analyst", "Critic", "Librarian"]
    monkeypatch.setenv(READER_PROFILE_SETTING, "on")
    monkeypatch.setenv(GENRE_SEARCH_SETTING, "on")

    assert capture_mesh_declarations() == {**off, **pinned}


def _changed(before: dict, after: dict) -> set[str]:
    return {key for key in after if after[key] != before[key]}


def test_genre_search_changes_only_the_instructions_the_search_tools_and_the_analysts_answer() -> None:
    off = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    profile = json.loads(SNAPSHOT_READER_PROFILE.read_text(encoding="utf-8"))
    on = json.loads(SNAPSHOT_GENRE_SEARCH.read_text(encoding="utf-8"))

    # The Analyst, against the one the reader profile already changed.
    assert _changed(profile["Analyst"], on["Analyst"]) == {"instruction_sha256", "output_schema", "tools"}
    assert set(on["Analyst"]["output_schema"]["properties"]) == {"tropes", "styles", "session_constraints", "genres"}
    (tool,) = on["Analyst"]["tools"]
    assert tool["name"] == "get_reader_profile" and set(tool["declaration"]) == {"name", "description"}

    for agent, searches in (
        ("Librarian", ["get_recommendation_candidates"]),
        ("Critic", ["search_internal_database", "get_recommendation_candidates"]),
    ):
        assert _changed(off[agent], on[agent]) == {"instruction_sha256", "tools"}
        before, after = off[agent]["tools"], on[agent]["tools"]
        assert [t["name"] for t in after] == [t["name"] for t in before]
        assert [new["name"] for old, new in zip(before, after, strict=True) if new != old] == searches
        for old, new in zip(before, after, strict=True):
            if new == old:
                continue
            given = new["declaration"]["parameters_json_schema"]["properties"]
            assert given.pop("target_genres")
            assert given == old["declaration"]["parameters_json_schema"]["properties"]
            assert new["declaration"]["description"].startswith(old["declaration"]["description"])

    assert {
        agent: prompt
        for agent in on
        for prompt in ("ANALYST_PROFILE_GENRES", "ADK_LIBRARIAN_GENRES", "CRITIC_GENRES")
        if on[agent]["instruction_sha256"]
        == hashlib.sha256(getattr(prompts, f"{prompt}_INSTRUCTION").encode()).hexdigest()
    } == {"Analyst": "ANALYST_PROFILE_GENRES", "Librarian": "ADK_LIBRARIAN_GENRES", "Critic": "CRITIC_GENRES"}


@pytest.mark.parametrize("others", [(), (READER_PROFILE_SETTING,), (GENRE_SEARCH_SETTING,)])
def test_the_reader_aware_critic_without_genre_search_changes_nothing(
    mesh_env: None, monkeypatch: pytest.MonkeyPatch, others: tuple[str, ...]
) -> None:
    for setting in others:
        monkeypatch.setenv(setting, "on")
    without = capture_mesh_declarations()
    monkeypatch.setenv(READER_AWARE_CRITIC_SETTING, "on")
    assert capture_mesh_declarations() == without


def test_with_the_reader_aware_critic_on_the_mesh_is_the_pinned_one(
    mesh_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    off, genres, pinned = (
        json.loads(path.read_text(encoding="utf-8"))
        for path in (SNAPSHOT, SNAPSHOT_GENRE_SEARCH, SNAPSHOT_READER_AWARE_CRITIC)
    )
    assert sorted(pinned) == ["Critic", "Librarian"]
    for setting in _MESH_SWITCHES:
        monkeypatch.setenv(setting, "on")

    assert capture_mesh_declarations() == {**off, **genres, **pinned}


def test_the_reader_aware_critic_changes_only_two_instructions_and_what_two_tools_say_they_return() -> None:
    genres = json.loads(SNAPSHOT_GENRE_SEARCH.read_text(encoding="utf-8"))
    on = json.loads(SNAPSHOT_READER_AWARE_CRITIC.read_text(encoding="utf-8"))

    for agent, carriers in (
        ("Librarian", ["get_recommendation_candidates"]),
        ("Critic", ["get_work_details", "get_recommendation_candidates"]),
    ):
        assert _changed(genres[agent], on[agent]) == {"instruction_sha256", "tools"}
        before, after = genres[agent]["tools"], on[agent]["tools"]
        assert [t["name"] for t in after] == [t["name"] for t in before]
        assert [new["name"] for old, new in zip(before, after, strict=True) if new != old] == carriers
        for old, new in zip(before, after, strict=True):
            told, was = new["declaration"], old["declaration"]
            # The arguments are the ones they were: the model can name no reader.
            assert {k: v for k, v in told.items() if k != "description"} == {
                k: v for k, v in was.items() if k != "description"
            }
            if new != old:
                added = told["description"].removeprefix(was["description"])
                assert added != told["description"] and added.strip().startswith("reader_record:")

    for agent, prompt in (("Librarian", "ADK_LIBRARIAN_GENRES_READER"), ("Critic", "CRITIC_GENRES_READER")):
        text = getattr(prompts, f"{prompt}_INSTRUCTION")
        assert on[agent]["instruction_sha256"] == hashlib.sha256(text.encode()).hexdigest()
