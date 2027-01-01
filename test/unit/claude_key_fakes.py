"""Fakes for the own-key endpoints' tests (GH #192 slice 2): an in-memory `user_credentials`, and a harness that seats
it, a strict fake KMS, a scripted Anthropic wire and a signed-in reader into the real app.

`FakeRows` mirrors what the SQL statements of `api/claude_key.py` do (their text is pinned by the compile tests and
executed by the db_integration tests): a save inserts with the first-save defaults or overwrites the key's columns
only; settings and marks never move the saved date; every operation is by (reader, `anthropic`).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import httpx2
import pytest
from fastapi.testclient import TestClient

from agentic_librarian.agents import claude_key_check
from agentic_librarian.api import claude_key
from agentic_librarian.api.auth import AuthenticatedUser, get_current_user
from agentic_librarian.api.main import app
from agentic_librarian.core import claude_keys
from agentic_librarian.core.claude_keys import KeyStore
from test.unit.fake_kms import FakeKms

KEY_NAME = "projects/test-project/locations/us-central1/keyRings/librarian/cryptoKeys/reader-keys"
# Made-up keys: never real ones. The leak tests search for the marks everywhere.
CANARY = "sk-ant-api03-CANARY-endpoint-made-up-not-a-key-4f2a"
CANARY_MARK = "CANARY-endpoint-made-up"
OTHER_KEY = "sk-ant-api03-SECOND-made-up-not-a-key-9b1c"
READER = UUID("11111111-2222-4333-8444-555555555555")
OTHER_READER = UUID("66666666-7777-4888-9999-aaaaaaaaaaaa")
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
FIELDS = ("encrypted_key", "kms_key_name", "key_hint", "enabled", "preset", "daily_cap", "status", "status_reason",
          "status_at", "created_at", "updated_at")  # fmt: skip


class FakeRows:
    """`user_credentials` in memory, keyed by (reader, vendor); records every call."""

    def __init__(self) -> None:
        self.table: dict[tuple[UUID, str], dict[str, Any]] = {}
        self.calls: list[tuple[str, UUID]] = []
        self.fail: Exception | None = None

    def _touch(self, name: str, user_id: UUID) -> None:
        self.calls.append((name, user_id))
        if self.fail is not None:
            raise self.fail

    def read(self, user_id: UUID, *, record: bool = True) -> claude_key.KeyRow | None:
        if record:
            self._touch("read", user_id)
        row = self.table.get((user_id, claude_key.VENDOR))
        if row is None:
            return None
        return claude_key.KeyRow(
            row["key_hint"], row["updated_at"], row["enabled"], row["preset"], row["daily_cap"], row["status"],
            row["status_reason"], row["status_at"],
        )  # fmt: skip

    def sealed(self, user_id: UUID) -> tuple[bytes, str] | None:
        self._touch("sealed", user_id)
        row = self.table.get((user_id, claude_key.VENDOR))
        return None if row is None else (row["encrypted_key"], row["kms_key_name"])

    def save(self, user_id: UUID, *, ciphertext: bytes, kms_key_name: str, hint: str, status: str,
             reason: str | None, at: datetime) -> claude_key.KeyRow:  # fmt: skip
        self._touch("save", user_id)
        key_columns = {
            "encrypted_key": ciphertext, "kms_key_name": kms_key_name, "key_hint": hint, "status": status,
            "status_reason": reason, "status_at": at, "updated_at": at,
        }  # fmt: skip
        row = self.table.get((user_id, claude_key.VENDOR))
        if row is None:
            self.table[(user_id, claude_key.VENDOR)] = {
                **key_columns, "created_at": at, "enabled": True, "preset": claude_key.DEFAULT_PRESET,
                "daily_cap": claude_key.DEFAULT_CAP,
            }  # fmt: skip
        else:
            row.update(key_columns)
        return self.read(user_id, record=False)

    def settings(self, user_id: UUID, values: dict[str, Any]) -> bool:
        self._touch("settings", user_id)
        assert set(values) <= {"enabled", "preset", "daily_cap"} and values
        row = self.table.get((user_id, claude_key.VENDOR))
        if row is None:
            return False
        row.update(values)
        return True

    def mark(self, user_id: UUID, *, ciphertext: bytes, status: str, reason: str | None, at: datetime) -> bool:
        self._touch("mark", user_id)
        row = self.table.get((user_id, claude_key.VENDOR))
        if row is None or row["encrypted_key"] != ciphertext:
            return False
        row.update(status=status, status_reason=reason, status_at=at)
        return True

    def delete(self, user_id: UUID) -> bool:
        self._touch("delete", user_id)
        return self.table.pop((user_id, claude_key.VENDOR), None) is not None


class Wire:
    """Anthropic at the HTTP wire: answers model listings from a script (200 by default)."""

    def __init__(self) -> None:
        self.script: list[httpx2.Response | Exception] = []
        self.sent: list[httpx2.Request] = []

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.sent.append(request)
        answer = self.script.pop(0) if self.script else httpx2.Response(200, json=MODELS_PAGE)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def client(self) -> httpx2.Client:
        return httpx2.Client(transport=httpx2.MockTransport(self.handle), trust_env=False)


def api_error(status: int, kind: str, message: str = "upstream text") -> httpx2.Response:
    return httpx2.Response(status, json={"type": "error", "error": {"type": kind, "message": message}})


@dataclass
class Harness:
    client: TestClient
    rows: FakeRows
    kms: FakeKms
    wire: Wire
    store: KeyStore
    signed_in: list[UUID] = field(default_factory=lambda: [READER])

    def sign_in(self, user_id: UUID | None) -> None:
        if user_id is None:
            app.dependency_overrides.pop(get_current_user, None)
        else:
            app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(id=user_id, email="r@example.com")

    def row(self, user_id: UUID = READER, vendor: str = claude_key.VENDOR) -> dict[str, Any] | None:
        return self.rows.table.get((user_id, vendor))

    def seed(self, user_id: UUID, key: str = OTHER_KEY, **settings: Any) -> dict[str, Any]:
        """A saved key for a reader, sealed for them as the endpoint would seal it."""
        sealed = self.store.seal(claude_keys.ReaderKey(key), user_id=user_id, vendor=claude_key.VENDOR)
        at = datetime(2026, 12, 30, 9, 0, tzinfo=claude_key.UTC)
        row = {
            "encrypted_key": sealed.ciphertext, "kms_key_name": sealed.kms_key_name, "key_hint": key[-4:],
            "enabled": True, "preset": "balanced", "daily_cap": 30, "status": "working", "status_reason": None,
            "status_at": at, "created_at": at, "updated_at": at, **settings,
        }  # fmt: skip
        self.rows.table[(user_id, claude_key.VENDOR)] = row
        return dict(row)


def seat_harness(monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    """The body of each test file's `harness` fixture: `yield from seat_harness(monkeypatch)`."""
    monkeypatch.setenv(claude_key.GATE_SETTING, "enabled")
    for name in ("ANTHROPIC_LOG", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS",
                 "GOOGLE_SDK_PYTHON_LOGGING_SCOPE", "GRPC_TRACE"):  # fmt: skip
        monkeypatch.delenv(name, raising=False)
    rows, kms, wire = FakeRows(), FakeKms(), Wire()
    store = KeyStore(KEY_NAME, client_factory=lambda: kms)
    original_rows = claude_key.rows
    claude_key.set_rows(rows)
    claude_keys.set_default_store(store)
    monkeypatch.setattr(claude_key_check, "http_client_factory", wire.client)
    monkeypatch.setattr(claude_key, "check_limit", claude_key.CheckLimit())
    monkeypatch.setattr(claude_keys, "_pinned", False)  # each test starts from a process that has not pinned yet
    made = Harness(client=TestClient(app), rows=rows, kms=kms, wire=wire, store=store)
    made.sign_in(READER)
    yield made
    app.dependency_overrides.pop(get_current_user, None)
    claude_keys.set_default_store(None)
    claude_key.set_rows(original_rows)
