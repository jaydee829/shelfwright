"""pitches.service rules that need no database (GH #163): the cooldown setting, the
row-state table, and the exclusion SQL compiled with the Postgres dialect. The executed
behavior is pinned in test/integration/test_pitch_service_db.py (db_integration)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.pitches import service


def _sql(stmt) -> str:
    return " ".join(str(stmt.compile(dialect=postgresql.dialect())).split())


def test_cooldown_defaults_to_60_days(monkeypatch):
    monkeypatch.delenv("PITCH_COOLDOWN_DAYS", raising=False)
    assert service.pitch_cooldown_days() == 60


def test_cooldown_env_override(monkeypatch):
    monkeypatch.setenv("PITCH_COOLDOWN_DAYS", "14")
    assert service.pitch_cooldown_days() == 14


@pytest.mark.parametrize("raw", ["", "sixty", "0", "-5", "1.5", " "])
def test_cooldown_env_invalid_falls_back(monkeypatch, raw):
    monkeypatch.setenv("PITCH_COOLDOWN_DAYS", raw)
    assert service.pitch_cooldown_days() == 60


@pytest.mark.parametrize(
    "pitch_status,entry_state,expected",
    [
        # the list wins: an active entry is shown whatever the pitch says
        ("Suggested", "saved", "saved"),
        ("Suggested", "reading", "reading"),
        ("Dismissed", "saved", "saved"),
        ("Dismissed", "reading", "reading"),
        ("Cleared", "saved", "saved"),
        ("Read", "reading", "reading"),
        # no active entry: a dismissal shows, even over an older finished or removed entry
        ("Dismissed", None, "dismissed"),
        ("Dismissed", "removed", "dismissed"),
        ("Dismissed", "finished", "dismissed"),
        # finished: the most recent entry was finished, or a history write resolved the pitch
        ("Suggested", "finished", "finished"),
        ("Read", "finished", "finished"),
        ("Read", None, "finished"),
        ("Read", "removed", "finished"),
        ("Cleared", "finished", "finished"),
        # everything else is undecided; removing from the list is neutral
        ("Suggested", None, "none"),
        ("Suggested", "removed", "none"),
        ("Cleared", None, "none"),
        ("Cleared", "removed", "none"),
        ("Removed", None, "none"),
        ("Removed", "removed", "none"),
        ("Accepted", None, "none"),
        ("Already Read", None, "none"),
    ],
)
def test_row_state(pitch_status, entry_state, expected):
    assert service.row_state(pitch_status, entry_state) == expected


def test_row_state_only_yields_known_states():
    statuses = ("Suggested", "Dismissed", "Cleared", "Read", "Removed", "Accepted", "Already Read")
    entry_states = (None, "saved", "reading", "finished", "removed")
    seen = {service.row_state(s, e) for s in statuses for e in entry_states}
    assert seen == set(service.ROW_STATES)
    assert set(service.OUTCOMES) == set(service.ROW_STATES)


def test_latest_dismissed_sql_is_user_scoped_and_compares_against_newer_rows():
    sql = _sql(service._latest_dismissed_select(uuid4()))
    assert "suggestions.status = %(status_1)s" in sql
    assert "suggestions.user_id = %(user_id_1)s::UUID" in sql
    # the anti-join: no row for the same user and work that sorts later by (suggested_at, id)
    assert "NOT (EXISTS" in sql
    assert "suggestions_1.user_id = suggestions.user_id" in sql
    assert "suggestions_1.work_id = suggestions.work_id" in sql
    assert "(suggestions_1.suggested_at, suggestions_1.id) > (suggestions.suggested_at, suggestions.id)" in sql
    # no expiry on a dismissal: nothing in this statement compares against a cutoff
    assert ">=" not in sql


def test_latest_dismissed_sql_binds_dismissed():
    compiled = service._latest_dismissed_select(uuid4()).compile(dialect=postgresql.dialect())
    assert compiled.params["status_1"] == "Dismissed"


def test_cooling_sql_is_user_scoped_suggested_and_bounded_by_the_cutoff():
    cutoff = datetime(2026, 10, 11, tzinfo=UTC)
    stmt = service._cooling_select(uuid4(), cutoff)
    sql = _sql(stmt)
    assert "suggestions.user_id = %(user_id_1)s::UUID" in sql
    assert "suggestions.status = %(status_1)s" in sql
    assert "suggestions.suggested_at >= %(suggested_at_1)s" in sql
    params = stmt.compile(dialect=postgresql.dialect()).params
    assert params["status_1"] == "Suggested"
    assert params["suggested_at_1"] == cutoff


@pytest.mark.parametrize("builder", ["_latest_dismissed_select", "_cooling_select"])
def test_single_work_form_adds_the_work_filter(builder):
    args = (uuid4(),) if builder == "_latest_dismissed_select" else (uuid4(), datetime(2026, 1, 1, tzinfo=UTC))
    wide = _sql(getattr(service, builder)(*args))
    narrow = _sql(getattr(service, builder)(*args, work_id=uuid4()))
    assert "suggestions.work_id = %(work_id_1)s::UUID" not in wide
    assert "suggestions.work_id = %(work_id_1)s::UUID" in narrow


# --- the re-read mark on a chat row (GH #282) ------------------------------------------------------
#
# The row says a pick is a re-read when the reader had finished it (or a duplicate work of it)
# on or before the day it was pitched: a book finished after it was pitched was new when
# offered. The history lookup is `completion_dates`, shared with present_recommendations; it
# is executed for real in test/integration/test_pitch_service_db.py.

_PITCHED = datetime(2026, 1, 15, 9, 0, tzinfo=UTC)


def _turn_rows(monkeypatch, pitches_and_titles, dates):
    """recommendations_for_turns over a mocked session whose row query yields the given
    (work, turn, title) pitches, all pitched on _PITCHED; returns (session, the lookup mock)."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    session = MagicMock()
    session.execute.return_value.all.return_value = [
        (SimpleNamespace(id=uuid4(), work_id=work, turn_id=turn, status="Suggested", suggested_at=_PITCHED), title)
        for work, turn, title in pitches_and_titles
    ]
    monkeypatch.setattr(service, "_authors_by_work", lambda s, ids: {wid: [] for wid in ids})
    monkeypatch.setattr(service, "_entries_by_work", lambda s, user, ids: {})
    lookup = MagicMock(return_value=dates)
    monkeypatch.setattr(service, "completion_dates", lookup)
    return session, lookup


