"""A web turn on a reader's own Claude key, through `POST /api/chat` (GH #192 slice 3, ADR-151).

The real endpoint, routing, `chat.turn`, `chat.stream` and the registry's backends: Gemini's on scripted models, Claude's
(`ClaudeWebChatBackend`) on the fake Claude API at the HTTP wire; the reader's row in slice 2's in-memory table
(`FakeRows`, the same `rows` the endpoints use) and the key sealed by slice 1's strict fake KMS under a real `KeyStore`.
No request leaves the process; every key is made up. The app's own key is set in every test and must never pay for a
reader's turn.

What is measured, for each path: the frames, what was opened, which key the wire saw, how many KMS calls were made, what
was stored (the reader message's `key_source`, who answered), the usage rows (`key_source`, `turn_id`), the mark, the
place held under the cap, the free limit's check and the `chat_route` line, and what must NOT happen.
"""

# ruff: noqa: F811 - fixtures imported from the slice-1 tests are taken as test arguments, which ruff reads as
# redefinitions.
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4

import httpx2
import pytest

from agentic_librarian.agents import claude_chat
from agentic_librarian.api import claude_key
from agentic_librarian.chat import routing
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, ChatBackendError, Route, TurnRequest
from agentic_librarian.chat.transcript import AnsweredBy
from agentic_librarian.core import budgets, claude_keys, claude_models, search_log
from agentic_librarian.core.claude_keys import KeyStore, ReaderKey
from agentic_librarian.core.user_context import as_user
from test.unit import claude_wire as cw
from test.unit.adk_scripted import row_tuples
from test.unit.chat_conformance import CONVERSATION, REPLY, USER, Reply
from test.unit.claude_key_fakes import KEY_NAME, FakeRows
from test.unit.fake_kms import FakeKms, FakeKmsError
from test.unit.test_api_chat_claude_fallback import FAILURES, Wire, _walk_error, frames_of
from test.unit.test_api_chat_claude_route import (
    KEY as APP_KEY,
)
from test.unit.test_api_chat_claude_route import (
    PRODUCTION_MODELS,
    claude_ready,  # noqa: F401 - a fixture, used by pytestmark
    client,  # noqa: F401 - a fixture
    mesh,  # noqa: F401 - a fixture
    opened,  # noqa: F401 - a fixture
)
from test.unit.test_claude_offline_proof import _patch_adk_tracer, _span_text
from test.unit.test_gemini_wire_requests import wire_env  # noqa: F401 - a fixture, used by pytestmark

pytestmark = pytest.mark.usefixtures("wire_env", "claude_ready")

SRC = Path(__file__).resolve().parents[2] / "src"
CANARY = "sk-ant-api03-CANARY-own-key-turn-made-up-not-a-key-8d1e"
CANARY_MARK = "CANARY-own-key-turn"
NEW_KEY = "sk-ant-api03-REPLACED-own-key-made-up-not-a-key-3c0a"
OTHER = UUID("66666666-7777-4888-9999-aaaaaaaaaaaa")
FAILED = "The Librarian hit a problem. Please try again."
OFFER = "standard_model"
MESSAGE = "Something gentle, please?"
BALANCED = tuple((role, claude_models.PRESETS["balanced"][role]) for role in claude_models.ROLES)
READER_ROUTE = Route("claude", "reader", models=BALANCED)
KEY_KINDS = ("key_invalid", "key_no_permission", "no_credit", "spend_limit")


@dataclass
class Own:
    rows: FakeRows
    kms: FakeKms
    store: KeyStore
    wire: Wire
    budget_calls: list[tuple[UUID, dict]] = field(default_factory=list)
    done_before: set[UUID] = field(default_factory=set)
    # The usage table's placeholders (`budgets.hold_own_key_turn`, `drop_own_key_turn_hold`), by turn id.
    placeholders: set[UUID] = field(default_factory=set)
    holds: list[tuple[UUID, int]] = field(default_factory=list)
    drops: list[UUID] = field(default_factory=list)
    real_rows: list = field(default_factory=list)

    def turns(self) -> set[UUID]:
        """Today's own-key turns as the count reads them: today's placeholders (earlier turns' included)."""
        return self.done_before | self.placeholders

    def seed(self, user_id: UUID = USER, key: str = CANARY, **settings: object) -> bytes:
        sealed = self.store.seal(ReaderKey(key), user_id=user_id, vendor=claude_key.VENDOR)
        self.rows.table[(user_id, claude_key.VENDOR)] = {
            "encrypted_key": sealed.ciphertext, "kms_key_name": sealed.kms_key_name, "key_hint": key[-4:],
            "enabled": True, "preset": "balanced", "daily_cap": 30, "status": "working", "status_reason": None,
            "status_at": None, "created_at": None, "updated_at": None, **settings,
        }  # fmt: skip
        self.kms.calls.clear()
        self.rows.calls.clear()
        return sealed.ciphertext

    def row(self, user_id: UUID = USER) -> dict | None:
        return self.rows.table.get((user_id, claude_key.VENDOR))

    def kms_calls(self) -> list[str]:
        return [name for name, _request in self.kms.calls]


