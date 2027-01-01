"""The own-key endpoints (GH #192 slice 2, ADR-150) through the real app: gate, sign-in, every route, every refusal.

Rows are an in-memory `user_credentials` (`claude_key_fakes.FakeRows`), KMS is the strict fake of slice 1, Anthropic is a
scripted wire under the helper's real pinned client. Each test asserts every side effect the route promises: what is
written, what is not, the state and the timestamps, the calls to KMS and Anthropic. The SQL each route runs is pinned
at the end by compiling it for Postgres; the db_integration tests execute it.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import datetime

import httpx2
import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.api import claude_key
from agentic_librarian.core import claude_keys
from agentic_librarian.core.claude_keys import ReaderKey
from test.unit.claude_key_fakes import (
    CANARY,
    KEY_NAME,
    OTHER_KEY,
    OTHER_READER,
    READER,
    Harness,
    api_error,
    seat_harness,
)


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    yield from seat_harness(monkeypatch)


URL = "/api/me/claude-key"
ROUTES = [("get", URL, None), ("put", URL, {"api_key": CANARY}), ("patch", URL, {"enabled": False}),
          ("post", URL + "/check", None), ("delete", URL, None)]  # fmt: skip


def _call(h: Harness, method: str, url: str, body: dict | None):
    if body is None:
        return getattr(h.client, method)(url)
    return h.client.request(method.upper(), url, json=body)


def _opens(h: Harness, row: dict, user_id=READER) -> str:
    return h.store.open(
        ciphertext=row["encrypted_key"], kms_key_name=row["kms_key_name"], user_id=user_id, vendor="anthropic"
    ).reveal()


# --- The gate and the sign-in --------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "on", "Enabled", "true", "1", "enabled,extra"])
def test_with_the_gate_off_get_says_unavailable_and_every_other_route_is_404_touching_nothing(
    harness: Harness, monkeypatch, value
) -> None:
    if value is None:
        monkeypatch.delenv(claude_key.GATE_SETTING, raising=False)
    else:
        monkeypatch.setenv(claude_key.GATE_SETTING, value)
    harness.seed(READER)
    harness.rows.calls.clear()
    kms_calls = len(harness.kms.calls)

    answers = {method: _call(harness, method, url, body) for method, url, body in ROUTES}

    assert answers["get"].status_code == 200 and answers["get"].json() == {"available": False}
    for method in ("put", "patch", "post", "delete"):
        assert answers[method].status_code == 404, method
        assert answers[method].json()["detail"]["code"] == "not_available"
    assert harness.rows.calls == [] and len(harness.kms.calls) == kms_calls and harness.wire.sent == []


def test_a_gate_with_surrounding_spaces_is_on(harness: Harness, monkeypatch) -> None:
    monkeypatch.setenv(claude_key.GATE_SETTING, " enabled\n")
    assert harness.client.get(URL).json()["available"] is True


def test_a_signed_out_request_is_401_on_every_route_and_touches_nothing(harness: Harness) -> None:
    harness.sign_in(None)

    for method, url, body in ROUTES:
        assert _call(harness, method, url, body).status_code == 401, method

    assert harness.rows.calls == [] and harness.kms.calls == [] and harness.wire.sent == []


# --- GET ----------------------------------------------------------------------------------------------------------


def test_status_without_a_key(harness: Harness) -> None:
    assert harness.client.get(URL).json() == {
        "available": True,
        "saved": False,
        "presets_offered": ["economy", "balanced"],
    }
    assert harness.rows.calls == [("read", READER)] and harness.kms.calls == []


def test_status_of_a_saved_key_reads_empty_settings_as_their_defaults_and_never_opens_the_key(harness: Harness) -> None:
    row = harness.seed(READER, enabled=None, preset=None, daily_cap=None, status=None, status_at=None)
    kms_calls = len(harness.kms.calls)

    assert harness.client.get(URL).json() == {
        "available": True,
        "saved": True,
        "hint": OTHER_KEY[-4:],
        "saved_at": row["updated_at"].isoformat(),
        "enabled": False,
        "preset": "balanced",
        "daily_cap": 30,
        "status": "working",
        "status_reason": None,
        "status_at": None,
        "presets_offered": ["economy", "balanced"],
    }
    assert len(harness.kms.calls) == kms_calls and harness.wire.sent == []


# --- PUT ----------------------------------------------------------------------------------------------------------


def test_a_first_save_checks_seals_and_writes_the_row_with_the_first_save_defaults(harness: Harness) -> None:
    answer = harness.client.put(URL, json={"api_key": f"  {CANARY}\n"})

    assert answer.status_code == 200
    row = harness.row()
    assert set(row) == {"encrypted_key", "kms_key_name", "key_hint", "enabled", "preset", "daily_cap", "status",
                        "status_reason", "status_at", "created_at", "updated_at"}  # fmt: skip
    assert _opens(harness, row) == CANARY  # surrounding spaces stripped, sealed for this reader
    assert CANARY.encode() not in row["encrypted_key"]
    assert (row["kms_key_name"], row["key_hint"]) == (KEY_NAME, CANARY[-4:])
    assert (row["enabled"], row["preset"], row["daily_cap"]) == (True, "balanced", 30)
    assert (row["status"], row["status_reason"]) == ("working", None)
    assert row["status_at"] == row["updated_at"] == row["created_at"]
    assert answer.json() == {
        "available": True, "saved": True, "hint": CANARY[-4:], "saved_at": row["updated_at"].isoformat(),
        "enabled": True, "preset": "balanced", "daily_cap": 30, "status": "working", "status_reason": None,
        "status_at": row["status_at"].isoformat(), "presets_offered": ["economy", "balanced"],
    }  # fmt: skip
    assert [name for name, _ in harness.kms.calls].count("encrypt") == 1
    assert len(harness.wire.sent) == 1 and harness.wire.sent[0].url.path == "/v1/models"


def test_a_replace_overwrites_the_key_and_its_state_and_keeps_the_readers_settings(harness: Harness) -> None:
    before = harness.seed(READER, enabled=False, preset="economy", daily_cap=12, status="not_working",
                          status_reason="key_invalid")  # fmt: skip

    assert harness.client.put(URL, json={"api_key": CANARY}).status_code == 200

    row = harness.row()
    assert _opens(harness, row) == CANARY and row["encrypted_key"] != before["encrypted_key"]
    assert row["key_hint"] == CANARY[-4:]
    assert (row["enabled"], row["preset"], row["daily_cap"]) == (False, "economy", 12)
    assert (row["status"], row["status_reason"]) == ("working", None)
    assert row["created_at"] == before["created_at"] and row["updated_at"] > before["updated_at"]
    assert row["status_at"] == row["updated_at"]


@pytest.mark.parametrize(
    "body",
    [
        {"api_key": ""},
        {"api_key": "   "},
        {"api_key": 12345},
        {"api_key": None},
        {"api_key": ["sk-ant-x"]},
        {},
        {"key": "sk-ant-api03-x"},
        {"api_key": "sk-ant-api03-x", "extra": 1},
    ],  # fmt: skip
    ids=["empty", "blank", "number", "null", "list", "missing", "misnamed", "extra-field"],
)
def test_a_body_that_is_not_one_key_is_refused_before_anything_is_read_checked_or_counted(
    harness: Harness, body
) -> None:
    answer = harness.client.put(URL, json=body)

    assert answer.status_code == 422
    assert answer.json()["detail"]["code"] in ("invalid_request", "key_refused")
    assert harness.rows.calls == [] and harness.kms.calls == [] and harness.wire.sent == []
    assert claude_key.check_limit._seen.get(READER) in (None, claude_key.deque())


@pytest.mark.parametrize(
    "key",
    ["sk-ant-api03 with spaces", "sk-ant-api03-été", "sk\nant", "x" * 513],
    ids=["spaces", "non-ascii", "newline-inside", "too-long"],
)
def test_a_key_that_cannot_be_one_is_refused_as_malformed_without_a_request(harness: Harness, key: str) -> None:
    answer = harness.client.put(URL, json={"api_key": key})

    assert answer.status_code == 422
    assert answer.json()["detail"] == {"code": "key_refused", "reason": "malformed",
                                       "message": "This does not look like a Claude API key."}  # fmt: skip
    assert harness.row() is None and harness.kms.calls == [] and harness.wire.sent == []


def test_a_512_character_key_is_accepted(harness: Harness) -> None:
    key = "sk-ant-api03-" + "k" * (512 - 13)
    assert harness.client.put(URL, json={"api_key": key}).status_code == 200
    assert _opens(harness, harness.row()) == key


def test_an_admin_key_is_refused_by_its_prefix_without_a_request_or_a_count(harness: Harness) -> None:
    answer = harness.client.put(URL, json={"api_key": "sk-ant-admin01-made-up-not-a-key"})

    assert answer.status_code == 422
    assert answer.json()["detail"] == {
        "code": "key_refused", "reason": "admin_key", "message": "This is an Admin key. Create a normal API key."
    }  # fmt: skip
    assert harness.row() is None and harness.kms.calls == [] and harness.wire.sent == []
    assert not claude_key.check_limit._seen.get(READER)


@pytest.mark.parametrize(
    "answer, reason, message",
    [
        (api_error(401, "authentication_error"), "key_invalid", "Anthropic did not accept this key."),
        (
            api_error(403, "permission_error"),
            "key_no_permission",
            "Anthropic says this key may not use the Claude API.",
        ),
    ],
)
def test_a_key_anthropic_refuses_is_not_saved_and_an_existing_one_is_untouched(
    harness: Harness, answer, reason, message
) -> None:
    before = harness.seed(READER)
    harness.wire.script.append(answer)

    response = harness.client.put(URL, json={"api_key": CANARY})

    assert response.status_code == 422
    assert response.json()["detail"] == {"code": "key_refused", "reason": reason, "message": message}
    assert harness.row() == before
    assert "encrypt" not in [name for name, _ in harness.kms.calls[1:]]  # the seed's encrypt only


@pytest.mark.parametrize(
    "answer",
    [
        api_error(429, "rate_limit_error"),
        api_error(529, "overloaded_error"),
        api_error(500, "api_error"),
        httpx2.ConnectError("no route to host"),
    ],  # fmt: skip
    ids=["429", "529", "500", "network"],
)
def test_a_check_anthropic_could_not_answer_is_a_503_and_changes_nothing(harness: Harness, answer) -> None:
    before = harness.seed(READER)
    harness.wire.script.append(answer)

    response = harness.client.put(URL, json={"api_key": CANARY})

    assert response.status_code == 503 and response.json()["detail"]["code"] == "check_unavailable"
    assert harness.row() == before and len(harness.wire.sent) == 1


@pytest.mark.parametrize(
    "answer, reason",
    [(api_error(402, "billing_error"), "no_credit"),
     (api_error(400, "invalid_request_error", "You have reached your specified API usage limits."), "spend_limit")],
)  # fmt: skip
def test_a_key_anthropic_accepts_without_credit_is_saved_and_marked(harness: Harness, answer, reason) -> None:
    harness.wire.script.append(answer)

    response = harness.client.put(URL, json={"api_key": CANARY})

    assert response.status_code == 200
    row = harness.row()
    assert _opens(harness, row) == CANARY
    assert (row["status"], row["status_reason"], row["status_at"]) == ("not_working", reason, row["updated_at"])
    assert response.json()["status"] == "not_working" and response.json()["status_reason"] == reason


@pytest.mark.parametrize("cause", ["not_configured", "logging_scope", "grpc_trace"])
def test_a_save_when_nothing_can_be_stored_sends_nothing_to_anthropic_and_takes_no_slot(
    harness: Harness, monkeypatch, caplog, cause
) -> None:
    """Otherwise the route would be a validity oracle on a service that stores nothing: a bad key 422, a good one 503."""
    if cause == "not_configured":
        claude_keys.set_default_store(None)
        monkeypatch.delenv("KMS_KEY_NAME", raising=False)
    elif cause == "logging_scope":
        monkeypatch.setenv("GOOGLE_SDK_PYTHON_LOGGING_SCOPE", "google")
    else:
        monkeypatch.setenv("GRPC_TRACE", "secure_endpoint")
    caplog.set_level(logging.WARNING)

    response = harness.client.put(URL, json={"api_key": CANARY})

    assert response.status_code == 503
    assert response.json()["detail"] == {
        "code": "store_unavailable", "message": "Shelfwright cannot store a key right now. Try again later."
    }  # fmt: skip
    assert harness.wire.sent == [] and harness.kms.calls == [] and harness.row() is None
    assert not claude_key.check_limit._seen.get(READER)
    reason = "not_configured" if cause == "not_configured" else "logging_unsafe"
    assert f"the key store cannot take a key ({reason})" in caplog.text


def test_a_kms_that_fails_at_seal_time_is_a_plain_503_after_the_check(harness: Harness, caplog) -> None:
    """KMS being down is known only when the key is sealed, after the check: that order stays."""
    harness.kms.fail_with = RuntimeError("KMS is down")
    caplog.set_level(logging.WARNING)

    response = harness.client.put(URL, json={"api_key": CANARY})

    assert response.status_code == 503 and response.json()["detail"]["code"] == "store_unavailable"
    assert harness.row() is None and len(harness.wire.sent) == 1
    assert "the key store refused to seal (kms_failed)" in caplog.text


def test_a_database_failure_is_a_plain_503(harness: Harness, caplog) -> None:
    harness.rows.fail = RuntimeError("connection reset")
    caplog.set_level(logging.WARNING)

    response = harness.client.put(URL, json={"api_key": CANARY})

    assert response.status_code == 503 and response.json()["detail"]["code"] == "store_unavailable"
    assert "writing the row failed (RuntimeError)" in caplog.text and "connection reset" not in caplog.text


def test_checks_are_limited_per_reader_in_a_window_save_and_try_again_together(harness: Harness) -> None:
    for _ in range(claude_key.CHECKS_PER_WINDOW - 1):
        assert harness.client.put(URL, json={"api_key": CANARY}).status_code == 200
    assert harness.client.post(URL + "/check").status_code == 200
    sent = len(harness.wire.sent)

    refused = harness.client.put(URL, json={"api_key": CANARY})
    again = harness.client.post(URL + "/check")

    assert refused.status_code == 429 and refused.json()["detail"]["code"] == "too_many_checks"
    assert again.status_code == 429 and len(harness.wire.sent) == sent
    harness.sign_in(OTHER_READER)  # another reader has a window of their own
    assert harness.client.put(URL, json={"api_key": OTHER_KEY}).status_code == 200


def test_the_window_lets_checks_through_again_once_it_has_passed() -> None:
    limit = claude_key.CheckLimit(limit=2, window=600.0)
    assert limit.take(READER, now=0.0) and limit.take(READER, now=1.0)
    assert not limit.take(READER, now=599.9)
    assert limit.take(READER, now=600.0)


# --- PATCH --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"enabled": False},
        {"preset": "economy"},
        {"daily_cap": 1},
        {"daily_cap": 200},
        {"enabled": False, "preset": "economy", "daily_cap": 77},
    ],  # fmt: skip
)
def test_settings_change_exactly_what_was_sent_and_never_the_key_its_state_or_its_saved_date(
    harness: Harness, body
) -> None:
    before = harness.seed(READER, status="not_working", status_reason="no_credit")

    response = harness.client.patch(URL, json=body)

    assert response.status_code == 200
    assert harness.row() == {**before, **body}
    assert {name: response.json()[name] for name in body} == body
    assert harness.wire.sent == [] and [name for name, _ in harness.kms.calls] == ["encrypt"]  # the seed's only


@pytest.mark.parametrize(
    "body, code",
    [
        ({"preset": "best"}, "preset_not_offered"),
        ({"preset": "nonsense"}, "preset_not_offered"),
        ({"daily_cap": 0}, "cap_out_of_range"),
        ({"daily_cap": 201}, "cap_out_of_range"),
        ({"daily_cap": -5}, "cap_out_of_range"),
        ({"daily_cap": "30"}, "invalid_request"),
        ({"daily_cap": 30.0}, "invalid_request"),
        ({"enabled": "yes"}, "invalid_request"),
        ({"enabled": 1}, "invalid_request"),
        ({"api_key": CANARY}, "invalid_request"),
        ({}, "invalid_request"),
        ({"enabled": None}, "invalid_request"),
    ],  # fmt: skip
)
def test_settings_that_are_not_allowed_are_refused_and_change_nothing(harness: Harness, body, code) -> None:
    before = harness.seed(READER)

    response = harness.client.patch(URL, json=body)

    assert response.status_code == 422 and response.json()["detail"]["code"] == code
    assert harness.row() == before


def test_settings_without_a_key_are_404(harness: Harness) -> None:
    response = harness.client.patch(URL, json={"enabled": True})
    assert response.status_code == 404 and response.json()["detail"]["code"] == "no_key"
    assert harness.row() is None


# --- POST /check ----------------------------------------------------------------------------------------------------


def test_try_again_on_a_working_key_clears_any_mark_and_keeps_the_switch_and_the_saved_date(harness: Harness) -> None:
    before = harness.seed(READER, enabled=False, status="not_working", status_reason="no_credit")

    response = harness.client.post(URL + "/check")

    assert response.status_code == 200
    row = harness.row()
    assert (row["status"], row["status_reason"]) == ("working", None) and row["status_at"] > before["status_at"]
    assert {k: v for k, v in row.items() if k not in ("status", "status_reason", "status_at")} == {
        k: v for k, v in before.items() if k not in ("status", "status_reason", "status_at")
    }
    assert [name for name, _ in harness.kms.calls].count("decrypt") == 1 and len(harness.wire.sent) == 1
    assert harness.wire.sent[0].headers.get("authorization", "").endswith(OTHER_KEY) or OTHER_KEY in str(
        dict(harness.wire.sent[0].headers)
    )  # the stored key, opened for this reader, is what was checked


@pytest.mark.parametrize(
    "answer, reason",
    [(api_error(401, "authentication_error"), "key_invalid"), (api_error(403, "permission_error"), "key_no_permission"),
     (api_error(402, "billing_error"), "no_credit")],
)  # fmt: skip
def test_try_again_on_a_key_anthropic_refuses_marks_it_with_the_reason(harness: Harness, answer, reason) -> None:
    before = harness.seed(READER)
    harness.wire.script.append(answer)

    response = harness.client.post(URL + "/check")

    assert response.status_code == 200
    row = harness.row()
    assert (row["status"], row["status_reason"]) == ("not_working", reason) and row["status_at"] > before["status_at"]
    assert row["encrypted_key"] == before["encrypted_key"] and row["enabled"] is True  # never deleted, switch untouched


def test_try_again_that_anthropic_could_not_answer_changes_no_mark(harness: Harness) -> None:
    before = harness.seed(READER, status="not_working", status_reason="no_credit")
    harness.wire.script.append(api_error(529, "overloaded_error"))

    response = harness.client.post(URL + "/check")

    assert response.status_code == 503 and response.json()["detail"]["code"] == "check_unavailable"
    assert harness.row() == before


def test_try_again_when_the_key_cannot_be_opened_is_a_503_and_changes_no_mark(harness: Harness, caplog) -> None:
    before = harness.seed(READER, kms_key_name=KEY_NAME.replace("reader-keys", "another-key"))
    caplog.set_level(logging.WARNING)

    response = harness.client.post(URL + "/check")

    assert response.status_code == 503 and response.json()["detail"]["code"] == "store_unavailable"
    assert harness.row() == before and harness.wire.sent == []
    assert "refused to open (key_name_mismatch)" in caplog.text
    assert not claude_key.check_limit._seen.get(READER)  # no slot for a key that could not be opened


def test_try_again_when_logging_is_unsafe_takes_no_slot_and_sends_nothing(harness: Harness, monkeypatch) -> None:
    before = harness.seed(READER)
    monkeypatch.setenv("GRPC_TRACE", "tcp")

    response = harness.client.post(URL + "/check")

    assert response.status_code == 503 and response.json()["detail"]["code"] == "store_unavailable"
    assert harness.row() == before and harness.wire.sent == []
    assert not claude_key.check_limit._seen.get(READER)


def test_try_again_without_a_key_is_404_without_a_count(harness: Harness) -> None:
    response = harness.client.post(URL + "/check")
    assert response.status_code == 404 and response.json()["detail"]["code"] == "no_key"
    assert harness.kms.calls == [] and harness.wire.sent == [] and not claude_key.check_limit._seen.get(READER)


# --- DELETE -----------------------------------------------------------------------------------------------------------


def test_remove_deletes_the_row_and_is_idempotent(harness: Harness) -> None:
    harness.seed(READER)

    first, second = harness.client.delete(URL), harness.client.delete(URL)

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json() == {"saved": False}
    assert harness.row() is None
    assert harness.client.get(URL).json()["saved"] is False


# --- Only the signed-in reader's own row, and never a gemini row ------------------------------------------------------


def test_another_readers_row_is_never_read_changed_checked_or_removed(harness: Harness) -> None:
    theirs = harness.seed(OTHER_READER)

    assert harness.client.get(URL).json()["saved"] is False
    assert harness.client.patch(URL, json={"enabled": False}).status_code == 404
    assert harness.client.post(URL + "/check").status_code == 404
    assert harness.client.delete(URL).status_code == 200
    assert harness.client.put(URL, json={"api_key": CANARY}).status_code == 200

    assert harness.row(OTHER_READER) == theirs
    assert {user for _, user in harness.rows.calls} == {READER}
    assert _opens(harness, harness.row(READER)) == CANARY
    with pytest.raises(claude_keys.KeyStoreError):  # what was sealed for this reader opens for no one else
        _opens(harness, harness.row(READER), user_id=OTHER_READER)


def test_a_gemini_row_of_the_same_reader_is_never_read_or_written(harness: Harness) -> None:
    gemini = {"encrypted_key": b"\x00gemini", "kms_key_name": KEY_NAME, "key_hint": "zzzz"}
    harness.rows.table[(READER, "gemini")] = dict(gemini)

    assert harness.client.get(URL).json()["saved"] is False
    harness.client.put(URL, json={"api_key": CANARY})
    harness.client.patch(URL, json={"daily_cap": 9})
    harness.client.post(URL + "/check")
    harness.client.delete(URL)

    assert harness.rows.table[(READER, "gemini")] == gemini


# --- The order an owner will click ------------------------------------------------------------------------------------


def test_the_whole_round_an_owner_will_click(harness: Harness) -> None:
    get = lambda: harness.client.get(URL).json()  # noqa: E731

    assert get()["saved"] is False
    assert harness.client.put(URL, json={"api_key": CANARY}).json()["status"] == "working"
    saved_at = get()["saved_at"]
    assert harness.client.patch(URL, json={"enabled": False}).json()["enabled"] is False
    assert harness.client.patch(URL, json={"enabled": True}).json()["enabled"] is True
    changed = harness.client.patch(URL, json={"preset": "economy", "daily_cap": 50}).json()
    assert (changed["preset"], changed["daily_cap"], changed["saved_at"]) == ("economy", 50, saved_at)
    harness.wire.script.append(api_error(402, "billing_error"))
    assert harness.client.post(URL + "/check").json()["status_reason"] == "no_credit"
    assert harness.client.post(URL + "/check").json()["status"] == "working"
    replaced = harness.client.put(URL, json={"api_key": OTHER_KEY}).json()
    assert (replaced["hint"], replaced["preset"], replaced["daily_cap"]) == (OTHER_KEY[-4:], "economy", 50)
    assert replaced["saved_at"] > saved_at
    assert harness.client.delete(URL).json() == {"saved": False}
    assert get() == {"available": True, "saved": False, "presets_offered": ["economy", "balanced"]}


# --- The SQL, compiled for Postgres -------------------------------------------------------------------------------


def _sql(statement) -> tuple[str, dict]:
    compiled = statement.compile(dialect=postgresql.dialect())
    return str(compiled), compiled.params


def test_the_status_read_names_the_settings_columns_and_never_the_ciphertext() -> None:
    sql, params = _sql(claude_key.status_select(READER))
    assert "encrypted_key" not in sql and "kms_key_name" not in sql
    for column in ("key_hint", "updated_at", "enabled", "preset", "daily_cap", "status", "status_reason", "status_at"):
        assert f"user_credentials.{column}" in sql
    assert params == {"user_id_1": READER, "vendor_1": "anthropic"}


def test_the_save_is_one_insert_that_on_conflict_overwrites_the_key_columns_only() -> None:
    at = datetime(2026, 12, 31, tzinfo=claude_key.UTC)
    sql, params = _sql(claude_key.save_statement(READER, ciphertext=b"c", kms_key_name=KEY_NAME, hint="4f2a",
                                                  status="working", reason=None, at=at))  # fmt: skip
    assert sql.startswith("INSERT INTO user_credentials")
    head, update = sql.split(" RETURNING ")[0].split("ON CONFLICT (user_id, vendor) DO UPDATE SET ")
    assert sorted(part.split(" = ")[0] for part in update.split(", ")) == sorted(
        ["encrypted_key", "kms_key_name", "key_hint", "status", "status_reason", "status_at", "updated_at"]
    )
    assert all(f"excluded.{part.split(' = ')[0]}" in part for part in update.split(", "))
    assert params["vendor"] == "anthropic" and params["user_id"] == READER
    assert (params["enabled"], params["preset"], params["daily_cap"]) == (True, "balanced", 30)


def test_settings_and_marks_never_set_the_key_and_keep_the_saved_date() -> None:
    settings, settings_params = _sql(claude_key.settings_statement(READER, {"enabled": False, "daily_cap": 9}))
    mark, mark_params = _sql(
        claude_key.mark_statement(
            READER, ciphertext=b"c", status="working", reason=None, at=datetime.now(claude_key.UTC)
        )
    )
    for sql in (settings, mark):
        assignments = sql.split(" WHERE ")[0]  # the mark names the ciphertext in its WHERE only, to match it
        assert "updated_at=user_credentials.updated_at" in assignments.replace(" ", "")
        assert "encrypted_key" not in assignments and "key_hint" not in sql and "kms_key_name" not in sql
        assert "WHERE user_credentials.user_id = %(user_id_1)s::UUID AND user_credentials.vendor = %(vendor_1)s" in sql
    assert "status" not in settings and "enabled" not in mark and "preset" not in mark
    assert settings_params["vendor_1"] == mark_params["vendor_1"] == "anthropic"
    with pytest.raises(ValueError):
        claude_key.settings_statement(READER, {"encrypted_key": b"x"})


def test_remove_deletes_only_the_readers_anthropic_row() -> None:
    sql, params = _sql(claude_key.delete_statement(READER))
    assert sql == (
        "DELETE FROM user_credentials WHERE user_credentials.user_id = %(user_id_1)s::UUID "
        "AND user_credentials.vendor = %(vendor_1)s"
    )
    assert params == {"user_id_1": READER, "vendor_1": "anthropic"}


def test_the_reader_key_type_is_what_the_endpoint_seals() -> None:
    """Guards the import the handler makes: the store's own type, so the binding and the leak rules apply."""
    assert claude_keys.ReaderKey is ReaderKey


