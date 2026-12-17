import os

import pytest
from google.genai import types

from agentic_librarian.agents import runtime
from agentic_librarian.agents.services import create_agent_mesh


@pytest.fixture(autouse=True)
def _adk_key(monkeypatch, request):
    """ADK's Gemini model reads GOOGLE_API_KEY. Set a dummy for offline tests so
    agent/runner construction never needs a real key. Live tests opt out."""
    if "api_dependent" not in request.keywords:
        monkeypatch.setenv("GOOGLE_API_KEY", "test-adk-key")


def test_all_mesh_agents_have_a_model():
    mesh = create_agent_mesh()
    for name in ("librarian", "analyst", "explorer", "critic"):
        assert mesh[name].model, f"{name} agent has no model"


def test_ensure_adk_credentials_falls_back(monkeypatch):
    # set-then-delete so teardown restores the unset state after the code writes the variable
    monkeypatch.setenv("GOOGLE_API_KEY", "placeholder")
    monkeypatch.delenv("GOOGLE_API_KEY")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "fallback-key-123")
    runtime._ensure_adk_credentials()
    assert os.environ["GOOGLE_API_KEY"] == "fallback-key-123"


def test_build_runner_constructs():
    r = runtime.build_runner()
    assert r is not None
    assert r.app_name == runtime.APP_NAME


class _FakeEvent:
    def __init__(self, text: str):
        self.content = types.Content(role="model", parts=[types.Part(text=text)])

    def is_final_response(self) -> bool:
        return True


class _FakeSessionService:
    def __init__(self):
        self.created = []

    async def create_session(self, app_name, user_id, session_id):
        self.created.append((app_name, user_id, session_id))
        return None


class _FakeRunner:
    def __init__(self, reply="Recommended: Dune"):
        self.app_name = runtime.APP_NAME
        self.session_service = _FakeSessionService()
        self.calls = []
        self._reply = reply

    async def run_async(self, user_id, session_id, new_message):
        self.calls.append((user_id, session_id, new_message.parts[0].text))
        yield _FakeEvent(self._reply)


def test_send_returns_final_response_text():
    conv = runtime.LibrarianConversation(_FakeRunner(reply="Try Hyperion"), "u", "s")
    assert conv.send("recommend sci-fi") == "Try Hyperion"


def test_asend_concatenates_multiple_text_parts():
    class _MultiPartRunner(_FakeRunner):
        async def run_async(self, user_id, session_id, new_message):
            event = _FakeEvent("")
            event.content = types.Content(role="model", parts=[types.Part(text="Hello "), types.Part(text="world")])
            yield event

    conv = runtime.LibrarianConversation(_MultiPartRunner(), "u", "s")
    assert conv.send("hi") == "Hello world"


def test_two_sends_reuse_the_same_session():
    fake = _FakeRunner()
    conv = runtime.LibrarianConversation(fake, "u", "sess-1")
    conv.send("first")
    conv.send("second")
    assert [sid for (_, sid, _) in fake.calls] == ["sess-1", "sess-1"]
    assert [msg for (_, _, msg) in fake.calls] == ["first", "second"]


def test_start_conversation_creates_a_session():
    fake = _FakeRunner()
    conv = runtime.start_conversation(user_id="alice", runner=fake)
    assert conv.user_id == "alice"
    assert fake.session_service.created
    assert fake.session_service.created[0][1] == "alice"


def test_run_recommendation_one_shot(monkeypatch):
    received = []

    class _FakeBackend:
        name = "fake"

        def run_recommendation(self, prompt, user_id="local"):
            received.append(prompt)
            return "Recommended: Dune"

    monkeypatch.setattr(runtime, "get_backend", lambda: _FakeBackend())
    assert runtime.run_recommendation("something like Dune") == "Recommended: Dune"
    assert received[0] == "something like Dune"


@pytest.mark.api_dependent
def test_live_conversation_runs():
    conv = runtime.start_conversation()
    first = conv.send("Recommend a sci-fi novel like Dune in one sentence.")
    assert isinstance(first, str) and first.strip()
    # Second turn shares the session (memory).
    second = conv.send("Actually, something more recent.")
    assert isinstance(second, str) and second.strip()


def test_explorer_uses_explorer_model_env(monkeypatch):
    # Each agent's model is an ADK Gemini object; its id is `.model.model`.
    monkeypatch.delenv("GROUNDING_MODEL", raising=False)
    monkeypatch.setenv("EXPLORER_MODEL", "gemini-test-explorer")
    mesh = create_agent_mesh()
    assert mesh["explorer"].model.model == "gemini-test-explorer"


def test_explorer_model_defaults_to_flash_lite_3_5(monkeypatch):
    monkeypatch.delenv("GROUNDING_MODEL", raising=False)
    monkeypatch.delenv("EXPLORER_MODEL", raising=False)
    mesh = create_agent_mesh()
    assert mesh["explorer"].model.model == "gemini-3.5-flash-lite"


