"""GH #193: one countable ``grounded_search`` line per grounded Gemini call. A log-based metric
counts the lines and sums ``search_queries`` (Gemini 3+ bills per search query), so the line's
shape on stdout is the contract: one JSON object, ``message`` and the fields at the top level."""

import json
from types import SimpleNamespace

import pytest

from agentic_librarian.core import search_log
from agentic_librarian.scouts import grounded_llm
from agentic_librarian.scouts import web_identify as wi

PROMPT = "Tell me about The Secret Prompt Title by Someone Private"
QUERIES = ["first secret query", "second secret query"]


def _response(queries: list[str] | None, model_version: str | None = "gemini-3.5-flash-lite"):
    meta = None if queries is None else SimpleNamespace(web_search_queries=queries, grounding_chunks=[])
    return SimpleNamespace(
        text="answer",
        candidates=[SimpleNamespace(grounding_metadata=meta)],
        usage_metadata=SimpleNamespace(prompt_token_count=1, candidates_token_count=1),
        model_version=model_version,
    )


def _client(responses: list):
    return SimpleNamespace(models=SimpleNamespace(generate_content=lambda **_kw: responses.pop(0)))


@pytest.fixture(autouse=True)
def _no_metering(monkeypatch):
    monkeypatch.setattr(grounded_llm, "record_llm_call", lambda *a, **k: None)


def _llm(responses: list, model_name: str = "gemini-2.5-flash") -> grounded_llm.GeminiGroundedLLM:
    llm = grounded_llm.GeminiGroundedLLM.__new__(grounded_llm.GeminiGroundedLLM)
    llm.model_name = model_name
    llm._client = _client(responses)
    return llm


def _records(caplog) -> list:
    return [r for r in caplog.records if r.name == search_log.LOGGER_NAME]


def _stdout_lines(capsys) -> list[dict]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]


def test_a_grounded_generate_logs_one_line_with_the_count_and_both_models(caplog, capsys, monkeypatch):
    monkeypatch.delenv("USE_SEARCH_GROUNDING", raising=False)
    caplog.set_level("INFO", logger=search_log.LOGGER_NAME)

    _llm([_response(QUERIES)]).generate(PROMPT, grounded=True)

    (record,) = _records(caplog)
    assert record.getMessage() == "grounded_search"
    assert record.levelname == "INFO"
    assert record.search_fields == {
        "requested_model": "gemini-2.5-flash",
        "model_version": "gemini-3.5-flash-lite",
        "search_queries": 2,
        "grounding_record": "present",
        "caller": "grounded_llm.generate",
    }
    (line,) = _stdout_lines(capsys)
    assert line == {
        "severity": "INFO",
        "message": "grounded_search",
        "requested_model": "gemini-2.5-flash",
        "model_version": "gemini-3.5-flash-lite",
        "search_queries": 2,
        "grounding_record": "present",
        "caller": "grounded_llm.generate",
    }


def test_the_line_never_carries_the_prompt_or_the_queries(capsys, monkeypatch):
    monkeypatch.delenv("USE_SEARCH_GROUNDING", raising=False)

    _llm([_response(QUERIES)]).generate(PROMPT, grounded=True)

    out = capsys.readouterr().out
    assert out.count("grounded_search") == 1
    for secret in ("Secret Prompt Title", "Someone Private", *QUERIES):
        assert secret not in out


@pytest.mark.parametrize(("grounded", "env"), [(False, "1"), (True, "0")])
def test_an_ungrounded_generate_logs_nothing(caplog, capsys, monkeypatch, grounded, env):
    monkeypatch.setenv("USE_SEARCH_GROUNDING", env)
    caplog.set_level("INFO", logger=search_log.LOGGER_NAME)

    _llm([_response(None)]).generate(PROMPT, grounded=grounded)

    assert _records(caplog) == []
    assert "grounded_search" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("queries", "record", "count"),
    [(None, "absent", 0), ([], "empty", 0), (["q"], "present", 1)],
)
def test_generate_with_grounding_logs_the_count_the_record_reports(caplog, queries, record, count):
    caplog.set_level("INFO", logger=search_log.LOGGER_NAME)

    _llm([_response(queries, model_version=None)], "gemini-3.5-flash-lite").generate_with_grounding(PROMPT)

    (logged,) = _records(caplog)
    assert logged.search_fields == {
        "requested_model": "gemini-3.5-flash-lite",
        "model_version": None,
        "search_queries": count,
        "grounding_record": record,
        "caller": "grounded_llm.generate_with_grounding",
    }


def test_the_web_fallback_search_logs_and_its_extraction_does_not(caplog):
    caplog.set_level("INFO", logger=search_log.LOGGER_NAME)
    provider = wi.GeminiWebSearch.__new__(wi.GeminiWebSearch)
    provider.model_name = "gemini-3.5-flash-lite"
    provider._client = _client([_response(["one"]), _response(None)])

    provider.search(PROMPT)
    provider.extract("extract this")

    (logged,) = _records(caplog)
    assert logged.search_fields == {
        "requested_model": "gemini-3.5-flash-lite",
        "model_version": "gemini-3.5-flash-lite",
        "search_queries": 1,
        "grounding_record": "present",
        "caller": "web_identify.search",
    }


def test_a_failure_to_log_never_costs_the_paid_answer(monkeypatch):
    def broken(**_kwargs):
        raise RuntimeError("logging is broken")

    monkeypatch.setattr(grounded_llm, "log_grounded_search", broken)
    monkeypatch.delenv("USE_SEARCH_GROUNDING", raising=False)

    assert _llm([_response(QUERIES)]).generate(PROMPT) == "answer"
    assert _llm([_response(QUERIES)]).generate_with_grounding(PROMPT).text == "answer"


def test_an_unknown_count_is_left_out_of_the_line(capsys):
    search_log.log_grounded_search(
        requested_model="m", model_version=None, search_queries=None, grounding_record=None, caller="x"
    )

    (line,) = _stdout_lines(capsys)
    assert "search_queries" not in line
    assert line["message"] == "grounded_search"


# --- the ADK Explorer (recommendation mesh and pipeline) ------------------------------------------------


def test_the_explorer_logs_each_model_response_and_leaves_it_unchanged(caplog, monkeypatch):
    from agentic_librarian.agents import services

    monkeypatch.delenv("GROUNDING_MODEL", raising=False)
    monkeypatch.delenv("EXPLORER_MODEL", raising=False)
    caplog.set_level("INFO", logger=search_log.LOGGER_NAME)
    llm_response = SimpleNamespace(
        grounding_metadata=SimpleNamespace(web_search_queries=QUERIES + [""]),
        model_version="gemini-3.5-flash-lite-002",
    )

    assert services._log_explorer_search(SimpleNamespace(), llm_response) is None

    (logged,) = _records(caplog)
    assert logged.search_fields == {
        "requested_model": "gemini-3.5-flash-lite",
        "model_version": "gemini-3.5-flash-lite-002",
        "search_queries": 2,
        "grounding_record": "present",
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
