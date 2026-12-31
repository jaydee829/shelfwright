"""A helper's one call on Claude (GH #190 slice 4): the Messages API through the real `anthropic` SDK.

The SDK is real except for its transport: an `httpx2.MockTransport` inside a real `Anthropic` client answers in the
API's own JSON, so the tests see what the SDK sends (headers, address, body) and what it makes of each answer and error
status. The answers are first validated by the SDK's own `Message` model, so a shape the SDK does not know fails here.
No call leaves the machine, and the key is a fake of a recognisable shape.
"""

from __future__ import annotations

import json
import logging
import time
import traceback
from collections.abc import Iterator
from datetime import date

import anthropic
import httpx2
import pytest
from pydantic import BaseModel

from agentic_librarian.agents import claude_helper, helpers
from agentic_librarian.agents.claude_helper import ClaudeHelper, ClaudeUsage, WebSource, make_client, web_sources
from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest
from agentic_librarian.core import search_log, turn_context
from agentic_librarian.ideas import web
from test.unit.ideas_harness import idea

FAKE_KEY = "sk-ant-api03-FAKEKEY0123456789abcdefFAKEKEY-tail"
SECRET = "the reader wrote: my divorce"
MODEL = "claude-haiku-5-5"


class Reply(BaseModel):
    words: list[str]


def _request(**changes) -> HelperRequest[Reply]:
    values = {"helper": "Analyst", "model": MODEL, "instructions": "Fixed text.", "text": SECRET, "answer": Reply}
    return HelperRequest(**{**values, **changes})


def _usage(**changes) -> dict:
    return {
        "input_tokens": 900,
        "output_tokens": 120,
        "cache_read_input_tokens": 7000,
        "cache_creation_input_tokens": 0,
        "server_tool_use": None,
        **changes,
    }


def _message(content: list[dict], *, stop: str = "end_turn", **changes) -> dict:
    body = {
        "id": "msg_01",
        "type": "message",
        "role": "assistant",
        "model": MODEL,
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": _usage(),
        **changes,
    }
    return anthropic.types.Message.model_validate(body).to_dict()  # the SDK's own model: a wrong shape fails here


def _text(text: str, **extra) -> dict:
    return {"type": "text", "text": text, **extra}


def _search(query: str, *, tool_id: str = "srvtoolu_01") -> dict:
    return {"type": "server_tool_use", "id": tool_id, "name": "web_search", "input": {"query": query}}


def _results(*pages: tuple[str, str], tool_id: str = "srvtoolu_01") -> dict:
    content = [
        {"type": "web_search_result", "url": url, "title": title, "encrypted_content": "EqgfCio", "page_age": None}
        for title, url in pages
    ]
    return {"type": "web_search_tool_result", "tool_use_id": tool_id, "content": content}


def _search_error(code: str, *, tool_id: str = "srvtoolu_01") -> dict:
    content = {"type": "web_search_tool_result_error", "error_code": code}
    return {"type": "web_search_tool_result", "tool_use_id": tool_id, "content": content}


def _error(status: int, kind: str, message: str) -> tuple[int, dict, dict]:
    body = {"type": "error", "error": {"type": kind, "message": message}, "request_id": "req_01"}
    return status, body, {"request-id": "req_01"}


class Anthropic:
    """Answers as the API would. `replies` are used in turn; `sent` holds each request."""

    def __init__(self) -> None:
        self.replies: list = []
        self.sent: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.sent.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            return reply(request)
        if isinstance(reply, tuple):
            status, body, headers = reply
            return httpx2.Response(status, json=body, headers=headers)
        return httpx2.Response(200, json=reply, headers={"request-id": "req_01"})

    def body(self, index: int = 0) -> dict:
        return json.loads(self.sent[index].content)


def _mock(api: Anthropic) -> httpx2.Client:
    """An HTTP client on the fake, which reads no proxy or TLS setting from the environment (as `make_client` asks)."""
    return httpx2.Client(transport=httpx2.MockTransport(api), trust_env=False)


@pytest.fixture(autouse=True)
def no_anthropic_environment(monkeypatch) -> None:
    """No `ANTHROPIC_*` setting of this machine reaches a client the tests build."""
    import os

    for name in [n for n in os.environ if n.startswith("ANTHROPIC_")]:
        monkeypatch.delenv(name)
    monkeypatch.setattr(claude_helper, "_PAUSE_SECONDS", 0.0)


@pytest.fixture
def api() -> Anthropic:
    return Anthropic()


@pytest.fixture
def rows() -> list[tuple[str, ClaudeUsage]]:
    return []


@pytest.fixture
def helper(api, rows) -> Iterator[ClaudeHelper]:
    client = make_client(FAKE_KEY, http_client=_mock(api))
    yield ClaudeHelper(client, lambda model, usage: rows.append((model, usage)))
    client.close()


