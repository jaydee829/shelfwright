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


# --- a re-pitched row stays under its reply until the new reply is stored (GH #293) -------------
#
# The tool commits a pitch in its own transaction and the reply is stored later, in another.
# A row moved by the tool belongs to no reply if the turn dies in between, and the card the
# reader already had is gone. So `record_pitch` leaves an existing row where it is shown, and
# `move_to_reply` moves it in the transaction that stores the reply. Executed for real in
# test/integration/test_pitch_service_db.py and test_chat_api.py.

_NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


def _shown_row(**columns):
    """A 'Suggested' row that sits under an earlier reply, with reasons from that pitch."""
    from types import SimpleNamespace

    values = {
        "id": uuid4(),
        "turn_id": uuid4(),
        "turn_position": 4,
        "conversation_id": uuid4(),
        "suggested_at": datetime(2026, 12, 1, tzinfo=UTC),
        "justification": "An older reason.",
        "because_tropes": ["Heist"],
        "because_title": "An Old Favourite",
    }
    return SimpleNamespace(**{**values, **columns})


def _repitch(monkeypatch, row, **overrides):
    from unittest.mock import MagicMock

    monkeypatch.setattr(service, "_suggested_row", lambda session, user_id, work_id: row)
    session = MagicMock()
    arguments = {
        "user_id": uuid4(),
        "work_id": uuid4(),
        "justification": "A new reason.",
        "conversation_id": uuid4(),
        "turn_id": uuid4(),
        "turn_position": 0,
        "now": _NOW,
    }
    return service.record_pitch(session, **{**arguments, **overrides}), session


@pytest.mark.parametrize("turn_id", [uuid4(), None], ids=["a later turn", "no turn (CLI, Claude backend)"])
def test_a_repitch_refreshes_the_pitch_and_leaves_the_row_under_its_reply(monkeypatch, turn_id):
    row = _shown_row()
    shown_under = (row.turn_id, row.turn_position, row.conversation_id)

    (returned, created), session = _repitch(monkeypatch, row, turn_id=turn_id)

    assert created is False and returned is row
    assert (row.turn_id, row.turn_position, row.conversation_id) == shown_under
    # the cooldown restarts and the latest pitch's words replace the old ones, as before
    assert (row.suggested_at, row.justification) == (_NOW, "A new reason.")
    assert (row.because_tropes, row.because_title) == (None, None)
    session.flush.assert_called_once_with()


@pytest.mark.parametrize(("known_to_the_turn", "kept"), [(True, True), (False, False)])
def test_a_bare_retry_keeps_the_reasons_only_in_the_turn_that_repitched_the_row(monkeypatch, known_to_the_turn, kept):
    """The same-turn rule for a row that has not moved yet: the turn knows it re-pitched the
    row (`repitched`), the row's own turn id still names the earlier reply."""
    row = _shown_row()
    repitched = {row.id} if known_to_the_turn else set()

    _repitch(monkeypatch, row, justification="Shorter.", because_supplied=False, repitched=repitched)

    assert (row.because_tropes, row.because_title) == ((["Heist"], "An Old Favourite") if kept else (None, None))
    assert row.justification == "Shorter."


def test_with_no_turn_there_is_no_same_turn_even_for_a_listed_row(monkeypatch):
    row = _shown_row()
    _repitch(monkeypatch, row, turn_id=None, because_supplied=False, repitched={row.id})
    assert (row.because_tropes, row.because_title) == (None, None)


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def first(self):
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


class _ScriptedSession:
    """Answers each execute() with the next scripted result."""

    def __init__(self, *results):
        self._results = list(results)

    def execute(self, _statement):
        return _Rows(self._results.pop(0))


