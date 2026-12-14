"""#100: grounded-scout + embedding metering. Fake response objects — no network, no DB
(record_llm_call is monkeypatched to a recorder)."""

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


@pytest.mark.parametrize(
    ("model_version", "recorded"),
    [
        # GH #193: Google answered gemini-2.5-flash requests with 3.5 Flash-Lite; the row must say so.
        ("gemini-3.5-flash-lite", "gemini-3.5-flash-lite"),
        (None, "gemini-2.5-flash"),
        ("", "gemini-2.5-flash"),
    ],
)
def test_the_row_names_the_model_that_answered(monkeypatch, model_version, recorded):
    rec = _Recorder()
    monkeypatch.setattr(grounded_llm, "record_llm_call", rec)
    response = SimpleNamespace(text="ok", usage_metadata=USAGE, model_version=model_version)

    grounded_llm._record_gemini_usage("gemini-2.5-flash", response)

    assert rec.calls == [("gemini", recorded, 10, 5)]


def test_a_response_without_the_attribute_records_the_requested_model(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(grounded_llm, "record_llm_call", rec)

    grounded_llm._record_gemini_usage("gemini-3.5-flash-lite", SimpleNamespace(usage_metadata=USAGE))

    assert rec.calls == [("gemini", "gemini-3.5-flash-lite", 10, 5)]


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


def test_embed_metering_names_the_model_that_answered_when_the_response_says(monkeypatch):
    from agentic_librarian.scouts import utils

    rec = _Recorder()
    monkeypatch.setattr(utils, "record_llm_call", rec)
    fake_resp = SimpleNamespace(embeddings=[SimpleNamespace(values=[0.0] * 4)], model_version="embed-v2")
    monkeypatch.setattr(utils, "get_shared_genai_client", lambda: _embed_client(fake_resp))

    utils.get_cached_embedding.cache_clear()
    utils.get_cached_embedding("m", "another text")
    utils.get_cached_embedding.cache_clear()

    assert rec.calls == [("gemini", "embed-v2", len("another text") // 4, 0)]
