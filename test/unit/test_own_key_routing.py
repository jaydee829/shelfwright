"""Routing a web turn to a reader's own Claude key (GH #192 slice 3, ADR-151): the order of plan section 5.2.

`chat.routing.web_route` reads the reader's `anthropic` row (slice 2's column-explicit status read) only while
`CLAUDE_OWN_KEYS=enabled`; `chat.routing.hold_turn` then counts today's own-key turns and holds a place for this one,
under a lock for the reader, so two messages at once at the cap minus one cannot both run in this process. Nothing here
opens a key or asks Anthropic: the key is opened by the Claude backend, last (`test_api_chat_own_key.py`).
"""

from __future__ import annotations

import threading
import time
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


class Counts:
    """Today's own-key turn ids, as `budgets.own_key_turn_ids_today` would read them; records each read."""

    def __init__(self) -> None:
        self.done: set[UUID] = set()
        self.reads = 0
        self.fail: Exception | None = None
        self.pause: threading.Event | None = None

    def __call__(self, user_id: UUID) -> set[UUID]:
        self.reads += 1
        if self.fail is not None:
            raise self.fail
        if self.pause is not None:
            self.pause.wait(0.2)  # long enough for a second thread to arrive at the lock
        return set(self.done)


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeRows]:
    made = FakeRows()
    monkeypatch.setattr(claude_key, "rows", made)
    routing._allowed.cache_clear()
    routing._Warm.failed = routing._Warm.retried = False
    routing._Holds.clear()
    yield made
    routing._Holds.clear()
    routing._allowed.cache_clear()


@pytest.fixture
def counts(monkeypatch: pytest.MonkeyPatch) -> Counts:
    made = Counts()
    monkeypatch.setattr(budgets, "own_key_turn_ids_today", made)
    return made


def _row(rows: FakeRows, user_id: UUID = READER, **settings: object) -> None:
    rows.table[(user_id, claude_key.VENDOR)] = {
        "encrypted_key": b"sealed", "kms_key_name": "k", "key_hint": "abcd", "enabled": True, "preset": "balanced",
        "daily_cap": 30, "status": "working", "status_reason": None, "status_at": AT, "created_at": AT,
        "updated_at": AT, **settings,
    }  # fmt: skip


def _route(user_id: UUID = READER, settings: dict | None = None) -> routing.RouteChoice:
    choice = routing.web_route(user_id, {**ON, **(settings or {})})
    return routing.hold_turn(choice, user_id)


def _stop(reason: str, kind: str) -> routing.RouteChoice:
    return routing.RouteChoice(route=routing.READER_STOP_ROUTE, unavailable=reason, stop_kind=kind)


# --- The gate ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "  ", "on", "Enabled", "true", "enabled,allow-list", "1"])
def test_with_the_gate_anything_but_enabled_nothing_of_a_key_is_read(rows, counts, value: str | None) -> None:
    _row(rows)
    settings = {} if value is None else {routing.OWN_KEYS_SETTING: value}

    choice = routing.hold_turn(routing.web_route(READER, settings), READER)

    assert choice == routing.GEMINI_CHOICE
    assert rows.calls == [] and counts.reads == 0  # the invariant probe: no query of either table


def test_the_routing_gate_agrees_with_the_endpoints_gate(monkeypatch) -> None:
    for value in ("enabled", " enabled\n", "", "on", "ENABLED"):
        monkeypatch.setenv(routing.OWN_KEYS_SETTING, value)
        assert routing.own_keys_on() is claude_key.own_keys_on(), value
    assert routing.OWN_KEYS_SETTING == claude_key.GATE_SETTING


# --- Rows 2 to 5 -------------------------------------------------------------------------------------------------


def test_a_reader_without_a_row_makes_one_query_and_is_todays_turn(rows, counts) -> None:
    assert _route() == routing.GEMINI_CHOICE
    assert rows.calls == [("read", READER)] and counts.reads == 0


