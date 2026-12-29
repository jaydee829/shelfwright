"""What each agent of the chat mesh hands google-genai on its first model call, pinned at the wire (GH #190).

`test_adk_mesh_declarations.py` pins ADK's description of the mesh (`tool._get_declaration()`), and the golden turn
replaces the `Gemini` class's model call with a script. Neither sees what ADK's real `Gemini` class builds from them:
the request's model, config (tools, tool config, thinking and safety settings, API version, headers) and contents. Here
google-genai's `AsyncModels.generate_content` is replaced by a recorder, so the real ADK class runs up to the client
and no request leaves the process. No network, no key (a fake string), no model call.

The snapshot is frozen: regenerate it (`write_snapshot()`) only when a change to what the agents send is the point of
the work, never to make an upgrade pass. The instruction is pinned by its sha256, as in the mesh snapshot; the ADK,
google-genai and Python versions in the headers are blanked so a patch release does not count as a change.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from pathlib import Path

import pytest
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import models as genai_models
from google.genai import types

from agentic_librarian.agents import services
from test.unit.test_adk_mesh_declarations import _MESH_SWITCHES, _MODEL_SETTINGS, _SETTING_PREFIXES

SNAPSHOT = Path(__file__).resolve().parents[1] / "data" / "chat" / "gemini_wire_requests.json"
AGENTS = ("librarian", "analyst", "explorer", "critic")
# Cloud Run's variables add a `+cloud_run` tag to ADK's headers; the snapshot is taken without them.
_RUNTIME_SETTINGS = ("K_SERVICE", "CLOUD_RUN_JOB")
# Only the version numbers: a tag after them (`+cloud_run`) stays visible.
_VERSIONS = re.compile(r"(google-adk|google-genai-sdk|gl-python)/[0-9]+(?:\.[0-9]+)*")


class _FirstRequestTakenError(Exception):
    """Ends the run once the first request is recorded: what comes back is not the subject here."""


@pytest.fixture
def wire_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if (
            name.startswith(_SETTING_PREFIXES)
            or name in _MODEL_SETTINGS
            or name in _MESH_SWITCHES
            or name in _RUNTIME_SETTINGS
            or name.startswith("CHAT_")
        ):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GOOGLE_API_KEY", "fake-key-for-the-wire-test-0000")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)


def _request_entry(model: str, contents: list, config: types.GenerateContentConfig | None) -> dict:
    dumped = config.model_dump(mode="json", exclude_none=True) if config is not None else {}
    instruction = dumped.pop("system_instruction", None)
    if instruction is not None:
        text = instruction if isinstance(instruction, str) else json.dumps(instruction, sort_keys=True)
        dumped["system_instruction_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    headers = dumped.get("http_options", {}).get("headers", {})
    for name, value in headers.items():
        headers[name] = _VERSIONS.sub(lambda m: f"{m.group(1)}/X", value)
    return {
        "model": model,
        "config": dumped,
        "contents": [c.model_dump(mode="json", exclude_none=True) for c in contents],
    }


def capture_wire_requests(monkeypatch: pytest.MonkeyPatch) -> dict:
    """The first request each agent's real `Gemini` object hands google-genai, keyed by agent name."""
    recorded: list[dict] = []

    async def record(self, *, model, contents, config=None):  # noqa: ARG001 - the client is not used
        recorded.append(_request_entry(model, contents, config))
        raise _FirstRequestTakenError

    monkeypatch.setattr(genai_models.AsyncModels, "generate_content", record)
    mesh = services.create_agent_mesh()

    async def first_request(agent) -> dict:
        recorded.clear()
        runner = Runner(app_name="wire", agent=agent, session_service=InMemorySessionService())
        session = await runner.session_service.create_session(app_name="wire", user_id="reader")
        message = types.Content(role="user", parts=[types.Part(text="hello")])
        with pytest.raises(_FirstRequestTakenError):
            async for _ in runner.run_async(user_id="reader", session_id=session.id, new_message=message):
                pass
        (request,) = recorded
        return request

    return {mesh[key].name: asyncio.run(first_request(mesh[key])) for key in AGENTS}


def write_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    """Write the requests to the snapshot file (run with `wire_env`'s environment)."""
    SNAPSHOT.write_text(
        json.dumps(capture_wire_requests(monkeypatch), indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )


def test_every_agents_first_request_matches_the_snapshot(wire_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert capture_wire_requests(monkeypatch) == expected


def test_the_snapshot_covers_the_tools_each_agent_is_sent(wire_env: None) -> None:
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert sorted(snapshot) == ["Analyst", "Critic", "Explorer", "Librarian"]

    def declared(agent: str) -> list[str]:
        tools = snapshot[agent]["config"].get("tools", [])
        return [d["name"] for tool in tools for d in tool.get("function_declarations", [])]

    assert declared("Librarian")[:3] == ["Analyst", "Explorer", "Critic"]
    assert any("google_search" in tool for tool in snapshot["Explorer"]["config"]["tools"])
    assert all(snapshot[agent]["config"]["system_instruction_sha256"] for agent in snapshot)
