"""One question to a helper agent, whichever provider answers (GH #189, GH #347, ADR-122).

The Gemini SDK is real except for its transport: a fake HTTP client answers in the API's own JSON, so the
tests see what the SDK makes of a blocked prompt, a cut-off answer or an error status. No call leaves the
machine.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from google import genai
from google.genai import types
from pydantic import BaseModel

from agentic_librarian.agents import gemini_helper, helpers
from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest
from agentic_librarian.core import background
from agentic_librarian.core.turn_context import as_turn, get_turn

REPO = Path(__file__).resolve().parents[2]
SECRET = "the reader wrote: my divorce"


class Reply(BaseModel):
    words: list[str]


def _request(**changes) -> HelperRequest[Reply]:
    values = {
        "helper": "Analyst",
        "model": "gemini-3.5-flash-lite",
        "instructions": "Fixed text.",
        "text": SECRET,
        "answer": Reply,
    }
    return HelperRequest(**{**values, **changes})


def _body(text: str | None = '{"words": ["a"]}', *, reason: str = "STOP", **changes) -> dict:
    parts = [] if text is None else [{"text": text}]
    return {
        "candidates": [{"content": {"parts": parts, "role": "model"}, "finishReason": reason, "index": 0}],
        "usageMetadata": {"promptTokenCount": 8000, "candidatesTokenCount": 300, "thoughtsTokenCount": 20},
        "modelVersion": "gemini-3.5-flash-lite",
        **changes,
    }


@pytest.fixture
def usage(monkeypatch) -> list[dict]:
    rows: list[dict] = []
    monkeypatch.setattr(gemini_helper, "record_llm_call", lambda **row: rows.append(row))
    return rows


@pytest.fixture
def google(monkeypatch):
    """Answers as Google would. ``google.replies`` are used in turn; ``google.sent`` holds the requests."""

    class Google:
        replies: list = []
        sent: list[dict] = []

        def __call__(self, request: httpx.Request) -> httpx.Response:
            self.sent.append({"url": str(request.url), "body": json.loads(request.content)})
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            status, body = reply if isinstance(reply, tuple) else (200, reply)
            return httpx.Response(status, json=body)

    fake = Google()
    fake.replies, fake.sent = [], []

    def client() -> genai.Client:
        http = httpx.Client(transport=httpx.MockTransport(fake))
        return genai.Client(api_key="not-a-key", http_options=types.HttpOptions(httpx_client=http))

    monkeypatch.setattr(gemini_helper, "_client", client)
    monkeypatch.setattr(gemini_helper, "_PAUSE_SECONDS", 0.0)
    return fake


# --- a good answer ------------------------------------------------------------------------------------------


def test_the_answer_comes_back_as_the_format_asked_for(google, usage) -> None:
    google.replies = [_body()]

    answer = helpers.ask(_request())

    assert answer == HelperAnswer(data=Reply(words=["a"]))
    assert answer.problem is None


def test_the_fixed_text_is_the_system_instruction_and_no_tool_is_offered(google, usage) -> None:
    """The provider can cache only what every request begins with, the same bytes each time."""
    google.replies = [_body(), _body()]

    helpers.ask(_request())
    helpers.ask(_request(text="another reader"))

    first, second = (sent["body"] for sent in google.sent)
    assert first["systemInstruction"] == second["systemInstruction"]
    assert first["systemInstruction"]["parts"] == [{"text": "Fixed text."}]
    assert [c["parts"] for c in first["contents"]] == [[{"text": SECRET}]]
    assert "tools" not in first
    assert first["generationConfig"]["responseMimeType"] == "application/json"
    assert first["generationConfig"]["responseJsonSchema"]["properties"].keys() == {"words"}
    # The trial's model answers at its own default thinking level; naming one would change it.
    assert "thinkingConfig" not in first["generationConfig"]
    assert "models/gemini-3.5-flash-lite:generateContent" in google.sent[0]["url"]


def test_what_the_model_thought_is_no_part_of_its_answer(google, usage) -> None:
    body = _body()
    body["candidates"][0]["content"]["parts"].insert(0, {"text": '{"words": ["a draft"]}', "thought": True})
    google.replies = [body]

    assert helpers.ask(_request()).data == Reply(words=["a"])


def test_a_call_is_metered_like_every_other_with_its_conversation(google, usage) -> None:
    google.replies = [_body(modelVersion="gemini-3.5-flash-lite-001")]
    conversation = uuid4()

    with as_turn(conversation, uuid4()):
        helpers.ask(_request())

    assert usage == [
        {
            "vendor": "gemini",
            "model": "gemini-3.5-flash-lite-001",  # the answering model, as the chat's other rows say it
            "input_tokens": 8000,
            "output_tokens": 320,  # thinking is billed as output
            "conversation_id": conversation,
        }
    ]
    assert isinstance(usage[0]["conversation_id"], UUID)


# --- what can go wrong ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "problem", "detail"),
    [
        (_body(None, reason="SAFETY"), "refused", "SAFETY"),
        (_body('{"words": ["a"]}', reason="PROHIBITED_CONTENT"), "refused", "PROHIBITED_CONTENT"),
        ({"promptFeedback": {"blockReason": "OTHER"}, "usageMetadata": {"promptTokenCount": 9}}, "refused", "OTHER"),
        ({}, "refused", "no answer"),
        (_body('{"words": ["a', reason="MAX_TOKENS"), "cut_off", "MAX_TOKENS"),
        (_body(""), "wrong_format", "empty"),
        (_body("Here are some ideas for you!"), "wrong_format", "json_invalid"),
        (_body('{"words": "a"}'), "wrong_format", "list_type"),
        (_body('{"word": []}'), "wrong_format", "missing"),
    ],
)
def test_an_answer_that_cannot_be_used_says_why_and_never_raises(google, usage, caplog, body, problem, detail) -> None:
    google.replies = [body]

    with caplog.at_level(logging.DEBUG):
        answer = helpers.ask(_request())

    assert (answer.data, answer.problem, answer.detail) == (None, problem, detail)
    assert len(google.sent) == 1  # asked once: the caller has something to fall back on
    assert SECRET not in caplog.text and "ideas for you" not in caplog.text
    # It is paid for all the same, wherever Google counted tokens.
    assert len(usage) == ("usageMetadata" in body)


def test_a_busy_provider_is_asked_once_more_and_then_given_up(google, usage) -> None:
    busy = (503, {"error": {"code": 503, "message": f"overloaded, asked {SECRET}", "status": "UNAVAILABLE"}})
    google.replies = [busy, busy]

    answer = helpers.ask(_request())

    assert (answer.data, answer.problem, answer.detail) == (None, "failed", "ServerError 503")
    assert len(google.sent) == 2 and usage == []


def test_a_refused_key_is_not_tried_again_and_its_message_is_not_logged(google, usage, caplog) -> None:
    google.replies = [(403, {"error": {"code": 403, "message": "key AIzaSECRET", "status": "PERMISSION_DENIED"}})]

    with caplog.at_level(logging.DEBUG):
        answer = helpers.ask(_request())

    assert (answer.problem, answer.detail) == ("failed", "ClientError 403")
    assert len(google.sent) == 1 and usage == []
    assert "AIzaSECRET" not in caplog.text


def test_a_lost_connection_is_tried_once_more(google, usage) -> None:
    google.replies = [httpx.ConnectError("reset"), _body()]

    assert helpers.ask(_request()).data == Reply(words=["a"]) and len(google.sent) == 2


# --- one time limit, tries included ----------------------------------------------------------------------------


class _Trickle(httpx.SyncByteStream):
    """An answer that comes a few bytes at a time, each well within any limit on a single read."""

    def __init__(self, body: dict, every: float) -> None:
        self.text, self.every, self.over = json.dumps(body).encode(), every, threading.Event()

    def __iter__(self) -> Iterator[bytes]:
        for start in range(0, len(self.text), 20):
            time.sleep(self.every)
            yield self.text[start : start + 20]
        self.over.set()


@pytest.fixture
def slow_google(monkeypatch):
    """``slow_google(reply)`` has Google answer every request with ``reply()``."""
    sent: list[float] = []

    def answering(reply) -> list[float]:
        def handle(_request: httpx.Request) -> httpx.Response:
            sent.append(time.monotonic())
            return reply()

        http = httpx.Client(transport=httpx.MockTransport(handle))
        client = genai.Client(api_key="not-a-key", http_options=types.HttpOptions(httpx_client=http))
        monkeypatch.setattr(gemini_helper, "_client", lambda: client)
        monkeypatch.setattr(gemini_helper, "_PAUSE_SECONDS", 0.0)
        return sent

    return answering


def _timed(request: HelperRequest) -> tuple[HelperAnswer, float]:
    began = time.monotonic()
    return helpers.ask(request), time.monotonic() - began


def test_an_answer_that_trickles_in_ends_at_the_limit_and_is_still_metered(slow_google, usage) -> None:
    """A read limit starts anew with every byte: under one of 3 seconds such an answer took 18."""
    trickle = _Trickle(_body(), every=0.1)
    slow_google(lambda: httpx.Response(200, stream=trickle))
    conversation = uuid4()

    with as_turn(conversation, uuid4()):
        answer, took = _timed(_request(timeout_seconds=0.3))

    assert (answer.data, answer.problem, answer.detail) == (None, "failed", "TimeoutError")
    assert took < 1.0 < len(trickle.text) / 20 * trickle.every
    # Google bills the answer that nobody waited for.
    assert trickle.over.wait(timeout=10)
    deadline = time.monotonic() + 5
    while not usage and time.monotonic() < deadline:
        time.sleep(0.01)
    assert [row["conversation_id"] for row in usage] == [conversation]


def test_a_hung_call_ends_at_the_limit_and_is_not_sent_again(slow_google, usage) -> None:
    ended = threading.Event()

    def hang() -> httpx.Response:
        time.sleep(1.5)
        ended.set()
        raise httpx.ReadTimeout("slow")

    sent = slow_google(hang)

    answer, took = _timed(_request(timeout_seconds=0.3))

    assert (answer.problem, answer.detail) == ("failed", "TimeoutError") and took < 1.2
    assert ended.wait(timeout=5)
    time.sleep(0.1)  # a second try would come now
    assert len(sent) == 1


def test_a_second_try_does_not_get_a_limit_of_its_own(slow_google, usage) -> None:
    replies = [lambda: httpx.Response(503, json={"error": {"code": 503}}), lambda: time.sleep(6)]
    sent = slow_google(lambda: replies.pop(0)())

    answer, took = _timed(_request(timeout_seconds=3.5))

    assert answer.problem == "failed" and len(sent) == 2 and took < 5


def test_a_second_try_without_time_for_an_answer_is_not_paid_for(slow_google, usage) -> None:
    """The first took all but two seconds, and an answer takes about two."""
    sent = slow_google(lambda: httpx.Response(503, json={"error": {"code": 503}}))

    assert helpers.ask(_request(timeout_seconds=2.9)).problem == "failed" and len(sent) == 1


# --- one client --------------------------------------------------------------------------------------------------


@pytest.fixture
def clients(monkeypatch) -> list[genai.Client]:
    """The real way to the client, with every client made on record. Each closes its connections when it goes."""
    made: list[genai.Client] = []
    real = genai.Client

    def handle(_request: httpx.Request) -> httpx.Response:
        time.sleep(0.05)
        return httpx.Response(200, json=_body())

    def make(**options) -> genai.Client:
        time.sleep(0.05)  # as long as making one takes, so that simultaneous first calls overlap
        made.append("a client")
        return real(http_options=types.HttpOptions(client_args={"transport": httpx.MockTransport(handle)}), **options)

    monkeypatch.setenv("GEMINI_API_KEY", "not-a-key")
    monkeypatch.setattr(gemini_helper.genai, "Client", make)
    gemini_helper._shared_client.cache_clear()
    yield made
    gemini_helper._shared_client.cache_clear()


def test_simultaneous_first_calls_share_one_client_and_all_succeed(clients, usage) -> None:
    """Three of four failed: each thread made a client, and those not kept were closed under their own calls."""
    together, answers = threading.Barrier(4), []

    def call() -> None:
        together.wait()
        answers.append(helpers.ask(_request()))

    threads = [threading.Thread(target=call) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert [answer.problem for answer in answers] == [None] * 4
    assert len(clients) == 1 and len(usage) == 4


def test_a_client_nobody_else_holds_stays_open_for_the_length_of_its_call(clients, usage, monkeypatch) -> None:
    monkeypatch.setattr(gemini_helper, "_client", lambda: gemini_helper.genai.Client(api_key="not-a-key"))

    assert helpers.ask(_request()).problem is None


def test_a_missing_key_is_a_failure_like_any_other(monkeypatch, usage) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_SEARCH_API_KEY", raising=False)
    gemini_helper._shared_client.cache_clear()

    answer = helpers.ask(_request())

    assert (answer.data, answer.problem, answer.detail) == (None, "failed", "ValueError")


@pytest.mark.parametrize(("limit", "sent"), [(12.5, 12500), (7.0, 10000)])
def test_the_time_limit_goes_with_the_request_and_google_is_never_given_less_than_ten_seconds(limit, sent) -> None:
    config = gemini_helper._config(_request(timeout_seconds=limit))
    assert config.http_options.timeout == sent
    assert config.http_options.retry_options is None  # the SDK's own retry knows no common limit


# --- a helper that searches the web -----------------------------------------------------------------------------


def test_a_helper_that_may_search_is_offered_googles_search_and_the_format_stays_enforced(google, usage) -> None:
    google.replies = [_body()]

    answer = helpers.ask(_request(web_search=True))

    (sent,) = (sent["body"] for sent in google.sent)
    assert sent["tools"] == [{"googleSearch": {}}]
    assert sent["generationConfig"]["responseJsonSchema"]["properties"].keys() == {"words"}
    assert answer.data == Reply(words=["a"]) and len(usage) == 1


def test_a_web_search_is_counted_like_the_others_and_its_pages_are_paid_as_input(google, usage, capsys) -> None:
    """The searches are the dearest part of a turn: the alert on them reads this line (ADR-089)."""
    body = _body()
    body["candidates"][0]["groundingMetadata"] = {"webSearchQueries": ["cosy heist novels", "about a divorce"]}
    body["usageMetadata"]["toolUsePromptTokenCount"] = 2000
    google.replies = [body, _body()]

    helpers.ask(_request(helper="Explorer", web_search=True))
    helpers.ask(_request())

    (line,) = (json.loads(row) for row in capsys.readouterr().out.splitlines() if "grounded_search" in row)
    assert (line["caller"], line["search_queries"], line["grounding_record"]) == ("helper.explorer", 2, "present")
    assert "divorce" not in json.dumps(line)
    assert [row["input_tokens"] for row in usage] == [10000, 8000]


# --- when the reader has gone -----------------------------------------------------------------------------------


def test_nobody_waits_for_a_helper_once_the_turn_is_over() -> None:
    asked, release = threading.Event(), threading.Event()
    came: list[HelperAnswer] = []

    def run(request: HelperRequest[Reply]) -> HelperAnswer[Reply]:
        asked.set()
        release.wait(10)
        return HelperAnswer(data=Reply(words=["late"]))

    with as_turn(uuid4(), uuid4()):
        waiting = background.start(lambda: came.append(helpers.ask(_request(timeout_seconds=30), run=run)), "waiting")
        assert asked.wait(10)
        assert came == []
    waiting.result(timeout=10)  # the turn is over: long before the thirty seconds
    release.set()

    assert [(answer.data, answer.problem) for answer in came] == [(None, "failed")]


def test_without_time_or_without_a_reader_nothing_is_sent_at_all() -> None:
    def run(_request: HelperRequest[Reply]) -> HelperAnswer[Reply]:
        raise AssertionError("asked")

    with as_turn(uuid4(), uuid4()):
        after_the_turn = contextvars.copy_context()
        no_time = helpers.ask(_request(timeout_seconds=0), run=run)
    nobody_there = after_the_turn.run(lambda: helpers.ask(_request(), run=run))

    assert [(answer.problem, answer.detail) for answer in (no_time, nobody_there)] == [("failed", "TimeoutError")] * 2


def test_no_second_try_is_paid_for_once_the_turn_is_over(google, usage, monkeypatch) -> None:
    google.replies = [(503, {"error": {"code": 503}}), _body()]
    request = _request()

    with as_turn(uuid4(), uuid4()):
        context = contextvars.copy_context()
    answer = context.run(gemini_helper.run, request)

    assert (answer.problem, len(google.sent)) == ("failed", 1)


# --- any provider -----------------------------------------------------------------------------------------------


def test_another_provider_is_one_function(monkeypatch) -> None:
    asked: list[HelperRequest] = []

    def run(request: HelperRequest[Reply]) -> HelperAnswer[Reply]:
        asked.append(request)
        return helpers.read_answer('{"words": ["from elsewhere"]}', request)

    answer = helpers.ask(_request(), run=run)

    assert answer.data == Reply(words=["from elsewhere"])
    assert asked == [_request()]


def test_a_provider_that_raises_is_a_failure_and_its_message_stays_out_of_the_log(caplog) -> None:
    def run(request: HelperRequest[Reply]) -> HelperAnswer[Reply]:
        raise RuntimeError(f"could not send {request.text}")

    with caplog.at_level(logging.DEBUG):
        answer = helpers.ask(_request(), run=run)

    assert (answer.problem, answer.detail) == ("failed", "RuntimeError")
    assert SECRET not in caplog.text and "Analyst" in caplog.text


def test_a_provider_without_helper_calls_is_a_failure_like_any_other(caplog) -> None:
    """The caller falls back on today's search, as for any other problem."""
    with caplog.at_level(logging.WARNING):
        answer = helpers.ask(_request(), provider="nobody")

    assert (answer.data, answer.problem, answer.detail) == (None, "failed", "no helper calls for provider 'nobody'")
    assert "'nobody'" in caplog.text


