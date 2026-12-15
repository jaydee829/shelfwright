"""GH #193: one countable ``grounded_search`` line per grounded Gemini call. A log-based metric
counts the lines and sums ``search_queries`` (Gemini 3+ bills per search query), so the line's
shape on stdout is the contract: one JSON object, ``message`` and the fields at the top level.

Metering is recorded for real in these tests (a recorder, not a no-op), so every test also
sees what the usage row says."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentic_librarian.core import search_log, tiers
from agentic_librarian.scouts import grounded_llm
from agentic_librarian.scouts import web_identify as wi

SRC = Path(__file__).resolve().parents[2] / "src"
PROMPT = "Tell me about The Secret Prompt Title by Someone Private"
QUERIES = ["first secret query", "second secret query"]
USAGE = SimpleNamespace(prompt_token_count=7, candidates_token_count=3)


def _response(queries: list[str] | None, model_version: str | None = "gemini-3.5-flash-lite", text: str = "answer"):
    meta = None if queries is None else SimpleNamespace(web_search_queries=queries, grounding_chunks=[])
    return SimpleNamespace(
        text=text,
        candidates=[SimpleNamespace(grounding_metadata=meta)],
        usage_metadata=USAGE,
        model_version=model_version,
    )


def _client(responses: list):
    return SimpleNamespace(models=SimpleNamespace(generate_content=lambda **_kw: responses.pop(0)))


@pytest.fixture(autouse=True)
def generate_content_transport(monkeypatch) -> None:
    """The responses above are generateContent-shaped, so these tests run the rollback transport;
    the Interactions transport has its own contract tests at the end of this file."""
    monkeypatch.setenv("GROUNDED_TRANSPORT", "generate_content")


@pytest.fixture(autouse=True)
def metered(monkeypatch) -> list[tuple]:
    """Every usage row the code under test writes: (vendor, model, input, output)."""
    rows: list[tuple] = []
    monkeypatch.setattr(
        grounded_llm,
        "record_llm_call",
        lambda vendor, model, i, o, conversation_id=None: rows.append((vendor, model, i, o)),
    )
    return rows


def _llm(responses: list, model_name: str = "gemini-2.5-flash") -> grounded_llm.GeminiGroundedLLM:
    llm = grounded_llm.GeminiGroundedLLM.__new__(grounded_llm.GeminiGroundedLLM)
    llm.model_name = model_name
    llm._client = _client(responses)
    return llm


def _web_search(responses: list, model_name: str = "gemini-3.5-flash-lite") -> wi.GeminiWebSearch:
    provider = wi.GeminiWebSearch.__new__(wi.GeminiWebSearch)
    provider.model_name = model_name
    provider._llm = _llm(responses, model_name)
    provider._client = provider._llm._client
    return provider


# The extraction asks for a schema, so its answer must be one; prose is retried.
EXTRACTION = '{"found": false, "title": "", "author": ""}'


def _lines(capsys, message: str = search_log.GROUNDED_SEARCH) -> list[dict]:
    out = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    return [line for line in out if line["message"] == message]


def test_a_grounded_generate_logs_one_line_with_the_count_and_both_models(capsys, monkeypatch, metered):
    monkeypatch.delenv("USE_SEARCH_GROUNDING", raising=False)

    _llm([_response(QUERIES)]).generate(PROMPT, grounded=True)

    assert _lines(capsys) == [
        {
            "severity": "INFO",
            "message": "grounded_search",
            "requested_model": "gemini-2.5-flash",
            "model_version": "gemini-3.5-flash-lite",
            "search_queries": 2,
            "grounding_record": "present",
            "caller": "grounded_llm.generate",
        }
    ]
    assert metered == [("gemini", "gemini-2.5-flash", 7, 3)]


def test_the_line_never_carries_the_prompt_or_the_queries(capsys, monkeypatch):
    monkeypatch.delenv("USE_SEARCH_GROUNDING", raising=False)

    _llm([_response(QUERIES)]).generate(PROMPT, grounded=True)

    out = capsys.readouterr().out
    assert out.count("grounded_search") == 1
    for secret in ("Secret Prompt Title", "Someone Private", *QUERIES):
        assert secret not in out


@pytest.mark.parametrize(("grounded", "env"), [(False, "1"), (True, "0")])
def test_an_ungrounded_generate_logs_no_search_but_is_metered(capsys, monkeypatch, metered, grounded, env):
    monkeypatch.setenv("USE_SEARCH_GROUNDING", env)

    _llm([_response(None, model_version=None)]).generate(PROMPT, grounded=grounded)

    assert capsys.readouterr().out == ""
    assert metered == [("gemini", "gemini-2.5-flash", 7, 3)]


@pytest.mark.parametrize(
    ("queries", "record", "count"),
    [(None, "absent", 0), ([], "empty", 0), (["q"], "present", 1)],
)
def test_generate_with_grounding_logs_the_count_the_record_reports(capsys, metered, queries, record, count):
    _llm([_response(queries, model_version=None)], "gemini-3.5-flash-lite").generate_with_grounding(PROMPT)

    assert _lines(capsys) == [
        {
            "severity": "INFO",
            "message": "grounded_search",
            "requested_model": "gemini-3.5-flash-lite",
            "model_version": None,
            "search_queries": count,
            "grounding_record": record,
            "caller": "grounded_llm.generate_with_grounding",
        }
    ]
    assert metered == [("gemini", "gemini-3.5-flash-lite", 7, 3)]


def test_the_web_fallback_search_logs_and_both_its_calls_are_metered(capsys, metered):
    provider = _web_search([_response(["one"]), _response(None, text=EXTRACTION)])

    provider.search(PROMPT)
    provider.extract("extract this")

    assert _lines(capsys) == [
        {
            "severity": "INFO",
            "message": "grounded_search",
            "requested_model": "gemini-3.5-flash-lite",
            "model_version": "gemini-3.5-flash-lite",
            "search_queries": 1,
            "grounding_record": "present",
            "caller": "web_identify.search",
        }
    ]
    assert metered == [("gemini", "gemini-3.5-flash-lite", 7, 3), ("gemini", "gemini-3.5-flash-lite", 7, 3)]


def test_a_failure_to_log_never_costs_the_paid_answer_or_its_usage_row(monkeypatch, metered):
    def broken(**_kwargs):
        raise RuntimeError("logging is broken")

    monkeypatch.setattr(grounded_llm, "log_grounded_search", broken)
    monkeypatch.delenv("USE_SEARCH_GROUNDING", raising=False)

    assert _llm([_response(QUERIES)]).generate(PROMPT) == "answer"
    assert _llm([_response(QUERIES)]).generate_with_grounding(PROMPT).text == "answer"
    assert metered == [("gemini", "gemini-2.5-flash", 7, 3)] * 2


def test_an_unknown_count_is_left_out_of_the_line(capsys):
    search_log.log_grounded_search(
        requested_model="m", model_version=None, search_queries=None, grounding_record=None, caller="x"
    )

    (line,) = _lines(capsys)
    assert "search_queries" not in line


# --- the budget invariant: a rerouted grounded call still counts (core/budgets) -------------------------

GROUNDED_CALLS = {
    "generate": lambda model: _llm([_response(["q"], "some-other-model")], model).generate(PROMPT),
    "generate_with_grounding": lambda model: _llm(
        [_response(["q"], "some-other-model")], model
    ).generate_with_grounding(PROMPT),
    "web_search": lambda model: _web_search([_response(["q"], "some-other-model")], model).search(PROMPT),
    "web_extract": lambda model: _web_search([_response(None, "some-other-model", EXTRACTION)], model).extract(PROMPT),
}


@pytest.mark.parametrize("call", sorted(GROUNDED_CALLS))
@pytest.mark.parametrize("research_model", [None, "gemini-research-x"])
def test_a_rerouted_call_is_recorded_under_a_name_the_grounded_budgets_count(
    monkeypatch, capsys, metered, call, research_model
):
    """``grounded_calls_today`` counts rows whose model is in ``grounded_model_names()``. A row
    under the answering model would escape it and the grounded limits would read 0."""
    monkeypatch.delenv("GROUNDING_MODEL", raising=False)
    monkeypatch.delenv("EXPLORER_MODEL", raising=False)
    if research_model:
        monkeypatch.setenv("STYLE_RESEARCH_MODEL", research_model)
    else:
        monkeypatch.delenv("STYLE_RESEARCH_MODEL", raising=False)
    model = research_model or tiers.grounding_model_name()

    GROUNDED_CALLS[call](model)

    ((_vendor, recorded, _i, _o),) = metered
    assert recorded in tiers.grounded_model_names()
    (warning,) = _lines(capsys, search_log.MODEL_REROUTED)
    assert warning["severity"] == "WARNING"
    assert (warning["requested_model"], warning["model_version"]) == (model, "some-other-model")


# --- the lines survive whatever logging configuration a process sets up ---------------------------------


def _run(code: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    return subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)


LOG_ONE = (
    "from agentic_librarian.core.search_log import log_grounded_search\n"
    "log_grounded_search(requested_model='m', model_version=None, search_queries=1, grounding_record='present',"
    " caller='c')\n"
)


def test_a_root_logging_setup_does_not_duplicate_the_line():
    result = _run("import logging, sys\nlogging.basicConfig(level=logging.INFO, stream=sys.stdout)\n" + LOG_ONE)

    assert result.stdout.count("grounded_search") == 1
    assert json.loads(result.stdout.strip())["search_queries"] == 1


def test_a_dict_config_that_disables_existing_loggers_does_not_silence_the_line():
    result = _run(
        "from agentic_librarian.core import search_log\n"
        "import logging.config\n"
        "logging.config.dictConfig({'version': 1, 'disable_existing_loggers': True,"
        " 'loggers': {'agentic_librarian': {'level': 'ERROR', 'handlers': []}}})\n" + LOG_ONE
    )

    (line,) = result.stdout.splitlines()
    assert json.loads(line)["message"] == "grounded_search"


# --- the ADK Explorer (recommendation mesh and pipeline) ------------------------------------------------


def test_the_explorer_logs_each_model_response_and_leaves_it_unchanged(capsys, monkeypatch):
    from agentic_librarian.agents import services

    monkeypatch.delenv("GROUNDING_MODEL", raising=False)
    monkeypatch.delenv("EXPLORER_MODEL", raising=False)
    llm_response = SimpleNamespace(
        grounding_metadata=SimpleNamespace(web_search_queries=QUERIES + [""]),
        model_version="gemini-3.5-flash-lite-002",
    )

    assert services._log_explorer_search(SimpleNamespace(), llm_response) is None

    out = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert out == [  # a version suffix of the requested model is not a reroute
        {
            "severity": "INFO",
            "message": "grounded_search",
            "requested_model": "gemini-3.5-flash-lite",
            "model_version": "gemini-3.5-flash-lite-002",
            "search_queries": 2,
            "grounding_record": "present",
            "caller": "adk.explorer",
        }
    ]


def test_a_rerouted_explorer_response_is_warned_about(capsys, monkeypatch):
    from agentic_librarian.agents import services

    monkeypatch.delenv("GROUNDING_MODEL", raising=False)
    monkeypatch.delenv("EXPLORER_MODEL", raising=False)

    services._log_explorer_search(SimpleNamespace(), SimpleNamespace(grounding_metadata=None, model_version="other"))

    (warning,) = _lines(capsys, search_log.MODEL_REROUTED)
    assert warning == {
        "severity": "WARNING",
        "message": "gemini_model_rerouted",
        "requested_model": "gemini-3.5-flash-lite",
        "model_version": "other",
        "caller": "adk.explorer",
    }


def test_a_failure_to_log_never_fails_the_explorer_turn(monkeypatch):
    from agentic_librarian.agents import services

    def broken(**_kwargs):
        raise RuntimeError("logging is broken")

    monkeypatch.setattr(services, "log_grounded_search", broken)

    assert services._log_explorer_search(SimpleNamespace(), SimpleNamespace(grounding_metadata=None)) is None


def test_the_explorer_agent_carries_the_callback(monkeypatch):
    from agentic_librarian.agents import services

    monkeypatch.setenv("GOOGLE_API_KEY", "test-adk-key")
    assert services.ExplorerAgent().after_model_callback is services._log_explorer_search


# --- the same contract on the Interactions transport (the default; GH #193 Task 2b) -------------------


def _interaction(queries: list[str] | None, model: str = "gemini-3.5-flash-lite", tool_count: int | None = None):
    """A real SDK Interaction shaped like the 2026-12-15 capture: one google_search_call step per
    search, then the answer as model_output text."""
    from google.genai import interactions

    steps: list[dict] = []
    if queries is not None:
        steps.append({"type": "google_search_call", "id": "c1", "arguments": {"queries": queries}})
        steps.append({"type": "google_search_result", "call_id": "c1", "result": []})
    steps.append({"type": "model_output", "content": [{"type": "text", "text": "answer"}]})
    usage: dict = {
        "total_input_tokens": 7,
        "total_output_tokens": 3,
        "total_tool_use_tokens": 0,
        "total_thought_tokens": 0,
    }
    if tool_count is not None:
        usage["grounding_tool_count"] = [{"type": "google_search", "count": tool_count}]
    return interactions.Interaction.model_validate(
        {"status": "completed", "model": model, "usage": usage, "steps": steps}
    )


def _ix_llm(monkeypatch, interactions_: list, model_name: str = "gemini-2.5-flash") -> grounded_llm.GeminiGroundedLLM:
    monkeypatch.delenv("GROUNDED_TRANSPORT", raising=False)  # the default
    llm = grounded_llm.GeminiGroundedLLM.__new__(grounded_llm.GeminiGroundedLLM)
    llm.model_name = model_name
    llm._client = SimpleNamespace(interactions=SimpleNamespace(create=lambda **_kw: interactions_.pop(0)))
    return llm


def test_interactions_generate_logs_one_line_with_the_billed_count_and_both_models(capsys, monkeypatch, metered):
    monkeypatch.delenv("USE_SEARCH_GROUNDING", raising=False)

    _ix_llm(monkeypatch, [_interaction(QUERIES, tool_count=3)]).generate(PROMPT, grounded=True)

    assert _lines(capsys) == [
        {
            "severity": "INFO",
            "message": "grounded_search",
            "requested_model": "gemini-2.5-flash",
            "model_version": "gemini-3.5-flash-lite",
            "search_queries": 3,
            "grounding_record": "present",
            "caller": "grounded_llm.generate",
        }
    ]
    assert metered == [("gemini", "gemini-2.5-flash", 7, 3)]


def test_interactions_line_never_carries_the_prompt_or_the_queries(capsys, monkeypatch):
    monkeypatch.delenv("USE_SEARCH_GROUNDING", raising=False)

    _ix_llm(monkeypatch, [_interaction(QUERIES)]).generate_with_grounding(PROMPT)

    out = capsys.readouterr().out
    assert out.count("grounded_search") == 1
    for secret in ("Secret Prompt Title", "Someone Private", *QUERIES):
        assert secret not in out


@pytest.mark.parametrize(("grounded", "env"), [(False, "1"), (True, "0")])
def test_interactions_ungrounded_generate_logs_no_search_but_is_metered(capsys, monkeypatch, metered, grounded, env):
    monkeypatch.setenv("USE_SEARCH_GROUNDING", env)

    _ix_llm(monkeypatch, [_interaction(None, model="gemini-2.5-flash")]).generate(PROMPT, grounded=grounded)

    assert capsys.readouterr().out == ""
    assert metered == [("gemini", "gemini-2.5-flash", 7, 3)]


@pytest.mark.parametrize(("queries", "record", "count"), [(None, "empty", 0), (["q"], "present", 1)])
def test_interactions_generate_with_grounding_logs_the_steps_record(
    capsys, monkeypatch, metered, queries, record, count
):
    llm = _ix_llm(monkeypatch, [_interaction(queries)], "gemini-3.5-flash-lite")

    llm.generate_with_grounding(PROMPT)

    (line,) = _lines(capsys)
    assert (line["search_queries"], line["grounding_record"]) == (count, record)
    assert line["caller"] == "grounded_llm.generate_with_grounding"
    assert metered == [("gemini", "gemini-3.5-flash-lite", 7, 3)]


def test_interactions_failure_to_log_never_costs_the_paid_answer_or_its_usage_row(monkeypatch, metered):
    def broken(**_kwargs):
        raise RuntimeError("logging is broken")

    monkeypatch.setattr(grounded_llm, "log_grounded_search", broken)
    monkeypatch.delenv("USE_SEARCH_GROUNDING", raising=False)

    assert _ix_llm(monkeypatch, [_interaction(QUERIES)]).generate(PROMPT) == "answer"
    assert _ix_llm(monkeypatch, [_interaction(QUERIES)]).generate_with_grounding(PROMPT).text == "answer"
    assert metered == [("gemini", "gemini-2.5-flash", 7, 3)] * 2


@pytest.mark.parametrize("call", ["generate", "generate_with_grounding"])
def test_interactions_rerouted_call_is_recorded_under_a_name_the_grounded_budgets_count(
    monkeypatch, capsys, metered, call
):
    monkeypatch.delenv("GROUNDING_MODEL", raising=False)
    monkeypatch.delenv("STYLE_RESEARCH_MODEL", raising=False)
    model = tiers.grounding_model_name()

    getattr(_ix_llm(monkeypatch, [_interaction(["q"], "some-other-model")], model), call)(PROMPT)

    ((_vendor, recorded, _i, _o),) = metered
    assert recorded in tiers.grounded_model_names()
    (warning,) = _lines(capsys, search_log.MODEL_REROUTED)
    assert (warning["requested_model"], warning["model_version"]) == (model, "some-other-model")
