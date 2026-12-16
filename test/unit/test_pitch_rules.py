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
# The row says a pick is a re-read when the reader has finished it (or a duplicate work of
# it), judged against their history when the row is shown. The history lookup is
# `latest_completions`, shared with present_recommendations; it is executed for real in
# test/integration/test_pitch_service_db.py.


def _turn_rows(monkeypatch, pitches_and_titles, completions):
    """recommendations_for_turns over a mocked session whose row query yields the given
    (pitch, title) pairs; returns (result, the latest_completions mock)."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    session = MagicMock()
    session.execute.return_value.all.return_value = [
        (SimpleNamespace(id=uuid4(), work_id=work, turn_id=turn, status="Suggested"), title)
        for work, turn, title in pitches_and_titles
    ]
    monkeypatch.setattr(service, "_authors_by_work", lambda s, ids: {wid: [] for wid in ids})
    monkeypatch.setattr(service, "_entries_by_work", lambda s, user, ids: {})
    latest = MagicMock(return_value=completions)
    monkeypatch.setattr(service, "latest_completions", latest)
    return session, latest


def test_rows_carry_the_date_the_reader_last_finished_the_book(monkeypatch):
    from datetime import date

    turn, reread, fresh = uuid4(), uuid4(), uuid4()
    me = uuid4()
    session, latest = _turn_rows(
        monkeypatch, [(reread, turn, "Old Read"), (fresh, turn, "New Book")], {reread: date(2021, 5, 3)}
    )

    items = service.recommendations_for_turns(session, user_id=me, turn_ids=[turn])[turn]

    assert [(i["title"], i["finished_on"]) for i in items] == [("Old Read", "2021-05-03"), ("New Book", None)]
    latest.assert_called_once()
    _session, user_id, work_ids = latest.call_args.args
    assert user_id == me and set(work_ids) == {reread, fresh}


def test_rows_of_many_turns_look_up_history_once(monkeypatch):
    turns = [uuid4() for _ in range(4)]
    rows = [(uuid4(), t, f"Book {i}") for i, t in enumerate(turns)]
    session, latest = _turn_rows(monkeypatch, rows, {})

    result = service.recommendations_for_turns(session, user_id=uuid4(), turn_ids=turns)

    assert latest.call_count == 1
    assert all(item["finished_on"] is None for items in result.values() for item in items)


def test_rec_item_uses_the_completions_it_is_given_and_looks_up_none(monkeypatch):
    from datetime import date
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    work = uuid4()
    session = MagicMock()
    session.execute.return_value.scalar_one.return_value = "Old Read"
    monkeypatch.setattr(service, "_authors_by_work", lambda s, ids: {wid: [] for wid in ids})
    monkeypatch.setattr(service, "_entries_by_work", lambda s, user, ids: {})
    latest = MagicMock(return_value={work: date(2020, 1, 2)})
    monkeypatch.setattr(service, "latest_completions", latest)
    pitch = SimpleNamespace(id=uuid4(), user_id=uuid4(), work_id=work, status="Suggested")

    assert service.rec_item(session, pitch, completions={work: date(2021, 5, 3)})["finished_on"] == "2021-05-03"
    latest.assert_not_called()
    assert service.rec_item(session, pitch)["finished_on"] == "2020-01-02"
    latest.assert_called_once_with(session, pitch.user_id, [work])
