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
    monkeypatch.setenv("GROUNDED_TRANSPORT", "generate_content")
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
    monkeypatch.setenv("GROUNDED_TRANSPORT", "generate_content")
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
    monkeypatch.setenv("GROUNDED_TRANSPORT", "generate_content")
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
    monkeypatch.setenv("GROUNDED_TRANSPORT", "generate_content")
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


def test_generate_json_no_search_record_is_searched_unknown(monkeypatch):
    answer = _gemini_sequence(monkeypatch, [_json_response(_GOOD)], []).generate_json("p", _Audio)
    assert answer.data == _Audio(narrators=["Ray Porter"], audio_minutes=970)
    # generateContent's record leaves uncited searches out on Gemini 3+ (GH #193): it can prove a
    # search ran, never that none did. Only the Interactions record may say False.
    assert answer.searched is None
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
    assert answer.searched is None  # generateContent cannot prove no search ran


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


# --- the Interactions transport (the default; GH #193 Task 2b) -------------------------------------------
# Fakes are real SDK ``Interaction`` objects built from wire JSON shaped like the 2026-12-15 capture
# (schema + google_search, store=false): google_search_call steps carry ``arguments.queries``, a
# google_search_result and a thought step follow, and the answer is a model_output step's text content.


def _ix(
    text: str | None = _GOOD,
    search_steps: tuple[tuple[str, ...], ...] = (),
    tool_count: int | None = None,
    model: str = "gemini-test",
    usage: dict | None = None,
    annotations: list[dict] | None = None,
    status: str = "completed",
):
    from google.genai import interactions

    steps: list[dict] = []
    for n, queries in enumerate(search_steps):
        steps.append(
            {
                "type": "google_search_call",
                "id": f"call_{n}",
                "arguments": {"queries": list(queries)},
                "search_type": "web_search",
            }
        )
        steps.append(
            {"type": "google_search_result", "call_id": f"call_{n}", "result": [{"search_suggestions": "<p/>"}]}
        )
    steps.append({"type": "thought", "signature": "sig"})
    if text is not None:
        content = {"type": "text", "text": text}
        if annotations is not None:
            content["annotations"] = annotations
        steps.append({"type": "model_output", "content": [content]})
    wire_usage = {
        "total_input_tokens": 77,
        "total_output_tokens": 39,
        "total_tool_use_tokens": 0,
        "total_thought_tokens": 0,
        **(usage or {}),
    }
    if tool_count is not None:
        wire_usage["grounding_tool_count"] = [{"type": "google_search", "count": tool_count}]
    return interactions.Interaction.model_validate(
        {"status": status, "object": "interaction", "model": model, "usage": wire_usage, "steps": steps}
    )


@pytest.fixture(autouse=True)
def no_retry_sleep(monkeypatch) -> list[float]:
    """The Interactions transport's retry waits, recorded instead of slept."""
    from agentic_librarian import llm_retry

    waited: list[float] = []
    monkeypatch.setattr(llm_retry, "_sleep", waited.append)
    return waited


def _ix_sequence(monkeypatch, items, calls, usage=None, transport="interactions"):
    """Fake client whose ``interactions.create`` returns (or raises) ``items`` in order and records
    its kwargs. ``generate_content`` fails the test: this transport must never reach it."""
    queue = list(items)

    class FakeInteractions:
        def create(self, **kwargs):
            calls.append(kwargs)
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    class FakeModels:
        def generate_content(self, **_kwargs):
            raise AssertionError("generateContent called on the interactions transport")

    class FakeClient:
        def __init__(self, *a, **k):
            self.models = FakeModels()
            self.interactions = FakeInteractions()

    monkeypatch.setattr(gl.genai, "Client", FakeClient)
    if transport is None:
        monkeypatch.delenv("GROUNDED_TRANSPORT", raising=False)
    else:
        monkeypatch.setenv("GROUNDED_TRANSPORT", transport)
    monkeypatch.setattr(gl, "record_llm_call", lambda *a, **k: usage.append(a) if usage is not None else None)
    return gl.GeminiGroundedLLM(api_key="k", model_name="gemini-test")


def _bad_request(status: int = 400, message: str = "Invalid JSON schema"):
    """An error as the SDK raises it for ``status`` (classes from google.genai._interactions)."""
    import httpx
    from google.genai import _interactions

    response = httpx.Response(status, request=httpx.Request("POST", "https://example.invalid/v1beta/interactions"))
    cls = {400: _interactions.BadRequestError, 429: _interactions.RateLimitError}.get(
        status, _interactions.InternalServerError
    )
    body = {"error": {"code": status, "message": message}}
    return cls(f"Error code: {status} - {body}", response=response, body=body)