# --- After the security review ----------------------------------------------------------------------------------------


def test_every_route_of_the_router_answers_its_own_validation_errors() -> None:
    """A route added later without the no-echo class fails here. (FastAPI 0.166 serves an included router through a
    wrapper of its own, `_IncludedRouter`, so the app's list does not show these routes; the leak tests drive the
    mounted routes through the app.)"""
    assert [(route.path, sorted(route.methods)) for route in claude_key.router.routes] == [
        ("/me/claude-key", ["GET"]), ("/me/claude-key", ["PUT"]), ("/me/claude-key", ["PATCH"]),
        ("/me/claude-key/check", ["POST"]), ("/me/claude-key", ["DELETE"]),
    ]  # fmt: skip
    assert all(type(route) is claude_key._NoEchoRoute for route in claude_key.router.routes)


def test_the_ciphertext_read_is_by_reader_and_vendor() -> None:
    sql, params = _sql(claude_key.sealed_select(READER))
    assert sql == (
        "SELECT user_credentials.encrypted_key, user_credentials.kms_key_name \nFROM user_credentials \n"
        "WHERE user_credentials.user_id = %(user_id_1)s::UUID AND user_credentials.vendor = %(vendor_1)s"
    )
    assert params == {"user_id_1": READER, "vendor_1": "anthropic"}