@pytest.fixture
def own(client, mesh, monkeypatch: pytest.MonkeyPatch) -> Iterator[Own]:
    """The feature on, the app's key set (it must never pay for a reader's turn), the reader not on the allow-list."""
    wire = Wire()
    wire.seat(monkeypatch)
    for name, value in PRODUCTION_MODELS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(routing.KEY_SETTING, APP_KEY)
    monkeypatch.setenv(routing.OWN_KEYS_SETTING, "enabled")
    for name in (claude_keys.LOGGING_SCOPE_SETTING, claude_keys.GRPC_TRACE_SETTING):
        monkeypatch.delenv(name, raising=False)
    rows, kms = FakeRows(), FakeKms()
    store = KeyStore(KEY_NAME, client_factory=lambda: kms)
    made = Own(rows=rows, kms=kms, store=store, wire=wire)
    monkeypatch.setattr(claude_key, "rows", rows)
    claude_keys.set_default_store(store)

    def allowed(user_id: UUID, **count: bool) -> tuple[bool, str]:
        made.budget_calls.append((user_id, count))
        return True, ""

    monkeypatch.setattr(budgets, "chat_turn_allowed", allowed)
    made.real_rows = mesh.rows

    def hold(user_id: UUID, turn_id: UUID, limit: int) -> bool:
        made.holds.append((turn_id, limit))
        if len(made.turns()) >= limit:
            return False
        made.placeholders.add(turn_id)
        return True

    def drop(user_id: UUID, turn_id: UUID) -> None:
        made.drops.append(turn_id)
        made.placeholders.discard(turn_id)

    monkeypatch.setattr(budgets, "hold_own_key_turn", hold)
    monkeypatch.setattr(budgets, "drop_own_key_turn_hold", drop)
    yield made
    claude_keys.set_default_store(None)


def _post(client, body: dict | None = None) -> str:
    answer = client.post("/api/chat", json=body or {"message": MESSAGE})
    assert answer.status_code == 200, answer.text
    return answer.text


def route_lines(capsys) -> list[dict]:
    out = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    return [line for line in out if line.get("message") == search_log.CHAT_ROUTE]


def _reply_script(own: Own) -> None:
    own.wire.claude.scripts["Librarian"] = [
        cw.message(cw.tool_use_block("toolu_1", "recall_pitches", {"description": "orchard"}), usage=cw.usage(10, 1)),
        cw.message(cw.text_block(REPLY), usage=cw.usage(12, 2)),
    ]


def _keys_on_the_wire(own: Own) -> set[str]:
    seen = set()
    for sent in own.wire.claude.sent:
        header = sent.headers.get("authorization", "") + sent.headers.get("x-api-key", "")
        seen |= {name for name, key in (("reader", CANARY), ("app", APP_KEY), ("new", NEW_KEY)) if key in header}
    return seen


def _error(kind: str, *, offer: bool) -> tuple[str, dict]:
    return ("error", {"detail": FAILED, "kind": kind, **({"offer": OFFER} if offer else {}), "key_source": "reader"})


# --- 1. A turn on the reader's key ----------------------------------------------------------------------------------


def test_a_turn_runs_on_the_readers_key_and_writes_who_paid_everywhere(client, mesh, opened, own: Own, capsys) -> None:
    own.seed()
    _reply_script(own)
    capsys.readouterr()

    frames = frames_of(_post(client))

    turn_id = opened.plans[-1].turn_id
    answered = AnsweredBy("anthropic", claude_models.PRESETS["balanced"]["librarian"], "reader")
    assert [f for f in frames if f[0] != "activity"][1:] == [
        ("text", {"text": REPLY}),
        ("answered_by", answered.as_dict()),
        ("done", {}),
    ]
    assert opened.routes == [READER_ROUTE]
    assert _keys_on_the_wire(own) == {"reader"} and len(own.wire.claude.sent) == 2  # never the app's key
    assert own.kms_calls() == ["decrypt"]  # opened once, for this turn
    assert own.rows.calls == [("read", USER), ("sealed", USER)]  # no mark, no other write
    assert own.row()["status"] == "working"
    assert [(role, content, t) for _c, role, content, t in mesh.stored] == [
        ("user", MESSAGE, None),
        ("assistant", REPLY, turn_id),
    ]
    assert mesh.stored.key_source == ["reader"] and mesh.stored.answered_by == [answered]
    assert {(r.vendor, r.key_source, r.__dict__.get("turn_id")) for r in mesh.rows} == {
        ("anthropic", "reader", turn_id)
    }
    assert len(mesh.rows) == 2 and mesh.received() == []  # no Gemini model was asked
    assert own.budget_calls == []  # an own-key turn never meets the free limit
    assert own.holds == [(turn_id, 30)] and own.drops == []  # its place kept: a request was sent
    assert own.turns() == {turn_id}  # one turn, by its placeholder and its two rows alike
    assert route_lines(capsys) == [
        {"severity": "INFO", "message": "chat_route", "provider": "anthropic", "why": "own_key", "outcome": "answered"}
    ]


def test_the_key_is_opened_though_the_root_logger_is_at_debug_and_the_kms_loggers_were_never_pinned(
    client, mesh, opened, own: Own, caplog
) -> None:
    """Slice 2's review: a logging check asked before the pin refuses forever at DEBUG. The store pins, then asks."""
    own.seed()
    for name in claude_keys.KMS_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)
        logging.getLogger(name).propagate = True
    fresh_kms = own.kms
    own.store = KeyStore(KEY_NAME, client_factory=lambda: fresh_kms)  # its client is not built yet
    claude_keys.set_default_store(own.store)
    caplog.set_level(logging.DEBUG)
    _reply_script(own)

    frames = frames_of(_post(client))

    assert frames[-1] == ("done", {}) and own.kms_calls() == ["decrypt"]
    assert all(logging.getLogger(name).level == logging.WARNING for name in claude_keys.KMS_LOGGERS)


