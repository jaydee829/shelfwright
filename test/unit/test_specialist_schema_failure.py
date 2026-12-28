"""A chat turn survives a specialist that answers outside its output schema (GH #279).

The Analyst is built with an output schema. ADK checks the schema only after the model has
answered, so a model that replies in prose makes ADK raise a pydantic ``ValidationError``
inside the AgentTool's nested run, and before the fix that ended the whole chat turn. These
tests drive the real runner and mesh with scripted models (the GH #193 metering pattern) and
assert everything the turn promises: the reply, what the Librarian's next call received, the
usage rows and the log line. They also pin what must NOT be caught: every other exception
leaves the turn exactly as before, the call ceiling included.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import AsyncGenerator
from uuid import UUID

import pytest
from google.adk.models.google_llm import Gemini
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from pydantic import BaseModel, ValidationError

from agentic_librarian.agents import runtime, services
from agentic_librarian.core.user_context import as_user
from test.unit.test_subagent_usage_metering import (
    _SCRIPTS,
    CHAT_MODEL,
    USER,
    _call,
    _row_tuples,
    _text,
    _usage,
    usage_rows,  # noqa: F401 - pytest fixture
)

READER_MESSAGE = "please find me something cosy for a rainy weekend"
ANALYST_REQUEST = "reader wants cosy rainy-weekend reads"
ANALYST_PROSE = "To provide a recommendation, I would suggest a cosy mystery such as The Thursday Murder Club."
SERVICES_LOGGER = "agentic_librarian.agents.services"

_REQUESTS: dict[str, list[LlmRequest]] = {}


class _RecordingScriptedGemini(Gemini):
    """Answers from the per-agent script and keeps every request each agent's model received."""

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        agent = llm_request.config.labels["adk_agent_name"]
        _REQUESTS.setdefault(agent, []).append(llm_request)
        yield _SCRIPTS[agent].pop(0)