def test_the_save_returns_the_row_it_wrote() -> None:
    sql, _ = _sql(claude_key.save_statement(READER, ciphertext=b"c", kms_key_name=KEY_NAME, hint="4f2a",
                                             status="working", reason=None, at=datetime.now(claude_key.UTC)))  # fmt: skip
    returning = sql.split(" RETURNING ")[1]
    assert "encrypted_key" not in returning and "kms_key_name" not in returning
    for column in ("key_hint", "updated_at", "enabled", "preset", "daily_cap", "status", "status_reason", "status_at"):
        assert f"user_credentials.{column}" in returning


def test_a_save_answers_from_what_it_wrote_without_a_second_read(harness: Harness) -> None:
    harness.seed(READER, enabled=False, preset="economy", daily_cap=7)
    harness.rows.calls.clear()

    answer = harness.client.put(URL, json={"api_key": CANARY})

    assert answer.status_code == 200
    assert [name for name, _ in harness.rows.calls] == ["save"]
    row = harness.row()
    assert (answer.json()["enabled"], answer.json()["preset"], answer.json()["daily_cap"]) == (False, "economy", 7)
    assert answer.json()["saved_at"] == row["updated_at"].isoformat() and answer.json()["hint"] == CANARY[-4:]


def test_the_limit_holds_under_fifty_threads_at_once() -> None:
    import sys
    import threading
    import time
    from collections import defaultdict, deque

    class SlowDeque(deque):
        """Yields the thread between the count and the append, where an unlocked limiter would let others in."""

        def __len__(self) -> int:
            time.sleep(0.001)
            return super().__len__()

    limit = claude_key.CheckLimit(limit=5, window=600.0)
    limit._seen = defaultdict(SlowDeque)
    start = threading.Barrier(50)
    taken: list[bool] = []

    def take() -> None:
        start.wait()
        taken.append(limit.take(READER, now=1.0))

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=take) for _ in range(50)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.setswitchinterval(interval)
    assert taken.count(True) == 5 and len(taken) == 50