# --- 2. Failures on the reader's key ----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(FAILURES))
def test_a_failure_before_any_tool_stops_and_asks_and_only_a_finding_about_the_key_marks_it(
    client, mesh, opened, own: Own, capsys, name: str
) -> None:
    failure, kind = FAILURES[name]
    ciphertext = own.seed()
    own.wire.claude.scripts["Librarian"] = list(failure)
    mesh.script("Librarian", [Reply(REPLY, 12, 2)])  # there to be taken, were Gemini opened
    capsys.readouterr()

    frames = frames_of(_post(client))

    assert frames[-1] == _error(kind, offer=True)
    assert [e for e, _ in frames].count("error") == 1 and "done" not in [e for e, _ in frames]
    assert opened.routes == [READER_ROUTE] and mesh.received() == [] and mesh.stored == []
    assert _keys_on_the_wire(own) == {"reader"} and own.kms_calls() == ["decrypt"]
    row = own.row()
    if kind in KEY_KINDS:
        assert (row["status"], row["status_reason"]) == ("not_working", kind) and row["status_at"] is not None
        assert own.rows.calls == [("read", USER), ("sealed", USER), ("mark", USER)]
    else:
        assert (row["status"], row["status_reason"]) == ("working", None)  # a transient failure never marks
        assert own.rows.calls == [("read", USER), ("sealed", USER)]
    assert row["encrypted_key"] == ciphertext and row["enabled"] is True  # the key and the switch are the reader's
    assert own.budget_calls == [] and own.drops == []
    assert own.turns() == {opened.plans[-1].turn_id}  # a request was sent: the stopped turn counts once
    assert route_lines(capsys) == [
        {"severity": "WARNING", "message": "chat_route", "provider": "anthropic", "why": "own_key",
         "outcome": "stopped", "kind": kind, "offered": True}
    ]  # fmt: skip


@pytest.mark.parametrize("name", list(FAILURES))
def test_a_failure_after_a_tool_ran_stops_without_an_offer_and_marks_only_for_the_key(
    client, mesh, opened, own: Own, name: str
) -> None:
    failure, kind = FAILURES[name]
    own.seed()
    own.wire.claude.scripts["Librarian"] = [
        cw.message(cw.tool_use_block("toolu_1", "recall_pitches", {"description": "orchard"}), usage=cw.usage(10, 1)),
        *failure,
    ]

    frames = frames_of(_post(client))

    assert frames[-1] == _error(kind, offer=False)
    assert mesh.stored == [] and len(mesh.tool_seen["recall_pitches"]) == 1  # the tool ran once, never again
    assert own.row()["status"] == ("not_working" if kind in KEY_KINDS else "working")
    # The one billed call names the turn, so the stopped turn counts against the cap.
    assert [r.__dict__.get("turn_id") for r in mesh.rows] == [opened.plans[-1].turn_id]


# --- 3. Stops at routing: nothing opened, no KMS call, no Anthropic call --------------------------------------------


@pytest.mark.parametrize("kind", KEY_KINDS)
def test_a_marked_key_stops_at_routing_with_its_kind_without_opening_the_key(
    client, mesh, opened, own: Own, capsys, kind: str
) -> None:
    own.seed(status="not_working", status_reason=kind)
    _reply_script(own)
    capsys.readouterr()

    frames = frames_of(_post(client))

    assert frames[-1] == _error(kind, offer=True)
    assert own.kms_calls() == [] and own.wire.claude.sent == [] and opened.routes == []
    assert mesh.stored == [] and mesh.rows == [] and mesh.received() == []
    assert own.rows.calls == [("read", USER)] and own.budget_calls == [] and own.holds == []
    assert route_lines(capsys) == [
        {"severity": "WARNING", "message": "chat_route", "provider": "none", "why": "own_key:key_marked",
         "outcome": "stopped", "kind": kind, "offered": True}
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("cap", "done"), [(2, 2), (1, 1), (200, 200), (None, 30)], ids=["cap", "one", "bound", "default"]
)
def test_at_the_cap_or_the_bound_the_turn_stops_as_daily_cap_without_opening_the_key(
    client, mesh, opened, own: Own, capsys, cap, done: int
) -> None:
    own.seed(daily_cap=cap)
    own.done_before = {uuid4() for _ in range(done)}
    _reply_script(own)
    capsys.readouterr()

    frames = frames_of(_post(client))

    assert frames[-1] == _error("daily_cap", offer=True)
    assert own.kms_calls() == [] and own.wire.claude.sent == [] and opened.routes == []
    assert mesh.stored == [] and mesh.rows == [] and own.budget_calls == []
    assert len(own.holds) == 1 and own.placeholders == set()  # asked once, nothing written
    assert route_lines(capsys)[0]["why"] == "own_key:daily_cap"


@pytest.mark.parametrize(
    "settings", [{"status": "not_working", "status_reason": "no_credit"}, {"daily_cap": 1}], ids=["marked", "cap"]
)
def test_answer_with_the_standard_model_after_an_own_key_stop_is_a_free_limit_turn_on_gemini(
    client, mesh, opened, own: Own, capsys, settings: dict
) -> None:
    own.seed(**settings)
    own.done_before = {uuid4()}
    reason = settings.get("status_reason", "daily_cap")
    mesh.script("Librarian", [Reply(REPLY, 12, 2)])
    capsys.readouterr()

    frames = frames_of(_post(client, {"message": MESSAGE, "standard_model": True, "standard_model_reason": reason}))

    expected = AnsweredBy("gemini", claude_chat.services.model_for("librarian"), "app", reason)
    assert [f for f in frames if f[0] != "activity"][1:] == [
        ("text", {"text": REPLY}),
        ("answered_by", expected.as_dict()),
        ("done", {}),
    ]
    assert opened.routes == [GEMINI_APP_ROUTE] and own.wire.claude.sent == [] and own.kms_calls() == []
    assert own.budget_calls == [(USER, {"leave_out_own_key_turns": True})]  # counts against the free limit
    assert mesh.stored.key_source == ["not passed"] and {(r.vendor, r.key_source) for r in mesh.rows} == {
        ("gemini", "app")
    }
    assert own.row()["status"] == settings.get("status", "working")  # nothing about the key changed
    assert route_lines(capsys)[0]["why"] == "chosen_standard"


