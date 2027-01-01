"""Routing a web turn to a reader's own Claude key (GH #192 slice 3, ADR-151): the order of plan section 5.2.

`chat.routing.web_route` reads the reader's `anthropic` row (slice 2's column-explicit status read) only while
`CLAUDE_OWN_KEYS=enabled`; for a turn let through on the reader's key, `turn_hold` names its count and `take_place`
takes its place under the cap with `budgets.hold_own_key_turn` (one transaction under the reader's advisory lock, exact
across instances: its SQL in `test_own_key_counts.py`, its execution in `test/integration/test_own_key_turn_db.py`);
`give_back` deletes the place of a turn that sent nothing. Here the usage table is a ledger that does what those
statements do. Nothing here opens a key or asks Anthropic: the key is opened by the Claude backend, last.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from agentic_librarian.api import claude_key
from agentic_librarian.chat import routing
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, Route
from agentic_librarian.core import budgets, claude_models
from test.unit.claude_key_fakes import FakeRows

READER = UUID("11111111-2222-4333-8444-555555555555")
LISTED = UUID("0f1e2d3c-4b5a-4968-8776-655443322110")
APP_KEY = "sk-ant-api03-ROUTING-APP-KEY-NOT-A-KEY-1d2e"
AT = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
ON = {routing.OWN_KEYS_SETTING: "enabled"}
BALANCED = tuple((role, claude_models.PRESETS["balanced"][role]) for role in claude_models.ROLES)
ECONOMY = tuple((role, claude_models.PRESETS["economy"][role]) for role in claude_models.ROLES)


class Ledger:
    """Today's own-key usage rows of the reader as `(turn_id, vendor)`, doing what `hold_own_key_turn` and
    `drop_own_key_turn_hold` do to them; records each call."""

    def __init__(self) -> None:
        self.rows: list[tuple[UUID, str]] = []
        self.holds: list[tuple[UUID, UUID, int]] = []
        self.drops: list[UUID] = []
        self.fail: Exception | None = None

    def turns(self) -> int:
        """As `own_key_turns_statement` counts: today's placeholders."""
        return len({turn for turn, vendor in self.rows if vendor == budgets.PLACEHOLDER_VENDOR})

    def done(self, count: int) -> None:
        """Turns that ran earlier today: each kept its placeholder, beside its calls' rows."""
        for _ in range(count):
            turn = uuid4()
            self.rows += [(turn, budgets.PLACEHOLDER_VENDOR), (turn, "anthropic")]

    def hold(self, user_id: UUID, turn_id: UUID, limit: int) -> bool:
        self.holds.append((user_id, turn_id, limit))
        if self.fail is not None:
            raise self.fail
        if self.turns() >= limit:
            return False
        self.rows.append((turn_id, budgets.PLACEHOLDER_VENDOR))
        return True

    def drop(self, user_id: UUID, turn_id: UUID) -> None:
        self.drops.append(turn_id)
        self.rows = [(t, v) for t, v in self.rows if not (t == turn_id and v == budgets.PLACEHOLDER_VENDOR)]


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeRows]:
    made = FakeRows()
    monkeypatch.setattr(claude_key, "rows", made)
    routing._allowed.cache_clear()
    routing._Warm.failed = routing._Warm.retried = False
    yield made
    routing._allowed.cache_clear()


@pytest.fixture
def counts(monkeypatch: pytest.MonkeyPatch) -> Ledger:
    made = Ledger()
    monkeypatch.setattr(budgets, "hold_own_key_turn", made.hold)
    monkeypatch.setattr(budgets, "drop_own_key_turn_hold", made.drop)
    return made


def _row(rows: FakeRows, user_id: UUID = READER, **settings: object) -> None:
    rows.table[(user_id, claude_key.VENDOR)] = {
        "encrypted_key": b"sealed", "kms_key_name": "k", "key_hint": "abcd", "enabled": True, "preset": "balanced",
        "daily_cap": 30, "status": "working", "status_reason": None, "status_at": AT, "created_at": AT,
        "updated_at": AT, **settings,
    }  # fmt: skip


def _route(user_id: UUID = READER, settings: dict | None = None) -> routing.RouteChoice:
    """Routing, then (for a turn let through on the reader's key) the place taken, as the endpoint and stream do."""
    choice = routing.web_route(user_id, {**ON, **(settings or {})})
    hold = routing.turn_hold(choice, user_id, uuid4())
    if hold is None:
        return choice
    stopped = routing.take_place(hold)
    return choice if stopped is None else _stop(*stopped)


