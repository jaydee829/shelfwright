import asyncio
from collections.abc import AsyncGenerator
from types import SimpleNamespace

from google.adk.models.google_llm import Gemini
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from agentic_librarian.agents import runtime, services


class _FakeSessionService:
    def __init__(self):
        self.created = []
        self.appended = []

    async def create_session(self, app_name, user_id, session_id):
        self.created.append(session_id)
        return object()

    async def append_event(self, session, event):
        self.appended.append(event)
        return event


class _FakeRunner:
    def __init__(self):
        self.session_service = _FakeSessionService()
        self.agent = SimpleNamespace(name="Root")


def test_history_is_seeded_as_events_in_order():
    runner = _FakeRunner()
    history = [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi there"},
    ]
    conv = asyncio.run(runtime.astart_conversation(user_id="u", runner=runner, session_id="abc123", history=history))
    assert conv.session_id == "abc123"
    assert runner.session_service.created == ["abc123"]
    assert len(runner.session_service.appended) == 2
    roles = [e.content.role for e in runner.session_service.appended]
    assert roles == ["user", "model"]
    texts = [e.content.parts[0].text for e in runner.session_service.appended]
    assert texts == ["hello", "hi there"]
    authors = [e.author for e in runner.session_service.appended]
    # The earlier replies carry the runner's own root agent name: ADK treats any other author
    # as a different agent (GH #271).
    assert authors == ["user", "Root"]


def test_no_history_seeds_no_events():
    runner = _FakeRunner()
    asyncio.run(runtime.astart_conversation(user_id="u", runner=runner, session_id="abc", history=None))
    assert runner.session_service.appended == []


class _RecordingGemini(Gemini):
    """Answers every call with a fixed line and keeps what each agent's model call received."""

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        _RECEIVED.append((llm_request.config.labels["adk_agent_name"], list(llm_request.contents)))
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="Sure.")]))


_RECEIVED: list[tuple[str, list[types.Content]]] = []


def test_the_model_sees_its_earlier_replies_as_its_own_turns(monkeypatch):
    """GH #271: history was seeded under the author "librarian" while the agent is "Librarian".
    ADK compares the two exactly, so it handed the model its own earlier replies as user-role
    "For context: ... another agent" blocks. Drives the REAL runner and mesh, with a recording
    model in place of Gemini, and asserts on what the model call receives."""
    monkeypatch.setenv("GOOGLE_API_KEY", "test-adk-key")
    monkeypatch.setattr(services, "_gemini", lambda name: _RecordingGemini(model=name))
    _RECEIVED.clear()
    history = [
        {"role": "user", "content": "Something cosy, please."},
        {"role": "assistant", "content": "Try The Thursday Murder Club."},
        {"role": "user", "content": "Read it. Another?"},
        {"role": "assistant", "content": "Then The Appeal."},
    ]

    async def turn() -> str:
        conv = await runtime.astart_conversation(user_id="u", runner=runtime.build_runner(), history=history)
        return await conv.asend("One more like those.")

    assert asyncio.run(turn()) == "Sure."

    ((agent, contents),) = _RECEIVED
    assert agent == "Librarian"
    assert [(c.role, [p.text for p in c.parts]) for c in contents] == [
        ("user", ["Something cosy, please."]),
        ("model", ["Try The Thursday Murder Club."]),
        ("user", ["Read it. Another?"]),
        ("model", ["Then The Appeal."]),
        ("user", ["One more like those."]),
    ]