# --- The sign-in's own answers pass through the route class (the real dependency, chained as in production) ----------


@pytest.fixture
def real_sign_in(harness: Harness, monkeypatch):
    """The real `get_current_user`, with Firebase's verifier stubbed: its failures are chained (`from e`)."""
    from agentic_librarian.api import auth

    harness.sign_in(None)
    return monkeypatch, auth


def _verifier_raising(error: Exception):
    def verify(token: str) -> dict:
        raise error

    return verify


@pytest.mark.parametrize("method, url, body", ROUTES, ids=[f"{m}:{u.rsplit('/', 1)[-1]}" for m, u, _ in ROUTES])
@pytest.mark.parametrize(
    "case, status, detail",
    [
        ("invalid", 401, "Invalid or expired credentials."),  # auth.py: ValueError / InvalidIdTokenError
        ("unexpected", 401, "Invalid or expired credentials."),  # auth.py: any other failure
        ("certificates", 503, "Authentication service unavailable."),  # auth.py: CertificateFetchError
    ],
)
def test_a_failed_sign_in_keeps_its_own_status_and_body_on_every_route(
    harness: Harness, real_sign_in, method, url, body, case, status, detail
) -> None:
    from firebase_admin import auth as firebase_auth

    monkeypatch, auth = real_sign_in
    error = {
        "invalid": ValueError("malformed token"),
        "unexpected": RuntimeError("SDK surprise"),
        "certificates": firebase_auth.CertificateFetchError("no certs", cause=None),
    }[case]
    monkeypatch.setattr(auth, "_verify_token", _verifier_raising(error))

    response = harness.client.request(method.upper(), url, json=body, headers={"Authorization": "Bearer t"})

    assert response.status_code == status
    assert response.json() == {"detail": detail}
    assert harness.rows.calls == [] and harness.kms.calls == [] and harness.wire.sent == []


