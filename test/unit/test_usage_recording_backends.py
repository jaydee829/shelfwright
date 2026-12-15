"""Both backends report per-call token usage into the recorder (Lift 1, ADR-048).
ADK: usage_metadata on events. Claude: usage on the ResultMessage. The Claude
conversation runs turns on a background loop thread — identity is explicitly
captured at construction and re-applied per turn (do not rely on implicit
context propagation through run_coroutine_threadsafe)."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user, get_required_user_id


def test_adk_conversation_records_usage(monkeypatch):
    calls = []
    monkeypatch.setattr("agentic_librarian.agents.runtime.record_llm_call", lambda **kw: calls.append(kw))

    class FakeEvent:
        usage_metadata = SimpleNamespace(prompt_token_count=10, candidates_token_count=4, thoughts_token_count=7)
        model_version = "gemini-test"
        author = None
        content = None

        def is_final_response(self):
            return False

    class FakeRunner:
        async def run_async(self, **kwargs):
            yield FakeEvent()

    from agentic_librarian.agents.runtime import LibrarianConversation

    convo = LibrarianConversation(FakeRunner(), "local", uuid4().hex)
    assert convo.send("hi") == "(no response)"
    assert calls == [
        {
            "vendor": "gemini",
            "model": "gemini-test",
            "input_tokens": 10,
            "output_tokens": 11,  # thinking is billed as output
            "conversation_id": convo.conversation_id,
        }
    ]


def test_adk_oneshot_arun_records_usage(monkeypatch):
    """#233: ADKBackend.arun called the async recorder without await, so the coroutine
    was dropped and the one-shot pipeline metered nothing. Drive the real arun."""
    import asyncio

    from agentic_librarian.agents.backends.adk import ADKBackend

    calls = []
    monkeypatch.setattr("agentic_librarian.agents.runtime.record_llm_call", lambda **kw: calls.append(kw))

    def make_event(prompt_tokens, candidate_tokens, thought_tokens, model):
        return SimpleNamespace(
            usage_metadata=SimpleNamespace(
                prompt_token_count=prompt_tokens,
                candidates_token_count=candidate_tokens,
                thoughts_token_count=thought_tokens,
            ),
            model_version=model,
        )

    non_llm_event = SimpleNamespace()  # no usage_metadata: must not be metered

    class FakeSessionService:
        async def create_session(self, **kwargs):
            self.session_id = kwargs["session_id"]

        async def get_session(self, **kwargs):
            return SimpleNamespace(state={"recommendation": "read this"})

    class FakeRunner:
        session_service = FakeSessionService()

        async def run_async(self, **kwargs):
            yield make_event(10, 4, 7, "gemini-test")
            yield non_llm_event
            yield make_event(3, 2, 0, "gemini-test-2")

    backend = ADKBackend()
    monkeypatch.setattr(backend, "build_runner", lambda: FakeRunner())

    # error (not just warn) on the dropped-coroutine symptom so the failure is explicit
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        result = asyncio.run(backend.arun("hi"))

    assert result == "read this"
    from uuid import UUID

    conversation_id = UUID(FakeRunner.session_service.session_id)
    assert calls == [
        {
            "vendor": "gemini",
            "model": "gemini-test",
            "input_tokens": 10,
            "output_tokens": 11,
            "conversation_id": conversation_id,
        },
        {
            "vendor": "gemini",
            "model": "gemini-test-2",
            "input_tokens": 3,
            "output_tokens": 2,
            "conversation_id": conversation_id,
        },
    ]


def test_claude_conversation_records_usage(monkeypatch):
    pytest.importorskip("claude_agent_sdk")  # the `claude` optional extra; skip if not installed
    calls = []
    monkeypatch.setattr("agentic_librarian.agents.backends.claude.record_llm_call", lambda **kw: calls.append(kw))

    class FakeResult:
        result = "hi"
        usage = {"input_tokens": 11, "output_tokens": 7}
        content = []

    class FakeClient:
        async def connect(self):
            pass

        async def query(self, message):
            pass

        async def receive_response(self):
            yield FakeResult()

        async def disconnect(self):
            pass

    from agentic_librarian.agents.backends.claude import ClaudeConversation

    with as_user(DEFAULT_USER_ID):
        convo = ClaudeConversation(client_factory=FakeClient)
        try:
            assert convo.send("hello") == "hi"
        finally:
            convo.close()
    assert len(calls) == 1
    assert calls[0]["vendor"] == "anthropic"
    assert calls[0]["input_tokens"] == 11
    assert calls[0]["output_tokens"] == 7
    assert calls[0]["conversation_id"] == convo.conversation_id


def test_claude_loop_thread_sees_the_user_context():
    """Pins CAPTURE-AT-CONSTRUCTION (ADR-048): identity captured in __init__ must be
    re-applied per turn by _with_user. The send happens OUTSIDE the as_user block, so
    implicit context propagation through run_coroutine_threadsafe would deliver None —
    only the explicit capture can make the loop thread see the user (T8 review,
    mutation-proven design).

    The ambient context during the send is a DIFFERENT uuid so that if the
    explicit capture is removed the assertion fails (seen gets the wrong uuid, not
    DEFAULT_USER_ID)."""
    pytest.importorskip("claude_agent_sdk")  # the `claude` optional extra; skip if not installed
    seen = []

    class FakeClient:
        async def connect(self):
            pass

        async def query(self, message):
            pass

        async def receive_response(self):
            seen.append(get_required_user_id())
            return
            yield  # makes this an async generator

        async def disconnect(self):
            pass

    from agentic_librarian.agents.backends.claude import ClaudeConversation

    with as_user(DEFAULT_USER_ID):
        convo = ClaudeConversation(client_factory=FakeClient)  # capture happens HERE
    try:
        with as_user(uuid4()):  # DIFFERENT ambient identity during the send
            convo.send("hello")  # only the CAPTURED identity may reach the loop thread
    finally:
        convo.close()
    assert seen == [DEFAULT_USER_ID]