def _grounded_lines(capsys) -> list[dict]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if '"grounded_search"' in line]


@pytest.mark.parametrize("grounded", [True, False])
def test_interactions_request_carries_schema_tool_and_store_false(monkeypatch, grounded):
    calls = []
    llm = _ix_sequence(monkeypatch, [_ix(search_steps=(("q",),))], calls, transport=None)
    llm.generate_json("the prompt", _Audio, grounded=grounded)

    expected = {
        "model": "gemini-test",
        "input": "the prompt",
        "store": False,
        "automatic_continuation": False,
        "response_format": {"type": "text", "mime_type": "application/json", "schema": _Audio.model_json_schema()},
    }
    if grounded:
        expected["tools"] = [{"type": "google_search"}]
    assert calls == [expected]


def test_interactions_search_steps_become_the_search_record(monkeypatch, capsys):
    usage = []
    resp = _ix(search_steps=(("massif audiobook narrators", "massif audible"), ("massif length",)), tool_count=3)
    answer = _ix_sequence(monkeypatch, [resp], [], usage).generate_json("p", _Audio)

    assert answer == gl.StructuredAnswer(
        data=_Audio(narrators=["Ray Porter"], audio_minutes=970),
        searched=True,
        search_queries=("massif audiobook narrators", "massif audible", "massif length"),
        source_uris=(),
        grounding_record=gl.RECORD_PRESENT,
        raw_text=_GOOD,
    )
    assert usage == [("gemini", "gemini-test", 77, 39)]
    assert len(_grounded_lines(capsys)) == 1


def test_interactions_two_queries_in_one_step_keep_their_order(monkeypatch):
    resp = _ix(search_steps=(("first query", "second query"),), tool_count=2)
    answer = _ix_sequence(monkeypatch, [resp], []).generate_json("p", _Audio)
    assert answer.searched is True
    assert answer.search_queries == ("first query", "second query")
    assert answer.grounding_record == gl.RECORD_PRESENT


def test_interactions_no_search_step_is_searched_false(monkeypatch, capsys):
    usage = []
    answer = _ix_sequence(monkeypatch, [_ix()], [], usage).generate_json("p", _Audio, caller="x.y")

    assert answer.data == _Audio(narrators=["Ray Porter"], audio_minutes=970)
    assert answer.searched is False
    assert answer.search_queries == ()
    assert answer.source_uris == ()
    assert answer.grounding_record == gl.RECORD_EMPTY
    assert usage == [("gemini", "gemini-test", 77, 39)]
    (line,) = _grounded_lines(capsys)
    assert (line["search_queries"], line["grounding_record"], line["caller"]) == (0, gl.RECORD_EMPTY, "x.y")


def test_interactions_usage_counts_tool_and_thought_tokens(monkeypatch):
    usage = []
    resp = _ix(
        search_steps=(("q",),),
        usage={
            "total_input_tokens": 77,
            "total_tool_use_tokens": 900,
            "total_output_tokens": 39,
            "total_thought_tokens": 120,
        },
    )
    _ix_sequence(monkeypatch, [resp], [], usage).generate_json("p", _Audio)
    assert usage == [("gemini", "gemini-test", 977, 159)]


def test_interactions_reroute_is_warned_and_metered_under_the_requested_name(monkeypatch, capsys):
    usage = []
    resp = _ix(search_steps=(("q",),), model="some-other-model")
    _ix_sequence(monkeypatch, [resp], [], usage).generate_json("p", _Audio, caller="x.y")

    assert [u[1] for u in usage] == ["gemini-test"]
    out = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    (warning,) = [line for line in out if line["message"] == "gemini_model_rerouted"]
    assert warning == {
        "severity": "WARNING",
        "message": "gemini_model_rerouted",
        "requested_model": "gemini-test",
        "model_version": "some-other-model",
        "caller": "x.y",
    }


def test_interactions_grounded_search_line_uses_grounding_tool_count(monkeypatch, capsys):
    resp = _ix(search_steps=(("q1", "q2"),), tool_count=3)
    _ix_sequence(monkeypatch, [resp], []).generate_json("p", _Audio, caller="x.y")

    assert _grounded_lines(capsys) == [
        {
            "severity": "INFO",
            "message": "grounded_search",
            "requested_model": "gemini-test",
            "model_version": "gemini-test",
            "search_queries": 3,
            "grounding_record": gl.RECORD_PRESENT,
            "caller": "x.y",
        }
    ]