def _stop(reason: str, kind: str) -> routing.RouteChoice:
    return routing.RouteChoice(route=routing.READER_STOP_ROUTE, unavailable=reason, stop_kind=kind)


# --- The gate ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "  ", "on", "Enabled", "true", "enabled,allow-list", "1"])
def test_with_the_gate_anything_but_enabled_nothing_of_a_key_is_read(rows, counts, value: str | None) -> None:
    _row(rows)
    settings = {} if value is None else {routing.OWN_KEYS_SETTING: value}

    choice = routing.web_route(READER, settings)
    assert routing.turn_hold(choice, READER, uuid4()) is None

    assert choice == routing.GEMINI_CHOICE
    assert rows.calls == [] and counts.holds == []  # the invariant probe: no query of either table


def test_the_routing_gate_agrees_with_the_endpoints_gate(monkeypatch) -> None:
    for value in ("enabled", " enabled\n", "", "on", "ENABLED"):
        monkeypatch.setenv(routing.OWN_KEYS_SETTING, value)
        assert routing.own_keys_on() is claude_key.own_keys_on(), value
    assert routing.OWN_KEYS_SETTING == claude_key.GATE_SETTING


# --- Rows 2 to 5 -------------------------------------------------------------------------------------------------


def test_a_reader_without_a_row_makes_one_query_and_is_todays_turn(rows, counts) -> None:
    assert _route() == routing.GEMINI_CHOICE
    assert rows.calls == [("read", READER)] and counts.holds == []


@pytest.mark.parametrize("enabled", [False, None])
def test_a_key_switched_off_is_todays_turn_and_nothing_is_counted(rows, counts, enabled) -> None:
    _row(rows, enabled=enabled, status="not_working", status_reason="key_invalid", daily_cap=1)
    counts.done(1)

    assert _route() == routing.GEMINI_CHOICE
    assert rows.calls == [("read", READER)] and counts.holds == []


def test_a_key_switched_off_on_the_allow_list_keeps_the_apps_key_route(rows, counts) -> None:
    _row(rows, LISTED, enabled=False)
    choice = _route(LISTED, {routing.ALLOW_SETTING: str(LISTED), routing.KEY_SETTING: APP_KEY})
    assert choice.route.key_source == "app" and choice.route.provider == "claude" and choice.unavailable is None


def test_a_key_switched_on_wins_over_the_allow_list(rows, counts) -> None:
    _row(rows, LISTED)
    choice = _route(LISTED, {routing.ALLOW_SETTING: str(LISTED), routing.KEY_SETTING: APP_KEY})
    assert choice.route == Route("claude", "reader", models=BALANCED) and choice.unavailable is None


@pytest.mark.parametrize("kind", ["key_invalid", "key_no_permission", "no_credit", "spend_limit"])
def test_a_marked_key_stops_at_routing_with_its_kind_and_nothing_is_counted(rows, counts, kind: str) -> None:
    _row(rows, status="not_working", status_reason=kind)

    choice = _route()

    assert choice == _stop("key_marked", kind)
    assert counts.holds == []


@pytest.mark.parametrize("reason", [None, "", "rate_limited", "junk"])
def test_a_marked_key_with_a_reason_that_is_no_key_finding_stops_as_unavailable(rows, counts, reason) -> None:
    _row(rows, status="not_working", status_reason=reason)
    assert _route() == _stop("key_marked", "unavailable")


@pytest.mark.parametrize(("preset", "models"), [("balanced", BALANCED), ("economy", ECONOMY), (None, BALANCED)])
def test_a_working_key_under_its_cap_runs_on_the_readers_key_with_its_preset(rows, counts, preset, models) -> None:
    _row(rows, preset=preset)

    choice = _route()

    assert choice.route == Route("claude", "reader", models=models)
    assert choice.unavailable is None and choice.stop_kind is None and choice.daily_cap == 30
    assert len(counts.holds) == 1 and counts.turns() == 1


@pytest.mark.parametrize("preset", ["best", "Balanced", "opus"])
def test_a_preset_that_is_not_offered_stops_and_is_never_served_as_another(rows, counts, preset: str) -> None:
    _row(rows, preset=preset)
    assert _route() == _stop("key_state", "unavailable") and counts.holds == []


def test_a_setting_the_route_refuses_stops_before_anything_is_counted(rows, counts) -> None:
    _row(rows)
    assert _route(settings={claude_models.LOG_SETTING: "debug"}) == _stop("settings", "unavailable")
    assert counts.holds == []


