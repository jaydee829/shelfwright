"""toread.service against real Postgres (GH #160/#129). Each test asserts every column the
function promises to touch, that nothing else on the row moved, and that no transition
ever writes reading_history."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import Suggestions, ToRead
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.toread import service
from test.integration.toread_helpers import (
    history_count,
    make_suggestion,
    make_user,
    make_work,
    snapshot,
    suggestion_status,
)

pytestmark = pytest.mark.db_integration

_BLOCK_TIMEOUT_S = 15
ME = DEFAULT_USER_ID


@pytest.fixture
def manager(db_url):
    m = DatabaseManager(db_url)
    yield m
    m.engine.dispose()


@pytest.fixture
def session(manager):
    """One committed-per-step session: tests commit between arrange/act/assert so every
    assertion reads what the database actually holds."""
    s = Session(manager.engine)
    yield s
    s.close()


@pytest.fixture
def work_id(session):
    wid = make_work(session, "The Saved Book")
    session.commit()
    return wid


def _backdate(session, entry_id, **columns):
    """Push timestamps into the past so a later bump is unambiguous."""
    session.execute(ToRead.__table__.update().where(ToRead.id == entry_id).values(**columns))
    session.commit()


_OLD = datetime(2026, 1, 1, tzinfo=UTC)


def _saved(session, work_id, *, user_id=ME, source="reader", suggestion_id=None):
    entry, _ = service.save(session, user_id=user_id, work_id=work_id, source=source, suggestion_id=suggestion_id)
    session.commit()
    _backdate(session, entry.id, created_at=_OLD, updated_at=_OLD)
    return entry.id


def _changed(before: dict, after: dict) -> set[str]:
    return {k for k in before if before[k] != after[k]}


# --- save ---------------------------------------------------------------------------------


@pytest.mark.parametrize("source", ["chat", "reader", "import"])
def test_save_creates_a_saved_entry(session, work_id, source):
    before_call = datetime.now(UTC)
    entry, created = service.save(session, user_id=ME, work_id=work_id, source=source)
    session.commit()

    assert created is True
    row = snapshot(session, entry.id)
    assert row["user_id"] == ME
    assert row["work_id"] == work_id
    assert row["source"] == source
    assert row["state"] == "saved"
    assert row["suggestion_id"] is None
    assert row["format"] is None
    assert row["started_at"] is None
    assert row["resolved_at"] is None
    assert row["created_at"] >= before_call
    assert row["updated_at"] == row["created_at"]
    assert history_count(session) == 0


def test_save_twice_returns_same_entry(session, work_id):
    """Review Focus 1, sequential half: the second save is a 'found', never a second row."""
    first_id = _saved(session, work_id, source="chat")
    before = snapshot(session, first_id)

    second, created = service.save(session, user_id=ME, work_id=work_id, source="reader")
    session.commit()

    assert created is False
    assert second.id == first_id
    after = snapshot(session, first_id)
    assert after == before  # source keeps the first origin; nothing bumped
    assert session.execute(select(ToRead)).scalars().all().__len__() == 1
    assert history_count(session) == 0


def test_save_returns_the_reading_entry_unchanged(session, work_id):
    entry_id = _saved(session, work_id)
    service.start(session, user_id=ME, entry_id=entry_id, fmt="audiobook")
    session.commit()
    before = snapshot(session, entry_id)

    again, created = service.save(session, user_id=ME, work_id=work_id, source="chat")
    session.commit()

    assert (again.id, created) == (entry_id, False)
    assert snapshot(session, entry_id) == before


def test_save_links_a_pitch_to_an_unlinked_entry_and_bumps_updated_at(session, work_id):
    entry_id = _saved(session, work_id, source="reader")
    sid = make_suggestion(session, work_id)
    session.commit()
    before = snapshot(session, entry_id)

    entry, created = service.save(session, user_id=ME, work_id=work_id, source="chat", suggestion_id=sid)
    session.commit()

    after = snapshot(session, entry_id)
    assert created is False
    assert entry.id == entry_id
    assert after["suggestion_id"] == sid
    assert after["source"] == "reader"
    assert after["updated_at"] > before["updated_at"]
    assert _changed(before, after) == {"suggestion_id", "updated_at"}


def test_save_keeps_an_existing_pitch_link(session, work_id):
    first = make_suggestion(session, work_id, status="Read")
    entry_id = _saved(session, work_id, source="chat", suggestion_id=first)
    second = make_suggestion(session, work_id)
    session.commit()
    before = snapshot(session, entry_id)

    service.save(session, user_id=ME, work_id=work_id, source="chat", suggestion_id=second)
    session.commit()

    assert snapshot(session, entry_id) == before


@pytest.mark.parametrize("resolved_state", ["finished", "removed"])
def test_save_after_a_resolved_entry_creates_a_new_one(session, work_id, resolved_state):
    old_id = _saved(session, work_id)
    if resolved_state == "finished":
        assert service.mark_finished(session, user_id=ME, work_id=work_id) is True
    else:
        service.remove(session, user_id=ME, entry_id=old_id)
    session.commit()
    before = snapshot(session, old_id)

    fresh, created = service.save(session, user_id=ME, work_id=work_id, source="reader")
    session.commit()

    assert created is True
    assert fresh.id != old_id
    assert snapshot(session, old_id) == before
    assert snapshot(session, fresh.id)["state"] == "saved"


def test_same_work_is_independent_per_user(session, work_id):
    other = make_user(session)
    session.commit()
    mine = _saved(session, work_id)
    theirs = _saved(session, work_id, user_id=other)

    assert mine != theirs
    assert service.active_work_ids(session, user_id=ME) == {work_id}
    assert service.active_work_ids(session, user_id=other) == {work_id}


def test_save_unknown_work_raises_and_leaves_the_session_usable(session, work_id):
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        service.save(session, user_id=ME, work_id=uuid4(), source="reader")
    # The savepoint absorbed the failure: the same transaction can still write.
    entry, created = service.save(session, user_id=ME, work_id=work_id, source="reader")
    session.commit()
    assert created is True
    assert snapshot(session, entry.id)["state"] == "saved"


# --- save race (Review Focus 1) -----------------------------------------------------------


def _wait_until_blocked(manager, thread, holder: Session) -> None:
    """Barrier from test_concurrent_trope_links.py: return once a backend is lock-waiting
    on the holder's backend, so the interleave is real and deterministic."""
    holder_pid = holder.connection().exec_driver_sql("SELECT pg_backend_pid()").scalar()
    deadline = time.monotonic() + _BLOCK_TIMEOUT_S
    with manager.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as probe:
        while time.monotonic() < deadline:
            waiting = probe.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE wait_event_type = 'Lock' AND :holder = ANY(pg_blocking_pids(pid))"
                ),
                {"holder": holder_pid},
            ).scalar()
            if waiting:
                return
            if not thread.is_alive():
                pytest.fail("loser finished without ever blocking on the winner — the race was not exercised")
            time.sleep(0.02)
    pytest.fail("loser never blocked on the winner — the race was not exercised")