def test_grounding_model_env_overrides_explorer_model(monkeypatch):
    monkeypatch.setenv("GROUNDING_MODEL", "gemini-grounded")
    monkeypatch.setenv("EXPLORER_MODEL", "gemini-legacy")
    mesh = create_agent_mesh()
    assert mesh["explorer"].model.model == "gemini-grounded"


def test_nongrounding_agents_default_to_flash_lite_3_1(monkeypatch):
    # Analyst/Critic/Librarian don't ground -> high-throughput gemini-3.1-flash-lite by default,
    # off the grounding model's capacity. The grounding Explorer stays on the grounding model.
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("GROUNDING_MODEL", raising=False)
    monkeypatch.delenv("EXPLORER_MODEL", raising=False)
    mesh = create_agent_mesh()
    for role in ("analyst", "critic", "librarian"):
        assert mesh[role].model.model == "gemini-3.1-flash-lite", role
    assert mesh["explorer"].model.model == "gemini-3.5-flash-lite"


def test_every_agent_model_carries_transient_retry(monkeypatch):
    from agentic_librarian.llm_retry import RETRY_OPTIONS

    mesh = create_agent_mesh()
    for role, agent in mesh.items():
        assert agent.model.retry_options is RETRY_OPTIONS, role


def test_explorer_has_a_google_search_tool():
    mesh = create_agent_mesh()
    tool_types = [type(t).__name__ for t in mesh["explorer"].tools]
    assert any("GoogleSearch" in name for name in tool_types), tool_types


class _FakeFunctionCall:
    def __init__(self, name):
        self.name = name


class _FakeToolEvent(_FakeEvent):
    """An intermediate event carrying tool calls from a named agent."""

    def __init__(self, author, tool_names):
        super().__init__("")
        self.author = author
        self._tool_names = tool_names

    def is_final_response(self) -> bool:
        return False

    def get_function_calls(self):
        return [_FakeFunctionCall(n) for n in self._tool_names]


def test_asend_fires_on_event_for_tools_and_agents():
    class _EventfulRunner(_FakeRunner):
        async def run_async(self, user_id, session_id, new_message):
            yield _FakeToolEvent("Librarian", ["get_to_read_list"])
            yield _FakeToolEvent("Explorer", ["google_search"])
            final = _FakeEvent("Try Hyperion")
            final.author = "Librarian"
            yield final

    seen = []
    conv = runtime.LibrarianConversation(
        _EventfulRunner(), "u", "s", on_event=lambda kind, detail: seen.append((kind, detail))
    )
    assert conv.send("recommend sci-fi") == "Try Hyperion"
    assert ("tool", "get_to_read_list") in seen
    assert ("tool", "google_search") in seen
    assert ("agent", "Explorer") in seen


def test_asend_without_on_event_is_unchanged():
    conv = runtime.LibrarianConversation(_FakeRunner(reply="Try Dune"), "u", "s")
    assert conv.send("recommend sci-fi") == "Try Dune"
    assert conv.close() is None  # close() exists and is a no-op


@pytest.mark.api_dependent
def test_explorer_discovers_real_books():
    # The Explorer in isolation: its grounded google_search should return a
    # substantive, book-naming response for a recent query. This verifies Spec 2's
    # deliverable (grounded web discovery). Strict grounding correctness is a manual
    # check (results vary). The full Librarian orchestration is non-deterministic
    # (clarify vs delegate vs no-response) and is covered by Spec 4.
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService

    runtime._ensure_adk_credentials()
    explorer = create_agent_mesh()["explorer"]
    runner = Runner(agent=explorer, app_name=runtime.APP_NAME, session_service=InMemorySessionService())
    conv = runtime.start_conversation(runner=runner)
    response = conv.send("Find grimdark fantasy novels published in 2024. List each title and author.")
    assert isinstance(response, str)
    assert len(response.strip()) > 30


# --- the Interactions API switch (GH #193, eval only) -------------------------------------------


class _RecordingSessionService:
    """Records every event appended, as ADK's session service would store them."""

    def __init__(self):
        self.events = []

    async def create_session(self, app_name, user_id, session_id):
        return object()

    async def append_event(self, session, event):
        self.events.append(event)
        return event


def _seed(history, **kwargs):
    import asyncio
    from types import SimpleNamespace

    service = _RecordingSessionService()
    fake = SimpleNamespace(session_service=service, agent=SimpleNamespace(name="Librarian"))
    asyncio.run(runtime.astart_conversation(user_id="u", runner=fake, session_id="ab12", history=history, **kwargs))
    return service.events


SEEDED_HISTORY = [
    {"role": "user", "content": "something cosy"},
    {"role": "assistant", "content": "Try this"},
    {"role": "user", "content": "more like that"},
    {"role": "assistant", "content": "And this"},
]


def test_seeded_librarian_event_carries_the_previous_id():
    events = _seed(SEEDED_HISTORY, previous_interaction_id="int-42")

    assert [(e.author, e.content.parts[0].text) for e in events] == [
        ("user", "something cosy"),
        ("Librarian", "Try this"),
        ("user", "more like that"),
        ("Librarian", "And this"),
    ]
    # ADK chains from the newest event authored by the agent itself, by exact name, outside any branch.
    assert [e.interaction_id for e in events] == [None, None, None, "int-42"]
    assert all(e.branch is None for e in events)