def test_a_route_that_failed_to_load_stops_as_warm_failed(rows, counts, monkeypatch) -> None:
    _row(rows)
    routing._Warm.failed = routing._Warm.retried = True
    assert _route() == _stop("warm_failed", "unavailable")


# --- Row 4: the cap and the bound ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("cap", "done", "limit", "stops"), [(3, 2, 3, False), (3, 3, 3, True), (1, 0, 1, False),
                                                              (1, 1, 1, True), (None, 29, 30, False),
                                                              (200, 199, 200, False), (200, 200, 200, True),
                                                              (500, 200, 200, True)])  # fmt: skip
def test_the_cap_counts_todays_turns_and_stops_at_it_or_at_200(rows, counts, cap, done, limit, stops: bool) -> None:
    _row(rows, daily_cap=cap)
    counts.done(done)

    choice = _route()

    ((_user, _turn, asked),) = counts.holds
    assert asked == limit  # the reader's cap, never over 200; an unset cap reads as 30
    if stops:
        assert choice == _stop("daily_cap", "daily_cap") and counts.turns() == done  # nothing written
    else:
        assert choice.route.key_source == "reader" and choice.unavailable is None and counts.turns() == done + 1


def test_a_turn_counts_once_by_its_placeholder_and_its_real_rows() -> None:
    ledger = Ledger()
    hold = routing.TurnHold(user_id=READER, turn_id=uuid4(), limit=3)
    ledger.hold(READER, hold.turn_id, 3)
    ledger.rows += [(hold.turn_id, "anthropic"), (hold.turn_id, "anthropic")]  # its calls' rows share its id
    assert ledger.turns() == 1


def test_a_turn_that_sent_nothing_gives_its_place_back_and_one_that_sent_keeps_it(rows, counts) -> None:
    hold = routing.TurnHold(user_id=READER, turn_id=uuid4(), limit=1)
    assert routing.take_place(hold) is None and hold.placed and counts.turns() == 1
    second = routing.TurnHold(user_id=READER, turn_id=uuid4(), limit=1)
    assert routing.take_place(second) == ("daily_cap", "daily_cap") and not second.placed

    routing.give_back(second)  # never placed: nothing to give back
    assert counts.drops == []
    routing.give_back(hold)
    assert counts.drops == [hold.turn_id] and counts.turns() == 0 and not hold.placed

    sent = routing.TurnHold(user_id=READER, turn_id=uuid4(), limit=1)
    routing.take_place(sent)
    sent.note_sent()
    routing.give_back(sent)
    assert counts.drops == [hold.turn_id] and counts.turns() == 1  # a turn that sent a request counts


def test_a_second_message_of_the_reader_waits_in_process_and_opens_no_session_then_stops(monkeypatch) -> None:
    """At most one pooled connection per reader per instance waits on the database's lock (the race review's N1)."""
    import threading

    opened: list[UUID] = []
    inside = threading.Event()
    release = threading.Event()

    def hold_in_the_database(user_id: UUID, turn_id: UUID, limit: int) -> bool:
        opened.append(turn_id)  # a session is opened here in the real one
        inside.set()
        release.wait(5)
        return True

    monkeypatch.setattr(budgets, "hold_own_key_turn", hold_in_the_database)
    monkeypatch.setattr(routing, "HOLD_WAIT_SECONDS", 0.2)
    first = routing.TurnHold(user_id=READER, turn_id=uuid4(), limit=3)
    second = routing.TurnHold(user_id=READER, turn_id=uuid4(), limit=3)
    other = routing.TurnHold(user_id=LISTED, turn_id=uuid4(), limit=3)
    results: dict[str, object] = {}
    worker = threading.Thread(target=lambda: results.setdefault("first", routing.take_place(first)))
    worker.start()
    assert inside.wait(5)

    results["second"] = routing.take_place(second)  # the same reader: waits 0.2 s in process, then stops
    assert results["second"] == ("key_state", "unavailable") and not second.placed
    assert opened == [first.turn_id]  # the second message opened no session

    inside.clear()
    other_thread = threading.Thread(target=lambda: results.setdefault("other", routing.take_place(other)))
    other_thread.start()
    assert inside.wait(5)  # another reader is not held up by this one
    release.set()
    worker.join()
    other_thread.join()
    assert results["first"] is None and results["other"] is None
    assert routing._ReaderLocks.entries == {}  # the last to leave removed each reader's entry


def test_a_second_message_that_gets_the_lock_in_time_counts_normally(rows, counts) -> None:
    hold = routing.TurnHold(user_id=READER, turn_id=uuid4(), limit=3)
    assert routing.take_place(hold) is None and routing.take_place(routing.TurnHold(READER, uuid4(), 3)) is None
    assert counts.turns() == 2 and routing._ReaderLocks.entries == {}