def _run(target):
    outcome: dict = {}

    def _runner():
        try:
            outcome["result"] = target()
        except BaseException as exc:  # noqa: BLE001 - surfaced by the test's own assertion
            outcome["error"] = exc

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    return thread, outcome


def _join(thread, outcome):
    thread.join(timeout=_BLOCK_TIMEOUT_S)
    assert not thread.is_alive(), "loser is still blocked after the winner finished"
    assert "error" not in outcome, f"loser raised: {outcome.get('error')!r}"
    return outcome["result"]


def test_concurrent_saves_of_one_work_yield_one_entry(manager, session, work_id):
    """Two requests save the same work at once. The loser blocks on the winner's
    uncommitted unique-index entry, then must adopt the winner's row — not raise — and its
    own transaction must still commit."""
    other_work = make_work(session, "Loser's Other Book")
    session.commit()

    winner = Session(manager.engine)
    thread = None
    try:
        winner_entry, winner_created = service.save(winner, user_id=ME, work_id=work_id, source="chat")
        winner_id = winner_entry.id  # flushed, NOT committed

        def _loser():
            with manager.get_session() as s:
                entry, created = service.save(s, user_id=ME, work_id=work_id, source="reader")
                # Written after the race in the same transaction: proves it is still usable.
                service.save(s, user_id=ME, work_id=other_work, source="reader")
                return entry.id, created

        thread, outcome = _run(_loser)
        _wait_until_blocked(manager, thread, winner)
        winner.commit()
        loser_id, loser_created = _join(thread, outcome)
    finally:
        winner.close()
        if thread is not None:
            thread.join(timeout=_BLOCK_TIMEOUT_S)

    assert winner_created is True
    assert (loser_id, loser_created) == (winner_id, False)
    rows = session.execute(select(ToRead.work_id, ToRead.source).where(ToRead.user_id == ME)).all()
    assert sorted(rows, key=str) == sorted([(work_id, "chat"), (other_work, "reader")], key=str)