def test_interactions_grounded_search_line_falls_back_to_the_listed_queries(monkeypatch, capsys):
    resp = _ix(search_steps=(("q1", "q2"),), tool_count=None)
    _ix_sequence(monkeypatch, [resp], []).generate_json("p", _Audio)
    (line,) = _grounded_lines(capsys)
    assert line["search_queries"] == 2


def test_interactions_invalid_then_valid_retries_once(monkeypatch, capsys):
    calls, usage = [], []
    items = [
        _ix('{"narrators": "not a list"}', search_steps=(("q1",),)),
        _ix(_GOOD, search_steps=(("q2",),)),
    ]
    answer = _ix_sequence(monkeypatch, items, calls, usage).generate_json("p", _Audio)

    assert len(calls) == 2
    assert calls[0] == calls[1]
    assert answer.data == _Audio(narrators=["Ray Porter"], audio_minutes=970)
    assert answer.search_queries == ("q2",)
    assert answer.raw_text == _GOOD
    assert [u[1] for u in usage] == ["gemini-test", "gemini-test"]
    assert len(_grounded_lines(capsys)) == 2


def test_interactions_empty_output_is_none(monkeypatch, capsys):
    calls, usage = [], []
    answer = _ix_sequence(monkeypatch, [_ix(None), _ix(None)], calls, usage).generate_json("p", _Audio, caller="x.y")
    assert len(calls) == 2
    assert answer.data is None
    assert answer.raw_text == ""
    assert answer.searched is False
    assert usage == [("gemini", "gemini-test", 77, 39)] * 2
    lines = _grounded_lines(capsys)
    assert [(line["caller"], line["search_queries"], line["grounding_record"]) for line in lines] == [
        ("x.y", 0, gl.RECORD_EMPTY)
    ] * 2


def test_interactions_400_is_schema_unsupported(monkeypatch, capsys, no_retry_sleep):
    calls, usage = [], []
    llm = _ix_sequence(monkeypatch, [_bad_request(400)], calls, usage)
    with pytest.raises(gl.SchemaUnsupportedError, match="gemini-test"):
        llm.generate_json("p", _Audio)
    assert usage == []
    assert len(calls) == 1
    assert no_retry_sleep == []
    assert "grounded_search" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "message", ["API key not valid. Please pass a valid API key.", "Billing account disabled", "quota exceeded"]
)
def test_interactions_400_about_the_key_or_account_is_not_a_schema_rejection(monkeypatch, message):
    """A bad key arrives as a 400 too; scouts fall back on SchemaUnsupportedError, so a key
    problem must propagate as itself and be classified as an outage."""
    from google.genai import _interactions

    from agentic_librarian.style_vocab.outage import is_provider_outage

    llm = _ix_sequence(monkeypatch, [_bad_request(400, message)], [])
    with pytest.raises(_interactions.BadRequestError) as caught:
        llm.generate_json("p", _Audio)
    assert is_provider_outage(caught.value) is True


@pytest.mark.parametrize("message", ["API key not valid. Please pass a valid API key.", "billing account disabled"])
def test_generate_content_400_about_the_key_or_account_is_not_a_schema_rejection(monkeypatch, message):
    err = genai_errors.ClientError(400, {"error": {"code": 400, "message": message, "status": "INVALID_ARGUMENT"}})
    with pytest.raises(genai_errors.ClientError):
        _gemini_sequence(monkeypatch, [err], []).generate_json("p", _Audio)


def test_interactions_rate_limit_is_retried_then_propagates(monkeypatch, no_retry_sleep):
    from google.genai import _interactions

    from agentic_librarian.llm_retry import RETRY_OPTIONS

    calls, usage = [], []
    llm = _ix_sequence(monkeypatch, [_bad_request(429)] * RETRY_OPTIONS.attempts, calls, usage)
    with pytest.raises(_interactions.RateLimitError):
        llm.generate_json("p", _Audio)
    assert len(calls) == RETRY_OPTIONS.attempts
    assert len(no_retry_sleep) == RETRY_OPTIONS.attempts - 1
    assert usage == []


def test_interactions_a_transient_failure_then_success_is_one_metered_call(monkeypatch, no_retry_sleep):
    calls, usage = [], []
    llm = _ix_sequence(monkeypatch, [_bad_request(503), _ix(search_steps=(("q",),))], calls, usage)
    answer = llm.generate_json("p", _Audio)
    assert answer.data == _Audio(narrators=["Ray Porter"], audio_minutes=970)
    assert len(calls) == 2
    assert usage == [("gemini", "gemini-test", 77, 39)]