def test_a_row_is_marked_only_for_a_finish_on_or_before_the_day_it_was_pitched(monkeypatch):
    from datetime import date

    turn, old, after, both, same_day, fresh = uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    me = uuid4()
    session, lookup = _turn_rows(
        monkeypatch,
        [(w, turn, t) for w, t in ((old, "Old"), (after, "After"), (both, "Both"), (same_day, "Same"), (fresh, "New"))],
        {
            old: [date(2021, 5, 3)],
            # pitched in January, saved, finished in March: new when it was offered
            after: [date(2026, 3, 1)],
            # read long ago and again after the pitch: the earlier read still marks it
            both: [date(2019, 4, 4), date(2026, 3, 1)],
            same_day: [date(2026, 1, 15)],
        },
    )

    items = service.recommendations_for_turns(session, user_id=me, turn_ids=[turn])[turn]

    assert [(i["title"], i["finished_on"]) for i in items] == [
        ("Old", "2021-05-03"),
        ("After", None),
        ("Both", "2019-04-04"),
        ("Same", "2026-01-15"),
        ("New", None),
    ]
    lookup.assert_called_once()
    _session, user_id, work_ids = lookup.call_args.args
    assert user_id == me and set(work_ids) == {old, after, both, same_day, fresh}


def test_rows_of_many_turns_look_up_history_once(monkeypatch):
    turns = [uuid4() for _ in range(4)]
    rows = [(uuid4(), t, f"Book {i}") for i, t in enumerate(turns)]
    session, lookup = _turn_rows(monkeypatch, rows, {})

    result = service.recommendations_for_turns(session, user_id=uuid4(), turn_ids=turns)

    assert lookup.call_count == 1
    assert all(item["finished_on"] is None for items in result.values() for item in items)