def test_blocked_save_wins_when_the_first_saver_rolls_back(manager, session, work_id):
    first = Session(manager.engine)
    thread = None
    try:
        abandoned_id = service.save(first, user_id=ME, work_id=work_id, source="chat")[0].id

        def _second():
            with manager.get_session() as s:
                entry, created = service.save(s, user_id=ME, work_id=work_id, source="reader")
                return entry.id, created

        thread, outcome = _run(_second)
        _wait_until_blocked(manager, thread, first)
        first.rollback()
        second_id, second_created = _join(thread, outcome)
    finally:
        first.close()
        if thread is not None:
            thread.join(timeout=_BLOCK_TIMEOUT_S)

    assert second_created is True
    assert second_id != abandoned_id
    assert session.execute(select(ToRead.id, ToRead.source)).all() == [(second_id, "reader")]


def test_restore_racing_a_save_is_refused_not_a_500(manager, session, work_id):
    """An Undo and a fresh save of the same work land together: the save holds the active
    slot uncommitted, the restore blocks on it and must come back InvalidTransition."""
    removed_id = _saved(session, work_id)
    service.remove(session, user_id=ME, entry_id=removed_id)
    session.commit()
    before = snapshot(session, removed_id)

    saver = Session(manager.engine)
    thread = None
    try:
        new_id = service.save(saver, user_id=ME, work_id=work_id, source="reader")[0].id

        def _restorer():
            with manager.get_session() as s:
                try:
                    service.restore(s, user_id=ME, entry_id=removed_id)
                except service.InvalidTransition:
                    return "refused"
                return "restored"

        thread, outcome = _run(_restorer)
        _wait_until_blocked(manager, thread, saver)
        saver.commit()
        result = _join(thread, outcome)
    finally:
        saver.close()
        if thread is not None:
            thread.join(timeout=_BLOCK_TIMEOUT_S)

    assert result == "refused"
    assert snapshot(session, removed_id) == before
    assert snapshot(session, new_id)["state"] == "saved"


# --- start / put_back ----------------------------------------------------------------------


@pytest.mark.parametrize("fmt", [*service.VALID_FORMATS, None])
def test_start_moves_saved_to_reading(session, work_id, fmt):
    entry_id = _saved(session, work_id)
    before = snapshot(session, entry_id)
    before_call = datetime.now(UTC)

    service.start(session, user_id=ME, entry_id=entry_id, fmt=fmt)
    session.commit()

    after = snapshot(session, entry_id)
    assert after["state"] == "reading"
    assert after["format"] == fmt
    assert after["started_at"] >= before_call
    assert after["updated_at"] == after["started_at"]
    assert after["resolved_at"] is None
    assert _changed(before, after) <= {"state", "format", "started_at", "updated_at"}
    assert history_count(session) == 0


def test_put_back_returns_to_saved_and_keeps_format(session, work_id):
    entry_id = _saved(session, work_id)
    service.start(session, user_id=ME, entry_id=entry_id, fmt="paperback")
    session.commit()
    _backdate(session, entry_id, updated_at=_OLD)
    before = snapshot(session, entry_id)

    service.put_back(session, user_id=ME, entry_id=entry_id)
    session.commit()

    after = snapshot(session, entry_id)
    assert after["state"] == "saved"
    assert after["started_at"] is None
    assert after["format"] == "paperback"
    assert after["updated_at"] > before["updated_at"]
    assert _changed(before, after) == {"state", "started_at", "updated_at"}
    assert history_count(session) == 0


# --- remove / restore ---------------------------------------------------------------------


@pytest.mark.parametrize("started", [False, True])
def test_remove_resolves_an_active_entry(session, work_id, started):
    entry_id = _saved(session, work_id)
    if started:
        service.start(session, user_id=ME, entry_id=entry_id, fmt="ebook")
        session.commit()
        _backdate(session, entry_id, updated_at=_OLD, started_at=_OLD)
    before = snapshot(session, entry_id)
    before_call = datetime.now(UTC)

    service.remove(session, user_id=ME, entry_id=entry_id)
    session.commit()

    after = snapshot(session, entry_id)
    assert after["state"] == "removed"
    assert after["resolved_at"] >= before_call
    assert after["updated_at"] == after["resolved_at"]
    assert after["started_at"] == before["started_at"]  # kept: restore needs it
    assert _changed(before, after) == {"state", "resolved_at", "updated_at"}
    assert service.active_work_ids(session, user_id=ME) == set()
    assert history_count(session) == 0


