"""#100: grounded-scout + embedding metering. Fake response objects — no network, no DB
(record_llm_call is monkeypatched to a recorder)."""

import json
from types import SimpleNamespace

import pytest

from agentic_librarian.scouts import grounded_llm


class _Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, vendor, model, input_tokens, output_tokens, conversation_id=None):
        self.calls.append((vendor, model, input_tokens, output_tokens))


@pytest.mark.parametrize(
    "usage,expected",
    [
        (
            SimpleNamespace(prompt_token_count=120, candidates_token_count=45),
            [("gemini", "gemini-3.5-flash-lite", 120, 45)],
        ),
        (
            SimpleNamespace(prompt_token_count=None, candidates_token_count=None),
            [("gemini", "gemini-3.5-flash-lite", 0, 0)],
        ),
        # Thinking is billed as output and search results read back as input; both are counted.
        (
            SimpleNamespace(
                prompt_token_count=100,
                tool_use_prompt_token_count=900,
                candidates_token_count=40,
                thoughts_token_count=600,
            ),
            [("gemini", "gemini-3.5-flash-lite", 1000, 640)],
        ),
        (None, []),  # no usage_metadata -> no row, no crash
    ],
)
def test_record_gemini_usage(monkeypatch, usage, expected):
    rec = _Recorder()
    monkeypatch.setattr(grounded_llm, "record_llm_call", rec)
    response = SimpleNamespace(text="ok", usage_metadata=usage)
    grounded_llm._record_gemini_usage("gemini-3.5-flash-lite", response)
    assert rec.calls == expected


USAGE = SimpleNamespace(prompt_token_count=10, candidates_token_count=5)


def _json_lines(capsys) -> list[dict]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]


@pytest.mark.parametrize(
    ("model_version", "rerouted"),
    [
        # GH #193: Google answered gemini-2.5-flash requests with 3.5 Flash-Lite.
        ("gemini-3.5-flash-lite", True),
        ("gemini-2.5-flash-001", False),  # a version suffix of the requested model
        ("gemini-2.5-flash", False),
        (None, False),
        ("", False),
    ],
)
def test_the_row_keeps_the_requested_model_and_a_reroute_is_logged(monkeypatch, capsys, model_version, rerouted):
    """The budgets count rows by the requested name (core/budgets), so the row never takes the
    answering model; the reroute goes to a WARNING line an alert can catch."""
    rec = _Recorder()
    monkeypatch.setattr(grounded_llm, "record_llm_call", rec)
    response = SimpleNamespace(text="ok", usage_metadata=USAGE, model_version=model_version)

    grounded_llm._record_gemini_usage("gemini-2.5-flash", response, "grounded_llm.generate")

    assert rec.calls == [("gemini", "gemini-2.5-flash", 10, 5)]
    expected = [
        {
            "severity": "WARNING",
            "message": "gemini_model_rerouted",
            "requested_model": "gemini-2.5-flash",
            "model_version": model_version,
            "caller": "grounded_llm.generate",
        }
    ]
    assert _json_lines(capsys) == (expected if rerouted else [])


@pytest.mark.parametrize(
    ("requested", "answered", "rerouted"),
    [
        ("gemini-3.5-flash", "gemini-3.5-flash-lite", True),  # a sibling model, not a version
        ("gemini-3.5-flash-lite", "gemini-3.5-flash-lite-preview", True),  # a different build
        ("gemini-2.5-flash", "gemini-3.5-flash-lite", True),
        ("gemini-3.5-flash-lite", "gemini-3.5-flash-lite", False),
        ("gemini-3.5-flash-lite", "gemini-3.5-flash-lite-002", False),
        ("gemini-3.5-flash-lite", "gemini-3.5-flash-lite-09-2025", False),
        ("gemini-3.5-flash-lite", "models/gemini-3.5-flash-lite", False),
        ("models/gemini-3.5-flash-lite", "gemini-3.5-flash-lite-001", False),
    ],
)
def test_only_another_model_counts_as_a_reroute(capsys, requested, answered, rerouted):
    from agentic_librarian.core import search_log

    assert search_log.is_rerouted(requested, answered) is rerouted
    search_log.warn_if_rerouted(requested, SimpleNamespace(model_version=answered), "c")
    assert len(_json_lines(capsys)) == (1 if rerouted else 0)


def test_a_reroute_is_logged_even_without_usage_metadata(monkeypatch, capsys):
    rec = _Recorder()
    monkeypatch.setattr(grounded_llm, "record_llm_call", rec)

    grounded_llm._record_gemini_usage("m-requested", SimpleNamespace(model_version="m-other"), "x")

    assert rec.calls == []
    assert [line["message"] for line in _json_lines(capsys)] == ["gemini_model_rerouted"]


def _embed_client(response):
    return SimpleNamespace(models=SimpleNamespace(embed_content=lambda **kw: response))


def test_embed_metering_records_only_on_cache_miss(monkeypatch):
    from agentic_librarian.scouts import utils

    rec = _Recorder()
    monkeypatch.setattr(utils, "record_llm_call", rec)

    fake_resp = SimpleNamespace(embeddings=[SimpleNamespace(values=[0.0] * 4)])
    monkeypatch.setattr(utils, "get_shared_genai_client", lambda: _embed_client(fake_resp))

    utils.get_cached_embedding.cache_clear()
    utils.get_cached_embedding("m", "some tag text!!")  # miss -> one row
    utils.get_cached_embedding("m", "some tag text!!")  # hit -> no new row
    assert rec.calls == [("gemini", "m", len("some tag text!!") // 4, 0)]


def test_embed_metering_keeps_the_requested_model_and_logs_a_reroute(monkeypatch, capsys):
    from agentic_librarian.scouts import utils

    rec = _Recorder()
    monkeypatch.setattr(utils, "record_llm_call", rec)
    fake_resp = SimpleNamespace(embeddings=[SimpleNamespace(values=[0.0] * 4)], model_version="embed-v2")
    monkeypatch.setattr(utils, "get_shared_genai_client", lambda: _embed_client(fake_resp))

    utils.get_cached_embedding.cache_clear()
    utils.get_cached_embedding("gemini-embedding-001", "another text")
    utils.get_cached_embedding.cache_clear()

    assert rec.calls == [("gemini", "gemini-embedding-001", len("another text") // 4, 0)]
    assert _json_lines(capsys) == [
        {
            "severity": "WARNING",
            "message": "gemini_model_rerouted",
            "requested_model": "gemini-embedding-001",
            "model_version": "embed-v2",
            "caller": "embeddings",
        }
    ]