@pytest.fixture
def scripted(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-adk-key")
    monkeypatch.setattr(services, "_gemini", lambda name: _RecordingScriptedGemini(model=name))
    _SCRIPTS.clear()
    _REQUESTS.clear()
    yield _SCRIPTS
    leftovers = {agent: len(s) for agent, s in _SCRIPTS.items() if s}
    _SCRIPTS.clear()
    _REQUESTS.clear()
    assert not leftovers, f"scripted model answers never requested: {leftovers}"


def _turn() -> tuple[str, UUID]:
    async def run() -> tuple[str, UUID]:
        with as_user(USER):
            conv = await runtime.astart_conversation(user_id=str(USER), runner=runtime.build_runner())
            return await conv.asend(READER_MESSAGE), conv.conversation_id

    return asyncio.run(run())


def _analyst_result_seen_by_librarian() -> dict:
    """The Analyst's function response in the Librarian's second model request."""
    second = _REQUESTS["Librarian"][1]
    responses = [
        part.function_response
        for content in second.contents
        for part in content.parts or []
        if part.function_response is not None and part.function_response.name == "Analyst"
    ]
    assert len(responses) == 1
    return responses[0].response


def _replace_analyst_tool(monkeypatch, behaviour) -> None:
    """Swap the Analyst's preferences tool (built from the services global when the mesh is
    built) for one with the same name and signature, so its declaration is unchanged."""
    original = services.get_user_trope_preferences

    @functools.wraps(original)
    def fake(limit: int = 20) -> list[str]:
        return behaviour()

    monkeypatch.setattr(services, "get_user_trope_preferences", fake)


def test_analyst_prose_answer_no_longer_fails_the_turn(scripted, usage_rows, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    scripted["Librarian"] = [
        _call("Analyst", {"request": ANALYST_REQUEST}, _usage(100, 10), CHAT_MODEL),
        _text("Here are some cosy picks.", _usage(200, 20), CHAT_MODEL),
    ]
    scripted["Analyst"] = [_text(ANALYST_PROSE, _usage(11, 1), CHAT_MODEL)]

    reply, conversation_id = _turn()

    assert reply == "Here are some cosy picks."
    assert _analyst_result_seen_by_librarian() == {
        "error": "The Analyst returned no result: its answer was not in its required format. Carry on without it."
    }
    # Every model call keeps exactly one row, the failed Analyst answer included.
    assert _row_tuples(usage_rows) == sorted(
        [
            ("gemini", CHAT_MODEL, 100, 10, USER, conversation_id, "app"),
            ("gemini", CHAT_MODEL, 200, 20, USER, conversation_id, "app"),
            ("gemini", CHAT_MODEL, 11, 1, USER, conversation_id, "app"),
        ]
    )
    ours = [r for r in caplog.records if r.name == SERVICES_LOGGER]
    assert [(r.levelno, r.getMessage()) for r in ours] == [
        (
            logging.WARNING,
            "specialist Analyst answered outside its output schema Targets (json_invalid); "
            "the Librarian is told it returned no result",
        )
    ]
    everything_logged = "\n".join(r.getMessage() for r in caplog.records)
    for private in (READER_MESSAGE, ANALYST_REQUEST, ANALYST_PROSE):
        assert private not in everything_logged


def test_well_formed_analyst_answer_is_unchanged(scripted, usage_rows, caplog):  # noqa: F811
    scripted["Librarian"] = [
        _call("Analyst", {"request": ANALYST_REQUEST}, _usage(100, 10), CHAT_MODEL),
        _text("Try The Thursday Murder Club.", _usage(200, 20), CHAT_MODEL),
    ]
    scripted["Analyst"] = [
        _text('{"tropes": ["cosy mystery"], "styles": [], "session_constraints": []}', _usage(11, 1), CHAT_MODEL)
    ]

    reply, conversation_id = _turn()

    assert reply == "Try The Thursday Murder Club."
    assert _analyst_result_seen_by_librarian() == {
        "tropes": ["cosy mystery"],
        "styles": [],
        "session_constraints": [],
    }
    assert len(usage_rows) == 3
    assert not [r for r in caplog.records if r.name == SERVICES_LOGGER]


def test_critic_prose_answer_with_the_verdict_setting_on_does_not_fail_the_turn(
    scripted,
    usage_rows,  # noqa: F811
    monkeypatch,
    caplog,
):
    """CHAT_CRITIC_VERDICT=on gives the chat Critic an output schema, and ADR-099's callback
    covers it like the Analyst."""
    monkeypatch.setenv("CHAT_CRITIC_VERDICT", "on")
    caplog.set_level(logging.DEBUG)
    scripted["Librarian"] = [
        _call("Critic", {"request": "rank these"}, _usage(100, 10), CHAT_MODEL),
        _text("Here are some picks.", _usage(200, 20), CHAT_MODEL),
    ]
    scripted["Critic"] = [_text("1. The Thursday Murder Club", _usage(11, 1), CHAT_MODEL)]

    reply, _ = _turn()

    assert reply == "Here are some picks."
    responses = [
        part.function_response.response
        for content in _REQUESTS["Librarian"][1].contents
        for part in content.parts or []
        if part.function_response is not None and part.function_response.name == "Critic"
    ]
    assert responses == [
        {"error": "The Critic returned no result: its answer was not in its required format. Carry on without it."}
    ]
    assert len(usage_rows) == 3
    ours = [r.getMessage() for r in caplog.records if r.name == SERVICES_LOGGER]
    assert ours == [
        "specialist Critic answered outside its output schema CriticVerdict (json_invalid); "
        "the Librarian is told it returned no result"
    ]
    assert "The Thursday Murder Club" not in " ".join(r.getMessage() for r in caplog.records)


class _Probe(BaseModel):
    n: int


def _pydantic_error() -> ValidationError:
    try:
        _Probe.model_validate_json("not json")
    except ValidationError as error:
        return error
    raise AssertionError("expected a ValidationError")


@pytest.mark.parametrize(
    "boom",
    [RuntimeError("tool exploded"), _pydantic_error()],
    ids=["tool_error", "tool_raises_a_pydantic_validation_error"],
)
def test_other_exceptions_inside_the_specialist_propagate_unchanged(
    scripted,
    usage_rows,  # noqa: F811
    monkeypatch,
    boom,
):
    """Only the specialist's own schema check is caught. A tool inside the specialist that
    raises (even a pydantic ValidationError of its own) still ends the turn with the same object."""

    def explode() -> list[str]:
        raise boom

    _replace_analyst_tool(monkeypatch, explode)
    scripted["Librarian"] = [_call("Analyst", {"request": ANALYST_REQUEST}, _usage(100, 10), CHAT_MODEL)]
    scripted["Analyst"] = [_call("get_user_trope_preferences", {}, _usage(11, 1), CHAT_MODEL)]

    with pytest.raises(type(boom)) as raised:
        _turn()

    assert raised.value is boom
    assert sorted((r.input_tokens, r.output_tokens) for r in usage_rows) == [(11, 1), (100, 10)]


def test_call_ceiling_inside_the_specialist_still_ends_the_turn(scripted, usage_rows, monkeypatch):  # noqa: F811
    """The eval detects the ceiling by class name; it must still leave the turn as before."""
    monkeypatch.setenv("ADK_MAX_LLM_CALLS", "1")
    _replace_analyst_tool(monkeypatch, lambda: ["cosy mystery"])
    scripted["Librarian"] = [_call("Analyst", {"request": ANALYST_REQUEST}, _usage(100, 10), CHAT_MODEL)]
    # The Analyst's first call asks for its tool; its second call passes the ceiling of 1.
    scripted["Analyst"] = [_call("get_user_trope_preferences", {}, _usage(11, 1), CHAT_MODEL)]

    with pytest.raises(Exception) as raised:
        _turn()

    assert type(raised.value).__name__ == "LlmCallsLimitExceededError"
    assert sorted((r.input_tokens, r.output_tokens) for r in usage_rows) == [(11, 1), (100, 10)]


def test_one_shot_pipeline_critic_prose_still_ends_the_run(scripted, usage_rows, monkeypatch):  # noqa: F811
    """Not covered by GH #279, pinned so the gap is visible. The one-shot pipeline runs the
    Critic (built with CriticVerdict) as a SequentialAgent step, not through an AgentTool, so
    no tool error callback sees its schema failure and the run ends. The chat turn does not
    use this path."""
    from agentic_librarian.agents import pipeline as pipeline_mod
    from agentic_librarian.agents.backends import adk as adk_mod

    monkeypatch.setattr(pipeline_mod, "extract_candidate_ids", lambda state: [])
    monkeypatch.setattr(pipeline_mod, "enrich_and_persist_work", lambda title, author: None)
    monkeypatch.setattr(pipeline_mod, "log_suggestion", lambda **kw: "ok")
    monkeypatch.setattr(services, "log_grounded_search", lambda **kw: None)
    scripted["Analyst"] = [_text('{"tropes": ["heist"]}', _usage(10, 1), CHAT_MODEL)]
    scripted["Explorer"] = [_text("[]", _usage(20, 2), CHAT_MODEL)]
    scripted["Critic"] = [_text("I recommend Six of Crows.", _usage(30, 3), CHAT_MODEL)]

    async def run() -> str:
        with as_user(USER):
            return await adk_mod.ADKBackend().arun("a heist")

    with pytest.raises(ValidationError) as raised:
        asyncio.run(run())

    assert raised.value.title == "CriticVerdict"
    assert sorted((r.input_tokens, r.output_tokens) for r in usage_rows) == [(10, 1), (20, 2), (30, 3)]


ERROR_RESULT = {
    "error": "The Analyst returned no result: its answer was not in its required format. Carry on without it."
}
WARNING_LINE = (
    logging.WARNING,
    "specialist Analyst answered outside its output schema Targets (json_invalid); "
    "the Librarian is told it returned no result",
)


@pytest.mark.parametrize("answer", ["", '{"tropes": ["cosy"'], ids=["empty", "truncated_json"])
def test_empty_or_truncated_analyst_answer_is_caught_like_prose(scripted, usage_rows, caplog, answer):  # noqa: F811
    """An empty answer skips the save-to-state check and fails at AgentTool's own
    validate_schema call instead; truncated JSON fails at the first. Both are the same failure."""
    caplog.set_level(logging.DEBUG)
    scripted["Librarian"] = [
        _call("Analyst", {"request": ANALYST_REQUEST}, _usage(100, 10), CHAT_MODEL),
        _text("Here are some cosy picks.", _usage(200, 20), CHAT_MODEL),
    ]
    scripted["Analyst"] = [_text(answer, _usage(11, 1), CHAT_MODEL)]

    reply, conversation_id = _turn()

    assert reply == "Here are some cosy picks."
    assert _analyst_result_seen_by_librarian() == ERROR_RESULT
    assert _row_tuples(usage_rows) == sorted(
        [
            ("gemini", CHAT_MODEL, 100, 10, USER, conversation_id, "app"),
            ("gemini", CHAT_MODEL, 200, 20, USER, conversation_id, "app"),
            ("gemini", CHAT_MODEL, 11, 1, USER, conversation_id, "app"),
        ]
    )
    ours = [r for r in caplog.records if r.name == SERVICES_LOGGER]
    assert [(r.levelno, r.getMessage()) for r in ours] == [WARNING_LINE]


def test_matcher_refuses_a_schema_check_for_another_schema():
    """The identity check is what keeps a nested agent's schema failure (another schema) from
    being mistaken for this specialist's own."""
    from google.adk.utils._schema_utils import validate_schema

    from agentic_librarian.agents.schemas import Targets

    try:
        validate_schema(_Probe, "not json")
    except ValidationError as error:
        other = error
    else:
        raise AssertionError("expected a ValidationError")

    assert services._raised_by_schema_check(other, Targets) is False
    assert services._raised_by_schema_check(other, _Probe) is True


def test_two_analyst_failures_in_one_turn(scripted, usage_rows, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    scripted["Librarian"] = [
        _call("Analyst", {"request": ANALYST_REQUEST}, _usage(100, 10), CHAT_MODEL),
        _call("Analyst", {"request": ANALYST_REQUEST}, _usage(200, 20), CHAT_MODEL),
        _text("Here are some cosy picks.", _usage(300, 30), CHAT_MODEL),
    ]
    scripted["Analyst"] = [
        _text(ANALYST_PROSE, _usage(11, 1), CHAT_MODEL),
        _text('{"tropes": ["cosy"', _usage(22, 2), CHAT_MODEL),
    ]

    async def run():
        with as_user(USER):
            runner = runtime.build_runner()
            conv = await runtime.astart_conversation(user_id=str(USER), runner=runner)
            reply = await conv.asend(READER_MESSAGE)
            session = await runner.session_service.get_session(
                app_name=runtime.APP_NAME, user_id=str(USER), session_id=conv.session_id
            )
            return reply, conv.conversation_id, session

    reply, conversation_id, session = asyncio.run(run())

    assert reply == "Here are some cosy picks."
    analyst_results = [
        part.function_response.response
        for content in _REQUESTS["Librarian"][2].contents
        for part in content.parts or []
        if part.function_response is not None and part.function_response.name == "Analyst"
    ]
    assert analyst_results == [ERROR_RESULT, ERROR_RESULT]
    assert _row_tuples(usage_rows) == sorted(
        [
            ("gemini", CHAT_MODEL, 100, 10, USER, conversation_id, "app"),
            ("gemini", CHAT_MODEL, 200, 20, USER, conversation_id, "app"),
            ("gemini", CHAT_MODEL, 300, 30, USER, conversation_id, "app"),
            ("gemini", CHAT_MODEL, 11, 1, USER, conversation_id, "app"),
            ("gemini", CHAT_MODEL, 22, 2, USER, conversation_id, "app"),
        ]
    )
    ours = [r for r in caplog.records if r.name == SERVICES_LOGGER]
    assert [(r.levelno, r.getMessage()) for r in ours] == [WARNING_LINE, WARNING_LINE]
    assert "targets" not in session.state
