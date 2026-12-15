"""GH #193: the audiobook scout's evidence rule, driven through the real Gemini provider on both
transports with fake SDK responses.

The Interactions record lists every search, so "no search step" proves the answer came from
memory and it is discarded (and logged). The generateContent record (the rollback transport)
leaves uncited searches out on Gemini 3+ (Trial 1: record absent on 81 of 90 calls), so it can
prove a search but never its absence: there the answer is used, as before this work."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from google.genai import errors as genai_errors

from agentic_librarian.scouts import grounded_llm as gl
from agentic_librarian.scouts import metadata_scout as md_scout

TITLE, AUTHOR = "Massif", "Garth Nix"
ANSWER = '{"title": "Massif", "narrators": ["Ray Porter"], "audio_minutes": 657}'
FACTS = {"title": "Massif", "narrator_names": ["Ray Porter"], "audio_minutes": 657}
DISCARDED = "audiobook_answer_discarded_no_search"


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    from agentic_librarian import llm_retry

    monkeypatch.setattr(llm_retry, "_sleep", lambda _s: None)
    monkeypatch.setattr(gl, "record_llm_call", lambda *a, **k: None)


def _interaction(text: str, queries: tuple[str, ...] | None):
    from google.genai import interactions

    steps: list[dict] = []
    if queries is not None:
        steps.append({"type": "google_search_call", "id": "c1", "arguments": {"queries": list(queries)}})
        steps.append({"type": "google_search_result", "call_id": "c1", "result": []})
    steps.append({"type": "model_output", "content": [{"type": "text", "text": text}]})
    return interactions.Interaction.model_validate(
        {
            "status": "completed",
            "model": "gemini-3.5-flash-lite",
            "usage": {"total_input_tokens": 1, "total_output_tokens": 1},
            "steps": steps,
        }
    )


def _schema_rejected_ix():
    import httpx
    from google.genai import _interactions

    response = httpx.Response(400, request=httpx.Request("POST", "https://example.invalid/v1beta/interactions"))
    body = {"error": {"code": 400, "message": "Invalid JSON schema"}}
    return _interactions.BadRequestError("Error code: 400", response=response, body=body)


def _content_response(text: str, queries: list[str] | None):
    meta = None if queries is None else SimpleNamespace(web_search_queries=queries, grounding_chunks=[])
    return SimpleNamespace(
        text=text,
        candidates=[SimpleNamespace(grounding_metadata=meta)],
        usage_metadata=SimpleNamespace(prompt_token_count=1, candidates_token_count=1),
        model_version="gemini-3.5-flash-lite",
    )


def _schema_rejected_content():
    return genai_errors.ClientError(400, {"error": {"code": 400, "message": "schema", "status": "INVALID_ARGUMENT"}})


def _scout(monkeypatch, transport: str, searched: bool, schema_rejected: bool):
    """The scout on the real provider. The schema call answers (or is rejected); a prose call
    (the fallback) answers with the same JSON text."""
    monkeypatch.setenv("GROUNDED_TRANSPORT", transport)
    calls: list[str] = []

    def create(**kwargs):
        schema = "response_format" in kwargs
        calls.append("schema" if schema else "prose")
        if schema and schema_rejected:
            raise _schema_rejected_ix()
        return _interaction(ANSWER, ("massif garth nix audiobook",) if searched else None)

    def generate_content(model, contents, config):
        schema = "response_json_schema" in config
        calls.append("schema" if schema else "prose")
        if schema and schema_rejected:
            raise _schema_rejected_content()
        return _content_response(ANSWER, ["massif garth nix audiobook"] if searched else None)

    llm = gl.GeminiGroundedLLM.__new__(gl.GeminiGroundedLLM)
    llm.model_name = "gemini-3.5-flash-lite"
    llm._client = SimpleNamespace(
        interactions=SimpleNamespace(create=create), models=SimpleNamespace(generate_content=generate_content)
    )
    return md_scout.DirectKnowledgeScout(api_key="k", llm=llm), calls


def _discards(capsys) -> list[dict]:
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    return [line for line in lines if line["message"] == DISCARDED]


CASES = [
    pytest.param(gl.TRANSPORT_INTERACTIONS, False, {}, id="interactions-no-search-discarded"),
    pytest.param(gl.TRANSPORT_INTERACTIONS, True, FACTS, id="interactions-searched-used"),
    pytest.param(gl.TRANSPORT_GENERATE_CONTENT, False, FACTS, id="generate-content-no-record-used"),
    pytest.param(gl.TRANSPORT_GENERATE_CONTENT, True, FACTS, id="generate-content-queries-used"),
]


@pytest.mark.parametrize(("transport", "searched", "expected"), CASES)
def test_schema_path_discards_only_what_the_record_proves(monkeypatch, capsys, transport, searched, expected):
    scout, calls = _scout(monkeypatch, transport, searched, schema_rejected=False)

    assert scout.scout_audiobook(TITLE, AUTHOR) == expected
    assert calls == ["schema"]
    discards = _discards(capsys)
    if expected:
        assert discards == []
    else:
        assert discards == [
            {
                "severity": "INFO",
                "message": DISCARDED,
                "caller": "metadata_scout.direct_knowledge",
                "title": TITLE,
                "path": "schema",
            }
        ]


@pytest.mark.parametrize(("transport", "searched", "expected"), CASES)
def test_fallback_path_discards_only_what_the_record_proves(monkeypatch, capsys, transport, searched, expected):
    scout, calls = _scout(monkeypatch, transport, searched, schema_rejected=True)

    assert scout.scout_audiobook(TITLE, AUTHOR) == expected
    assert calls == ["schema", "prose"]
    discards = _discards(capsys)
    if expected:
        assert discards == []
    else:
        assert [(d["caller"], d["title"], d["path"]) for d in discards] == [
            ("metadata_scout.direct_knowledge", TITLE, "prompt_json_fallback")
        ]


def test_the_discard_line_carries_no_author_or_answer(monkeypatch, capsys):
    scout, _calls = _scout(monkeypatch, gl.TRANSPORT_INTERACTIONS, False, schema_rejected=False)
    scout.scout_audiobook(TITLE, AUTHOR)

    out = capsys.readouterr().out
    assert DISCARDED in out
    for secret in (AUTHOR, "Ray Porter", "657"):
        assert secret not in out.split(DISCARDED)[1]


@pytest.mark.parametrize(
    ("answer", "proves"),
    [
        (gl.GroundedAnswer("t", (), (), gl.RECORD_EMPTY, record_complete=True), True),
        (gl.GroundedAnswer("t", ("q",), (), gl.RECORD_PRESENT, record_complete=True), False),
        # A search step the SDK could not parse still counts (record present, no listed query).
        (gl.GroundedAnswer("t", (), (), gl.RECORD_PRESENT, record_complete=True), False),
        (gl.GroundedAnswer("t", (), (), gl.RECORD_EMPTY), False),
        (gl.GroundedAnswer("t", (), (), gl.RECORD_ABSENT), False),
        (gl.GroundedAnswer("t"), False),
    ],
)
def test_record_proves_no_search(answer, proves):
    assert gl.record_proves_no_search(answer) is proves


def test_generate_with_grounding_marks_only_the_interactions_record_complete(monkeypatch):
    ix, _ = _scout(monkeypatch, gl.TRANSPORT_INTERACTIONS, False, schema_rejected=False)
    assert ix._llm.generate_with_grounding("p").record_complete is True
    gc, _ = _scout(monkeypatch, gl.TRANSPORT_GENERATE_CONTENT, False, schema_rejected=False)
    assert gc._llm.generate_with_grounding("p").record_complete is False