@pytest.mark.parametrize("enabled", [False, None])
def test_a_key_switched_off_is_todays_turn_and_nothing_is_counted(rows, counts, enabled) -> None:
    _row(rows, enabled=enabled, status="not_working", status_reason="key_invalid", daily_cap=1)
    counts.done = {uuid4()}

    assert _route() == routing.GEMINI_CHOICE
    assert rows.calls == [("read", READER)] and counts.reads == 0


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
    assert choice.turn_id is None and counts.reads == 0 and routing._Holds.held(READER) == set()


@pytest.mark.parametrize("reason", [None, "", "rate_limited", "junk"])
def test_a_marked_key_with_a_reason_that_is_no_key_finding_stops_as_unavailable(rows, counts, reason) -> None:
    _row(rows, status="not_working", status_reason=reason)
    assert _route() == _stop("key_marked", "unavailable")


@pytest.mark.parametrize(("preset", "models"), [("balanced", BALANCED), ("economy", ECONOMY), (None, BALANCED)])
def test_a_working_key_under_its_cap_runs_on_the_readers_key_with_its_preset(rows, counts, preset, models) -> None:
    _row(rows, preset=preset)

    choice = _route()

    assert choice.route == Route("claude", "reader", models=models)
    assert choice.unavailable is None and choice.stop_kind is None and choice.turn_id is not None
    assert routing._Holds.held(READER) == {choice.turn_id}
    assert counts.reads == 1


@pytest.mark.parametrize("preset", ["best", "Balanced", "opus"])
def test_a_preset_that_is_not_offered_stops_and_is_never_served_as_another(rows, counts, preset: str) -> None:
    _row(rows, preset=preset)
    assert _route() == _stop("key_state", "unavailable") and counts.reads == 0


def test_a_setting_the_route_refuses_stops_before_anything_is_counted(rows, counts) -> None:
    _row(rows)
    assert _route(settings={claude_models.LOG_SETTING: "debug"}) == _stop("settings", "unavailable")
    assert counts.reads == 0


def test_a_route_that_failed_to_load_stops_as_warm_failed(rows, counts, monkeypatch) -> None:
    _row(rows)
    routing._Warm.failed = routing._Warm.retried = True
    assert _route() == _stop("warm_failed", "unavailable")


# --- Row 4: the cap and the bound ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("cap", "done", "stops"), [(3, 2, False), (3, 3, True), (1, 0, False), (1, 1, True),
                                                     (None, 29, False), (None, 30, True), (200, 199, False),
                                                     (200, 200, True), (500, 200, True)])  # fmt: skip
def test_the_cap_counts_todays_turns_and_stops_at_it_or_at_200(rows, counts, cap, done: int, stops: bool) -> None:
    _row(rows, daily_cap=cap)
    counts.done = {uuid4() for _ in range(done)}

    choice = _route()

    if stops:
        assert choice == _stop("daily_cap", "daily_cap") and routing._Holds.held(READER) == set()
    else:
        assert choice.route.key_source == "reader" and choice.unavailable is None


def test_a_turn_in_flight_counts_once_and_not_twice_once_its_first_call_is_metered(rows, counts) -> None:
    _row(rows, daily_cap=3)
    counts.done = {uuid4()}
    first = _route()
    assert first.turn_id is not None
    counts.done.add(first.turn_id)  # its first call returned: its usage row names it

    second = _route()  # 2 turns so far (one in flight, already metered): a third may run
    assert second.unavailable is None
    assert _route() == _stop("daily_cap", "daily_cap")  # now 3, the cap


def test_letting_go_of_a_turn_that_made_no_call_gives_its_place_back(rows, counts) -> None:
    _row(rows, daily_cap=1)
    first = _route()
    assert _route() == _stop("daily_cap", "daily_cap")

    routing.let_go(READER, first.turn_id)

    assert _route().unavailable is None
    routing.let_go(READER, None)  # harmless
    routing.let_go(READER, uuid4())  # harmless