@pytest.mark.parametrize(
    ("in_a_turn", "repitched_in_it", "expected"),
    [(True, True, None), (True, False, "cooldown"), (False, True, "cooldown")],
)
def test_a_row_this_turn_repitched_is_not_inside_its_own_cooldown(monkeypatch, in_a_turn, repitched_in_it, expected):
    """A second present call in the turn (the retry) must not be refused by the cooldown the
    first call restarted, although the row still carries the earlier reply's turn id."""
    monkeypatch.setattr(service.toread, "active_entry", lambda session, user_id, work_id: None)
    work_id, pitch_id = uuid4(), uuid4()
    session = _ScriptedSession([], [(work_id, uuid4(), pitch_id)])  # not dismissed; one cooling row

    reason = service.block_reason(
        session,
        user_id=uuid4(),
        work_id=work_id,
        turn_id=uuid4() if in_a_turn else None,
        repitched={pitch_id} if repitched_in_it else (),
        now=_NOW,
    )

    assert reason == expected


# --- the Not for me hold, read with its row locked (GH #392) ----------------------------------------


def test_the_latest_status_query_is_one_readers_one_work_newest_first():
    reader, work = uuid4(), uuid4()
    stmt = service._latest_status_select(reader, work)
    sql = _sql(stmt)
    assert sql.startswith("SELECT suggestions.status FROM suggestions")
    assert "suggestions.user_id = %(user_id_1)s::UUID AND suggestions.work_id = %(work_id_1)s::UUID" in sql
    # the order "latest" means everywhere: _latest_dismissed_select's anti-join and clear_dismissal
    assert sql.endswith("ORDER BY suggestions.suggested_at DESC, suggestions.id DESC LIMIT %(param_1)s")
    params = stmt.compile(dialect=postgresql.dialect()).params
    assert (params["user_id_1"], params["work_id_1"], params["param_1"]) == (reader, work, 1)
    # no status filter: the row is locked whatever it says, so a later Not for me must wait
    assert "status =" not in sql


class _RecordingSession(_ScriptedSession):
    def __init__(self, *results):
        super().__init__(*results)
        self.statements: list = []

    def execute(self, statement):
        self.statements.append(statement)
        return super().execute(statement)


@pytest.mark.parametrize(
    ("latest", "listed", "expected"),
    [(None, False, False), ("Suggested", False, False), ("Cleared", False, False), ("Dismissed", False, True)]
    + [("Dismissed", True, False)],
    ids=["no_pitch", "latest_suggested", "latest_cleared", "latest_dismissed", "dismissed_but_on_the_list"],
)
@pytest.mark.parametrize("lock", [False, True])
def test_dismissal_holds_is_the_latest_row_and_not_on_the_list(monkeypatch, latest, listed, expected, lock):
    asked: list = []

    def active_entry(_session, *, user_id, work_id):
        asked.append(work_id)
        return object() if listed else None

    monkeypatch.setattr(service.toread, "active_entry", active_entry)
    work_id = uuid4()
    session = _RecordingSession([] if latest is None else [(latest,)])

    assert service.dismissal_holds(session, user_id=uuid4(), work_id=work_id, lock=lock) is expected
    (statement,) = session.statements
    assert _sql(statement).endswith("FOR UPDATE") is lock
    # the list is asked only once the pitch row has been read (and, with lock, locked)
    assert asked == ([work_id] if latest == "Dismissed" else [])


def test_block_reason_and_the_hold_share_one_rule(monkeypatch):
    """A dismissed latest row is "dismissed" for block_reason exactly when dismissal_holds says so."""
    monkeypatch.setattr(service.toread, "active_entry", lambda _session, *, user_id, work_id: None)
    work_id = uuid4()
    assert service.block_reason(_ScriptedSession([("Dismissed",)]), user_id=uuid4(), work_id=work_id) == "dismissed"
    assert service.dismissal_holds(_ScriptedSession([("Dismissed",)]), user_id=uuid4(), work_id=work_id)
    # a newer row in another state is the latest: neither holds, and block_reason goes on to the cooldown
    assert service.block_reason(_ScriptedSession([("Cleared",)], []), user_id=uuid4(), work_id=work_id) is None
    assert not service.dismissal_holds(_ScriptedSession([("Cleared",)]), user_id=uuid4(), work_id=work_id)


def test_the_cooling_query_also_yields_the_pitch_id():
    sql = _sql(service._cooling_select(uuid4(), _NOW))
    assert sql.startswith("SELECT suggestions.work_id, suggestions.turn_id, suggestions.id FROM suggestions")