def test_a_reader_whose_key_is_switched_off_is_answered_as_today_and_the_switch_takes_effect_next_message(
    client, mesh, opened, own: Own
) -> None:
    own.seed()
    _reply_script(own)
    assert frames_of(_post(client))[-1] == ("done", {})
    own.row()["enabled"] = False
    mesh.script("Librarian", [Reply(REPLY, 12, 2)])

    frames = frames_of(_post(client))

    assert frames[-1] == ("done", {}) and opened.routes == [READER_ROUTE, GEMINI_APP_ROUTE]
    assert own.kms_calls() == ["decrypt"]  # the first turn's only
    assert own.budget_calls == [(USER, {"leave_out_own_key_turns": True})]


# --- 4. A key that cannot be opened: stop and ask, the key left as it is ---------------------------------------------


def _unopenable(own: Own, monkeypatch, how: str) -> None:
    if how == "logging_scope":
        monkeypatch.setenv(claude_keys.LOGGING_SCOPE_SETTING, "google")
    elif how == "grpc_trace":
        monkeypatch.setenv(claude_keys.GRPC_TRACE_SETTING, "secure_endpoint")
    elif how == "not_configured":
        claude_keys.set_default_store(None)
        monkeypatch.delenv(claude_keys.KEY_NAME_SETTING, raising=False)
    elif how == "kms_down":
        own.kms.fail_with = FakeKmsError(f"unavailable while decrypting {CANARY}")
    elif how == "binding":
        # Another reader's ciphertext copied onto this reader's row: KMS refuses the binding.
        other = own.store.seal(ReaderKey(NEW_KEY), user_id=OTHER, vendor=claude_key.VENDOR)
        own.row()["encrypted_key"] = other.ciphertext
    elif how == "key_name":
        own.row()["kms_key_name"] = KEY_NAME.replace("reader-keys", "another-key")
    elif how == "integrity":
        own.kms.tamper = "plaintext_crc32c"
    elif how == "row_gone":
        monkeypatch.setattr(own.rows, "sealed", lambda user_id: None)  # removed between routing and opening
    elif how == "row_read_fails":

        def broken(user_id):
            raise RuntimeError("database down")

        monkeypatch.setattr(own.rows, "sealed", broken)


UNOPENABLE = ["logging_scope", "grpc_trace", "not_configured", "kms_down", "binding", "key_name", "integrity",
              "row_gone", "row_read_fails"]  # fmt: skip


@pytest.mark.parametrize("how", UNOPENABLE)
def test_a_key_that_cannot_be_opened_stops_as_unavailable_and_is_never_marked_nor_replaced_by_the_apps(
    client, mesh, opened, own: Own, monkeypatch, capsys, how: str
) -> None:
    ciphertext = own.seed()
    _unopenable(own, monkeypatch, how)
    _reply_script(own)
    mesh.script("Librarian", [Reply(REPLY, 12, 2)])
    capsys.readouterr()

    frames = frames_of(_post(client))

    assert frames[-1] == _error("unavailable", offer=True)
    assert own.wire.claude.sent == [] and mesh.received() == [] and mesh.stored == [] and mesh.rows == []
    assert opened.routes == [READER_ROUTE]
    row = own.row()
    assert (row["status"], row["status_reason"]) == ("working", None)  # our side failed, not the key
    assert ("mark", USER) not in own.rows.calls
    if how not in ("binding",):
        assert row["encrypted_key"] == ciphertext
    if how in ("logging_scope", "grpc_trace", "not_configured", "key_name", "row_gone", "row_read_fails"):
        assert own.kms_calls() == []  # refused before any KMS call
    turn_id = opened.plans[-1].turn_id
    assert own.drops == [turn_id] and own.turns() == set()  # no request was sent: the turn does not count
    line = route_lines(capsys)[0]
    assert (line["why"], line["kind"], line["offered"]) == ("own_key", "unavailable", True)


# --- 5. Replaced or removed while the turn runs ---------------------------------------------------------------------


class ChangingWire(Wire):
    """Runs `change` once, after the Librarian's first request was answered and before its second is sent."""

    def __init__(self, change) -> None:
        super().__init__()
        self.change = change

    async def handle_async(self, request: httpx2.Request) -> httpx2.Response:
        if len(self.claude.sent) == 1 and self.change is not None:
            self.change()
            self.change = None
        return await super().handle_async(request)


def test_a_key_replaced_during_the_turn_keeps_its_own_state_when_the_old_one_is_refused(
    client, mesh, opened, own: Own, monkeypatch
) -> None:
    own.seed()
    wire = ChangingWire(lambda: own.seed(key=NEW_KEY))
    wire.seat(monkeypatch)
    own.wire = wire
    own.wire.claude.scripts["Librarian"] = [
        cw.message(cw.tool_use_block("toolu_1", "recall_pitches", {"description": "orchard"}), usage=cw.usage(10, 1)),
        cw.error(401, "authentication_error", "invalid x-api-key"),
    ]

    frames = frames_of(_post(client))

    assert frames[-1] == _error("key_invalid", offer=False)
    assert _keys_on_the_wire(own) == {"reader"}  # the turn finished with the key it held
    row = own.row()
    assert row["key_hint"] == NEW_KEY[-4:] and (row["status"], row["status_reason"]) == ("working", None)
    assert ("mark", USER) in own.rows.calls  # asked, and matched nothing: the new key is not the one refused


