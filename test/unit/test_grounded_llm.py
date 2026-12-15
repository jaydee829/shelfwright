import json
from unittest.mock import MagicMock

import pytest
from google.genai import errors as genai_errors
from pydantic import BaseModel

import agentic_librarian.scouts.grounded_llm as gl


def test_extract_text_prefers_text_then_parts():
    direct = MagicMock()
    direct.text = "hello"
    assert gl._extract_text(direct) == "hello"

    grounded = MagicMock()
    grounded.text = None
    part = MagicMock()
    part.text = '{"x": 1}'
    grounded.candidates = [MagicMock(content=MagicMock(parts=[part]))]
    assert gl._extract_text(grounded) == '{"x": 1}'

    empty = MagicMock()
    empty.text = None
    empty.candidates = []
    assert gl._extract_text(empty) is None


def test_gemini_generate_grounded_and_plain(monkeypatch):
    captured = {}

    class FakeModels:
        def generate_content(self, model, contents, config):
            captured["model"] = model
            captured["config"] = config
            resp = MagicMock()
            resp.text = "RESULT"
            return resp

    class FakeClient:
        def __init__(self, *a, **k):
            self.models = FakeModels()

    monkeypatch.setattr(gl.genai, "Client", FakeClient)
    monkeypatch.setenv("USE_SEARCH_GROUNDING", "1")
    monkeypatch.setenv("GROUNDING_MODEL", "gemini-test")

    llm = gl.GeminiGroundedLLM(api_key="k")
    assert llm.generate("p", grounded=True) == "RESULT"
    assert captured["config"]["tools"] == [{"google_search": {}}]
    assert captured["model"] == "gemini-test"

    llm.generate("p", grounded=False)
    assert captured["config"]["tools"] == []


def test_gemini_respects_use_search_grounding_flag(monkeypatch):
    captured = {}

    class FakeModels:
        def generate_content(self, model, contents, config):
            captured["config"] = config
            resp = MagicMock()
            resp.text = "x"
            return resp

    class FakeClient:
        def __init__(self, *a, **k):
            self.models = FakeModels()

    monkeypatch.setattr(gl.genai, "Client", FakeClient)
    monkeypatch.setenv("USE_SEARCH_GROUNDING", "0")
    gl.GeminiGroundedLLM(api_key="k").generate("p", grounded=True)
    assert captured["config"]["tools"] == []


def test_factory_selects_backend(monkeypatch):
    monkeypatch.setattr(gl.genai, "Client", lambda *a, **k: MagicMock())
    monkeypatch.setenv("AGENT_BACKEND", "adk")
    assert isinstance(gl.get_grounded_llm("k"), gl.GeminiGroundedLLM)
    monkeypatch.delenv("AGENT_BACKEND", raising=False)
    assert isinstance(gl.get_grounded_llm("k"), gl.GeminiGroundedLLM)
    monkeypatch.setenv("AGENT_BACKEND", "claude")
    assert isinstance(gl.get_grounded_llm("k"), gl.ClaudeGroundedLLM)


def test_factory_threads_model_name_to_gemini(monkeypatch):
    monkeypatch.setattr(gl.genai, "Client", lambda *a, **k: MagicMock())
    monkeypatch.delenv("AGENT_BACKEND", raising=False)
    llm = gl.get_grounded_llm("k", model_name="gemini-custom")
    assert llm.model_name == "gemini-custom"  # not silently ignored


def test_factory_raises_on_unknown_backend(monkeypatch):
    import pytest

    monkeypatch.setenv("AGENT_BACKEND", "gemni")  # typo
    with pytest.raises(ValueError, match="Unknown AGENT_BACKEND"):
        gl.get_grounded_llm("k")


def test_claude_generate_collects_result_and_sets_tools(monkeypatch):
    captured = {}

    class FakeMsg:
        def __init__(self, result):
            self.result = result

    async def fake_query(prompt, options):
        captured["allowed_tools"] = options.allowed_tools
        captured["model"] = options.model
        yield FakeMsg(None)
        yield FakeMsg("CLAUDE_JSON")

    fake_sdk = MagicMock()
    fake_sdk.query = fake_query
    fake_sdk.ClaudeAgentOptions = lambda **kw: MagicMock(**kw)
    monkeypatch.setitem(__import__("sys").modules, "claude_agent_sdk", fake_sdk)
    monkeypatch.setenv("CLAUDE_MODEL", "claude-test")

    llm = gl.ClaudeGroundedLLM()
    assert llm.generate("p", grounded=True) == "CLAUDE_JSON"
    assert captured["allowed_tools"] == ["WebSearch"]
    assert captured["model"] == "claude-test"
    assert llm.generate("p", grounded=False) == "CLAUDE_JSON"
    assert captured["allowed_tools"] == []