def _one_pitch(monkeypatch, dates):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    session = MagicMock()
    session.execute.return_value.scalar_one.return_value = "Old Read"
    monkeypatch.setattr(service, "_authors_by_work", lambda s, ids: {wid: [] for wid in ids})
    monkeypatch.setattr(service, "_entries_by_work", lambda s, user, ids: {})
    lookup = MagicMock(return_value=dates)
    monkeypatch.setattr(service, "completion_dates", lookup)
    work = next(iter(dates), uuid4())
    pitch = SimpleNamespace(id=uuid4(), user_id=uuid4(), work_id=work, status="Suggested", suggested_at=_PITCHED)
    return session, lookup, pitch


def test_rec_item_uses_the_history_it_is_given_and_looks_up_none(monkeypatch):
    from datetime import date

    work = uuid4()
    session, lookup, pitch = _one_pitch(monkeypatch, {work: [date(2020, 1, 2)]})

    item = service.rec_item(session, pitch, history={work: [date(2021, 5, 3), date(2026, 6, 1)]})

    assert item["finished_on"] == "2021-05-03"  # the finish after the pitch does not count
    assert service.rec_item(session, pitch, history={})["finished_on"] is None
    lookup.assert_not_called()


def test_rec_item_looks_up_history_when_none_is_given(monkeypatch):
    from datetime import date

    work = uuid4()
    session, lookup, pitch = _one_pitch(monkeypatch, {work: [date(2020, 1, 2)]})
    assert service.rec_item(session, pitch)["finished_on"] == "2020-01-02"
    lookup.assert_called_once_with(session, pitch.user_id, [work])


@pytest.mark.parametrize(
    "dates,day,expected",
    [
        ([], "2026-01-15", None),
        (["2021-05-03"], "2026-01-15", "2021-05-03"),
        (["2026-01-15"], "2026-01-15", "2026-01-15"),
        (["2026-01-16"], "2026-01-15", None),
        (["2019-04-04", "2021-05-03", "2026-03-01"], "2026-01-15", "2021-05-03"),
    ],
)
def test_latest_on_or_before(dates, day, expected):
    from datetime import date

    found = service.latest_on_or_before([date.fromisoformat(d) for d in dates], date.fromisoformat(day))
    assert found == (None if expected is None else date.fromisoformat(expected))


def test_the_history_query_collects_every_finish_per_matching_work():
    reader, work = uuid4(), uuid4()
    sql = _sql(service.completions_select(reader, [work]))
    assert "array_agg(reading_history.date_completed)" in sql
    assert "reading_history.user_id = %(user_id_1)s" in sql
    assert sql.endswith("GROUP BY works_1.id, works_2.id")


def test_the_pitch_day_is_the_utc_date_whatever_offset_the_datetime_carries(monkeypatch):
    """ADR-100: the bound is the pitch's UTC date. 23:30 on Jan 14 at UTC-5 is Jan 15 in UTC,
    so a finish on Jan 15 is on the pitch day and marks the row."""
    from datetime import date, timedelta, timezone

    work = uuid4()
    session, _lookup, pitch = _one_pitch(monkeypatch, {work: [date(2026, 1, 15)]})
    pitch.suggested_at = datetime(2026, 1, 14, 23, 30, tzinfo=timezone(timedelta(hours=-5)))
    assert service.rec_item(session, pitch, history={work: [date(2026, 1, 15)]})["finished_on"] == "2026-01-15"
    # and the other way: 00:30 on Jan 16 at UTC+5 is still Jan 15 in UTC
    pitch.suggested_at = datetime(2026, 1, 16, 0, 30, tzinfo=timezone(timedelta(hours=5)))
    assert service.rec_item(session, pitch, history={work: [date(2026, 1, 16)]})["finished_on"] is None