def test_a_key_removed_during_the_turn_lets_the_turn_finish_with_the_key_it_holds(
    client, mesh, opened, own: Own, monkeypatch
) -> None:
    own.seed()
    wire = ChangingWire(lambda: own.rows.table.clear())
    wire.seat(monkeypatch)
    own.wire = wire
    _reply_script(own)

    frames = frames_of(_post(client))

    assert frames[-1] == ("done", {}) and _keys_on_the_wire(own) == {"reader"} and own.row() is None


# --- 6. The backend's reader branch, directly ---------------------------------------------------------------------


def _request(user_id: UUID = USER, route: Route = READER_ROUTE) -> TurnRequest:
    return TurnRequest(user_id=str(user_id), session_id=CONVERSATION.hex, history=[], on_event=None, route=route)


def test_opening_the_key_comes_off_the_turns_time_limit(own: Own, monkeypatch) -> None:
    def slow(user_id: UUID):
        time.sleep(0.3)
        return ReaderKey(CANARY), b"sealed"

    monkeypatch.setattr(claude_chat, "_open_key_now", slow)

    async def open_it():
        with as_user(USER):
            return await claude_chat.ClaudeWebChatBackend().open(_request())

    conversation = asyncio.run(open_it())

    seconds = conversation._limits.turn_seconds
    assert claude_chat.WEB_TURN_SECONDS - 1.0 < seconds <= claude_chat.WEB_TURN_SECONDS - 0.25  # clock resolution
    assert conversation._limits.max_llm_calls == claude_chat.WEB_MAX_LLM_CALLS
    assert CANARY not in repr(conversation) and conversation._api_key is None


def test_a_key_that_takes_too_long_to_open_is_unavailable(own: Own, monkeypatch) -> None:
    monkeypatch.setattr(claude_chat, "OPEN_KEY_SECONDS", 0.05)
    monkeypatch.setattr(claude_chat, "_open_key_now", lambda user_id: time.sleep(0.5) or (ReaderKey(CANARY), b"c"))

    async def open_it():
        with as_user(USER):
            return await claude_chat.ClaudeWebChatBackend().open(_request())

    with pytest.raises(ChatBackendError) as raised:
        asyncio.run(open_it())
    assert raised.value.kind == "unavailable" and raised.value.__cause__ is None and raised.value.__context__ is None


def test_a_key_is_never_opened_for_anyone_but_the_turns_signed_in_reader(own: Own, monkeypatch) -> None:
    own.seed(OTHER)
    opened_for: list[UUID] = []
    monkeypatch.setattr(claude_chat, "_open_key_now", lambda user_id: opened_for.append(user_id))

    async def open_it():
        with as_user(USER):  # the session's reader; the request names another
            return await claude_chat.ClaudeWebChatBackend().open(_request(OTHER))

    with pytest.raises(ChatBackendError, match="could not be opened"):
        asyncio.run(open_it())
    assert opened_for == [] and own.kms_calls() == []


@pytest.mark.parametrize(
    "route",
    [Route("claude", "reader"), Route("claude", "reader", models=(("librarian", "gemini-3.1-flash-lite"),)),
     Route("gemini", "reader", models=BALANCED)],
    ids=["no_models", "not_claudes", "not_claude"],
)  # fmt: skip
def test_a_reader_route_the_backend_refuses_opens_no_key(own: Own, route: Route) -> None:
    own.seed()

    async def open_it():
        with as_user(USER):
            return await claude_chat.ClaudeWebChatBackend().open(_request(route=route))

    with pytest.raises(ChatBackendError, match="refused to open"):
        asyncio.run(open_it())
    assert own.kms_calls() == [] and own.rows.calls == []


def test_the_evals_backend_still_refuses_a_readers_route(own: Own) -> None:
    with pytest.raises(ValueError, match="cannot serve route"):
        asyncio.run(claude_chat.ClaudeChatBackend(api_key=APP_KEY).open(_request()))
    assert own.kms_calls() == []


# --- 7. The key in nothing a turn leaves --------------------------------------------------------------------------


LEAK_PATHS = ["success", "offer_401", "after_tool_401", "kms_down", "transient_529", "marked"]