def test_the_move_is_one_readers_one_pitch():
    user_id, pitch_id, conversation_id, turn_id = uuid4(), uuid4(), uuid4(), uuid4()
    stmt = service._move_stmt(user_id, pitch_id, conversation_id=conversation_id, turn_id=turn_id, position=2)
    compiled = stmt.compile(dialect=postgresql.dialect())
    sql = " ".join(str(compiled).split())
    assert sql.startswith("UPDATE suggestions SET ")
    assert "WHERE suggestions.id = %(id_1)s::UUID AND suggestions.user_id = %(user_id_1)s::UUID" in sql
    assert compiled.params == {
        "conversation_id": conversation_id,
        "turn_id": turn_id,
        "turn_position": 2,
        "id_1": pitch_id,
        "user_id_1": user_id,
    }


def _move_session(dialect="postgresql", *, lock_timeout="0", rows_per_move=1):
    """A session that answers the lock_timeout read with `lock_timeout` and every UPDATE
    with `rows_per_move` rows."""
    from unittest.mock import MagicMock

    session = MagicMock()
    session.get_bind.return_value.dialect.name = dialect
    session.execute.return_value.scalar.return_value = lock_timeout
    session.execute.return_value.rowcount = rows_per_move
    return session


def _is_move(call) -> bool:
    return str(call.args[0]).startswith("UPDATE suggestions")


def test_move_to_reply_takes_the_presenting_lock_then_moves_each_pitch():
    """The lock a presenting call holds: without it this transaction and another tab's
    presenting call could take the same pitch rows in opposite orders."""
    from agentic_librarian.db.get_or_create import ADVISORY_XACT_LOCK

    session = _move_session()
    user_id, conversation_id, turn_id = uuid4(), uuid4(), uuid4()
    first, second = uuid4(), uuid4()

    service.move_to_reply(
        session, user_id=user_id, conversation_id=conversation_id, turn_id=turn_id, positions={first: 0, second: 3}
    )

    calls = session.execute.call_args_list
    lock_at = [c.args for c in calls].index(
        (ADVISORY_XACT_LOCK, {"namespace": service.PRESENT_LOCK_NAMESPACE, "key": str(user_id)})
    )
    assert service.PRESENT_LOCK_NAMESPACE == 163
    moves = [c for c in calls if _is_move(c)]
    assert all(calls.index(move) > lock_at for move in moves)
    moved = [call.args[0].compile(dialect=postgresql.dialect()).params for call in moves]
    assert [(p["id_1"], p["turn_position"], p["turn_id"], p["conversation_id"], p["user_id_1"]) for p in moved] == [
        (first, 0, turn_id, conversation_id, user_id),
        (second, 3, turn_id, conversation_id, user_id),
    ]


# PR #297 review: storing a reply took no lock before GH #293. The move must not make a
# finished reply wait, without limit, for a presenting call that is slow or stuck elsewhere.


def test_the_move_waits_for_locks_only_so_long_and_puts_the_readers_setting_back():
    """A wait for a lock is not an error, so without a limit a stuck presenting transaction
    in another tab would hold back a reply that is ready to store. The limit is set for the
    move alone: before the first lock is asked for, and put back once the rows are moved
    (SET LOCAL outlives a released savepoint; it lasts to the end of the transaction)."""
    from agentic_librarian.db.get_or_create import ADVISORY_XACT_LOCK

    session = _move_session(lock_timeout="7s")
    user_id, pitch_id = uuid4(), uuid4()

    service.move_to_reply(session, user_id=user_id, conversation_id=uuid4(), turn_id=uuid4(), positions={pitch_id: 0})

    assert service.MOVE_LOCK_TIMEOUT_MS == 2000
    assert _sql(service.LOCK_TIMEOUT_NOW) == "SELECT current_setting('lock_timeout')"
    # the third argument is is_local: true makes it SET LOCAL, gone with the transaction
    assert _sql(service.SET_LOCK_TIMEOUT) == "SELECT set_config('lock_timeout', %(value)s, true)"
    calls = session.execute.call_args_list
    assert [c.args for c in calls if not _is_move(c)] == [
        (service.LOCK_TIMEOUT_NOW,),
        (service.SET_LOCK_TIMEOUT, {"value": "2000ms"}),
        (ADVISORY_XACT_LOCK, {"namespace": service.PRESENT_LOCK_NAMESPACE, "key": str(user_id)}),
        (service.SET_LOCK_TIMEOUT, {"value": "7s"}),
    ]
    # the row updates wait for row locks too: they run inside the limit, before it is put back
    assert [_is_move(c) for c in calls] == [False, False, False, True, False]


