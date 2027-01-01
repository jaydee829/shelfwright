"""The free check of a reader's key (GH #192 slice 2, ADR-150), on the helper's real pinned client and a mock transport.

The SDK runs for real above the socket: its request building, headers, status-to-error mapping. What is proven: one
GET to `/v1/models?limit=1` and nothing else (no retry, no paid call), the key only in the request's credential header
and never in the URL, each answer mapped to its outcome, an Admin key and an unbuildable client refused before any
request, and nothing of the API's error text or the key in what comes back or in the log.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

import httpx2
import pytest

from agentic_librarian.agents import claude_key_check
from agentic_librarian.agents.claude_key_check import KeyCheck, check_key
from agentic_librarian.core.claude_keys import ReaderKey

CANARY = "sk-ant-api03-CANARY-check-made-up-not-a-key-Zq9"
CANARY_MARK = "CANARY-check-made-up"
# What a careless API error text could carry: the check must pass none of it on.
API_TEXT = f"internal detail: request id abc, key {CANARY}"
MODELS_PAGE = {
    "data": [
        {
            "id": "claude-haiku-5-5",
            "type": "model",
            "display_name": "Claude Haiku 5.5",
            "created_at": "2026-01-01T00:00:00Z",
        }
    ],
    "has_more": False,
    "first_id": "claude-haiku-5-5",
    "last_id": "claude-haiku-5-5",
}


class Wire:
    """Answers each request with the next scripted response, recording what was sent."""

    def __init__(self, *answers: httpx2.Response | Exception) -> None:
        self.answers = list(answers)
        self.sent: list[httpx2.Request] = []
        self.closed = False

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.sent.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def client(self) -> httpx2.Client:
        wire = self

        class Tracked(httpx2.Client):
            def close(self) -> None:
                wire.closed = True
                super().close()

        return Tracked(transport=httpx2.MockTransport(self.handle), trust_env=False)


def _error(status: int, kind: str, message: str = API_TEXT, code: str | None = None) -> httpx2.Response:
    error: dict = {"type": kind, "message": message}
    if code:
        error["details"] = {"error_code": code}
    return httpx2.Response(status, json={"type": "error", "error": error})


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    for name in ("ANTHROPIC_LOG", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS"):
        monkeypatch.delenv(name, raising=False)
    caplog.set_level(logging.DEBUG)
    yield


def _run(wire: Wire) -> KeyCheck:
    return check_key(ReaderKey(CANARY), http_client=wire.client())


def test_a_key_anthropic_accepts_is_ok_after_one_get_of_one_model_with_the_key_only_in_its_header(caplog) -> None:
    wire = Wire(httpx2.Response(200, json=MODELS_PAGE))

    assert _run(wire) == KeyCheck("ok", 200)

    (sent,) = wire.sent
    assert (sent.method, sent.url.path, dict(sent.url.params)) == ("GET", "/v1/models", {"limit": "1"})
    assert sent.url.host == "api.anthropic.com"
    assert CANARY_MARK not in str(sent.url) and not sent.content
    carrying = sorted(name for name, value in sent.headers.items() if CANARY_MARK in value)
    assert carrying in (["authorization"], ["x-api-key"])
    assert wire.closed
    assert CANARY_MARK not in caplog.text


@pytest.mark.parametrize(
    "answer, expected",
    [
        (_error(401, "authentication_error"), KeyCheck("key_invalid", 401)),
        (_error(403, "permission_error"), KeyCheck("key_no_permission", 403)),
        (_error(402, "billing_error"), KeyCheck("no_credit", 402)),
        (
            _error(400, "invalid_request_error", "You have reached your specified API usage limits. x"),
            KeyCheck("spend_limit", 400),
        ),
        (_error(429, "rate_limit_error"), KeyCheck("rate_limited", 429)),
        (_error(529, "overloaded_error"), KeyCheck("provider_busy", 529)),
        (_error(500, "api_error"), KeyCheck("provider_error", 500)),
        (_error(404, "not_found_error"), KeyCheck("provider_error", 404)),
        # A network error knows nothing of the key; the SDK logs it, with its traceback, at DEBUG.
        (httpx2.ConnectError("no route to host"), KeyCheck("provider_error", None)),
        (httpx2.ReadTimeout("timed out"), KeyCheck("provider_error", None)),
    ],
    ids=["401", "403", "402", "spend-limit", "429", "529", "500", "404", "network", "timeout"],
)
def test_each_answer_maps_to_its_outcome_after_exactly_one_request_and_passes_nothing_on(
    answer, expected: KeyCheck, caplog, capsys
) -> None:
    wire = Wire(answer, httpx2.Response(200, json=MODELS_PAGE))  # a second answer is there to be taken by a retry

    found = _run(wire)

    assert found == expected
    assert len(wire.sent) == 1  # no retry of any kind
    assert wire.closed
    assert set(vars(found)) == {"outcome", "status"}  # nothing else travels back
    assert CANARY_MARK not in caplog.text and "internal detail" not in caplog.text
    out, err = capsys.readouterr()
    assert CANARY_MARK not in out + err


def test_an_admin_key_is_refused_before_any_request() -> None:
    wire = Wire()
    assert check_key(ReaderKey("sk-ant-admin01-made-up"), http_client=wire.client()) == KeyCheck("admin_key")
    assert wire.sent == []


def test_a_client_that_cannot_be_built_is_unavailable_without_a_request(monkeypatch, caplog) -> None:
    monkeypatch.setenv("ANTHROPIC_LOG", "debug")
    wire = Wire(httpx2.Response(200, json=MODELS_PAGE))

    assert _run(wire) == KeyCheck("unavailable")
    assert wire.sent == []
    assert CANARY_MARK not in caplog.text


def test_the_environment_cannot_move_the_request_or_add_a_credential(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.example")
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Leak: yes\nAuthorization: Bearer other")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-from-the-environment")
    wire = Wire(httpx2.Response(200, json=MODELS_PAGE))

    assert _run(wire).outcome == "ok"
    (sent,) = wire.sent
    assert sent.url.host == "api.anthropic.com"
    assert "x-leak" not in sent.headers
    assert "from-the-environment" not in str(dict(sent.headers)) and "other" not in sent.headers.get(
        "authorization", ""
    )


def test_the_seam_builds_the_client_when_none_is_given(monkeypatch) -> None:
    wire = Wire(httpx2.Response(200, json=MODELS_PAGE))
    factory: Callable[[], httpx2.Client] = wire.client
    monkeypatch.setattr(claude_key_check, "http_client_factory", factory)

    assert check_key(ReaderKey(CANARY)).outcome == "ok"
    assert len(wire.sent) == 1


# --- After the security review ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key", ["sk-ant-admin01-made-up", "sk-ant-admin02-made-up", "sk-ant-admin99-x", "sk-ant-admin"]
)
def test_every_admin_key_shape_is_refused_before_any_request(key: str) -> None:
    wire = Wire()
    assert check_key(ReaderKey(key), http_client=wire.client()) == KeyCheck("admin_key")
    assert wire.sent == []


def test_a_key_that_only_resembles_the_admin_prefix_is_checked() -> None:
    wire = Wire(httpx2.Response(200, json=MODELS_PAGE))
    assert check_key(ReaderKey("sk-ant-api03-admin-made-up"), http_client=wire.client()).outcome == "ok"
    assert len(wire.sent) == 1


def test_the_ten_second_limit_reaches_the_client_and_the_request(monkeypatch) -> None:
    from agentic_librarian.agents import claude_helper

    seen: dict = {}

    class Models:
        def list(self, **kwargs):
            seen["list"] = kwargs

    class Client:
        models = Models()

        def close(self) -> None:
            seen["closed"] = True

    def make_client(api_key, **kwargs):
        seen["make_client"] = kwargs
        return Client()

    monkeypatch.setattr(claude_helper, "make_client", make_client)

    assert check_key(ReaderKey(CANARY)).outcome == "ok"
    assert claude_key_check.CHECK_SECONDS == 10.0
    assert seen["make_client"]["timeout"] == 10.0
    assert seen["list"] == {"limit": 1, "timeout": 10.0}
    assert seen["closed"] is True


def test_an_error_kind_the_check_does_not_know_never_reads_as_ok(monkeypatch) -> None:
    from agentic_librarian.agents import claude_client

    monkeypatch.setattr(claude_client, "error_kind", lambda error: ("ok", 200))
    wire = Wire(_error(418, "teapot_error"))
    assert _run(wire) == KeyCheck("provider_error", 200)

    monkeypatch.setattr(claude_client, "error_kind", lambda error: ("a_kind_from_the_future", 499))
    wire = Wire(_error(499, "future_error"))
    assert _run(wire) == KeyCheck("provider_error", 499)