def test_a_place_left_held_lapses_after_the_longest_turn(rows, counts, monkeypatch) -> None:
    _row(rows, daily_cap=1)
    now = [1000.0]
    monkeypatch.setattr(routing.time, "monotonic", lambda: now[0])
    assert _route().unavailable is None
    assert _route() == _stop("daily_cap", "daily_cap")

    now[0] += routing.HOLD_SECONDS + 1

    assert _route().unavailable is None


def test_two_messages_at_once_at_the_cap_minus_one_do_not_both_run(rows, counts, monkeypatch) -> None:
    _row(rows, daily_cap=3)
    counts.done = {uuid4(), uuid4()}
    take = routing._Holds.take.__func__

    def slow_take(cls, *args) -> None:
        time.sleep(0.2)  # a wide window between the count and the hold: without the reader's lock both would pass
        take(cls, *args)

    monkeypatch.setattr(routing._Holds, "take", classmethod(slow_take))
    results: list[routing.RouteChoice] = []
    start = threading.Barrier(2)

    def message() -> None:
        start.wait()
        results.append(_route())

    threads = [threading.Thread(target=message) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(choice.unavailable or "runs" for choice in results) == ["daily_cap", "runs"]
    assert counts.reads == 2


def test_two_readers_at_once_do_not_wait_for_each_other(rows, counts) -> None:
    other = UUID("66666666-7777-4888-9999-aaaaaaaaaaaa")
    _row(rows)
    _row(rows, other)
    counts.pause = threading.Event()
    started = time.monotonic()
    threads = [threading.Thread(target=_route, args=(user,)) for user in (READER, other)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert time.monotonic() - started < 0.35  # two 0.2 s reads side by side, not one after the other


# --- Faults ---------------------------------------------------------------------------------------------------------


def test_a_fault_reading_the_row_is_todays_turn_for_an_ordinary_reader(rows, counts) -> None:
    rows.fail = RuntimeError("database down")
    assert _route() == routing.GEMINI_CHOICE and counts.reads == 0


def test_a_fault_reading_the_row_of_a_listed_account_keeps_the_apps_key_route(rows, counts) -> None:
    rows.fail = RuntimeError("database down")
    choice = _route(LISTED, {routing.ALLOW_SETTING: str(LISTED), routing.KEY_SETTING: APP_KEY})
    assert choice.route.key_source == "app" and choice.unavailable is None


def test_a_fault_counting_after_the_key_was_found_on_stops_closed(rows, counts, caplog) -> None:
    _row(rows)
    counts.fail = RuntimeError(f"connection to {READER} refused")

    choice = _route()

    assert choice == _stop("key_state", "unavailable") and routing._Holds.held(READER) == set()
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
    counts.done = {uuid4()}

    choice = routing.hold_turn(routing.chosen_standard(routing.web_route(READER, ON)), READER)

    assert choice == routing.STANDARD_CHOICE
    assert counts.reads == 0 and routing._Holds.held(READER) == set()


def test_routing_logs_a_reason_and_never_the_reader_or_the_row(rows, counts, caplog) -> None:
    import logging

    caplog.set_level(logging.DEBUG)
    _row(rows, status="not_working", status_reason="key_invalid", key_hint="WXYZ")
    _route()
    _row(rows, daily_cap=1)
    counts.done = {uuid4()}
    _route()
    text = caplog.text
    assert "own key" in text
    assert str(READER) not in text and READER.hex not in text and "WXYZ" not in text and "sealed" not in text


def test_hold_turn_passes_every_choice_but_a_running_readers_route_through_untouched(rows, counts) -> None:
    for choice in (
        routing.GEMINI_CHOICE,
        routing.STANDARD_CHOICE,
        routing.RouteChoice(route=GEMINI_APP_ROUTE, unavailable="no_key"),
        _stop("key_marked", "key_invalid"),
    ):
        assert routing.hold_turn(choice, READER) is choice
    assert counts.reads == 0