@pytest.mark.parametrize("path", LEAK_PATHS)
def test_the_readers_key_is_in_no_log_output_frame_row_span_or_error_of_any_path(
    client, mesh, opened, own: Own, monkeypatch, caplog, capsys, path: str
) -> None:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    _patch_adk_tracer(monkeypatch, provider.get_tracer("test"))
    caplog.set_level(logging.DEBUG)
    for name in ("", "anthropic", "httpx", "httpx2", "httpcore", "google_adk", "agentic_librarian", "google"):
        caplog.set_level(logging.DEBUG, logger=name)
    own.seed(**({"status": "not_working", "status_reason": "key_invalid"} if path == "marked" else {}))
    quoted = f"invalid x-api-key {CANARY}"  # the API's message quotes the key, as a 401's can
    if path == "success":
        _reply_script(own)
    elif path == "offer_401":
        own.wire.claude.scripts["Librarian"] = [cw.error(401, "authentication_error", quoted)]
    elif path == "after_tool_401":
        own.wire.claude.scripts["Librarian"] = [
            cw.message(cw.tool_use_block("toolu_1", "recall_pitches", {"description": "o"}), usage=cw.usage(10, 1)),
            cw.error(401, "authentication_error", quoted),
        ]
    elif path == "transient_529":
        own.wire.claude.scripts["Librarian"] = [cw.error(529, "overloaded_error", quoted)] * 2
    elif path == "kms_down":
        own.kms.fail_with = FakeKmsError(f"decrypt failed for {CANARY}")
    capsys.readouterr()

    body = _post(client)

    printed = capsys.readouterr()
    errors = [r.exc_info[1] for r in caplog.records if r.exc_info and r.exc_info[1] is not None]
    if path in ("success", "offer_401", "after_tool_401", "transient_529"):
        assert own.wire.claude.sent and all(CANARY in s.headers["authorization"] for s in own.wire.claude.sent)
    if path == "success":
        assert exporter.get_finished_spans()  # the control: spans were recorded, so the search below reads something
    left = {
        "logs": caplog.text + repr([(r.msg, r.args, r.getMessage()) for r in caplog.records]),
        "stdout": printed.out,
        "stderr": printed.err,
        "errors": "\n".join(_walk_error(e) for e in errors),
        "spans": _span_text(exporter.get_finished_spans()),
        "rows": repr([vars(r) for r in mesh.rows]),
        "stored": repr(mesh.stored) + repr(mesh.stored.answered_by) + repr(mesh.stored.key_source),
        "frames": body,
        "plans": repr(opened.plans) + repr(opened.requests),
        "key_row": repr({k: v for k, v in own.row().items() if k != "encrypted_key"}),
        "holds": repr(own.placeholders) + repr(own.holds),
    }
    for place, text in left.items():
        assert CANARY not in text and CANARY_MARK not in text, place
    assert CANARY.encode() not in own.row()["encrypted_key"]
    logged = left["logs"] + printed.out
    assert str(USER) not in logged and USER.hex not in logged


# --- 8. Dark by default --------------------------------------------------------------------------------------------


def _record(client, mesh, opened, caplog, capsys, *, listed: bool) -> dict:
    """One scripted turn and everything it left, the turn's id normalised."""
    mesh.script("Librarian", [Reply(REPLY, 12, 2)])
    stored, rows, routes = len(mesh.stored), len(mesh.rows), len(opened.routes)
    sources, answers = len(mesh.stored.key_source), len(mesh.stored.answered_by)
    caplog.clear()
    capsys.readouterr()
    body = _post(client)
    turn_id = opened.plans[-1].turn_id
    normal = body.replace(str(turn_id), "<turn>")
    return {
        "frames": normal,
        "routes": opened.routes[routes:],
        "stored": [(role, content, t == turn_id if t else None) for _c, role, content, t in mesh.stored[stored:]],
        "labels": (mesh.stored.key_source[sources:], mesh.stored.answered_by[answers:]),
        "rows": row_tuples(mesh.rows[rows:]),
        "turn_ids": [r.__dict__.get("turn_id", "absent") for r in mesh.rows[rows:]],
        "logs": sorted((r.name, r.levelno, r.getMessage().replace(str(turn_id), "<turn>")) for r in caplog.records),
        "stdout": capsys.readouterr().out.replace(str(turn_id), "<turn>"),
        "plan": (opened.plans[-1].route, opened.plans[-1].unavailable, opened.plans[-1].stop_kind),
    }


@pytest.mark.parametrize("listed", [False, True], ids=["ordinary", "allow_listed"])
def test_with_the_gate_unset_a_reader_with_a_key_switched_on_gets_todays_turn_byte_for_byte(
    client, mesh, opened, own: Own, monkeypatch, caplog, capsys, listed: bool
) -> None:
    """The same scripted turn with no key at all and with a working key switched on, the gate unset both times: the
    same frames, routes, stored rows and labels, usage rows (no `turn_id` named), logs and stdout, and neither the key's
    table nor KMS nor the count is touched. The free limit is checked before routing, as today."""
    monkeypatch.delenv(routing.OWN_KEYS_SETTING)
    if listed:
        monkeypatch.setenv(routing.ALLOW_SETTING, str(USER))
        claude_script = [cw.message(cw.text_block(REPLY), usage=cw.usage(12, 2))]
    caplog.set_level(logging.DEBUG)
    order: list[str] = []
    real_route = routing.web_route
    monkeypatch.setattr(routing, "web_route", lambda user_id: order.append("route") or real_route(user_id))
    budget = budgets.chat_turn_allowed
    monkeypatch.setattr(budgets, "chat_turn_allowed", lambda *a, **k: order.append("budget") or budget(*a, **k))
    counted: list[UUID] = []
    monkeypatch.setattr(budgets, "hold_own_key_turn", lambda *args: counted.append(args) or True)

    if listed:
        own.wire.claude.scripts["Librarian"] = list(claude_script)
    without = _record(client, mesh, opened, caplog, capsys, listed=listed)
    own.seed()
    if listed:
        own.wire.claude.scripts["Librarian"] = list(claude_script)
        own.wire.claude._served = 0  # the fake's response ids count up; both turns see the same ones
    with_key = _record(client, mesh, opened, caplog, capsys, listed=listed)

    assert with_key == without
    assert without["plan"][0] == (Route("claude", "app", models=tuple(
        (r, claude_models.PRESETS["economy"][r]) for r in claude_models.ROLES)) if listed else GEMINI_APP_ROUTE)  # fmt: skip
    assert without["turn_ids"] == ["absent"] * len(without["turn_ids"])
    assert own.rows.calls == [] and own.kms_calls() == [] and counted == []
    assert own.budget_calls == [(USER, {}), (USER, {})]  # today's call, without the new count
    assert order == ["budget", "route", "budget", "route"]
    assert "key_source" not in without["frames"] or listed