def test_seeded_previous_id_is_what_adk_chains_from():
    """The rule ADK 2.14.1 itself applies (flows/llm_flows/context/_interactions.py)."""
    from google.adk.flows.llm_flows.context._interactions import _find_previous_interaction_state

    events = _seed(SEEDED_HISTORY, previous_interaction_id="int-42")

    assert _find_previous_interaction_state(events, agent_name="Librarian", current_branch=None) == ("int-42", None)


def test_a_previous_id_without_a_seeded_reply_is_dropped_not_misplaced(caplog):
    events = _seed([{"role": "user", "content": "hello"}], previous_interaction_id="int-42")

    assert [e.interaction_id for e in events] == [None]
    assert "no earlier Librarian reply" in caplog.text


def test_setting_off_changes_nothing(monkeypatch):
    monkeypatch.delenv("CHAT_INTERACTIONS_API", raising=False)

    events = _seed(SEEDED_HISTORY)
    mesh = create_agent_mesh()

    assert [e.interaction_id for e in events] == [None, None, None, None]
    assert [e.model_dump(exclude={"id", "timestamp"}) for e in events] == [
        e.model_dump(exclude={"id", "timestamp"}) for e in _seed(SEEDED_HISTORY, previous_interaction_id=None)
    ]
    for role, agent in mesh.items():
        assert agent.model.use_interactions_api is False, role
        assert "use_interactions_api" not in agent.model.model_fields_set, role


@pytest.mark.parametrize("value", ["", "off", "true", "1", "yes"])
def test_only_on_switches_the_librarian_to_the_interactions_api(monkeypatch, value, interactions_permission):
    interactions_permission.allow_interactions_api()
    monkeypatch.setenv("CHAT_INTERACTIONS_API", value)
    assert create_agent_mesh()["librarian"].model.use_interactions_api is False


@pytest.fixture
def interactions_permission(monkeypatch):
    """The process-level permission, withdrawn before and after: tests share one process."""
    from agentic_librarian.agents import services
    from agentic_librarian.chat import interactions

    interactions.forbid_interactions_api()
    monkeypatch.setattr(services, "_warned_interactions_ignored", False)
    yield interactions
    interactions.forbid_interactions_api()


def _built_by(monkeypatch):
    """Which builder made each agent's model: the ordinary `_gemini` or the Interactions one."""
    from agentic_librarian.agents import services

    built = []
    real_gemini, real_interactions = services._gemini, services._interactions_gemini
    monkeypatch.setattr(services, "_gemini", lambda name: built.append(("ordinary", name)) or real_gemini(name))
    monkeypatch.setattr(
        services, "_interactions_gemini", lambda name: built.append(("interactions", name)) or real_interactions(name)
    )
    return built


def test_the_variable_without_the_permission_is_ignored_with_one_warning(monkeypatch, caplog, interactions_permission):
    """A stray CHAT_INTERACTIONS_API=on in the web service must not put real readers on a
    path where Google retains their turns, nor take the chat down."""
    monkeypatch.setenv("CHAT_INTERACTIONS_API", "on")
    built = _built_by(monkeypatch)

    mesh = create_agent_mesh()
    create_agent_mesh()

    assert [kind for kind, _ in built] == ["ordinary"] * 8
    for role, agent in mesh.items():
        assert agent.model.use_interactions_api is False, role
        assert "use_interactions_api" not in agent.model.model_fields_set, role
    warnings = [r for r in caplog.records if "CHAT_INTERACTIONS_API" in r.getMessage()]
    assert len(warnings) == 1 and warnings[0].levelname == "WARNING"
    assert "ignored" in warnings[0].getMessage()


def test_the_permission_without_the_variable_changes_nothing(monkeypatch, interactions_permission):
    monkeypatch.delenv("CHAT_INTERACTIONS_API", raising=False)
    interactions_permission.allow_interactions_api()
    built = _built_by(monkeypatch)

    mesh = create_agent_mesh()

    assert [kind for kind, _ in built] == ["ordinary"] * 4
    assert mesh["librarian"].model.use_interactions_api is False


def test_setting_on_puts_only_the_librarian_on_the_interactions_api(monkeypatch, interactions_permission):
    from agentic_librarian.llm_retry import RETRY_OPTIONS

    interactions_permission.allow_interactions_api()
    monkeypatch.setenv("CHAT_INTERACTIONS_API", "on")
    monkeypatch.delenv("LIBRARIAN_MODEL", raising=False)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test")

    mesh = create_agent_mesh()

    librarian = mesh["librarian"].model
    assert librarian.use_interactions_api is True
    assert (librarian.model, librarian.retry_options) == ("gemini-test", RETRY_OPTIONS)
    # Each AgentTool call runs the specialist in a fresh nested session: nothing to chain.
    for role in ("analyst", "explorer", "critic"):
        assert mesh[role].model.use_interactions_api is False, role