@pytest.mark.parametrize("method, url, body", ROUTES, ids=[f"{m}:{u.rsplit('/', 1)[-1]}" for m, u, _ in ROUTES])
def test_an_account_that_was_not_invited_keeps_its_403_on_every_route(
    harness: Harness, real_sign_in, method, url, body
) -> None:
    from unittest.mock import MagicMock

    monkeypatch, auth = real_sign_in
    monkeypatch.setattr(auth, "_verify_token", lambda token: {"uid": "u1", "email": "", "email_verified": False})
    monkeypatch.setenv("SIGNUP_MODE", "invite")
    manager = MagicMock()
    session = manager.get_session.return_value.__enter__.return_value
    session.query.return_value.filter.return_value.first.return_value = None
    monkeypatch.setattr(auth, "db_manager", manager)

    response = harness.client.request(method.upper(), url, json=body, headers={"Authorization": "Bearer t"})

    assert response.status_code == 403
    assert response.json() == {"detail": "This account has not been invited."}


def test_fastapis_own_body_parse_failure_is_still_the_one_the_route_class_replaces(harness: Harness) -> None:
    """The route class replaces exactly FastAPI's body-parsing 400 (its detail read from fastapi/routing.py). A FastAPI
    that rewords it fails here, instead of letting the chained body through unnoticed."""
    import inspect

    import fastapi.routing

    assert f'detail="{claude_key.FASTAPI_BODY_PARSE_DETAIL}"' in inspect.getsource(fastapi.routing)
    response = harness.client.put(URL, content=b'{"api_key": "abc\xff"}', headers={"Content-Type": "application/json"})
    assert response.status_code == 400
    assert response.json() == {"detail": {"code": "invalid_request", "message": "The request could not be read."}}