def test_claude_generate_works_inside_running_loop(monkeypatch):
    import asyncio

    class FakeMsg:
        def __init__(self, result):
            self.result = result

    async def fake_query(prompt, options):
        yield FakeMsg("CLAUDE_JSON")

    fake_sdk = MagicMock()
    fake_sdk.query = fake_query
    fake_sdk.ClaudeAgentOptions = lambda **kw: MagicMock(**kw)
    monkeypatch.setitem(__import__("sys").modules, "claude_agent_sdk", fake_sdk)

    async def driver():
        # generate() is sync but invoked from within a running loop — must offload, not raise.
        return gl.ClaudeGroundedLLM().generate("p", grounded=True)

    assert asyncio.run(driver()) == "CLAUDE_JSON"


def _grounded_response(queries, uris, text="NOTE"):
    resp = MagicMock()
    resp.text = text
    meta = MagicMock()
    meta.web_search_queries = queries
    meta.grounding_chunks = [MagicMock(web=MagicMock(uri=u)) for u in uris]
    resp.candidates = [MagicMock(grounding_metadata=meta)]
    return resp


def _gemini_returning(monkeypatch, response, captured):
    class FakeModels:
        def generate_content(self, model, contents, config):
            captured["config"] = config
            return response

    class FakeClient:
        def __init__(self, *a, **k):
            self.models = FakeModels()

    monkeypatch.setattr(gl.genai, "Client", FakeClient)
    monkeypatch.setattr(gl, "record_llm_call", lambda *a, **k: None)
    return gl.GeminiGroundedLLM(api_key="k")


def test_generate_with_grounding_reports_queries_and_distinct_sources(monkeypatch):
    captured = {}
    resp = _grounded_response(["book x review", "book x pov"], ["https://a", "https://b", "https://a"])
    # The evidence method always offers the tool, even where generate() would not.
    monkeypatch.setenv("USE_SEARCH_GROUNDING", "0")
    answer = _gemini_returning(monkeypatch, resp, captured).generate_with_grounding("p")
    assert answer == gl.GroundedAnswer(
        "NOTE", ("book x review", "book x pov"), ("https://a", "https://b"), gl.RECORD_PRESENT
    )
    assert captured["config"]["tools"] == [{"google_search": {}}]


def test_generate_with_grounding_shows_when_the_tool_did_not_fire(monkeypatch):
    resp = MagicMock()
    resp.text = "from memory"
    resp.candidates = [MagicMock(grounding_metadata=None)]
    answer = _gemini_returning(monkeypatch, resp, {}).generate_with_grounding("p")
    assert answer == gl.GroundedAnswer("from memory", (), (), gl.RECORD_ABSENT)


def test_generate_with_grounding_tolerates_a_response_without_candidates(monkeypatch):
    resp = MagicMock()
    resp.text = None
    resp.candidates = []
    answer = _gemini_returning(monkeypatch, resp, {}).generate_with_grounding("p")
    assert answer == gl.GroundedAnswer("", (), (), gl.RECORD_ABSENT)


def _sdk_response(metadata, text="NOTE", candidates=True):
    """A real google-genai response object, as the API client returns it."""
    from google.genai import types

    if not candidates:
        return types.GenerateContentResponse(candidates=[])
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(parts=[types.Part(text=text)]),
                grounding_metadata=metadata,
                finish_reason="STOP",
            )
        ]
    )


def _metadata(queries=None, uris=None):
    from google.genai import types

    chunks = None if uris is None else [types.GroundingChunk(web=types.GroundingChunkWeb(uri=u)) for u in uris]
    return types.GroundingMetadata(web_search_queries=queries, grounding_chunks=chunks)


