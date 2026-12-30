"""The turn's date is the reader's own: the browser names its time zone with each chat message.

The server runs in UTC. Without the zone a reader in Sydney who says in the morning "I finished it
last night" has the book logged a day early, and a reader in New York is told tomorrow's date from 19:00.

Here the zone name on its own, then whole turns through the web endpoint: the real ADK mesh with
scripted models and the real history tools, down to the write. No model, network or database.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from agentic_librarian.api import auth
from agentic_librarian.api import main as api_main
from agentic_librarian.chat import transcript
from agentic_librarian.chat.thread_note import date_line
from agentic_librarian.chat.transcript import TurnContext
from agentic_librarian.core import budgets, reader_date, turn_context
from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.mcp import server
from test.unit.chat_conformance import CONVERSATION, HISTORY_USER_FIRST, REPLY, USER, CallTools, Reply
from test.unit.conformance_gemini import GeminiHarness

SYDNEY_MORNING = datetime(2026, 12, 28, 21, 0, tzinfo=UTC)  # 08:00 on the 29th there
NEW_YORK_EVENING = datetime(2026, 12, 29, 1, 0, tzinfo=UTC)  # 20:00 on the 28th there


# --- the zone's name ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("zone", "now", "day"),
    [
        ("Australia/Sydney", SYDNEY_MORNING, date(2026, 12, 29)),
        ("America/New_York", NEW_YORK_EVENING, date(2026, 12, 28)),
        ("America/New_York", datetime(2027, 1, 1, 4, 59, tzinfo=UTC), date(2026, 12, 31)),
        # Summer time: the 16th begins at 04:00 UTC in July and not at 05:00.
        ("America/New_York", datetime(2026, 7, 16, 4, 0, tzinfo=UTC), date(2026, 7, 16)),
        # The two ends of the world: a day ahead of the server, and a day behind it.
        ("Pacific/Kiritimati", datetime(2026, 12, 28, 10, 0, tzinfo=UTC), date(2026, 12, 29)),
        ("Pacific/Pago_Pago", datetime(2026, 12, 28, 10, 59, tzinfo=UTC), date(2026, 12, 27)),
        ("UTC", SYDNEY_MORNING, date(2026, 12, 28)),
        # Browsers still send names that the database has since renamed.
        ("Asia/Calcutta", SYDNEY_MORNING, date(2026, 12, 29)),
    ],
)
def test_a_zone_gives_the_readers_day(zone, now, day) -> None:
    assert reader_date.today_in(zone, now=now) == day


def test_the_zone_database_is_installed() -> None:
    """Without a zone database `today_in` reads every zone as unknown and puts every reader on the server's
    date, silently. Renamed zones that browsers still send (Asia/Calcutta) are missing from current Debian
    and Ubuntu systems; the `tzdata` package, a direct dependency since Dagster left, supplies them
    (GH #190; key_facts "The zone database").

    The system's database is switched off, so only the package can answer: on a host whose system still has
    the legacy links the test would otherwise pass without it."""
    import zoneinfo

    system_path = zoneinfo.TZPATH
    zoneinfo.reset_tzpath(to=[])
    zoneinfo.ZoneInfo.clear_cache()
    try:
        for zone in ("Australia/Sydney", "America/New_York", "Europe/London", "Asia/Calcutta"):
            zoneinfo.ZoneInfo(zone)
    finally:
        zoneinfo.reset_tzpath(to=system_path)
        zoneinfo.ZoneInfo.clear_cache()


@pytest.mark.parametrize(
    "zone",
    [
        None,
        "",
        " ",
        "Mars/Olympus_Mons",
        "America",  # a folder of the database, not a zone
        "../../etc/passwd",
        "/etc/passwd",
        "C:/Windows/win.ini",
        "America/New_York\x00",
        "zone.tab",
        "__init__.py",
        "+11:00",
        "Z" * 100_000,
        "\ud800",
    ],
)
def test_anything_else_is_no_zone_and_never_raises(zone) -> None:
    assert reader_date.today_in(zone, now=SYDNEY_MORNING) is None


# --- the history tools ------------------------------------------------------------------------------------


@pytest.fixture
def logged(monkeypatch: pytest.MonkeyPatch) -> list[date]:
    """The day each read was logged on, by the tools' own code down to the write."""
    days: list[date] = []

    def add_read_event(_work_id: object, *, completed: date, **_rest: object) -> dict:
        days.append(completed)
        return {"read_number": 1, "already_logged": False, "title": "Emberwing"}

    monkeypatch.setattr(server.two_phase, "enrich_fast", lambda *_args: ("work-1", False))
    monkeypatch.setattr(server.two_phase, "add_read_event", add_read_event)
    monkeypatch.setattr(server, "get_required_user_id", lambda: USER)
    return days


@pytest.fixture
def catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """What update_reading_status looks up before it logs: one work, on no list."""
    from unittest.mock import MagicMock

    manager = MagicMock()
    manager.get_session.return_value.__enter__.return_value.get.return_value.title = "Emberwing"
    monkeypatch.setattr(server, "db_manager", manager)
    monkeypatch.setattr(server.toread, "active_entry", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(server.two_phase, "find_existing_work", lambda *_args: "work-1")


def _add(**when: object) -> str:
    return server.add_book_to_history("Emberwing", "Jamie Carrow", format="paperback", **when)


def _update(**when: object) -> str:
    return server.update_reading_status("Emberwing", "Jamie Carrow", "read", format="paperback", **when)


# A turn whose reader names the format, so the read is logged on the first call (GH #429): these are about the date.
SAID = "I read it in paperback"

# The reader's day beside the server's: ahead of it, behind it, and the same.
AROUND = [date.today() + timedelta(days=offset) for offset in (1, -1, 0)]


@pytest.mark.parametrize("tool", [_add, _update])
@pytest.mark.parametrize("today", AROUND, ids=["ahead", "behind", "same"])
def test_the_tools_default_and_limit_are_the_turns_date(logged, catalog, tool, today) -> None:
    tomorrow = today + timedelta(days=1)
    with as_turn(None, None, reader_message=SAID, today=today):
        assert "Error" not in tool()
        assert "Error" not in tool(date_completed=today.isoformat())
        assert "Error" not in tool(date_completed=(today - timedelta(days=1)).isoformat())
        assert tool(date_completed=tomorrow.isoformat()) == f"Error: date_completed {tomorrow} is in the future."
    assert logged == [today, today, today - timedelta(days=1)]


@pytest.mark.parametrize("tool", [_add, _update])
def test_outside_a_turn_the_tools_go_by_the_servers_date(logged, catalog, tool) -> None:
    """The command line."""
    today = date.today()
    assert "Error" not in tool()
    assert "is in the future" in tool(date_completed=(today + timedelta(days=1)).isoformat())
    assert logged == [today]


def test_a_year_is_measured_by_the_readers_calendar_as_well(logged, catalog) -> None:
    """New Year's morning in Sydney, the old year's last day on the server, and the other way round."""
    with as_turn(None, None, reader_message=SAID, today=date(2027, 1, 1)):
        assert "Error" not in _update(year=2027)
    with as_turn(None, None, reader_message=SAID, today=date(2025, 12, 31)):
        assert _update(year=2026) == "Error: year must be between 1900 and 2025; got 2026."
    assert logged == [date(2027, 1, 1)]


# --- a turn through the web endpoint ----------------------------------------------------------------------


class ServerClock(datetime):
    at = SYDNEY_MORNING

    @classmethod
    def now(cls, tz=None) -> datetime:
        return cls.at.astimezone(tz)


@pytest.fixture
def mesh(monkeypatch: pytest.MonkeyPatch) -> GeminiHarness:
    harness = GeminiHarness()
    harness.install(monkeypatch)
    monkeypatch.setattr(
        transcript,
        "get_or_create_active_conversation",
        lambda: TurnContext(conversation_id=CONVERSATION, history=HISTORY_USER_FIRST),
    )
    monkeypatch.setattr(transcript, "thread_items", lambda _conversation_id: [])
    return harness


@pytest.fixture
def client(mesh: GeminiHarness, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """The web app on the server's clock, which is in UTC."""

    class ServerDate(date):
        @classmethod
        def today(cls) -> date:
            return ServerClock.at.date()

    monkeypatch.setattr(ServerClock, "at", SYDNEY_MORNING)
    monkeypatch.setattr(reader_date, "datetime", ServerClock)
    monkeypatch.setattr(turn_context, "date", ServerDate)
    monkeypatch.setattr(budgets, "chat_turn_allowed", lambda _user_id: (True, ""))
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=UUID(str(USER)), email="reader@example.test"),
    )
    yield TestClient(api_main.app)


def _send(client: TestClient, message: str, **fields: object) -> str:
    answer = client.post("/api/chat", json={"message": message, **fields})
    assert answer.status_code == 200, answer.text
    assert "event: done" in answer.text and "event: error" not in answer.text
    return answer.text


def _told(mesh: GeminiHarness, agent: str) -> str:
    return next(r.contents[-1][1][-1] for r in mesh.received() if r.agent == agent)


@pytest.mark.parametrize(
    ("at", "zone", "today"),
    [
        (SYDNEY_MORNING, {"time_zone": "Australia/Sydney"}, date(2026, 12, 29)),
        (NEW_YORK_EVENING, {"time_zone": "America/New_York"}, date(2026, 12, 28)),
        # An old client, one that cannot say, and one that says something else: as before, the server's.
        (SYDNEY_MORNING, {}, date(2026, 12, 28)),
        (SYDNEY_MORNING, {"time_zone": None}, date(2026, 12, 28)),
        (SYDNEY_MORNING, {"time_zone": "Mars/Olympus_Mons"}, date(2026, 12, 28)),
    ],
    ids=["sydney", "new_york", "not_sent", "null", "unknown"],
)
def test_a_turn_runs_on_the_readers_date_from_the_agents_to_the_log(
    client, mesh, logged, caplog, at, zone, today
) -> None:
    """Both agents are told it, a read with no date is logged on it, "last night" is the day before it,
    and the day after it is refused. The zone itself goes nowhere."""
    caplog.set_level(logging.DEBUG)
    ServerClock.at = at
    book = {"title": "Emberwing", "author": "Jamie Carrow", "format": "paperback"}
    dates = [{}, {"date_completed": str(today - timedelta(days=1))}, {"date_completed": str(today + timedelta(days=1))}]
    mesh.script(
        "Librarian",
        [
            CallTools((("Explorer", {"request": "new this month"}),), 10, 1),
            *(CallTools((("add_book_to_history", {**book, **when}),), 10, 1) for when in dates),
            Reply(REPLY, 10, 1),
        ],
    )
    mesh.script("Explorer", [Reply("[]", 10, 1)])

    body = _send(client, "I finished the paperback last night", **zone)

    assert date_line(today) in _told(mesh, "Librarian") and date_line(today) in _told(mesh, "Explorer")
    assert logged == [today, today - timedelta(days=1)]
    answers = [
        part
        for role, parts in [r for r in mesh.received() if r.agent == "Librarian"][-1].contents
        for part in parts
        if part.startswith("function_response add_book_to_history")
    ]
    assert len(answers) == 3 and f"{today + timedelta(days=1)} is in the future" in answers[2]
    assert [(role, content) for _id, role, content, _turn in mesh.stored] == [
        ("user", "I finished the paperback last night"),
        ("assistant", REPLY),
    ]
    if name := zone.get("time_zone"):
        for place in (caplog.text, body, repr(mesh.stored), repr(mesh.received()), repr(mesh.rows)):
            assert name not in place and name.split("/")[1] not in place


def test_the_zone_of_one_message_does_not_stay_for_the_next(client, mesh) -> None:
    """A reader who travels, or who writes from a second device, is told the day of that device."""
    mesh.script("Librarian", [Reply(REPLY, 10, 1)] * 3)
    for zone in ({"time_zone": "Australia/Sydney"}, {"time_zone": "Europe/London"}, {}):
        _send(client, "hi", **zone)
    told = [r.contents[-1][1][-1] for r in mesh.received()]
    assert [date_line(date(2026, 12, day)) in text for text, day in zip(told, (29, 28, 28), strict=True)] == [True] * 3


# --- a read the chat logged on the reader's date ------------------------------------------------------------


@pytest.mark.parametrize(("ahead", "accepted"), [(0, True), (1, True), (2, False)])
def test_a_history_entry_dated_the_readers_today_can_still_be_edited(ahead, accepted) -> None:
    """The edit page sends an entry's date back unchanged with a new rating. It names no zone, so the
    limit is the latest date it can be anywhere, as on the To Read page."""
    latest = datetime.now(UTC).date() + timedelta(days=ahead)
    if accepted:
        assert api_main.HistoryUpdate(date_completed=latest, rating=5).date_completed == latest
    else:
        with pytest.raises(ValueError, match="cannot be in the future"):
            api_main.HistoryUpdate(date_completed=latest)