# --- A result applies only to the key that was checked (the automated reviews of ba0151b3) ---------------------------


@pytest.mark.parametrize("meanwhile", ["replaced", "removed"])
def test_a_key_replaced_or_removed_during_try_again_keeps_its_own_state(
    harness: Harness, monkeypatch, meanwhile
) -> None:
    """The old key's result (here: no credit) must not land on the key saved while it was being checked."""
    from agentic_librarian.agents import claude_key_check

    harness.seed(READER, key=OTHER_KEY)
    replacement: dict = {}

    def check_while_the_reader_acts(key, **kwargs):
        if meanwhile == "replaced":
            replacement.update(harness.seed(READER, key=CANARY, status="working", status_reason=None))
        else:
            harness.rows.table.pop((READER, "anthropic"))
        return claude_key_check.KeyCheck("no_credit", 402)

    monkeypatch.setattr(claude_key_check, "check_key", check_while_the_reader_acts)

    response = harness.client.post(URL + "/check")

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "key_changed", "message": "The key changed while it was being checked. Check it again."
    }  # fmt: skip
    assert harness.row() == (replacement or None)


def test_the_mark_names_the_ciphertext_it_checked() -> None:
    sql, params = _sql(
        claude_key.mark_statement(
            READER, ciphertext=b"checked", status="working", reason=None, at=datetime.now(claude_key.UTC)
        )
    )
    assert sql.endswith(
        "WHERE user_credentials.user_id = %(user_id_1)s::UUID AND user_credentials.vendor = %(vendor_1)s "
        "AND user_credentials.encrypted_key = %(encrypted_key_1)s"
    )
    assert params["encrypted_key_1"] == b"checked" and params["vendor_1"] == "anthropic"