@pytest.mark.parametrize(("started", "back_to"), [(False, "saved"), (True, "reading")])
def test_restore_returns_to_the_previous_active_state(session, work_id, started, back_to):
    entry_id = _saved(session, work_id)
    if started:
        service.start(session, user_id=ME, entry_id=entry_id, fmt="hardcover")
    service.remove(session, user_id=ME, entry_id=entry_id)
    session.commit()
    _backdate(session, entry_id, updated_at=_OLD)
    before = snapshot(session, entry_id)

    service.restore(session, user_id=ME, entry_id=entry_id)
    session.commit()

    after = snapshot(session, entry_id)
    assert after["state"] == back_to
    assert after["resolved_at"] is None
    assert after["updated_at"] > before["updated_at"]
    assert _changed(before, after) == {"state", "resolved_at", "updated_at"}
    assert service.active_work_ids(session, user_id=ME) == {work_id}
    assert history_count(session) == 0


def test_remove_for_work_removes_without_touching_the_pick(session, work_id):
    sid = make_suggestion(session, work_id)
    entry_id = _saved(session, work_id, source="chat", suggestion_id=sid)
    before = snapshot(session, entry_id)

    assert service.remove_for_work(session, user_id=ME, work_id=work_id) is True
    session.commit()

    after = snapshot(session, entry_id)
    assert after["state"] == "removed"
    assert after["resolved_at"] is not None
    assert after["updated_at"] > before["updated_at"]
    assert _changed(before, after) == {"state", "resolved_at", "updated_at"}
    assert suggestion_status(session, sid) == "Suggested"  # the caller owns the pick write
    assert service.remove_for_work(session, user_id=ME, work_id=work_id) is False


# --- the two transitional pick writes (deleted by the Save-from-chat PR, #163) --------------


def test_transitional_remove_marks_the_linked_pick_removed(session, work_id):
    sid = make_suggestion(session, work_id)
    entry_id = _saved(session, work_id, source="chat", suggestion_id=sid)

    service.remove(session, user_id=ME, entry_id=entry_id)
    session.commit()

    assert suggestion_status(session, sid) == "Removed"
    assert snapshot(session, entry_id)["suggestion_id"] == sid


def test_transitional_remove_frees_an_unlinked_migrated_import_pick(session, work_id):
    """An entry the migration copied from an import has no pitch link, but its original
    'Suggested' row is still there. Remove must resolve it too (and record the link so
    Undo can reverse it), or the book stays excluded from search forever."""
    sid = make_suggestion(session, work_id, context="imported:to-read", justification=None)
    entry_id = _saved(session, work_id, source="import")
    assert snapshot(session, entry_id)["suggestion_id"] is None

    service.remove(session, user_id=ME, entry_id=entry_id)
    session.commit()

    assert suggestion_status(session, sid) == "Removed"
    assert snapshot(session, entry_id)["suggestion_id"] == sid

    service.restore(session, user_id=ME, entry_id=entry_id)
    session.commit()
    assert suggestion_status(session, sid) == "Suggested"


@pytest.mark.parametrize("status", ["Read", "Dismissed", "Accepted", "Already Read"])
def test_transitional_remove_leaves_a_resolved_pick_alone(session, work_id, status):
    sid = make_suggestion(session, work_id, status=status)
    entry_id = _saved(session, work_id, source="chat", suggestion_id=sid)

    service.remove(session, user_id=ME, entry_id=entry_id)
    session.commit()

    assert suggestion_status(session, sid) == status


def test_transitional_remove_never_touches_another_users_pick(session, work_id):
    other = make_user(session)
    theirs = make_suggestion(session, work_id, user_id=other)
    entry_id = _saved(session, work_id)

    service.remove(session, user_id=ME, entry_id=entry_id)
    session.commit()

    assert suggestion_status(session, theirs) == "Suggested"
    assert snapshot(session, entry_id)["suggestion_id"] is None


def test_transitional_restore_puts_the_pick_back(session, work_id):
    sid = make_suggestion(session, work_id)
    entry_id = _saved(session, work_id, source="chat", suggestion_id=sid)
    service.remove(session, user_id=ME, entry_id=entry_id)
    session.commit()

    service.restore(session, user_id=ME, entry_id=entry_id)
    session.commit()

    assert suggestion_status(session, sid) == "Suggested"