def test_a_failed_give_back_is_quiet_and_the_turn_counts(rows, counts, monkeypatch, caplog) -> None:
    hold = routing.TurnHold(user_id=READER, turn_id=uuid4(), limit=2)
    routing.take_place(hold)

    def broken(user_id, turn_id):
        raise RuntimeError(f"database down for {READER}")

    monkeypatch.setattr(budgets, "drop_own_key_turn_hold", broken)
    routing.give_back(hold)
    assert counts.turns() == 1 and str(READER) not in caplog.text and "RuntimeError" in caplog.text


def test_only_a_turn_let_through_on_the_readers_key_has_a_hold(rows, counts) -> None:
    turn = uuid4()
    for choice in (
        routing.GEMINI_CHOICE,
        routing.STANDARD_CHOICE,
        routing.RouteChoice(route=GEMINI_APP_ROUTE, unavailable="no_key"),
        _stop("key_marked", "key_invalid"),
        routing.RouteChoice(route=Route("claude", "app", models=BALANCED)),
    ):
        assert routing.turn_hold(choice, READER, turn) is None
    held = routing.turn_hold(
        routing.RouteChoice(route=Route("claude", "reader", models=BALANCED), daily_cap=7), READER, turn
    )
    assert held == routing.TurnHold(user_id=READER, turn_id=turn, limit=7)
    assert counts.holds == []  # making a hold reads nothing


# --- Faults ---------------------------------------------------------------------------------------------------------


def test_a_fault_reading_the_row_stops_and_asks_for_an_ordinary_reader(rows, counts) -> None:
    """The owner's rule: whether a key is on is unknown, so no other model answers without the reader's press."""
    rows.fail = RuntimeError("database down")
    assert _route() == _stop("key_unread", "key_unread") and counts.holds == []


def test_a_fault_reading_the_row_of_a_listed_account_stops_too_and_never_uses_the_apps_key(rows, counts) -> None:
    rows.fail = RuntimeError("database down")
    choice = _route(LISTED, {routing.ALLOW_SETTING: str(LISTED), routing.KEY_SETTING: APP_KEY})
    assert choice == _stop("key_unread", "key_unread")


def test_the_press_after_an_unreadable_row_is_the_standard_model_though_the_row_fails_again(rows, counts) -> None:
    rows.fail = RuntimeError("database down")
    choice = routing.chosen_standard(routing.web_route(READER, ON))
    assert choice == routing.STANDARD_CHOICE and routing.turn_hold(choice, READER, uuid4()) is None
    assert rows.calls == [("read", READER)]  # tried once, and the press does not loop back to the stop


def test_a_fault_counting_after_the_key_was_found_on_stops_closed(rows, counts, caplog) -> None:
    _row(rows)
    counts.fail = RuntimeError(f"connection to {READER} refused")

    choice = _route()

    assert choice == _stop("key_state", "unavailable") and counts.turns() == 0
    assert str(READER) not in caplog.text and "RuntimeError" in caplog.text


def test_a_fault_after_the_row_was_read_stops_closed(rows, counts, monkeypatch) -> None:
    _row(rows)

    def broken(_preset: str) -> dict:
        raise KeyError("preset table")

    monkeypatch.setattr(claude_models, "preset_models", broken)
    assert _route() == _stop("key_state", "unavailable")


# --- The standard model, and what the log says ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "settings", [{"status": "not_working", "status_reason": "no_credit"}, {"daily_cap": 1}, {}], ids=str
)
def test_the_standard_model_after_any_own_key_choice_is_geminis_and_holds_nothing(rows, counts, settings) -> None:
    _row(rows, **settings)
    counts.done(1)

    choice = routing.chosen_standard(routing.web_route(READER, ON))

    assert choice == routing.STANDARD_CHOICE and routing.turn_hold(choice, READER, uuid4()) is None
    assert counts.holds == []


def test_routing_logs_a_reason_and_never_the_reader_or_the_row(rows, counts, caplog) -> None:
    import logging

    caplog.set_level(logging.DEBUG)
    _row(rows, status="not_working", status_reason="key_invalid", key_hint="WXYZ")
    _route()
    _row(rows, daily_cap=1)
    counts.done(1)
    _route()
    text = caplog.text
    assert "own key" in text
    assert str(READER) not in text and READER.hex not in text and "WXYZ" not in text and "sealed" not in text