# --- The pre-check pins before it asks; a reader with no slots left costs no read and no decrypt (the delta review) --


def _fresh_kms_loggers(monkeypatch) -> None:
    monkeypatch.setattr(claude_keys, "_pinned", False)
    for name in claude_keys.KMS_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)
        logging.getLogger(name).propagate = True


def test_a_fresh_process_with_the_root_logger_at_debug_saves_and_checks_again(
    harness: Harness, monkeypatch, caplog
) -> None:
    _fresh_kms_loggers(monkeypatch)
    caplog.set_level(logging.DEBUG)

    assert harness.client.put(URL, json={"api_key": CANARY}).status_code == 200
    assert harness.client.post(URL + "/check").status_code == 200
    assert len(harness.wire.sent) == 2


def test_a_kms_logger_set_to_debug_after_the_pin_still_refuses_without_a_slot_or_a_request(
    harness: Harness, monkeypatch
) -> None:
    _fresh_kms_loggers(monkeypatch)
    assert harness.client.put(URL, json={"api_key": CANARY}).status_code == 200
    taken = len(claude_key.check_limit._seen[READER])
    logging.getLogger(claude_keys.TRANSPORT_LOGGER).setLevel(logging.DEBUG)

    for answer in (harness.client.put(URL, json={"api_key": OTHER_KEY}), harness.client.post(URL + "/check")):
        assert answer.status_code == 503 and answer.json()["detail"]["code"] == "store_unavailable"
    assert len(harness.wire.sent) == 1 and len(claude_key.check_limit._seen[READER]) == taken


def test_try_again_with_no_slots_left_is_429_before_the_row_is_read_or_opened(harness: Harness) -> None:
    harness.seed(READER)
    for _ in range(claude_key.CHECKS_PER_WINDOW):
        assert claude_key.check_limit.take(READER)
    harness.rows.calls.clear()
    kms_calls = len(harness.kms.calls)

    answer = harness.client.post(URL + "/check")

    assert answer.status_code == 429 and answer.json()["detail"]["code"] == "too_many_checks"
    assert harness.rows.calls == [] and len(harness.kms.calls) == kms_calls and harness.wire.sent == []


def test_full_reads_the_window_without_taking_a_slot() -> None:
    limit = claude_key.CheckLimit(limit=2, window=600.0)
    assert not limit.full(READER, now=0.0)
    limit.take(READER, now=0.0)
    limit.take(READER, now=1.0)
    assert limit.full(READER, now=2.0) and limit.full(READER, now=2.0)  # reading takes nothing
    assert not limit.full(READER, now=600.0)  # the first slot has left the window
    assert len(limit._seen[READER]) == 1