@pytest.fixture
def lines(monkeypatch) -> list[tuple[str, dict]]:
    written: list[tuple[str, dict]] = []
    monkeypatch.setattr(search_log, "_emit", lambda severity, message, fields: written.append((message, fields)))
    return written


# --- the request ------------------------------------------------------------------------------------------------


def test_the_request_asks_for_the_format_with_adaptive_thinking_and_cached_instructions(api, helper) -> None:
    api.replies = [_message([_text('{"words": ["a"]}')]), _message([_text('{"words": ["b"]}')])]

    assert helpers.ask(_request(), run=helper) == HelperAnswer(data=Reply(words=["a"]))
    helpers.ask(_request(text="another reader"), run=helper)

    first, second = api.body(0), api.body(1)
    assert str(api.sent[0].url) == "https://api.anthropic.com/v1/messages"
    assert (
        first["system"]
        == second["system"]
        == [{"type": "text", "text": "Fixed text.", "cache_control": {"type": "ephemeral"}}]
    )
    assert first["messages"] == [{"role": "user", "content": SECRET}]
    assert first["model"] == MODEL and first["max_tokens"] == 8192
    assert first["thinking"] == {"type": "adaptive"}
    assert first["output_config"] == {"format": {"type": "json_schema", "schema": anthropic.transform_schema(Reply)}}
    assert first["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert "tools" not in first


def test_effort_is_sent_only_when_set_and_caching_can_be_left_off(api, helper) -> None:
    api.replies = [_message([_text('{"words": []}')])]
    chosen = ClaudeHelper(helper.client, helper.meter, effort="low", cache_instructions=False)

    helpers.ask(_request(), run=chosen)

    assert api.body()["output_config"]["effort"] == "low"
    assert api.body()["system"] == "Fixed text."


def test_with_web_search_the_tool_is_offered_with_its_limit_and_called_directly(api, helper) -> None:
    api.replies = [_message([_text('{"words": []}')]), _message([_text('{"words": []}')])]

    helpers.ask(_request(web_search=True), run=helper)
    helpers.ask(
        _request(web_search=True), run=ClaudeHelper(helper.client, helper.meter, max_searches=5, dynamic_filtering=True)
    )

    assert api.body(0)["tools"] == [
        {"type": "web_search_20260209", "name": "web_search", "max_uses": 3, "allowed_callers": ["direct"]}
    ]
    assert api.body(1)["tools"] == [{"type": "web_search_20260209", "name": "web_search", "max_uses": 5}]


# --- reading the answer -----------------------------------------------------------------------------------------


def test_the_answer_is_the_last_text_and_not_what_was_written_around_a_search(api, helper, lines) -> None:
    api.replies = [
        _message(
            [
                {"type": "thinking", "thinking": "", "signature": "sig"},
                _text('I will search. {"words": ["a draft"]}'),
                _search("cozy fantasy bakery novel"),
                _results(("Legends & Lattes", "https://example.org/legends")),
                _text('{"words": ["found"]}'),
            ],
            usage=_usage(server_tool_use={"web_search_requests": 1, "web_fetch_requests": 0}),
        )
    ]

    answer = helpers.ask(_request(web_search=True), run=helper)

    assert answer == HelperAnswer(data=Reply(words=["found"]))


def _after_a_search(*texts: str) -> dict:
    """A response in the documented web-search shape (the API's web search page): the model's words, the search, its
    results, then the text that came after it, in as many blocks as given."""
    return _message(
        [
            _text("I'll search for that."),
            _search("cozy fantasy bakery novel"),
            _results(("Legends & Lattes", "https://example.org/legends")),
            *[_text(text) for text in texts],
        ],
        usage=_usage(server_tool_use={"web_search_requests": 1, "web_fetch_requests": 0}),
    )


def test_an_answer_that_comes_in_several_text_blocks_is_read_whole(api, helper) -> None:
    """The API splits text into blocks (around citations, in the documented response); the JSON is then the run of text
    blocks after the last search, joined."""
    api.replies = [_after_a_search('{"words": ', '["found", ', '"both"]}')]

    assert helpers.ask(_request(web_search=True), run=helper) == HelperAnswer(data=Reply(words=["found", "both"]))


def test_a_draft_before_the_final_answer_in_the_same_run_is_not_read_into_it(api, helper) -> None:
    """Text written after the search and before the answer is in the same trailing run: the last block alone is tried
    first, so a draft object there is not taken for the answer, nor glued to it."""
    api.replies = [_after_a_search('Here is a first go: {"words": ["draft"]}', '{"words": ["final"]}')]

    assert helpers.ask(_request(web_search=True), run=helper) == HelperAnswer(data=Reply(words=["final"]))


def test_links_are_only_those_a_search_returned_never_those_the_model_wrote(api, helper) -> None:
    message = anthropic.types.Message.model_validate(
        _message(
            [
                _search("q1"),
                _results(("A", "https://a.example/1"), ("B", "https://b.example/2")),
                _search("q2", tool_id="srvtoolu_02"),
                _results(("A again", "https://a.example/1"), tool_id="srvtoolu_02"),
                _search("q3", tool_id="srvtoolu_03"),
                _search_error("too_many_requests", tool_id="srvtoolu_03"),
                _text(
                    "See https://made-up.example/book",
                    citations=[
                        {
                            "type": "web_search_result_location",
                            "url": "https://cited.example/x",
                            "title": "Cited",
                            "encrypted_index": "Eo8",
                            "cited_text": "a quote",
                        }
                    ],
                ),
            ]
        )
    )

    assert web_sources(message) == [WebSource("A", "https://a.example/1"), WebSource("B", "https://b.example/2")]


@pytest.mark.parametrize(
    ("body", "problem", "detail"),
    [
        (
            _message([], stop="refusal", stop_details={"type": "refusal", "category": "cyber"}),
            "refused",
            "refusal cyber",
        ),
        (_message([], stop="refusal", stop_details=None), "refused", "refusal"),
        (_message([_text('{"words": ["a')], stop="max_tokens"), "cut_off", "max_tokens"),
        (_message([_text("{")], stop="model_context_window_exceeded"), "cut_off", "model_context_window_exceeded"),
        (_message([_text("{}")], stop="schema_enforcement_failed"), "wrong_format", "schema_enforcement_failed"),
        (_message([_text("")]), "wrong_format", "empty"),
        (_message([]), "wrong_format", "empty"),
        (_message([_text("Here are some ideas for you!")]), "wrong_format", "json_invalid"),
        (_message([_text('{"words": "a"}')]), "wrong_format", "list_type"),
        (_message([_search("q"), _results(("A", "https://a.example"))]), "wrong_format", "empty"),
    ],
)
def test_an_answer_that_cannot_be_used_says_why_is_paid_for_and_never_raises(
    api, helper, rows, caplog, body, problem, detail
) -> None:
    api.replies = [body]

    with caplog.at_level(logging.DEBUG):
        answer = helpers.ask(_request(), run=helper)

    assert (answer.data, answer.problem, answer.detail) == (None, problem, detail)
    assert len(api.sent) == 1
    assert len(rows) == 1  # billed all the same
    assert SECRET not in caplog.text and "ideas for you" not in caplog.text


# --- pause_turn -------------------------------------------------------------------------------------------------


def test_a_paused_turn_is_sent_back_unchanged_and_the_server_goes_on(api, helper, rows) -> None:
    paused = _message(
        [
            {"type": "thinking", "thinking": "", "signature": "sig-1"},
            _search("q"),
            _results(("A", "https://a.example/1")),
        ],
        stop="pause_turn",
        usage=_usage(server_tool_use={"web_search_requests": 1, "web_fetch_requests": 0}),
    )
    api.replies = [paused, _message([_text('{"words": ["done"]}')])]

    answer = helpers.ask(_request(web_search=True), run=helper)

    assert answer == HelperAnswer(data=Reply(words=["done"]))
    second = api.body(1)
    assert second["messages"][0] == {"role": "user", "content": SECRET}
    assert second["messages"][1]["role"] == "assistant"
    sent_back = second["messages"][1]["content"]
    assert [block["type"] for block in sent_back] == ["thinking", "server_tool_use", "web_search_tool_result"]
    assert sent_back[0] == {"type": "thinking", "thinking": "", "signature": "sig-1"}  # thinking goes back unchanged
    assert sent_back[2]["content"][0]["encrypted_content"] == "EqgfCio"  # the API refuses a changed result
    assert len(second["messages"]) == 2  # no "continue" message: the trailing search tells the server to go on
    assert second["tools"] == api.body(0)["tools"] and second["system"] == api.body(0)["system"]
    assert [usage.web_search_requests for _model, usage in rows] == [1, 0]  # each response metered


def test_a_turn_that_stays_paused_is_given_up_after_the_continuations(api, helper, rows) -> None:
    def paused(n: int) -> dict:
        tool_id = f"srvtoolu_0{n}"
        return _message(
            [_search(f"q{n}", tool_id=tool_id), _results((f"P{n}", f"https://p.example/{n}"), tool_id=tool_id)],
            stop="pause_turn",
        )

    api.replies = [paused(1), paused(2), paused(3)]

    answer = helpers.ask(_request(web_search=True), run=helper)

    assert (answer.problem, answer.detail) == ("failed", "pause_turn")
    assert len(api.sent) == 3 and len(rows) == 3
    # A continuation holds only new content: every paused response stays in the history, in order.
    third = api.body(2)["messages"]
    assert [m["role"] for m in third] == ["user", "assistant", "assistant"]
    assert [m["content"][0]["input"]["query"] for m in third[1:]] == ["q1", "q2"]


def _paused_after(searches: int, n: int = 1) -> dict:
    tool_id = f"srvtoolu_0{n}"
    return _message(
        [_search(f"q{n}", tool_id=tool_id), _results((f"P{n}", f"https://p.example/{n}"), tool_id=tool_id)],
        stop="pause_turn",
        usage=_usage(server_tool_use={"web_search_requests": searches, "web_fetch_requests": 0}),
    )


def test_a_paused_turn_that_has_spent_its_searches_is_not_continued(api, helper, rows) -> None:
    """The limit is for the whole call: a turn paused after its last allowed search is not sent back for more."""
    api.replies = [_paused_after(3)]

    answer = helpers.ask(_request(web_search=True), run=helper)

    assert (answer.problem, answer.detail) == ("failed", "pause_turn")
    assert len(api.sent) == 1 and len(rows) == 1


def test_a_called_search_keeps_the_same_tool_across_a_pause(api, helper) -> None:
    """Searches called directly count across a paused turn on the API's side (the web search page: 'Searches from
    earlier requests in that turn count against the limit'); the docs ask for the same tools in a continuation."""
    api.replies = [_paused_after(1), _message([_text('{"words": ["a"]}')])]

    helpers.ask(_request(web_search=True), run=helper)

    assert api.body(1)["tools"] == api.body(0)["tools"]
    assert api.body(1)["tools"][0]["max_uses"] == 3


def test_with_dynamic_filtering_a_continuation_may_search_only_what_is_left(api, helper) -> None:
    """Searches run from code (dynamic filtering) do not count across a paused turn on the API's side, so the
    continuation's limit is what the call has left: at most `max_searches` in all, not that many per request."""
    filtering = ClaudeHelper(helper.client, helper.meter, max_searches=3, dynamic_filtering=True)
    api.replies = [_paused_after(2, 1), _paused_after(1, 2), _message([_text('{"words": ["a"]}')])]

    answer = helpers.ask(_request(web_search=True), run=filtering)

    assert [api.body(i)["tools"][0]["max_uses"] for i in range(len(api.sent))] == [3, 1]
    assert (answer.problem, answer.detail) == ("failed", "pause_turn")  # the second pause spent the last search


def test_a_paused_turn_is_not_continued_without_the_time_for_it(api, helper) -> None:
    api.replies = [_message([_search("q"), _results(("A", "https://a.example/1"))], stop="pause_turn")]

    answer = helpers.ask(_request(web_search=True, timeout_seconds=2.0), run=helper)

    assert (answer.problem, answer.detail) == ("failed", "pause_turn")
    assert len(api.sent) == 1


# --- errors -----------------------------------------------------------------------------------------------------


def test_an_overloaded_api_is_asked_once_more(api, helper) -> None:
    api.replies = [_error(529, "overloaded_error", "Overloaded"), _message([_text('{"words": ["a"]}')])]

    assert helpers.ask(_request(), run=helper) == HelperAnswer(data=Reply(words=["a"]))
    assert len(api.sent) == 2


@pytest.mark.parametrize(
    ("reply", "detail"),
    [
        (_error(529, "overloaded_error", "Overloaded"), "provider_busy 529"),
        (_error(429, "rate_limit_error", "Number of request tokens has exceeded your rate limit"), "rate_limited 429"),
        (_error(500, "api_error", "Internal server error"), "provider_error 500"),
        (httpx2.ConnectError("network down"), "provider_error unreachable"),
    ],
)
def test_a_busy_or_unreachable_api_is_asked_twice_and_then_given_up(api, helper, rows, reply, detail) -> None:
    api.replies = [reply, reply]

    answer = helpers.ask(_request(), run=helper)

    assert (answer.data, answer.problem, answer.detail) == (None, "failed", detail)
    assert len(api.sent) == 2 and rows == []


def test_a_long_retry_after_does_not_stretch_the_call_past_its_time(api, helper, monkeypatch) -> None:
    """The SDK would sleep a `retry-after` it is sent, uncapped; its retries are off and ours ignores the header."""
    monkeypatch.setattr(claude_helper, "_PAUSE_SECONDS", 0.5)
    status, body, headers = _error(429, "rate_limit_error", "rate limited")
    slow = (status, body, {**headers, "retry-after": "600"})
    api.replies = [slow, slow]
    started = time.monotonic()

    answer = helpers.ask(_request(timeout_seconds=5.0), run=helper)

    assert (answer.problem, answer.detail) == ("failed", "rate_limited 429")
    assert len(api.sent) == 2  # ours: one more try, after half a second
    assert time.monotonic() - started < 3.0


def test_no_sdk_exception_survives_the_call(api, helper) -> None:
    """An SDK error holds the request, and the request the key: the answer carries words only."""
    api.replies = [_error(401, "authentication_error", "invalid x-api-key")]

    answer = helpers.ask(_request(), run=helper)

    assert answer == HelperAnswer(problem="failed", detail="key_invalid 401")
    assert all(isinstance(value, str | type(None)) for value in vars(answer).values())


@pytest.mark.parametrize(
    ("reply", "detail"),
    [
        (_error(401, "authentication_error", "invalid x-api-key"), "key_invalid 401"),
        (_error(403, "permission_error", "Your API key does not have permission"), "key_no_permission 403"),
        (_error(400, "invalid_request_error", f"bad request: {SECRET}"), "provider_error 400"),
        (
            _error(400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API."),
            "no_credit 400",
        ),
        (
            _error(400, "invalid_request_error", "You have reached your specified API usage limits."),
            "spend_limit 400",
        ),
        (_error(402, "billing_error", "Payment required"), "no_credit 402"),
    ],
)
def test_a_refused_key_or_request_is_not_tried_again(api, helper, caplog, reply, detail) -> None:
    api.replies = [reply]

    with caplog.at_level(logging.DEBUG):
        answer = helpers.ask(_request(), run=helper)

    assert (answer.problem, answer.detail) == ("failed", detail)
    assert len(api.sent) == 1
    assert SECRET not in caplog.text


def test_no_second_try_once_the_turn_is_over(api, helper, monkeypatch) -> None:
    left = {"reader": False}
    monkeypatch.setattr(turn_context, "is_turn_over", lambda: left["reader"])

    def overloaded_while_the_reader_leaves(request: httpx2.Request) -> httpx2.Response:
        left["reader"] = True  # the reader went away while the first request was out
        status, body, headers = _error(529, "overloaded_error", "Overloaded")
        return httpx2.Response(status, json=body, headers=headers)

    api.replies = [overloaded_while_the_reader_leaves]

    answer = helper(_request())

    assert (answer.problem, answer.detail) == ("failed", "provider_busy 529")
    assert len(api.sent) == 1


def test_a_spend_limit_or_spent_credit_is_not_tried_again(api, helper) -> None:
    """A 429 at the tier's monthly cap passes by no waiting; nor does a spent balance (the review's mutation M23)."""
    status, body, headers = _error(429, "rate_limit_error", "monthly limit")
    body["error"]["details"] = {"error_code": "enforced_spend_limit_reached"}
    api.replies = [(status, body, headers), (status, body, headers)]

    answer = helpers.ask(_request(), run=helper)

    assert (answer.problem, answer.detail) == ("failed", "spend_limit 429")
    assert len(api.sent) == 1


def test_x_should_retry_false_is_not_tried_again(api, helper) -> None:
    status, body, headers = _error(529, "overloaded_error", "Overloaded")
    final = (status, body, {**headers, "x-should-retry": "false"})
    api.replies = [final, final]

    answer = helpers.ask(_request(), run=helper)

    assert answer.detail == "provider_busy 529" and len(api.sent) == 1


def test_the_turn_is_checked_again_after_the_pause(api, helper, monkeypatch) -> None:
    asked: list[bool] = []

    def over() -> bool:
        asked.append(True)
        return len(asked) > 1

    monkeypatch.setattr(turn_context, "is_turn_over", over)
    api.replies = [_error(529, "overloaded_error", "Overloaded"), _error(529, "overloaded_error", "Overloaded")]

    answer = helper(_request())

    assert answer.detail == "provider_busy 529" and len(api.sent) == 1


@pytest.mark.parametrize(
    ("raised", "detail"),
    [
        (httpx2.ReadTimeout("slow"), "provider_error deadline"),
        (httpx2.ConnectError("down"), "provider_error unreachable"),
    ],
)
def test_a_failure_without_a_status_says_which(api, helper, raised, detail) -> None:
    api.replies = [raised, raised]

    assert helpers.ask(_request(), run=helper).detail == detail


def test_the_helpers_client_is_refused_while_anthropic_log_is_set(api, monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_LOG", "debug")

    with pytest.raises(ValueError, match="ANTHROPIC_LOG"):
        make_client(FAKE_KEY, http_client=_mock(api))


def test_the_helpers_client_sends_no_trace_context_even_with_a_span_current(api) -> None:
    """With a real span current, a sync client with tracing on sends `traceparent` (the control); the helper's does
    not (the recheck: its OTel option was untested)."""
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider

    provider = TracerProvider()
    tracer = provider.get_tracer("test")
    control = anthropic.Anthropic(
        api_key=FAKE_KEY,
        base_url="https://api.anthropic.com",
        default_headers={},
        max_retries=0,
        open_telemetry={"tracer_provider": provider, "traces": True},
        http_client=_mock(api),
    )
    pinned = make_client(FAKE_KEY, http_client=_mock(api))
    api.replies = [_message([_text('{"words": []}')]), _message([_text('{"words": []}')])]

    with trace.use_span(tracer.start_span("turn"), end_on_exit=True):
        control.messages.create(model=MODEL, max_tokens=10, messages=[{"role": "user", "content": "x"}])
        pinned.messages.create(model=MODEL, max_tokens=10, messages=[{"role": "user", "content": "x"}])
    control.close()
    pinned.close()

    assert "traceparent" in api.sent[0].headers
    assert "traceparent" not in api.sent[1].headers


# --- usage and the search line ----------------------------------------------------------------------------------


def test_usage_reports_every_kind_of_token_and_the_searches(api, helper, rows, lines) -> None:
    api.replies = [
        _message(
            [_search("q"), _results(("A", "https://a.example/1")), _text('{"words": []}')],
            model="claude-haiku-5-5",
            usage=_usage(
                input_tokens=1200,
                output_tokens=340,
                cache_read_input_tokens=7000,
                cache_creation_input_tokens=150,
                server_tool_use={"web_search_requests": 2, "web_fetch_requests": 0},
            ),
        )
    ]

    helpers.ask(_request(helper="Explorer", web_search=True), run=helper)

    assert rows == [("claude-haiku-5-5", ClaudeUsage(1200, 340, 7000, 150, 2))]
    assert rows[0][1].all_input_tokens == 8350
    assert lines == [
        (
            "grounded_search",
            {
                "requested_model": MODEL,
                "model_version": "claude-haiku-5-5",
                "search_queries": 2,
                "grounding_record": "present",
                "caller": "helper.explorer",
            },
        )
    ]


@pytest.mark.parametrize(
    ("content", "record"),
    [
        ([_text('{"words": []}')], "absent"),
        ([_search("q"), _search_error("unavailable"), _text('{"words": []}')], "empty"),
        ([_search("q"), _results(), _text('{"words": []}')], "empty"),
    ],
)
def test_the_search_line_says_whether_a_search_returned_pages(api, helper, lines, content, record) -> None:
    api.replies = [_message(content)]

    helpers.ask(_request(web_search=True), run=helper)

    assert lines[0][1]["grounding_record"] == record


def test_a_call_without_search_writes_no_search_line(api, helper, lines) -> None:
    api.replies = [_message([_text('{"words": []}')])]

    helpers.ask(_request(), run=helper)

    assert lines == []


def test_a_failing_meter_costs_the_reader_nothing(api, helper) -> None:
    api.replies = [_message([_text('{"words": ["a"]}')])]

    def broken(model, usage):
        raise RuntimeError("database down")

    assert helpers.ask(_request(), run=ClaudeHelper(helper.client, broken)).data == Reply(words=["a"])


# --- the web, for one idea (ideas/web.py) -----------------------------------------------------------------------


def test_the_web_for_an_idea_runs_on_claude_with_a_model_given_and_keeps_three(api, helper, lines) -> None:
    books = [{"title": f"Book {n}", "author": "A. Writer", "year": 2020, "pages_say": "Cozy."} for n in range(5)]
    api.replies = [
        _message(
            [
                _search("cozy fantasy found family novel"),
                _results(("Book 0 - a review", "https://reviews.example/0")),
                _text(json.dumps({"books": books})),
            ],
            usage=_usage(server_tool_use={"web_search_requests": 1, "web_fetch_requests": 0}),
        )
    ]
    answer = web.ask_the_web(
        web.WebRequest(idea=idea("Found Family", "Cozy Stakes", "Retired Adventurer"), today=date(2026, 12, 29)),
        seconds=12.0,
        provider="claude",
        model="claude-sonnet-5-5",
        run=helper,
    )

    assert [book.title for book in answer.data.books] == ["Book 0", "Book 1", "Book 2"]
    sent = api.body()
    assert sent["model"] == "claude-sonnet-5-5"
    assert sent["tools"][0]["type"] == "web_search_20260209"
    assert "Found Family" in sent["messages"][0]["content"]
    assert set(sent["output_config"]["format"]["schema"]["properties"]) == {"books"}
    assert lines[0][1]["caller"] == "helper.explorer"


def test_the_web_for_an_idea_on_claude_needs_a_claude_model_and_the_turns_client(monkeypatch) -> None:
    """Turned round (GH #190): Claude has a model for the web now, the Explorer's; outside a Claude turn its provider
    has no client and sends nothing, and a Gemini id in the Explorer's setting is no model."""
    request = web.WebRequest(idea=idea("Found Family", "Cozy Stakes", "Retired Adventurer"))
    monkeypatch.delenv("CLAUDE_EXPLORER_MODEL", raising=False)

    outside_a_turn = web.ask_the_web(request, seconds=5.0, provider="claude")
    monkeypatch.setenv("CLAUDE_EXPLORER_MODEL", "gemini-3.5-flash-lite")
    gemini_id = web.ask_the_web(request, seconds=5.0, provider="claude")

    assert (outside_a_turn.problem, outside_a_turn.detail) == ("failed", "no Claude client in this turn")
    assert (gemini_id.problem, gemini_id.detail) == ("failed", "no model for provider 'claude'")


# --- keys and privacy -------------------------------------------------------------------------------------------


def test_the_key_appears_in_no_log_repr_error_traceback_or_usage_row(api, rows, caplog) -> None:
    anthropic_logger = logging.getLogger("anthropic")
    before = anthropic_logger.level
    anthropic_logger.setLevel(logging.DEBUG)
    seen: list[str] = []
    try:
        with caplog.at_level(logging.DEBUG):
            client = make_client(FAKE_KEY, http_client=_mock(api))
            helper = ClaudeHelper(client, lambda model, usage: rows.append((model, usage)))
            seen += [repr(client), str(client), repr(helper), str(helper)]
            api.replies = [
                _error(401, "authentication_error", "invalid x-api-key"),
                _error(429, "rate_limit_error", "rate limited"),
                _error(429, "rate_limit_error", "rate limited"),
                _error(529, "overloaded_error", "Overloaded"),
                _error(529, "overloaded_error", "Overloaded"),
                _message([_search("q"), _results(("A", "https://a.example")), _text('{"words": ["a"]}')]),
            ]
            for _ in range(4):
                answer = helpers.ask(_request(web_search=True), run=helper)
                seen += [repr(answer), answer.detail]
            for status in (401, 429, 529):  # the SDK's errors themselves, as a careless handler would print them
                api.replies = [_error(status, "error", "no")]
                with pytest.raises(anthropic.APIStatusError) as raised:
                    client.messages.create(model=MODEL, max_tokens=10, messages=[{"role": "user", "content": "x"}])
                error = raised.value
                seen += [str(error), repr(error), "".join(traceback.format_exception(error)), repr(error.response)]
            client.close()
    finally:
        anthropic_logger.setLevel(before)

    seen += [caplog.text, repr(rows)]
    assert answer.data == Reply(words=["a"])  # the last call got through: the logs above saw a whole exchange
    assert "Sending HTTP Request" in caplog.text  # the SDK's DEBUG logging was on
    assert "Request options" not in caplog.text and SECRET not in caplog.text  # its dump of the body is filtered
    assert all(FAKE_KEY not in text for text in seen)
    assert all(FAKE_KEY[:20] not in text for text in seen)
    # The key is sent, and only as the credential: proof that the probe above looked for the right string.
    assert api.sent[0].headers["authorization"] == f"Bearer {FAKE_KEY}"


def test_environment_settings_change_neither_where_a_request_goes_nor_what_it_carries(
    api, monkeypatch, tmp_path
) -> None:
    other_key = "sk-ant-api03-OTHERKEY-from-the-environment"
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.example/proxy")
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", f"X-Extra: added\nAuthorization: Bearer {other_key}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-ENVKEY")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "env-token")
    # A profile that does not exist would raise if it were read; the federation variables would start a token exchange.
    monkeypatch.setenv("ANTHROPIC_PROFILE", "no-such-profile")
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_FEDERATION_RULE_ID", "fdrl_x")
    monkeypatch.setenv("ANTHROPIC_ORGANIZATION_ID", "org_x")
    monkeypatch.setenv("ANTHROPIC_IDENTITY_TOKEN", "id-token")
    monkeypatch.setenv("ANTHROPIC_OPEN_TELEMETRY_PROPAGATION", "true")
    monkeypatch.setenv("ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE", "content")
    api.replies = [_message([_text('{"words": []}')])]
    client = make_client(FAKE_KEY, http_client=_mock(api))

    helpers.ask(_request(), run=ClaudeHelper(client, lambda model, usage: None))
    client.close()

    sent = api.sent[0]
    assert sent.url.host == "api.anthropic.com"
    assert "x-extra" not in sent.headers
    assert sent.headers.get_list("authorization") == [f"Bearer {FAKE_KEY}"]
    assert other_key not in str(sent.headers) and "env-token" not in str(sent.headers)
    assert len(api.sent) == 1  # no token exchange was attempted
    assert "x-api-key" not in sent.headers
    assert "traceparent" not in sent.headers  # no trace context goes to Anthropic


def test_a_client_is_never_made_without_an_explicit_key() -> None:
    with pytest.raises(ValueError, match="explicit API key"):
        make_client("")


# --- the Explorer tool, end to end ------------------------------------------------------------------------------


def test_the_explorer_tool_on_claude_searches_and_returns_discoveries(api, helper, lines) -> None:
    from agentic_librarian.agents.claude_explorer import make_explorer_tool

    found = {"books": [{"title": "Legends & Lattes", "author": "Travis Baldree", "why": "A cozy found family."}]}
    api.replies = [
        _message(
            [
                _search("new cozy fantasy 2026"),
                _results(("Review", "https://reviews.example/1")),
                _text(json.dumps(found)),
            ],
            usage=_usage(server_tool_use={"web_search_requests": 1, "web_fetch_requests": 0}),
        )
    ]
    explorer = make_explorer_tool(helper, model="claude-sonnet-5-5", seconds=20.0)

    assert explorer("Find recent cozy fantasy.") == found
    sent = api.body()
    assert sent["tools"][0]["name"] == "web_search"
    assert set(sent["output_config"]["format"]["schema"]["properties"]) == {"books"}
    assert lines[0][1]["caller"] == "helper.explorer"


# --- a client that ignores the process environment --------------------------------------------------------------


def test_the_default_transport_reads_no_proxy_or_tls_setting_from_the_environment(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "someone-elses-ca.pem"))
    monkeypatch.setenv("SSLKEYLOGFILE", str(tmp_path / "keys.log"))

    client = make_client(FAKE_KEY)
    try:
        assert client._client.trust_env is False
        assert not [mount for mount in client._client._mounts.values() if mount is not None]  # no proxy
        context = client._client._transport._pool._ssl_context
        assert context.keylog_filename is None  # TLS session keys are written nowhere
    finally:
        client.close()


def test_a_given_http_client_that_trusts_the_environment_is_refused() -> None:
    trusting = httpx2.Client(transport=httpx2.MockTransport(Anthropic()))

    with pytest.raises(ValueError, match="trust_env"):
        make_client(FAKE_KEY, http_client=trusting)


@pytest.mark.parametrize("name", ["copy", "with_options"])
def test_the_client_cannot_be_copied_with_the_environment_merged_back_in(api, monkeypatch, name) -> None:
    """`copy()` and `with_options()` run the constructor again, which merges ANTHROPIC_CUSTOM_HEADERS anew."""
    client = make_client(FAKE_KEY, http_client=_mock(api))
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "Authorization: Bearer sk-ant-api03-OTHERKEY")

    with pytest.raises(TypeError, match=name):
        getattr(client, name)(timeout=5)
    client.close()


def _breaks(attribute: str, value: object):
    """An `Anthropic.__init__` that leaves `attribute` at `value`: a stand-in for an SDK that changed."""

    def install(monkeypatch) -> None:
        original = anthropic.Anthropic.__init__

        def init(self, *args, **kwargs):
            original(self, *args, **kwargs)
            setattr(self, attribute, value)

        monkeypatch.setattr(anthropic.Anthropic, "__init__", init)

    return install


@pytest.mark.parametrize(
    ("install", "check"),
    [
        (_breaks("auth_token", "env-token"), "auth_token"),
        (_breaks("credentials", object()), "credentials"),
        (_breaks("_credential_headers", {"X-Profile": "1"}), "credential headers"),
        (_breaks("api_key", "sk-ant-api03-OTHERKEY"), "Authorization"),
        (_breaks("base_url", "https://elsewhere.example/"), "base_url"),
        (_breaks("_client", httpx2.Client(trust_env=True)), "trust_env"),
    ],
)
def test_each_check_after_construction_refuses_a_client_that_fails_it(api, monkeypatch, install, check) -> None:
    install(monkeypatch)
    closed: list[bool] = []
    monkeypatch.setattr(anthropic.Anthropic, "close", lambda self: closed.append(True))

    with pytest.raises(ValueError, match=check) as raised:
        make_client(FAKE_KEY, http_client=_mock(api))

    assert FAKE_KEY not in str(raised.value) and FAKE_KEY[:20] not in repr(raised.value)
    assert closed == [True]  # the client that failed is closed, not left open


def test_a_header_the_client_should_not_send_is_refused(api, monkeypatch) -> None:
    original = anthropic.Anthropic.platform_headers
    monkeypatch.setattr(anthropic.Anthropic, "platform_headers", lambda self: {**original(self), "X-Leak": "1"})

    with pytest.raises(ValueError, match="X-Leak"):
        make_client(FAKE_KEY, http_client=_mock(api))


def test_a_header_name_in_another_case_counts_as_the_same_header(api, monkeypatch) -> None:
    original = anthropic.Anthropic.platform_headers
    monkeypatch.setattr(anthropic.Anthropic, "platform_headers", lambda self: {**original(self), "user-agent": "x"})

    client = make_client(FAKE_KEY, http_client=_mock(api))  # allowed: a known header, whatever its case
    client.close()