@pytest.mark.parametrize("status", ["Read", "Dismissed"])
def test_transitional_restore_only_reverses_a_removed_pick(session, work_id, status):
    """Restore reverses its own write and nothing else: a pick resolved some other way
    (the Librarian marked it Dismissed) stays resolved."""
    sid = make_suggestion(session, work_id)
    entry_id = _saved(session, work_id, source="chat", suggestion_id=sid)
    service.remove(session, user_id=ME, entry_id=entry_id)
    session.execute(Suggestions.__table__.update().where(Suggestions.id == sid).values(status=status))
    session.commit()

    service.restore(session, user_id=ME, entry_id=entry_id)
    session.commit()

    assert suggestion_status(session, sid) == status
    assert snapshot(session, entry_id)["state"] == "saved"


def test_transitional_restore_yields_to_another_active_pick(session, work_id):
    """uq_suggestions_active allows one 'Suggested' row per (user, work). If one exists
    when the entry is restored, the old pick stays 'Removed' and the restore still
    succeeds — no unique violation."""
    old = make_suggestion(session, work_id)
    entry_id = _saved(session, work_id, source="chat", suggestion_id=old)
    service.remove(session, user_id=ME, entry_id=entry_id)
    session.commit()
    newer = make_suggestion(session, work_id)
    session.commit()

    service.restore(session, user_id=ME, entry_id=entry_id)
    session.commit()

    assert snapshot(session, entry_id)["state"] == "saved"
    assert suggestion_status(session, old) == "Removed"
    assert suggestion_status(session, newer) == "Suggested"


# --- mark_finished ------------------------------------------------------------------------


@pytest.mark.parametrize("started", [False, True])
def test_mark_finished_resolves_the_active_entry(session, work_id, started):
    entry_id = _saved(session, work_id)
    if started:
        service.start(session, user_id=ME, entry_id=entry_id, fmt="audiobook")
        session.commit()
        _backdate(session, entry_id, updated_at=_OLD)
    before = snapshot(session, entry_id)
    before_call = datetime.now(UTC)

    assert service.mark_finished(session, user_id=ME, work_id=work_id) is True
    session.commit()

    after = snapshot(session, entry_id)
    assert after["state"] == "finished"
    assert after["resolved_at"] >= before_call
    assert after["updated_at"] == after["resolved_at"]
    assert _changed(before, after) == {"state", "resolved_at", "updated_at"}
    # The service itself never writes history; add_read_event does, in the same transaction.
    assert history_count(session) == 0


def test_mark_finished_without_an_active_entry_is_false(session, work_id):
    other = make_user(session)
    theirs = _saved(session, work_id, user_id=other)
    before = snapshot(session, theirs)

    assert service.mark_finished(session, user_id=ME, work_id=work_id) is False
    session.commit()

    assert snapshot(session, theirs) == before


# --- illegal transitions (Review Focus 5) ---------------------------------------------------


def _to_state(session, entry_id, work_id, state):
    if state == "reading":
        service.start(session, user_id=ME, entry_id=entry_id, fmt="ebook")
    elif state == "finished":
        service.mark_finished(session, user_id=ME, work_id=work_id)
    elif state == "removed":
        service.remove(session, user_id=ME, entry_id=entry_id)
    session.commit()


_ACTIONS = {
    "start": lambda s, eid: service.start(s, user_id=ME, entry_id=eid, fmt="ebook"),
    "put_back": lambda s, eid: service.put_back(s, user_id=ME, entry_id=eid),
    "remove": lambda s, eid: service.remove(s, user_id=ME, entry_id=eid),
    "restore": lambda s, eid: service.restore(s, user_id=ME, entry_id=eid),
}


@pytest.mark.parametrize(
    ("state", "action"),
    [
        ("reading", "start"),
        ("finished", "start"),
        ("removed", "start"),
        ("saved", "put_back"),
        ("finished", "put_back"),
        ("removed", "put_back"),
        ("finished", "remove"),
        ("removed", "remove"),
        ("saved", "restore"),
        ("reading", "restore"),
        ("finished", "restore"),
    ],
)
def test_illegal_transition_raises_and_changes_nothing(session, work_id, state, action):
    sid = make_suggestion(session, work_id)
    entry_id = _saved(session, work_id, source="chat", suggestion_id=sid)
    _to_state(session, entry_id, work_id, state)
    before = snapshot(session, entry_id)
    pick_before = suggestion_status(session, sid)

    with pytest.raises(service.InvalidTransition):
        _ACTIONS[action](session, entry_id)
    session.commit()

    assert snapshot(session, entry_id) == before
    assert suggestion_status(session, sid) == pick_before
    assert history_count(session) == 0