def test_a_provider_runs_in_the_readers_turn() -> None:
    """In a thread of its own, or the time limit could not hold; with the context, or the usage row has no reader."""
    seen: list = []

    def run(request: HelperRequest[Reply]) -> HelperAnswer[Reply]:
        seen.append((get_turn(), threading.current_thread() is threading.main_thread()))
        return HelperAnswer(data=Reply(words=[]))

    turn = (uuid4(), uuid4())
    with as_turn(*turn):
        helpers.ask(_request(), run=run)

    assert seen == [(turn, False)]


def test_neither_the_request_nor_the_answer_prints_the_readers_words() -> None:
    assert SECRET not in repr(_request())
    assert SECRET not in repr(HelperAnswer(data=Reply(words=[SECRET])))


def test_asking_needs_no_agent_framework() -> None:
    """Another provider must be able to run the helpers without ADK (GH #189)."""
    code = (
        "import sys\n"
        "import agentic_librarian.agents.helpers, agentic_librarian.agents.gemini_helper\n"
        "import agentic_librarian.ideas.analyst\n"
        "print([m for m in sys.modules if m.startswith('google.adk')])"
    )
    env = {**os.environ, "PYTHONPATH": str(REPO / "src")}
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=REPO, env=env)
    assert result.stdout.strip().splitlines()[-1] == "[]"


# --- an escape written twice (eval 2026-12-28) ------------------------------------------------------------------


def test_an_escape_the_model_wrote_twice_is_decoded_in_the_answer() -> None:
    """The model wrote two backslashes before "u00e8" in its JSON: one decode leaves six typed characters.
    Below, "~" stands for a typed backslash, so the JSON reads as the model wrote it."""
    text = '{"words": ["P. Dj~~u00e8l~~u00e9 Clark", "Caf~u00e9", "AC~~DC"]}'.replace("~", chr(92))

    answer = helpers.read_answer(text, _request())

    assert answer.problem is None
    assert answer.data == Reply(words=["P. Djèlé Clark", "Café", "AC" + chr(92) + "DC"])