@pytest.mark.parametrize("status", ["requires_continuation", "incomplete", "failed"])
def test_interactions_an_unfinished_interaction_is_an_unusable_answer(monkeypatch, capsys, status):
    """Continuation is off, so a cut-off answer comes back as it is: each is metered once and
    treated like an empty answer (one retry, then data=None), never raised."""
    calls, usage = [], []
    items = [_ix(_GOOD, search_steps=(("q",),), status=status)] * 2
    answer = _ix_sequence(monkeypatch, items, calls, usage).generate_json("p", _Audio)

    assert len(calls) == 2
    assert all(call["automatic_continuation"] is False for call in calls)
    assert answer.data is None
    assert answer.raw_text == ""
    assert answer.searched is True
    assert usage == [("gemini", "gemini-test", 77, 39)] * 2
    assert len(_grounded_lines(capsys)) == 2


def test_interactions_an_unfinished_prose_answer_is_empty(monkeypatch):
    llm = _ix_sequence(monkeypatch, [_ix("Half a no", search_steps=(("q",),), status="incomplete")], [])
    assert llm.generate_with_grounding("p") == gl.GroundedAnswer(
        "", ("q",), (), gl.RECORD_PRESENT, record_complete=True
    )


def test_interactions_a_reported_search_without_a_parsed_step_still_counts_as_searched(monkeypatch, capsys):
    """A search step the SDK cannot parse becomes an UnknownStep; the API's own count still says
    a search ran, and the evidence rule must not throw the searched answer away."""
    answer = _ix_sequence(monkeypatch, [_ix(tool_count=2)], []).generate_json("p", _Audio)
    assert (answer.searched, answer.search_queries, answer.grounding_record) == (True, (), gl.RECORD_PRESENT)
    (line,) = _grounded_lines(capsys)
    assert (line["search_queries"], line["grounding_record"]) == (2, gl.RECORD_PRESENT)


def test_interactions_a_search_step_without_queries_counts_as_one_search(monkeypatch, capsys):
    answer = _ix_sequence(monkeypatch, [_ix(search_steps=((),))], []).generate_json("p", _Audio)
    assert (answer.searched, answer.search_queries, answer.grounding_record) == (True, (), gl.RECORD_PRESENT)
    (line,) = _grounded_lines(capsys)
    assert line["search_queries"] == 1


def test_interactions_prose_citations_become_source_uris(monkeypatch):
    calls = []
    annotations = [
        {"type": "url_citation", "url": "https://redirect/a", "title": "libro.fm", "start_index": 0, "end_index": 64},
        {
            "type": "url_citation",
            "url": "https://redirect/b",
            "title": "audible.com",
            "start_index": 66,
            "end_index": 121,
        },
        {
            "type": "url_citation",
            "url": "https://redirect/a",
            "title": "libro.fm",
            "start_index": 125,
            "end_index": 271,
        },
    ]
    resp = _ix("Narrated by Ray Porter.", search_steps=(("q1", "q2"),), tool_count=2, annotations=annotations)
    answer = _ix_sequence(monkeypatch, [resp], calls).generate_with_grounding("p")

    assert answer == gl.GroundedAnswer(
        "Narrated by Ray Porter.",
        ("q1", "q2"),
        ("https://redirect/a", "https://redirect/b"),
        gl.RECORD_PRESENT,
        record_complete=True,
    )
    assert calls == [
        {
            "model": "gemini-test",
            "input": "p",
            "store": False,
            "automatic_continuation": False,
            "tools": [{"type": "google_search"}],
        }
    ]


def test_generate_and_generate_with_grounding_use_interactions(monkeypatch, capsys):
    calls, usage = [], []
    items = [_ix("A", search_steps=(("q",),)), _ix("B"), _ix("C", search_steps=(("q",),))]
    llm = _ix_sequence(monkeypatch, items, calls, usage, transport=None)
    monkeypatch.setenv("USE_SEARCH_GROUNDING", "1")

    assert llm.generate("p1", grounded=True) == "A"
    assert llm.generate("p2", grounded=False) == "B"
    # The evidence method always offers the tool, even where generate() would not.
    monkeypatch.setenv("USE_SEARCH_GROUNDING", "0")
    assert llm.generate_with_grounding("p3") == gl.GroundedAnswer(
        "C", ("q",), (), gl.RECORD_PRESENT, record_complete=True
    )

    tool = [{"type": "google_search"}]
    assert calls == [
        {"model": "gemini-test", "input": "p1", "store": False, "automatic_continuation": False, "tools": tool},
        {"model": "gemini-test", "input": "p2", "store": False, "automatic_continuation": False},
        {"model": "gemini-test", "input": "p3", "store": False, "automatic_continuation": False, "tools": tool},
    ]
    assert usage == [("gemini", "gemini-test", 77, 39)] * 3
    lines = _grounded_lines(capsys)
    assert [line["caller"] for line in lines] == ["grounded_llm.generate", "grounded_llm.generate_with_grounding"]