def test_with_the_gate_unset_a_reader_over_the_free_limit_is_refused_before_routing(
    client, own: Own, monkeypatch
) -> None:
    monkeypatch.delenv(routing.OWN_KEYS_SETTING)
    own.seed()
    monkeypatch.setattr(budgets, "chat_turn_allowed", lambda user_id: (False, "limit"))
    routed: list[UUID] = []
    monkeypatch.setattr(routing, "web_route", lambda user_id: routed.append(user_id))

    answer = client.post("/api/chat", json={"message": MESSAGE})

    assert answer.status_code == 429 and routed == [] and own.rows.calls == []


def test_with_the_gate_on_a_reader_over_the_free_limit_still_runs_on_their_own_key(
    client, mesh, opened, own: Own, monkeypatch
) -> None:
    own.seed()
    monkeypatch.setattr(budgets, "chat_turn_allowed", lambda user_id, **count: (False, "limit"))
    _reply_script(own)

    assert frames_of(_post(client))[-1] == ("done", {})

    own.row()["enabled"] = False
    assert client.post("/api/chat", json={"message": MESSAGE}).status_code == 429


def test_a_plan_that_cannot_be_made_takes_no_place(client, own: Own, monkeypatch) -> None:
    from agentic_librarian.chat import turn as chat_turn

    own.seed(daily_cap=1)

    def broken(*_args, **_kwargs):
        raise RuntimeError("database down")

    monkeypatch.setattr(chat_turn, "plan_turn", broken)
    with pytest.raises(RuntimeError):
        client.post("/api/chat", json={"message": MESSAGE})
    assert own.holds == [] and own.turns() == set()


def test_a_response_whose_body_never_starts_takes_no_place(own: Own, mesh) -> None:
    """The client gone before the first send: the stream's body never runs, so nothing was counted to give back."""
    from fastapi.responses import StreamingResponse

    from agentic_librarian.api import auth
    from agentic_librarian.api import main as api_main

    own.seed()
    response = api_main.chat(
        user=auth.AuthenticatedUser(id=USER, email="reader@example.test"),
        message=MESSAGE,
        conversation_id=None,
        time_zone=None,
        standard_model=False,
        standard_model_reason=None,
    )
    asyncio.run(response.body_iterator.aclose())

    assert isinstance(response, StreamingResponse)
    assert own.holds == [] and own.turns() == set() and own.kms_calls() == []


# --- 9. The reader leaving: a turn counts once if it sent a request, not at all if it did not -------------------------


def _plan():
    from agentic_librarian.chat import turn as chat_turn
    from agentic_librarian.chat.transcript import TurnContext

    return chat_turn.TurnPlan(
        ctx=TurnContext(conversation_id=CONVERSATION, history=[]), note="", turn_id=uuid4(), route=READER_ROUTE
    )


@pytest.mark.parametrize("sent", [True, False], ids=["sent_a_request", "sent_nothing"])
def test_the_reader_leaving_mid_turn_leaves_the_turn_counted_once_or_not_at_all(own: Own, capsys, sent: bool) -> None:
    from agentic_librarian.chat import stream

    plan = _plan()
    hold = routing.TurnHold(user_id=USER, turn_id=plan.turn_id, limit=3)

    async def leave_mid_turn() -> None:
        running = asyncio.Event()

        async def opener(request):
            class Conversation:
                async def asend(self, message: str) -> str:
                    if sent:
                        request.on_send()
                    running.set()
                    await asyncio.sleep(60)  # the reader leaves first
                    return REPLY

                def close(self) -> None:
                    pass

            return Conversation()

        frames = stream.sse_turn(plan, MESSAGE, USER, open_conversation=opener, hold=hold)
        assert (await frames.__anext__()).startswith("event: conversation")
        consumer = asyncio.ensure_future(frames.__anext__())
        await running.wait()
        consumer.cancel()  # the client went away: Starlette cancels the response's task
        with pytest.raises(asyncio.CancelledError):
            await consumer

    with as_user(USER):
        asyncio.run(leave_mid_turn())

    if sent:
        assert own.turns() == {plan.turn_id} and own.drops == []
    else:
        assert own.turns() == set() and own.drops == [plan.turn_id]
    assert own.holds == [(plan.turn_id, 3)]
    assert route_lines(capsys)[-1]["outcome"] == "left"


def test_a_stream_closed_before_the_place_is_taken_counts_nothing(own: Own) -> None:
    from agentic_librarian.chat import stream

    plan = _plan()
    hold = routing.TurnHold(user_id=USER, turn_id=plan.turn_id, limit=3)

    async def close_at_the_first_frame() -> None:
        frames = stream.sse_turn(plan, MESSAGE, USER, open_conversation=None, hold=hold)
        await frames.__anext__()
        await frames.aclose()

    asyncio.run(close_at_the_first_frame())
    assert own.holds == [] and own.turns() == set() and own.drops == []