@pytest.mark.parametrize(
    ("response", "record", "queries", "uris"),
    [
        # The 2026-12 JSON trial: no grounding_metadata at all, though the answer had searched.
        (_sdk_response(None), gl.RECORD_ABSENT, (), ()),
        (_sdk_response(None, candidates=False), gl.RECORD_ABSENT, (), ()),
        # A metadata object with nothing in it, or with sources but no query list.
        (_sdk_response(_metadata()), gl.RECORD_EMPTY, (), ()),
        (_sdk_response(_metadata([], [])), gl.RECORD_EMPTY, (), ()),
        (_sdk_response(_metadata(None, ["https://a"])), gl.RECORD_EMPTY, (), ("https://a",)),
        (
            _sdk_response(_metadata(["book review"], ["https://a", "https://b"])),
            gl.RECORD_PRESENT,
            ("book review",),
            ("https://a", "https://b"),
        ),
    ],
    ids=["absent", "no_candidates", "empty", "empty_lists", "sources_without_queries", "present"],
)
def test_the_answer_says_whether_the_grounding_record_was_absent_empty_or_present(
    monkeypatch, response, record, queries, uris
):
    answer = _gemini_returning(monkeypatch, response, {}).generate_with_grounding("p")
    assert answer.grounding_record == record
    assert (answer.search_queries, answer.source_uris) == (queries, uris)
    assert answer.text == ("" if not response.candidates else "NOTE")


def test_a_provider_that_cannot_report_has_no_grounding_record():
    class TextOnly:
        def generate(self, prompt, grounded=True):
            return "x"

    assert gl.generate_with_grounding(TextOnly(), "p").grounding_record is None


def test_helper_marks_grounding_unknown_for_a_provider_that_cannot_report_it():
    class TextOnly:
        def generate(self, prompt, grounded=True):
            return f"{prompt}:{grounded}"

    assert gl.generate_with_grounding(TextOnly(), "p") == gl.GroundedAnswer("p:True", None, None)


def test_helper_uses_the_providers_own_method_when_present():
    class Reporting:
        def generate(self, prompt, grounded=True):
            raise AssertionError("must use generate_with_grounding")

        def generate_with_grounding(self, prompt):
            return gl.GroundedAnswer("t", ("q",), ("u",))

    assert gl.generate_with_grounding(Reporting(), "p") == gl.GroundedAnswer("t", ("q",), ("u",))


class _Audio(BaseModel):
    narrators: list[str]
    audio_minutes: int | None = None


def _json_response(text, queries=None, model_version=None):
    resp = MagicMock()
    resp.text = text
    resp.model_version = model_version
    resp.candidates = [MagicMock(grounding_metadata=_metadata(queries) if queries is not None else None)]
    return resp


def _gemini_sequence(monkeypatch, items, calls, usage=None):
    """Fake client that returns (or raises) ``items`` in order, recording each config."""
    queue = list(items)

    class FakeModels:
        def generate_content(self, model, contents, config):
            calls.append({"model": model, "config": config})
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    class FakeClient:
        def __init__(self, *a, **k):
            self.models = FakeModels()

    monkeypatch.setattr(gl.genai, "Client", FakeClient)
    monkeypatch.setattr(gl, "record_llm_call", lambda *a, **k: usage.append(a) if usage is not None else None)
    return gl.GeminiGroundedLLM(api_key="k", model_name="gemini-test")


_GOOD = '{"narrators":["Ray Porter"],"audio_minutes":970}'


@pytest.mark.parametrize("grounded, tools", [(True, [{"google_search": {}}]), (False, [])])
def test_generate_json_sends_schema_and_search_tool(monkeypatch, grounded, tools):
    calls = []
    llm = _gemini_sequence(monkeypatch, [_json_response(_GOOD, ["q"])], calls)
    llm.generate_json("p", _Audio, grounded=grounded)
    config = calls[0]["config"]
    assert calls[0]["model"] == "gemini-test"
    assert config["response_mime_type"] == "application/json"
    assert config["response_json_schema"] == _Audio.model_json_schema()
    assert config["tools"] == tools


def test_generate_json_returns_validated_model_and_search_record(monkeypatch):
    queries = ["project hail mary audiobook"]
    resp = _grounded_response(queries, ["https://a", "https://b"], text=_GOOD)
    answer = _gemini_sequence(monkeypatch, [resp], []).generate_json("p", _Audio)
    assert answer == gl.StructuredAnswer(
        data=_Audio(narrators=["Ray Porter"], audio_minutes=970),
        searched=True,
        search_queries=("project hail mary audiobook",),
        source_uris=("https://a", "https://b"),
        grounding_record=gl.RECORD_PRESENT,
        raw_text=_GOOD,
    )


