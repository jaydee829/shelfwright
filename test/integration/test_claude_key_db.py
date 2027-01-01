"""The own-key endpoints on a real database (GH #192 slice 2, ADR-150), against the schema as migrated (f9a0b1c2d3e4).

The routes run through the real app with the real SQL (`api.claude_key.PostgresRows`); KMS is slice 1's strict fake and
Anthropic a scripted wire. What only Postgres can show: the save is one `INSERT ... ON CONFLICT` that keeps a reader's
settings on a replace, a second first save does not fail, settings and marks leave the saved date where it was (the
column's `onupdate` would move it), every timestamp round-trips with its zone, another reader's row and a `gemini` row
are never touched, and no usage row is written.

CI only (db_integration): never run on the build host.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from sqlalchemy import text

from agentic_librarian.api import claude_key
from agentic_librarian.core.claude_keys import ReaderKey
from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.session import DatabaseManager
from test.unit.claude_key_fakes import (
    CANARY,
    KEY_NAME,
    OTHER_KEY,
    Harness,
    api_error,
    seat_harness,
)

pytestmark = pytest.mark.db_integration


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    yield from seat_harness(monkeypatch)


URL = "/api/me/claude-key"
OTHER = UUID("66666666-7777-4888-9999-aaaaaaaaaaaa")
COLUMNS = ("encrypted_key", "kms_key_name", "key_hint", "enabled", "preset", "daily_cap", "status", "status_reason",
           "status_at", "created_at", "updated_at")  # fmt: skip


@pytest.fixture
def db(db_url, harness: Harness) -> Iterator[tuple[Harness, DatabaseManager]]:
    manager = DatabaseManager(db_url)
    with manager.engine.begin() as connection:
        connection.execute(
            text("INSERT INTO users (id, email, display_name, created_at) VALUES (:id, :email, 'Other', now())"),
            {"id": OTHER, "email": "other-reader@example.invalid"},
        )
    claude_key.set_rows(claude_key.PostgresRows(manager))
    harness.sign_in(DEFAULT_USER_ID)
    try:
        yield harness, manager
    finally:
        manager.engine.dispose()


def _row(manager: DatabaseManager, user_id: UUID = DEFAULT_USER_ID, vendor: str = "anthropic") -> dict | None:
    with manager.engine.connect() as connection:
        found = (
            connection.execute(
                text(f"SELECT {', '.join(COLUMNS)} FROM user_credentials WHERE user_id = :u AND vendor = :v"),
                {"u": user_id, "v": vendor},
            )
            .mappings()
            .one_or_none()
        )
    return (
        None if found is None else {name: (bytes(v) if isinstance(v, memoryview) else v) for name, v in found.items()}
    )


def _seed_gemini(manager: DatabaseManager) -> dict:
    with manager.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO user_credentials (user_id, vendor, encrypted_key, kms_key_name, created_at, updated_at)"
                " VALUES (:u, 'gemini', :c, :k, '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')"
            ),
            {"u": DEFAULT_USER_ID, "c": b"\x00gemini-ciphertext", "k": KEY_NAME},
        )
    return _row(manager, vendor="gemini")


def _opens(h: Harness, row: dict, user_id: UUID = DEFAULT_USER_ID) -> str:
    return h.store.open(
        ciphertext=row["encrypted_key"], kms_key_name=row["kms_key_name"], user_id=user_id, vendor="anthropic"
    ).reveal()


def test_save_replace_settings_try_again_and_remove_on_postgres(db) -> None:
    h, manager = db
    gemini = _seed_gemini(manager)

    assert h.client.put(URL, json={"api_key": CANARY}).status_code == 200
    first = _row(manager)
    assert _opens(h, first) == CANARY and CANARY.encode() not in first["encrypted_key"]
    assert (first["kms_key_name"], first["key_hint"]) == (KEY_NAME, CANARY[-4:])
    assert (first["enabled"], first["preset"], first["daily_cap"]) == (True, "balanced", 30)
    assert (first["status"], first["status_reason"]) == ("working", None)
    assert first["created_at"] == first["updated_at"] == first["status_at"]
    assert first["updated_at"].tzinfo is not None

    assert h.client.patch(URL, json={"enabled": False, "preset": "economy", "daily_cap": 200}).status_code == 200
    changed = _row(manager)
    assert (changed["enabled"], changed["preset"], changed["daily_cap"]) == (False, "economy", 200)
    assert {k: changed[k] for k in COLUMNS if k not in ("enabled", "preset", "daily_cap")} == {
        k: first[k] for k in COLUMNS if k not in ("enabled", "preset", "daily_cap")
    }  # the key, its state and the saved date (onupdate held back) did not move

    h.wire.script.append(api_error(402, "billing_error"))
    assert h.client.post(URL + "/check").status_code == 200
    marked = _row(manager)
    assert (marked["status"], marked["status_reason"]) == ("not_working", "no_credit")
    assert marked["status_at"] > first["status_at"] and marked["updated_at"] == first["updated_at"]
    assert marked["enabled"] is False  # the switch is the reader's

    assert h.client.put(URL, json={"api_key": OTHER_KEY}).status_code == 200
    replaced = _row(manager)
    assert _opens(h, replaced) == OTHER_KEY and replaced["key_hint"] == OTHER_KEY[-4:]
    assert (replaced["enabled"], replaced["preset"], replaced["daily_cap"]) == (False, "economy", 200)
    assert (replaced["status"], replaced["status_reason"]) == ("working", None)
    assert replaced["created_at"] == first["created_at"] and replaced["updated_at"] > first["updated_at"]

    assert h.client.delete(URL).json() == {"saved": False}
    assert h.client.delete(URL).json() == {"saved": False}
    assert _row(manager) is None
    assert _row(manager, vendor="gemini") == gemini
    with manager.engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM usage")).scalar_one() == 0


def test_a_second_first_save_updates_instead_of_failing(db) -> None:
    """Two first saves racing: the second INSERT meets the primary key and updates (ON CONFLICT), it does not fail."""
    h, manager = db
    at = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    rows = claude_key.PostgresRows(manager)
    for key in (CANARY, OTHER_KEY):
        sealed = h.store.seal(ReaderKey(key), user_id=DEFAULT_USER_ID, vendor="anthropic")
        rows.save(DEFAULT_USER_ID, ciphertext=sealed.ciphertext, kms_key_name=sealed.kms_key_name, hint=key[-4:],
                  status="working", reason=None, at=at)  # fmt: skip

    assert _opens(h, _row(manager)) == OTHER_KEY
    with manager.engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM user_credentials")).scalar_one() == 1


def test_another_readers_row_is_never_touched(db) -> None:
    h, manager = db
    h.sign_in(OTHER)
    assert h.client.put(URL, json={"api_key": OTHER_KEY}).status_code == 200
    theirs = _row(manager, OTHER)
    h.sign_in(DEFAULT_USER_ID)

    assert h.client.get(URL).json()["saved"] is False
    assert h.client.patch(URL, json={"daily_cap": 5}).status_code == 404
    assert h.client.post(URL + "/check").status_code == 404
    assert h.client.delete(URL).status_code == 200
    assert h.client.put(URL, json={"api_key": CANARY}).status_code == 200

    assert _row(manager, OTHER) == theirs
    assert _opens(h, _row(manager)) == CANARY


def test_status_reads_a_row_written_before_any_setting_was_set(db) -> None:
    """A row with only the slice-1 columns (all settings NULL) reads with the defaults."""
    h, manager = db
    sealed = h.store.seal(ReaderKey(CANARY), user_id=DEFAULT_USER_ID, vendor="anthropic")
    with manager.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO user_credentials (user_id, vendor, encrypted_key, kms_key_name, created_at, updated_at)"
                " VALUES (:u, 'anthropic', :c, :k, now(), now())"
            ),
            {"u": DEFAULT_USER_ID, "c": sealed.ciphertext, "k": sealed.kms_key_name},
        )

    status = h.client.get(URL).json()

    assert (status["saved"], status["enabled"], status["preset"], status["daily_cap"], status["status"]) == (
        True, False, "balanced", 30, "working"
    )  # fmt: skip
    assert status["hint"] is None


def test_a_mark_for_a_ciphertext_the_row_no_longer_holds_changes_nothing(db) -> None:
    """Try again's result applies only to the key it checked: on Postgres a mark naming the old ciphertext matches no
    row after a replace, and the replacement keeps its own state."""
    h, manager = db
    assert h.client.put(URL, json={"api_key": CANARY}).status_code == 200
    old = _row(manager)["encrypted_key"]
    assert h.client.put(URL, json={"api_key": OTHER_KEY}).status_code == 200
    replaced = _row(manager)

    rows = claude_key.PostgresRows(manager)
    late = datetime(2027, 1, 1, tzinfo=UTC)
    assert rows.mark(DEFAULT_USER_ID, ciphertext=old, status="not_working", reason="no_credit", at=late) is False
    assert _row(manager) == replaced
    assert rows.mark(DEFAULT_USER_ID, ciphertext=replaced["encrypted_key"], status="not_working", reason="no_credit",
                     at=late) is True  # fmt: skip
    assert (_row(manager)["status"], _row(manager)["status_reason"]) == ("not_working", "no_credit")