def test_interactions_generate_respects_use_search_grounding_flag(monkeypatch, capsys):
    calls = []
    llm = _ix_sequence(monkeypatch, [_ix("x")], calls)
    monkeypatch.setenv("USE_SEARCH_GROUNDING", "0")
    llm.generate("p", grounded=True)
    assert "tools" not in calls[0]
    assert _grounded_lines(capsys) == []


def test_transport_setting_selects_generate_content(monkeypatch):
    calls = []
    gc_calls = []

    class FakeInteractions:
        def create(self, **kwargs):
            calls.append(kwargs)
            raise AssertionError("interactions.create called on the generate_content transport")

    class FakeModels:
        def generate_content(self, model, contents, config):
            gc_calls.append(config)
            return _json_response(_GOOD, ["q"])

    class FakeClient:
        def __init__(self, *a, **k):
            self.models = FakeModels()
            self.interactions = FakeInteractions()

    monkeypatch.setattr(gl.genai, "Client", FakeClient)
    monkeypatch.setattr(gl, "record_llm_call", lambda *a, **k: None)
    llm = gl.GeminiGroundedLLM(api_key="k", model_name="gemini-test")
    # Read at call time, so an operator can flip it without rebuilding the provider.
    monkeypatch.setenv("GROUNDED_TRANSPORT", "generate_content")

    llm.generate("p")
    llm.generate_with_grounding("p")
    answer = llm.generate_json("p", _Audio)

    assert calls == []
    assert len(gc_calls) == 3
    assert answer.grounding_record == gl.RECORD_PRESENT


def test_unknown_transport_fails_at_construction(monkeypatch):
    with pytest.raises(ValueError, match="GROUNDED_TRANSPORT"):
        _ix_sequence(monkeypatch, [_ix()], [], transport="interaction")  # typo


def test_a_transport_typo_set_after_construction_still_fails_loudly(monkeypatch):
    llm = _ix_sequence(monkeypatch, [_ix()], [])
    monkeypatch.setenv("GROUNDED_TRANSPORT", "generate-content")
    with pytest.raises(ValueError, match="GROUNDED_TRANSPORT"):
        llm.generate("p")


# --- end to end through the REAL SDK create(), over a mock transport (no network) -----------------------


def _real_llm(monkeypatch, handler, usage):
    from test.genai_fakes import route

    monkeypatch.delenv("GROUNDED_TRANSPORT", raising=False)
    monkeypatch.setattr(gl, "record_llm_call", lambda *a, **k: usage.append(a))
    llm = gl.GeminiGroundedLLM(api_key="test-key", model_name="gemini-3.5-flash-lite")
    return llm, route(llm._client, handler)


def test_end_to_end_a_captured_schema_search_answer(monkeypatch, capsys, no_retry_sleep):
    import httpx

    from test.genai_fakes import captured

    usage = []
    llm, bodies = _real_llm(monkeypatch, lambda request: httpx.Response(200, json=captured()), usage)

    answer = llm.generate_json("the prompt", _Audio, caller="x.y")

    assert bodies == [
        {
            "model": "gemini-3.5-flash-lite",
            "input": "the prompt",
            "tools": [{"type": "google_search"}],
            "store": False,
            "response_format": {"type": "text", "mime_type": "application/json", "schema": _Audio.model_json_schema()},
        }
    ]
    assert answer == gl.StructuredAnswer(
        data=_Audio(narrators=["Ray Porter"], audio_minutes=657),
        searched=True,
        search_queries=("Massif Garth Nix audiobook narrators duration", "Massif Garth Nix audible"),
        source_uris=(),
        grounding_record=gl.RECORD_PRESENT,
        raw_text='{\n  "title": "Massif",\n  "narrators": [\n    "Ray Porter"\n  ],\n  "audio_minutes": 657\n}',
    )
    assert usage == [("gemini", "gemini-3.5-flash-lite", 77, 39)]
    assert capsys.readouterr().out.splitlines() == [
        json.dumps(
            {
                "caller": "x.y",
                "grounding_record": "present",
                "message": "grounded_search",
                "model_version": "gemini-3.5-flash-lite",
                "requested_model": "gemini-3.5-flash-lite",
                "search_queries": 2,
                "severity": "INFO",
            },
            sort_keys=True,
        )
    ]
    assert no_retry_sleep == []