def test_a_move_that_times_out_raises_and_leaves_the_setting_to_the_rollback():
    """The caller's savepoint (chat/transcript.py) takes the limit back with the move:
    rolling back to a savepoint cancels a SET LOCAL made after it. Nothing can run in the
    failed transaction anyway, so the function must not try to put the setting back."""
    from agentic_librarian.db.get_or_create import ADVISORY_XACT_LOCK

    session = _move_session()
    statements = []

    def _execute(statement, *args, **kwargs):
        statements.append(statement)
        if statement is ADVISORY_XACT_LOCK:
            raise RuntimeError("canceling statement due to lock timeout")
        return session.execute.return_value

    session.execute.side_effect = _execute

    with pytest.raises(RuntimeError, match="lock timeout"):
        service.move_to_reply(
            session, user_id=uuid4(), conversation_id=uuid4(), turn_id=uuid4(), positions={uuid4(): 0}
        )

    assert statements == [service.LOCK_TIMEOUT_NOW, service.SET_LOCK_TIMEOUT, ADVISORY_XACT_LOCK]


def test_off_postgres_the_move_sets_no_lock_timeout():
    """lock_timeout and advisory locks are Postgres's; another dialect gets the moves only."""
    session = _move_session(dialect="sqlite")

    service.move_to_reply(session, user_id=uuid4(), conversation_id=uuid4(), turn_id=uuid4(), positions={uuid4(): 0})

    assert [_is_move(c) for c in session.execute.call_args_list] == [True]


@pytest.mark.parametrize(("rows_per_move", "warned"), [(1, False), (0, True)])
def test_a_noted_row_that_did_not_move_is_reported(caplog, rows_per_move, warned):
    """PR #297 review: the UPDATE matches nothing when the row is gone (a works merge) or is
    not this reader's. The reply then names a book whose card did not come with it; say so."""
    session = _move_session(rows_per_move=rows_per_move)
    turn_id = uuid4()

    with caplog.at_level("WARNING", logger=service.logger.name):
        service.move_to_reply(
            session, user_id=uuid4(), conversation_id=uuid4(), turn_id=turn_id, positions={uuid4(): 0, uuid4(): 1}
        )

    expected = [f"moved 0 of the 2 re-pitched rows noted for the reply of turn {turn_id}"] if warned else []
    assert [r.getMessage() for r in caplog.records] == expected


def test_move_to_reply_with_nothing_to_move_runs_no_statement():
    from unittest.mock import MagicMock

    session = MagicMock()
    service.move_to_reply(session, user_id=uuid4(), conversation_id=uuid4(), turn_id=uuid4(), positions={})
    session.execute.assert_not_called()


def test_a_pick_counts_as_read_when_the_read_copys_author_is_spelled_another_way():
    """The catalog can hold one book twice under two spellings of its author; the reader
    finished one copy and is shown the other. Authors are compared as the scouts compare
    them, so since GH #300 "CG Drews" is "C.G. Drews" here too, and "Jo Walton" is still
    not "J. O. Walton"."""
    from datetime import date
    from unittest.mock import MagicMock

    pick, other_pick, read = uuid4(), uuid4(), uuid4()
    day = date(2026, 3, 1)
    session = MagicMock()
    session.execute.return_value.all.return_value = [
        (pick, read, [day], ["CG Drews"], ["C.G. Drews"]),
        (other_pick, read, [day], ["Jo Walton"], ["J. O. Walton"]),
    ]

    assert service.completion_dates(session, uuid4(), [pick, other_pick]) == {pick: [day]}