def test_a_place_being_taken_when_the_reader_leaves_is_given_back_even_through_a_second_cancellation(
    own: Own, monkeypatch
) -> None:
    """Codex and the Claude review on 40eaad66: an AnyIO scope cancels again while the clean-up waits; the place that
    was still being taken must be given back all the same (the clean-up runs on its own task)."""
    import threading

    from agentic_librarian.chat import stream

    plan = _plan()
    hold = routing.TurnHold(user_id=USER, turn_id=plan.turn_id, limit=3)
    release = threading.Event()
    taking = threading.Event()
    real_hold = budgets.hold_own_key_turn

    def slow_hold(user_id, turn_id, limit):
        taking.set()
        release.wait(5)
        return real_hold(user_id, turn_id, limit)

    monkeypatch.setattr(budgets, "hold_own_key_turn", slow_hold)

    async def leave_twice() -> None:
        frames = stream.sse_turn(plan, MESSAGE, USER, open_conversation=None, hold=hold)
        await frames.__anext__()
        consumer = asyncio.ensure_future(frames.__anext__())
        while not taking.is_set():
            await asyncio.sleep(0.01)
        consumer.cancel()
        await asyncio.sleep(0.05)  # the generator's clean-up is now waiting for the place being taken
        consumer.cancel()  # and is cancelled again
        with contextlib.suppress(asyncio.CancelledError):
            await consumer
        release.set()
        for _ in range(300):
            if own.drops:
                break
            await asyncio.sleep(0.01)

    asyncio.run(leave_twice())
    assert own.drops == [plan.turn_id] and own.turns() == set()


# --- 10. The reader's row cannot be read: stop and ask, for every reader ----------------------------------------------


def test_a_row_that_cannot_be_read_stops_and_asks_and_the_press_then_answers_on_the_standard_model(
    client, mesh, opened, own: Own, capsys
) -> None:
    own.rows.fail = RuntimeError("database down")
    _reply_script(own)
    mesh.script("Librarian", [Reply(REPLY, 12, 2)])
    capsys.readouterr()

    frames = frames_of(_post(client))

    assert frames[-1] == _error("key_unread", offer=True)
    assert opened.routes == [] and own.wire.claude.sent == [] and mesh.received() == [] and mesh.stored == []
    assert own.kms_calls() == [] and own.holds == [] and own.budget_calls == []
    assert route_lines(capsys)[0]["why"] == "own_key:key_unread"

    body = {"message": MESSAGE, "standard_model": True, "standard_model_reason": "key_unread"}
    again = frames_of(_post(client, body))  # the row still cannot be read: the press must not loop to the stop

    assert again[-1] == ("done", {}) and opened.routes == [GEMINI_APP_ROUTE]
    assert own.budget_calls == [(USER, {"leave_out_own_key_turns": True})]  # a standard turn, on the free limit
    assert mesh.stored.answered_by[-1].fallback_reason == "key_unread" and own.wire.claude.sent == []


# --- 11. The review's two frames -----------------------------------------------------------------------------------


def test_only_the_key_stores_own_reason_is_logged_never_another_errors_reason(own: Own, monkeypatch, caplog) -> None:
    class OddError(Exception):
        reason = "REASON-CANARY any text an error may carry"

    def odd(user_id: UUID):
        raise OddError()

    monkeypatch.setattr(claude_chat, "_open_key_now", odd)
    caplog.set_level(logging.DEBUG)

    async def open_it():
        with as_user(USER):
            return await claude_chat.ClaudeWebChatBackend().open(_request())

    with pytest.raises(ChatBackendError):
        asyncio.run(open_it())
    assert "REASON-CANARY" not in caplog.text and "(OddError)" in caplog.text


def test_the_key_is_in_no_frame_of_an_error_raised_while_building_the_turns_clients(own: Own, monkeypatch) -> None:
    def broken(*args, **kwargs):
        del args, kwargs  # the builder's own frame is not what this test reads
        raise RuntimeError("the client could not be built")

    monkeypatch.setattr(claude_chat, "_open_key_now", lambda user_id: (ReaderKey(CANARY), b"sealed"))
    monkeypatch.setattr(claude_chat, "turn_clients", broken)

    async def turn() -> None:
        with as_user(USER):
            conversation = await claude_chat.ClaudeWebChatBackend().open(_request())
            await conversation.asend("hello")

    with pytest.raises(RuntimeError) as raised:
        asyncio.run(turn())
    walked = _walk_error(raised.value)
    assert "_run" in walked  # the control: the turn's own frame is in what was walked
    assert CANARY not in walked and CANARY_MARK not in walked


def test_a_fresh_process_loads_no_key_store_kms_or_sdk_with_the_gate_unset_and_no_store_with_it_on() -> None:
    """The measurement: the API imported and warmed in a fresh process. Unset, nothing of the route, the key store or
    KMS; `enabled`, the warm-up loads the Claude route (so a first own-key turn does not import it on the loop) and
    still neither the key store nor KMS, which only a reader's turn opens."""
    code = """
import asyncio, json, os, sys
for name in list(os.environ):
    if name.upper().startswith(("CLAUDE_", "ANTHROPIC")):
        del os.environ[name]
os.environ["KMS_KEY_NAME"] = "projects/p/locations/l/keyRings/r/cryptoKeys/k"
import agentic_librarian.api.main
from agentic_librarian.chat import routing

def loaded():
    return sorted(m for m in sys.modules if m.startswith(("anthropic", "agentic_librarian.agents.claude",
        "agentic_librarian.core.claude_keys", "google.cloud.kms")))

asyncio.run(routing.warm_claude())
unset = loaded()
os.environ["CLAUDE_OWN_KEYS"] = "enabled"
asyncio.run(routing.warm_claude())
print(json.dumps({"unset": unset, "enabled": loaded()}))
"""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(SRC), os.environ.get("PYTHONPATH", "")])}
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=600, check=False, env=env
    )

    assert done.returncode == 0, done.stderr[-3000:]
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    assert seen["unset"] == []
    assert "anthropic" in seen["enabled"] and "agentic_librarian.agents.claude_chat" in seen["enabled"]
    assert not [m for m in seen["enabled"] if m.startswith(("agentic_librarian.core.claude_keys", "google.cloud.kms"))]