def test_end_to_end_continuation_is_off(monkeypatch, no_retry_sleep):
    """A requires_continuation answer is not continued (one request per attempt); its cut-off
    text is unusable, so the retry-once runs and the answer is data=None."""
    import httpx

    from test.genai_fakes import captured

    usage = []
    cut = captured(status="requires_continuation", continuation_token="t1", id="i1")
    llm, bodies = _real_llm(monkeypatch, lambda request: httpx.Response(200, json=cut), usage)

    answer = llm.generate_json("p", _Audio)

    assert len(bodies) == 2
    assert all("continuation_token" not in body for body in bodies)
    assert answer.data is None
    assert usage == [("gemini", "gemini-3.5-flash-lite", 77, 39)] * 2


def test_end_to_end_a_constant_503_is_tried_exactly_as_often_as_generate_content(monkeypatch, no_retry_sleep):
    import httpx
    from google.genai import _interactions

    from agentic_librarian.llm_retry import RETRY_OPTIONS
    from test.genai_fakes import error_body

    usage = []
    llm, bodies = _real_llm(monkeypatch, lambda request: httpx.Response(503, json=error_body(503, "busy")), usage)

    with pytest.raises(_interactions.InternalServerError):
        llm.generate("p")

    assert len(bodies) == RETRY_OPTIONS.attempts == 5
    assert len(no_retry_sleep) == 4
    assert usage == []


def test_end_to_end_a_bad_key_400_is_not_a_schema_rejection(monkeypatch, no_retry_sleep):
    import httpx
    from google.genai import _interactions

    from test.genai_fakes import error_body

    usage = []
    llm, bodies = _real_llm(
        monkeypatch,
        lambda request: httpx.Response(400, json=error_body(400, "API key not valid. Please pass a valid API key.")),
        usage,
    )
    with pytest.raises(_interactions.BadRequestError):
        llm.generate_json("p", _Audio)
    assert len(bodies) == 1


def test_the_interactions_client_keeps_the_shared_timeout_and_sends_each_request_once(monkeypatch):
    """The timeout comes from genai_http_options() and applies to each try; the SDK's own retry
    is off (llm_retry.call_with_retries applies RETRY_OPTIONS instead). Built for real."""
    from agentic_librarian.llm_retry import GENAI_TIMEOUT_MS

    llm = gl.GeminiGroundedLLM(api_key="test-key")
    config = llm._interactions().sdk_configuration

    assert config.timeout_ms == GENAI_TIMEOUT_MS
    assert config.retry_config is None


def test_generate_content_ungrounded_json_did_not_search(monkeypatch):
    """No tool offered: "did not search" is certain on either transport."""
    answer = _gemini_sequence(monkeypatch, [_json_response(_GOOD)], []).generate_json("p", _Audio, grounded=False)
    assert answer.searched is False


def test_generate_content_listed_queries_are_searched(monkeypatch):
    answer = _gemini_sequence(monkeypatch, [_json_response(_GOOD, ["q"])], []).generate_json("p", _Audio)
    assert answer.searched is True


# --- required fields: what downstream code needs must be required in the generated schema ------------


def test_schema_required_fields():
    from agentic_librarian.scouts.schemas import AudiobookFacts, TropeItem, TropeList, WebBookRecord

    assert sorted(AudiobookFacts.model_json_schema()["required"]) == ["audio_minutes", "narrators"]
    assert sorted(TropeList.model_json_schema()["required"]) == ["tropes"]
    assert sorted(TropeItem.model_json_schema()["required"]) == [
        "description",
        "justification",
        "relevance_score",
        "trope_name",
    ]
    assert sorted(WebBookRecord.model_json_schema()["required"]) == ["author", "found", "title"]


def test_an_answer_omitting_found_does_not_validate():
    """found has no default: an omitted found must not read as "not found" silently."""
    from pydantic import ValidationError

    from agentic_librarian.scouts.schemas import WebBookRecord

    with pytest.raises(ValidationError):
        WebBookRecord.model_validate({"title": "T", "author": "A"})