def test_restore_is_refused_when_the_work_is_on_the_list_again(session, work_id):
    removed_id = _saved(session, work_id)
    service.remove(session, user_id=ME, entry_id=removed_id)
    session.commit()
    newer_id = _saved(session, work_id)
    before = snapshot(session, removed_id)
    newer_before = snapshot(session, newer_id)

    with pytest.raises(service.InvalidTransition):
        service.restore(session, user_id=ME, entry_id=removed_id)
    session.commit()

    assert snapshot(session, removed_id) == before
    assert snapshot(session, newer_id) == newer_before


# --- user scoping -------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["start", "put_back", "remove", "restore"])
def test_other_users_entry_is_not_found(session, work_id, action):
    other = make_user(session)
    session.commit()
    theirs = _saved(session, work_id, user_id=other)
    before = snapshot(session, theirs)

    with pytest.raises(service.EntryNotFound):
        _ACTIONS[action](session, theirs)
    with pytest.raises(service.EntryNotFound):
        service.get_entry(session, user_id=ME, entry_id=theirs)
    session.commit()

    assert snapshot(session, theirs) == before
    assert service.list_entries(session, user_id=ME) == []
    assert service.active_work_ids(session, user_id=ME) == set()
    assert service.active_entry(session, user_id=ME, work_id=work_id) is None


def test_unknown_entry_id_is_not_found(session):
    with pytest.raises(service.EntryNotFound):
        service.remove(session, user_id=ME, entry_id=uuid4())


# --- reads --------------------------------------------------------------------------------


def test_active_entry_returns_only_the_active_row(session, work_id):
    old_id = _saved(session, work_id)
    service.remove(session, user_id=ME, entry_id=old_id)
    session.commit()
    assert service.active_entry(session, user_id=ME, work_id=work_id) is None

    new_id = _saved(session, work_id)
    assert service.active_entry(session, user_id=ME, work_id=work_id).id == new_id


def test_list_entries_orders_reading_first_then_newest(session):
    ids = {}
    for i, title in enumerate(["oldest", "middle", "newest", "reading-early", "reading-late", "gone", "done"]):
        wid = make_work(session, title)
        session.commit()
        ids[title] = _saved(session, wid)
        _backdate(session, ids[title], created_at=_OLD + timedelta(days=i))
        if title.startswith("reading"):
            service.start(session, user_id=ME, entry_id=ids[title], fmt="ebook")
            session.commit()
        elif title == "gone":
            service.remove(session, user_id=ME, entry_id=ids[title])
        elif title == "done":
            service.mark_finished(session, user_id=ME, work_id=wid)
        session.commit()
    _backdate(session, ids["reading-early"], started_at=_OLD)
    _backdate(session, ids["reading-late"], started_at=_OLD + timedelta(days=1))
    session.expire_all()

    listed = service.list_entries(session, user_id=ME)

    assert [e.work.title for e in listed] == ["reading-late", "reading-early", "newest", "middle", "oldest"]
    assert [e.work.title for e in service.list_entries(session, user_id=ME, states=("reading",))] == [
        "reading-late",
        "reading-early",
    ]
    assert {e.work.title for e in service.list_entries(session, user_id=ME, states=("removed", "finished"))} == {
        "gone",
        "done",
    }


def test_list_entries_loads_what_a_card_reads_without_further_queries(manager, session):
    wid = make_work(
        session, "Loaded", "Card Author", genres=["Fantasy"], tropes=[("found family", 0.9, "it is the core")]
    )
    sid = make_suggestion(session, wid, justification="You will love it.")
    session.commit()
    _saved(session, wid, source="chat", suggestion_id=sid)
    session.expire_all()

    entries = service.list_entries(session, user_id=ME)
    session.expunge_all()  # detached: any lazy load from here on raises

    entry = entries[0]
    assert entry.work.title == "Loaded"
    assert [c.author.name for c in entry.work.contributors] == ["Card Author"]
    assert [wt.trope.name for wt in entry.work.tropes] == ["found family"]
    assert entry.suggestion.justification == "You will love it."
