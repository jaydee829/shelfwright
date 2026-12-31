"""A canary key through every path of the own-key endpoints (GH #192 slice 2, ADR-150): it must come back nowhere.

For each path: the response's body and headers, every log record at DEBUG (all loggers), stdout and stderr, every
column of the stored row but the ciphertext (and the ciphertext does not contain it), and the usage rows (none is
written). FastAPI's default 422 quotes the offending input; the paths where the key's field is malformed show that this
router's answer does not. Anthropic's error text, which could hold anything, is made to contain the canary too.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator

import httpx2
import pytest

from agentic_librarian.core import usage
from test.unit.claude_key_fakes import (
    CANARY,
    CANARY_MARK,
    READER,
    Harness,
    api_error,
    seat_harness,
)


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    yield from seat_harness(monkeypatch)


URL = "/api/me/claude-key"
UPSTREAM = f"upstream detail quoting {CANARY}"


@pytest.fixture
def watched(harness: Harness, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch):
    caplog.set_level(logging.DEBUG)
    written: list[tuple] = []
    monkeypatch.setattr(usage, "record_llm_call", lambda *args, **kwargs: written.append((args, kwargs)))
    harness.usage_written = written  # type: ignore[attr-defined]
    return harness


def _assert_nowhere(h: Harness, response: httpx2.Response, caplog, capsys) -> None:
    assert response.status_code != 500
    assert CANARY_MARK not in response.text
    assert CANARY_MARK not in json.dumps(dict(response.headers))
    assert CANARY_MARK not in caplog.text
    assert all(CANARY_MARK not in str(record.args) for record in caplog.records)
    out, err = capsys.readouterr()
    assert CANARY_MARK not in out and CANARY_MARK not in err
    for row in h.rows.table.values():
        for name, value in row.items():
            if isinstance(value, bytes):
                assert CANARY_MARK.encode() not in value, name
            else:
                assert CANARY_MARK not in str(value), name
    assert h.usage_written == []  # type: ignore[attr-defined]


PUT_PATHS = {
    "saved": None,
    "key_invalid": api_error(401, "authentication_error", UPSTREAM),
    "key_no_permission": api_error(403, "permission_error", UPSTREAM),
    "no_credit": api_error(402, "billing_error", UPSTREAM),
    "rate_limited": api_error(429, "rate_limit_error", UPSTREAM),
    "provider_error": api_error(500, "api_error", UPSTREAM),
    "network": httpx2.ConnectError("no route to host"),
}


@pytest.mark.parametrize("path", list(PUT_PATHS))
def test_a_save_on_each_answer_anthropic_can_give(watched: Harness, path, caplog, capsys) -> None:
    if PUT_PATHS[path] is not None:
        watched.wire.script.append(PUT_PATHS[path])

    response = watched.client.put(URL, json={"api_key": CANARY})

    _assert_nowhere(watched, response, caplog, capsys)
    assert "upstream detail" not in response.text and "upstream detail" not in caplog.text


@pytest.mark.parametrize("cause", ["kms_failed", "logging_unsafe", "database"])
def test_a_save_that_the_store_or_the_database_refuses(watched: Harness, monkeypatch, cause, caplog, capsys) -> None:
    if cause == "kms_failed":
        watched.kms.fail_with = RuntimeError(f"KMS said: plaintext={CANARY}")
    elif cause == "logging_unsafe":
        monkeypatch.setenv("GOOGLE_SDK_PYTHON_LOGGING_SCOPE", "google")
    else:
        watched.rows.fail = RuntimeError(f"INSERT failed near {CANARY}")

    response = watched.client.put(URL, json={"api_key": CANARY})

    assert response.status_code == 503
    _assert_nowhere(watched, response, caplog, capsys)


@pytest.mark.parametrize(
    "content",
    [
        json.dumps({"api_key": [CANARY]}),
        json.dumps({"api_key": {"value": CANARY}}),
        json.dumps({"api_key": 7, "note": CANARY}),
        json.dumps({"key": CANARY}),
        json.dumps({"api_key": CANARY, "extra": CANARY}),
        '{"api_key": "' + CANARY,  # malformed JSON
        CANARY,  # not JSON at all
        json.dumps([CANARY]),
    ],
    ids=["list", "object", "wrong-type-beside", "misnamed", "extra-field", "malformed-json", "bare", "array"],
)
def test_a_malformed_body_holding_the_key_is_not_echoed_or_logged(watched: Harness, content, caplog, capsys) -> None:
    response = watched.client.put(URL, content=content, headers={"Content-Type": "application/json"})

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_request", "message": "The request could not be read."}}
    _assert_nowhere(watched, response, caplog, capsys)
    assert watched.rows.calls == [] and watched.wire.sent == []


def test_a_key_sent_to_the_settings_route_is_not_echoed(watched: Harness, caplog, capsys) -> None:
    watched.seed(READER)
    response = watched.client.patch(URL, json={"api_key": CANARY, "enabled": False})

    assert response.status_code == 422
    _assert_nowhere(watched, response, caplog, capsys)


@pytest.mark.parametrize("path", list(PUT_PATHS))
def test_try_again_with_the_stored_key_on_each_answer(watched: Harness, path, caplog, capsys) -> None:
    watched.seed(READER, key=CANARY)
    if PUT_PATHS[path] is not None:
        watched.wire.script.append(PUT_PATHS[path])
    caplog.clear()

    response = watched.client.post(URL + "/check")

    _assert_nowhere(watched, response, caplog, capsys)


def test_a_malformed_key_and_an_admin_key_are_refused_without_quoting_them(watched: Harness, caplog, capsys) -> None:
    for key in (f"{CANARY} trailing words", f"sk-ant-admin01-{CANARY_MARK}"):
        response = watched.client.put(URL, json={"api_key": key})
        assert response.status_code == 422
        _assert_nowhere(watched, response, caplog, capsys)