def test_generate_json_no_search_record_is_searched_false(monkeypatch):
    answer = _gemini_sequence(monkeypatch, [_json_response(_GOOD)], []).generate_json("p", _Audio)
    assert answer.data == _Audio(narrators=["Ray Porter"], audio_minutes=970)
    assert answer.searched is False
    assert answer.search_queries == ()
    assert answer.source_uris == ()
    assert answer.grounding_record == gl.RECORD_ABSENT


def test_generate_json_tolerates_code_fences(monkeypatch):
    fenced = "```json\n" + _GOOD + "\n```"
    answer = _gemini_sequence(monkeypatch, [_json_response(fenced, ["q"])], []).generate_json("p", _Audio)
    assert answer.data == _Audio(narrators=["Ray Porter"], audio_minutes=970)
    assert answer.raw_text == fenced


def test_generate_json_invalid_then_valid_retries_once(monkeypatch):
    calls, usage = [], []
    items = [_json_response('{"narrators": "not a list"}', ["q1"]), _json_response(_GOOD, ["q2"])]
    answer = _gemini_sequence(monkeypatch, items, calls, usage).generate_json("p", _Audio)
    assert len(calls) == 2
    assert answer.data == _Audio(narrators=["Ray Porter"], audio_minutes=970)
    assert answer.search_queries == ("q2",)
    assert answer.raw_text == _GOOD
    assert [u[1] for u in usage] == ["gemini-test", "gemini-test"]


def test_generate_json_invalid_twice_is_none_with_raw_text(monkeypatch):
    calls = []
    bad = '{"narrators": 5}'
    answer = _gemini_sequence(monkeypatch, [_json_response(bad), _json_response(bad)], calls).generate_json("p", _Audio)
    assert len(calls) == 2
    assert answer.data is None
    assert answer.raw_text == bad


def test_generate_json_empty_response_is_none(monkeypatch):
    calls = []
    empty = MagicMock()
    empty.text = None
    empty.candidates = []
    answer = _gemini_sequence(monkeypatch, [empty, empty], calls).generate_json("p", _Audio)
    assert len(calls) == 2
    assert answer.data is None
    assert answer.raw_text == ""
    assert answer.searched is False


def test_generate_json_surfaces_schema_rejection(monkeypatch):
    err = genai_errors.ClientError(
        400, {"error": {"code": 400, "message": "schema too deep", "status": "INVALID_ARGUMENT"}}
    )
    llm = _gemini_sequence(monkeypatch, [err], [])
    with pytest.raises(gl.SchemaUnsupportedError, match="gemini-test"):
        llm.generate_json("p", _Audio)


def test_generate_json_other_client_errors_propagate(monkeypatch):
    err = genai_errors.ClientError(429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}})
    with pytest.raises(genai_errors.ClientError):
        _gemini_sequence(monkeypatch, [err], []).generate_json("p", _Audio)


def test_generate_json_logs_grounded_search_with_caller(monkeypatch, capsys):
    _gemini_sequence(monkeypatch, [_json_response(_GOOD, ["q"])], []).generate_json("p", _Audio, caller="x.y")
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if "grounded_search" in line]
    assert len(lines) == 1
    assert lines[0]["caller"] == "x.y"
    assert lines[0]["requested_model"] == "gemini-test"
    assert lines[0]["search_queries"] == 1


def test_generate_json_ungrounded_does_not_log_grounded_search(monkeypatch, capsys):
    _gemini_sequence(monkeypatch, [_json_response(_GOOD)], []).generate_json("p", _Audio, grounded=False)
    assert "grounded_search" not in capsys.readouterr().out


def test_claude_generate_json_validates_and_reports_unknown_search(monkeypatch):
    prompts = []

    async def fake_agenerate(self, prompt, grounded):
        prompts.append((prompt, grounded))
        return _GOOD

    monkeypatch.setattr(gl.ClaudeGroundedLLM, "_agenerate", fake_agenerate)
    answer = gl.ClaudeGroundedLLM().generate_json("p", _Audio)
    assert answer == gl.StructuredAnswer(
        data=_Audio(narrators=["Ray Porter"], audio_minutes=970),
        searched=None,
        search_queries=None,
        source_uris=None,
        grounding_record=None,
        raw_text=_GOOD,
    )
    assert prompts[0][0].startswith("p")
    assert "narrators" in prompts[0][0]
    assert prompts[0][1] is True
