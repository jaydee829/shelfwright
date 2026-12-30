"""pitches.service against real Postgres (GH #163): the exclusion rule, the pitch writes,
dismissal and its reversal, and the reads behind chat rows and the app note. Each write
test asserts every column the function promises to touch and that the rest of the row,
`to_read` and `reading_history` did not move."""

from __future__ import annotations

import threading
import time
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import Conversation, Message, Suggestions, ToRead
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.pitches import service
from agentic_librarian.toread import service as toread
from test.integration.toread_helpers import count, history_count, make_read, make_user, make_work

pytestmark = pytest.mark.db_integration

ME = DEFAULT_USER_ID
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
_BLOCK_TIMEOUT_S = 15


@pytest.fixture
def manager(db_url):
    m = DatabaseManager(db_url)
    yield m
    m.engine.dispose()


@pytest.fixture
def session(manager):
    s = Session(manager.engine)
    yield s
    s.close()


@pytest.fixture
def work_id(session):
    wid = make_work(session, "The Pitched Book", "Ada Writer")
    session.commit()
    return wid


def _pitch(session, work_id, *, status="Suggested", days_ago=0.0, user_id=ME, **columns):
    row = Suggestions(
        user_id=user_id,
        work_id=work_id,
        status=status,
        context="chat",
        justification="Because it fits.",
        suggested_at=NOW - timedelta(days=days_ago),
        **columns,
    )
    session.add(row)
    session.commit()
    return row.id


def _row(session, pitch_id) -> dict:
    session.expire_all()
    return dict(session.execute(select(Suggestions.__table__).where(Suggestions.id == pitch_id)).mappings().one())


def _changed(before: dict, after: dict) -> set[str]:
    return {k for k in before if before[k] != after[k]}


def _excluded(session, user_id=ME):
    return service.excluded_work_ids(session, user_id=user_id, now=NOW)


# --- the exclusion rule (Review Focus 3) -------------------------------------------------------


@pytest.mark.parametrize(
    "rows,expected",
    [
        pytest.param([("Dismissed", 400)], True, id="dismissed_alone_never_expires"),
        pytest.param([("Suggested", 300), ("Dismissed", 200)], True, id="suggested_then_newer_dismissed"),
        pytest.param(
            [("Dismissed", 300), ("Suggested", 200)], False, id="dismissed_then_newer_suggested_past_cooldown"
        ),
        pytest.param([("Dismissed", 300), ("Cleared", 200)], False, id="latest_cleared"),
        pytest.param([("Dismissed", 300), ("Read", 200)], False, id="latest_read"),
        pytest.param([("Cleared", 400)], False, id="cleared_alone"),
        pytest.param([("Removed", 5)], False, id="legacy_removed_alone"),
        pytest.param([("Read", 5)], False, id="legacy_read_alone"),
    ],
)
def test_excluded_work_ids_latest_verdict_wins(session, work_id, rows, expected):
    for status, days_ago in rows:
        _pitch(session, work_id, status=status, days_ago=days_ago)
    assert (work_id in _excluded(session)) is expected
    assert (service.block_reason(session, user_id=ME, work_id=work_id, now=NOW) == "dismissed") is expected
    # GH #392: the hold reader_asked checks is the same rule, locked or not
    assert service.dismissal_holds(session, user_id=ME, work_id=work_id) is expected
    assert service.dismissal_holds(session, user_id=ME, work_id=work_id, lock=True) is expected
    session.rollback()


def test_latest_verdict_ties_on_suggested_at_break_by_id(session, work_id):
    """Two rows with the same suggested_at: the higher id is the latest, deterministically."""
    first = _pitch(session, work_id, status="Dismissed", days_ago=200)
    second = _pitch(session, work_id, status="Cleared", days_ago=200)
    dismissed_is_latest = first > second
    assert (work_id in _excluded(session)) is dismissed_is_latest
    assert service.dismissal_holds(session, user_id=ME, work_id=work_id, lock=True) is dismissed_is_latest
    session.rollback()


@pytest.mark.parametrize("days_ago,expected", [(59, True), (60, True), (61, False)])
def test_cooldown_boundary(session, work_id, monkeypatch, days_ago, expected):
    monkeypatch.delenv("PITCH_COOLDOWN_DAYS", raising=False)
    _pitch(session, work_id, days_ago=days_ago)
    assert (work_id in _excluded(session)) is expected
    reason = service.block_reason(session, user_id=ME, work_id=work_id, now=NOW)
    assert reason == ("cooldown" if expected else None)


def test_cooldown_env_override_changes_the_window(session, work_id, monkeypatch):
    _pitch(session, work_id, days_ago=10)
    monkeypatch.setenv("PITCH_COOLDOWN_DAYS", "7")
    assert work_id not in _excluded(session)
    monkeypatch.setenv("PITCH_COOLDOWN_DAYS", "14")
    assert work_id in _excluded(session)


def test_active_entry_is_excluded_and_a_removed_entry_is_neutral(session, work_id):
    entry, _ = toread.save(session, user_id=ME, work_id=work_id, source="reader")
    session.commit()
    assert work_id in _excluded(session)

    toread.remove(session, user_id=ME, entry_id=entry.id)
    session.commit()
    assert work_id not in _excluded(session)
    assert service.block_reason(session, user_id=ME, work_id=work_id, now=NOW) is None


def test_removed_entry_leaves_the_cooldown_in_force(session, work_id):
    pitch_id = _pitch(session, work_id, days_ago=5)
    entry, _ = toread.save(session, user_id=ME, work_id=work_id, source="chat", suggestion_id=pitch_id)
    session.commit()
    toread.remove(session, user_id=ME, entry_id=entry.id)
    session.commit()
    assert work_id in _excluded(session)  # still inside the pitch cooldown
    assert service.block_reason(session, user_id=ME, work_id=work_id, now=NOW) == "cooldown"


def test_active_entry_beats_a_dismissal_for_presenting(session, work_id):
    _pitch(session, work_id, status="Dismissed", days_ago=3)
    # A raw row, not toread.save: the point is a dismissal and an active entry side by side.
    session.add(ToRead(user_id=ME, work_id=work_id, source="reader", state="saved"))
    session.commit()
    assert service.block_reason(session, user_id=ME, work_id=work_id, now=NOW) is None
    assert service.dismissal_holds(session, user_id=ME, work_id=work_id, lock=True) is False
    session.rollback()
    assert work_id in _excluded(session)  # on the list, so not a fresh candidate either way


def test_other_users_rows_do_not_exclude(session, work_id):
    other = make_user(session)
    session.commit()
    _pitch(session, work_id, user_id=other, status="Dismissed", days_ago=1)
    cooled = make_work(session, "Their Fresh Pitch")
    listed = make_work(session, "Their Listed Book")
    session.commit()
    _pitch(session, cooled, user_id=other, days_ago=1)
    toread.save(session, user_id=other, work_id=listed, source="reader")
    session.commit()

    assert _excluded(session) == set()
    assert _excluded(session, other) == {work_id, cooled, listed}
    assert service.block_reason(session, user_id=ME, work_id=work_id, now=NOW) is None


def test_block_reason_same_turn_is_none(session, work_id):
    turn = uuid4()
    _pitch(session, work_id, days_ago=0, turn_id=turn)
    assert service.block_reason(session, user_id=ME, work_id=work_id, turn_id=turn, now=NOW) is None
    assert service.block_reason(session, user_id=ME, work_id=work_id, turn_id=uuid4(), now=NOW) == "cooldown"
    assert service.block_reason(session, user_id=ME, work_id=work_id, turn_id=None, now=NOW) == "cooldown"


def test_block_reason_a_pitch_with_no_turn_is_never_the_same_turn(session, work_id):
    _pitch(session, work_id, days_ago=0, turn_id=None)
    assert service.block_reason(session, user_id=ME, work_id=work_id, turn_id=None, now=NOW) == "cooldown"


def test_block_reason_active_entry_is_none(session, work_id):
    _pitch(session, work_id, days_ago=1)
    toread.save(session, user_id=ME, work_id=work_id, source="reader")
    session.commit()
    assert service.block_reason(session, user_id=ME, work_id=work_id, now=NOW) is None


# --- record_pitch ----------------------------------------------------------------------------


def test_record_pitch_inserts_a_suggested_row(session, work_id):
    conv, turn = uuid4(), uuid4()
    row, created = service.record_pitch(
        session,
        user_id=ME,
        work_id=work_id,
        justification="A slow-burn mystery.",
        conversation_id=conv,
        turn_id=turn,
        turn_position=2,
        now=NOW,
    )
    session.commit()
    assert created is True
    stored = _row(session, row.id)
    assert stored["status"] == "Suggested"
    assert stored["context"] == "chat"
    assert stored["justification"] == "A slow-burn mystery."
    assert stored["conversation_id"] == conv
    assert stored["turn_id"] == turn
    assert stored["turn_position"] == 2
    assert stored["suggested_at"] == NOW
    assert stored["verdict_at"] is None
    assert stored["because_tropes"] is None and stored["because_title"] is None
    assert count(session, ToRead) == 0  # recording a pitch never files the book
    assert history_count(session) == 0


def test_record_pitch_refreshes_instead_of_inserting(session, work_id):
    old_conv, old_turn = uuid4(), uuid4()
    pitch_id = _pitch(session, work_id, days_ago=90, turn_id=old_turn, conversation_id=old_conv, turn_position=0)
    before = _row(session, pitch_id)
    conv, turn = uuid4(), uuid4()

    row, created = service.record_pitch(
        session,
        user_id=ME,
        work_id=work_id,
        justification="A new reason.",
        conversation_id=conv,
        turn_id=turn,
        turn_position=3,
        now=NOW,
    )
    session.commit()

    assert created is False
    assert row.id == pitch_id
    assert count(session, Suggestions) == 1
    after = _row(session, pitch_id)
    # GH #293: the row stays under the reply that shows it (`move_to_reply` moves it when the
    # new reply is stored), so a re-pitch changes the pitch and nothing about where it is shown
    assert _changed(before, after) == {"suggested_at", "justification"}
    assert after["suggested_at"] == NOW
    assert (after["turn_id"], after["conversation_id"], after["turn_position"]) == (old_turn, old_conv, 0)
    assert after["justification"] == "A new reason."
    assert after["status"] == "Suggested" and after["context"] == "chat" and after["id"] == pitch_id


def test_move_to_reply_moves_only_the_named_pitches_of_this_reader(session, work_id, caplog):
    """GH #293: every column the move promises, and nothing else: not another pitch of the
    reader's, not another reader's pitch even when its id is named. A named row that did not
    move is reported (PR #297 review)."""
    other_work = make_work(session, "Another Book", "Bea Author")
    stranger = make_user(session)
    session.commit()
    old_turn, old_conv = uuid4(), uuid4()
    moved_id = _pitch(session, work_id, days_ago=3, turn_id=old_turn, conversation_id=old_conv, turn_position=4)
    left_id = _pitch(session, other_work, days_ago=3, turn_id=old_turn, conversation_id=old_conv, turn_position=5)
    theirs_id = _pitch(session, work_id, user_id=stranger, turn_id=old_turn, conversation_id=old_conv, turn_position=0)
    before = {pid: _row(session, pid) for pid in (moved_id, left_id, theirs_id)}
    conv, turn = uuid4(), uuid4()

    with caplog.at_level("WARNING", logger=service.logger.name):
        service.move_to_reply(
            session, user_id=ME, conversation_id=conv, turn_id=turn, positions={moved_id: 1, theirs_id: 0}
        )
    session.commit()

    assert [r.getMessage() for r in caplog.records if r.name == service.logger.name] == [
        f"moved 1 of the 2 re-pitched rows noted for the reply of turn {turn}"
    ]
    after = {pid: _row(session, pid) for pid in before}
    assert _changed(before[moved_id], after[moved_id]) == {"turn_id", "conversation_id", "turn_position"}
    assert (after[moved_id]["turn_id"], after[moved_id]["conversation_id"], after[moved_id]["turn_position"]) == (
        turn,
        conv,
        1,
    )
    assert after[left_id] == before[left_id]
    assert after[theirs_id] == before[theirs_id]
    assert count(session, Suggestions) == 3
    assert count(session, ToRead) == 0 and history_count(session) == 0


def test_move_to_reply_puts_the_transactions_lock_timeout_back(session, work_id, monkeypatch, caplog):
    """PR #297 review: the move's short lock_timeout is SET LOCAL, which lasts to the end of
    the transaction. It must not be what the rest of the transaction waits with."""
    monkeypatch.setattr(service, "MOVE_LOCK_TIMEOUT_MS", 300)
    pitch_id = _pitch(session, work_id, days_ago=3, turn_id=uuid4(), turn_position=0)
    session_default = session.execute(text("SHOW lock_timeout")).scalar()
    session.commit()
    turn = uuid4()

    session.execute(text("SET LOCAL lock_timeout = '7s'"))
    with caplog.at_level("WARNING", logger=service.logger.name), session.begin_nested():
        service.move_to_reply(session, user_id=ME, conversation_id=uuid4(), turn_id=turn, positions={pitch_id: 0})
    # the savepoint was released, not rolled back: only the explicit restore can explain 7s
    assert session.execute(text("SHOW lock_timeout")).scalar() == "7s"
    session.commit()

    assert session.execute(text("SHOW lock_timeout")).scalar() == session_default
    assert _row(session, pitch_id)["turn_id"] == turn
    assert [r for r in caplog.records if r.name == service.logger.name] == []  # every noted row moved


def test_move_to_reply_gives_up_on_a_held_presenting_lock_and_the_savepoint_undoes_its_timeout(
    manager, session, work_id, monkeypatch
):
    """PR #297 review. The reader's presenting lock is held by another transaction that
    never lets go. The move raises lock_not_available after its own short limit, and rolling
    back to the caller's savepoint leaves the transaction usable, with the lock_timeout it
    had before and the row where it was."""
    from sqlalchemy.exc import OperationalError

    from agentic_librarian.db.get_or_create import advisory_xact_lock

    monkeypatch.setattr(service, "MOVE_LOCK_TIMEOUT_MS", 300)
    old_turn = uuid4()
    pitch_id = _pitch(session, work_id, days_ago=3, turn_id=old_turn, turn_position=4)
    before = _row(session, pitch_id)
    session.commit()
    holder = Session(manager.engine)
    try:
        assert advisory_xact_lock(holder, service.PRESENT_LOCK_NAMESPACE, str(ME)) is True
        session.execute(text("SET LOCAL lock_timeout = '7s'"))
        # If lock_timeout did not cancel a wait for an advisory lock, this would end the
        # wait instead (57014, not 55P03) and the test would fail rather than hang.
        session.execute(text("SET LOCAL statement_timeout = '20s'"))
        started = time.monotonic()
        with pytest.raises(OperationalError) as raised, session.begin_nested():
            service.move_to_reply(
                session, user_id=ME, conversation_id=uuid4(), turn_id=uuid4(), positions={pitch_id: 0}
            )
        waited = time.monotonic() - started

        assert raised.value.orig.pgcode == "55P03"  # lock_not_available, from lock_timeout
        assert 0.25 <= waited < 7  # its own 300 ms, not the transaction's 7 s
        assert session.execute(text("SHOW lock_timeout")).scalar() == "7s"
        session.rollback()
    finally:
        holder.rollback()
        holder.close()

    assert _row(session, pitch_id) == before


def test_block_reason_a_row_this_turn_repitched_is_not_cooling(session, work_id):
    """GH #293: the row still carries the earlier reply's turn id, so the turn says which
    rows it re-pitched. Another turn, or no turn, is still refused."""
    pitch_id = _pitch(session, work_id, days_ago=0, turn_id=uuid4())
    turn = uuid4()
    assert service.block_reason(session, user_id=ME, work_id=work_id, turn_id=turn, now=NOW) == "cooldown"
    assert (
        service.block_reason(session, user_id=ME, work_id=work_id, turn_id=turn, repitched={pitch_id}, now=NOW) is None
    )
    assert (
        service.block_reason(session, user_id=ME, work_id=work_id, turn_id=None, repitched={pitch_id}, now=NOW)
        == "cooldown"
    )


def test_record_pitch_keeps_the_justification_when_none_is_given(session, work_id):
    pitch_id = _pitch(session, work_id, days_ago=90)
    service.record_pitch(
        session,
        user_id=ME,
        work_id=work_id,
        justification=None,
        conversation_id=None,
        turn_id=uuid4(),
        turn_position=0,
        now=NOW,
    )
    session.commit()
    assert _row(session, pitch_id)["justification"] == "Because it fits."


def test_record_pitch_same_turn_refresh_keeps_its_position(session, work_id):
    turn = uuid4()
    first, _ = service.record_pitch(
        session,
        user_id=ME,
        work_id=work_id,
        justification="First.",
        conversation_id=None,
        turn_id=turn,
        turn_position=1,
        now=NOW,
    )
    session.commit()
    again, created = service.record_pitch(
        session,
        user_id=ME,
        work_id=work_id,
        justification="Shorter.",
        conversation_id=None,
        turn_id=turn,
        turn_position=4,
        now=NOW + timedelta(seconds=5),
    )
    session.commit()
    assert created is False and again.id == first.id
    stored = _row(session, first.id)
    assert stored["turn_position"] == 1
    assert stored["turn_id"] == turn
    assert stored["justification"] == "Shorter."


def test_record_pitch_adds_a_new_row_beside_resolved_ones(session, work_id):
    old = _pitch(session, work_id, status="Read", days_ago=900)
    row, created = service.record_pitch(
        session,
        user_id=ME,
        work_id=work_id,
        justification="Time for a re-read.",
        conversation_id=None,
        turn_id=None,
        turn_position=None,
        now=NOW,
    )
    session.commit()
    assert created is True and row.id != old
    assert _row(session, old)["status"] == "Read"  # resolved rows are never rewritten


# --- "why this rec" (GH #68): validate_because and the because columns ---------------------------


def _record(session, work_id, *, turn_id=None, now=NOW, justification="A reason.", **because):
    row, _created = service.record_pitch(
        session,
        user_id=ME,
        work_id=work_id,
        justification=justification,
        conversation_id=None,
        turn_id=turn_id,
        turn_position=0,
        now=now,
        **because,
    )
    session.commit()
    return _row(session, row.id)


def _read(session, title, *, rating=None, completed=date(2024, 5, 1), user_id=ME, author=None):
    wid = make_work(session, title, author or f"{title} Author")
    make_read(session, wid, completed, user_id=user_id, rating=rating)
    session.commit()
    return wid


def _validated_title(session, work_id, title, user_id=ME):
    _tropes, kept = service.validate_because(
        session, user_id=user_id, work_id=work_id, because_tropes=None, because_title=title
    )
    return kept


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("The Martian", "The Martian"),
        # Review Focus 2: casing and spacing match, and the catalog's spelling is stored
        ("the  MARTIAN ", "The Martian"),
        # a subtitle or another word is a different title: dropped, not guessed
        ("The Martian: Stranded on Mars", None),
        ("Martians", None),
        # GH #285: the title rule is the catalog lookup's, so one leading article, a series
        # label and one of its ten kind-of-book labels are not a difference (the first and
        # second of these were None before)
        ("Martian", "The Martian"),
        ("The Martian: A Novel", "The Martian"),
        ("The Martian (Ares, #1)", "The Martian"),
        ("Never Read", None),  # in the catalog, not in anyone's history
        ("Theirs Alone", None),  # only in another reader's history
        ("Not In The Catalog", None),
        ("x" * 2000, None),
        ("", None),
        ("   ", None),
        (None, None),
        (["The Martian"], None),
        (42, None),
    ],
)
def test_validate_because_title(session, work_id, given, expected):
    _read(session, "The Martian", rating=5)
    make_work(session, "Never Read")
    other = make_user(session)
    _read(session, "Theirs Alone", rating=5, user_id=other)

    assert _validated_title(session, work_id, given) == expected


@pytest.mark.parametrize(
    ("rating", "expected"),
    [(5, "Rated"), (4, "Rated"), (3, "Rated"), (None, "Rated"), (2, None), (1, None)],
)
def test_validate_because_title_follows_the_readers_rating(session, work_id, rating, expected):
    """Owner decision: an unrated or 3-star book still qualifies (many imported books have
    no rating); a 1- or 2-star book is never offered as a reason."""
    _read(session, "Rated", rating=rating)
    assert _validated_title(session, work_id, "rated") == expected


@pytest.mark.parametrize(
    ("reads", "expected"),
    [
        # the LATEST rating decides, in both directions
        ([(date(2019, 1, 1), 5), (date(2024, 1, 1), 1)], None),
        ([(date(2019, 1, 1), 1), (date(2024, 1, 1), 5)], "Twice Read"),
        # an unrated re-read does not hide the rating the reader did give
        ([(date(2019, 1, 1), 2), (date(2024, 1, 1), None)], None),
        ([(date(2019, 1, 1), 5), (date(2024, 1, 1), None)], "Twice Read"),
    ],
)
def test_validate_because_title_uses_the_latest_rating(session, work_id, reads, expected):
    wid = make_work(session, "Twice Read")
    for completed, rating in reads:
        make_read(session, wid, completed, rating=rating)
    session.commit()
    assert _validated_title(session, work_id, "Twice Read") == expected
    hit = service.history_titles(session, user_id=ME, titles=["twice read"])["twice read"]
    assert hit.rating == next(r for _d, r in sorted(reads, reverse=True) if r is not None)


def test_validate_because_title_ignores_another_readers_rating_of_my_book(session, work_id):
    wid = _read(session, "Shared Book", rating=5)
    other = make_user(session)
    make_read(session, wid, date(2025, 1, 1), user_id=other, rating=1)
    session.commit()
    assert _validated_title(session, work_id, "Shared Book") == "Shared Book"
    assert _validated_title(session, work_id, "Shared Book", user_id=other) is None


@pytest.mark.parametrize(
    ("in_history", "reason"),
    [
        ("Fourth Wing (The Empyrean, #1)", "Fourth Wing"),
        ("Fourth Wing", "Fourth Wing (The Empyrean, #1)"),
        ("Butcher & Blackbird (The Ruinous Love Trilogy, #1)", "butcher and blackbird"),
    ],
)
def test_a_reason_names_the_readers_book_by_the_lookups_title_rule(session, work_id, in_history, reason):
    """GH #285: an import stores the Goodreads title and the Librarian says the bare one. The
    reason was dropped; it is kept, as the catalog spells the book the reader read."""
    wid = _read(session, in_history, rating=5)

    assert _validated_title(session, work_id, reason) == in_history
    hits = service.history_titles(session, user_id=ME, titles=[reason])
    assert hits == {" ".join(reason.lower().split()): service.HistoryTitle(wid, in_history, 5)}
    assert service.because_line(hits, reason) == (in_history, "loved")
    # Never the pitched book itself, whichever spelling the reason gives.
    assert _validated_title(session, wid, reason) is None


@pytest.mark.parametrize(
    ("in_history", "reason"),
    [
        ("Mistborn: Secret History", "Mistborn"),
        ("Mistborn", "Mistborn: Secret History"),
        ("Fourth Wing (The Empyrean, #2)", "Fourth Wing (The Empyrean, #1)"),
    ],
)
def test_a_reason_does_not_name_another_book_whose_title_begins_alike(session, work_id, in_history, reason):
    _read(session, in_history, rating=5)
    _save(session, in_history, author="Someone Else")

    assert _validated_title(session, work_id, reason) is None
    assert service.history_titles(session, user_id=ME, titles=[reason]) == {}


def test_another_readers_labelled_copy_never_satisfies_my_reason(session, work_id):
    """The rule is applied to rows read for ONE reader: their history and their list."""
    other = make_user(session)
    theirs = _read(session, "Fourth Wing (The Empyrean, #1)", rating=5, user_id=other)
    _save(session, "Fourth Wing", user_id=other, author="Their Copy")

    assert _validated_title(session, work_id, "Fourth Wing") is None
    assert service.history_titles(session, user_id=ME, titles=["Fourth Wing"]) == {}
    assert service.history_titles(session, user_id=other, titles=["Fourth Wing"]) == {
        "fourth wing": service.HistoryTitle(theirs, "Fourth Wing (The Empyrean, #1)", 5)
    }


def test_a_saved_book_is_found_under_its_labelled_title_when_it_is_not_in_history(session, work_id):
    wid = _save(session, "Fourth Wing (The Empyrean, #1)")

    assert service.history_titles(session, user_id=ME, titles=["Fourth Wing"]) == {
        "fourth wing": service.HistoryTitle(wid, "Fourth Wing (The Empyrean, #1)", None, saved=True)
    }
    assert _validated_title(session, work_id, "fourth wing") == "Fourth Wing (The Empyrean, #1)"


def test_validate_because_title_is_never_the_pitched_book_itself(session):
    """A re-read pitch must not explain itself with its own title."""
    wid = _read(session, "Read Before", rating=5)
    assert _validated_title(session, wid, "Read Before") is None


def test_validate_because_matches_tropes_against_this_work_only(session):
    mine = make_work(session, "Mine", tropes=[("Found Family", 0.9, "j"), ("Heist", 0.8, None)])
    make_work(session, "Other", tropes=[("Space Opera", 0.9, "j")])
    bare = make_work(session, "Bare")
    session.commit()

    def kept(work, given):
        tropes, title = service.validate_because(
            session, user_id=ME, work_id=work, because_tropes=given, because_title=None
        )
        assert title is None
        return tropes

    assert kept(mine, ["found family", "Space Opera", "HEIST"]) == ["Found Family", "Heist"]
    assert kept(mine, ["Space Opera"]) is None  # a real trope, of another book
    assert kept(bare, ["Found Family"]) is None  # tropes not landed yet (background enrichment)
    assert kept(mine, "Found Family") is None
    assert kept(mine, []) is None


def test_record_pitch_stores_the_because_fields_on_insert(session, work_id):
    stored = _record(session, work_id, because_tropes=["Found Family", "Heist"], because_title="The Martian")
    assert stored["because_tropes"] == ["Found Family", "Heist"]
    assert stored["because_title"] == "The Martian"
    assert (stored["status"], stored["justification"], stored["suggested_at"]) == ("Suggested", "A reason.", NOW)


def _because_tropes_is_sql_null(session, pitch_id) -> bool:
    """IS NULL as SQL sees it. A JSON `null` reads back as Python None too, so only this
    tells "nothing stored" from "the JSON value null stored"."""
    return session.execute(
        text("SELECT because_tropes IS NULL FROM suggestions WHERE id = :id"), {"id": pitch_id}
    ).scalar_one()


@pytest.mark.parametrize("given", [None, []])
def test_record_pitch_never_stores_an_empty_list(session, work_id, given):
    stored = _record(session, work_id, because_tropes=given)
    assert stored["because_tropes"] is None
    assert _because_tropes_is_sql_null(session, stored["id"])


def test_a_repitch_without_tropes_leaves_sql_null_not_json_null(session, work_id):
    first = _record(session, work_id, turn_id=uuid4(), because_tropes=["Heist"])
    assert not _because_tropes_is_sql_null(session, first["id"])

    _record(session, work_id, turn_id=uuid4(), now=NOW + timedelta(days=70))

    assert _because_tropes_is_sql_null(session, first["id"])


@pytest.mark.parametrize(
    ("newer", "expected"),
    [
        ({}, (None, None)),
        ({"because_tropes": ["Slow Burn"]}, (["Slow Burn"], None)),
        ({"because_title": "Artemis"}, (None, "Artemis")),
        # even a caller that says "nothing was supplied" replaces across turns
        ({"because_supplied": False}, (None, None)),
    ],
)
def test_repitch_replaces_because_fields_with_null(session, work_id, newer, expected):
    """Review Focus 5: the reasons follow the latest pitch. A later pitch without them
    must not leave the older pitch's reasons beside its own justification."""
    first = _record(session, work_id, turn_id=uuid4(), because_tropes=["Heist"], because_title="The Martian")
    later = NOW + timedelta(days=70)

    after = _record(session, work_id, turn_id=uuid4(), now=later, justification="A newer reason.", **newer)

    assert after["id"] == first["id"] and count(session, Suggestions) == 1
    assert (after["because_tropes"], after["because_title"]) == expected
    assert (after["justification"], after["suggested_at"]) == ("A newer reason.", later)


def test_same_turn_retry_without_because_fields_keeps_them(session, work_id):
    """The retry the model makes to shorten a refused justification is the same pitch: a
    call that sends no reasons must not wipe the ones it sent a moment earlier."""
    turn = uuid4()
    _record(session, work_id, turn_id=turn, justification=None, because_tropes=["Heist"], because_title="The Martian")

    after = _record(session, work_id, turn_id=turn, justification="Shorter.", because_supplied=False)

    assert (after["because_tropes"], after["because_title"]) == (["Heist"], "The Martian")
    assert after["justification"] == "Shorter."


def test_same_turn_retry_that_supplies_because_fields_replaces_them(session, work_id):
    turn = uuid4()
    _record(session, work_id, turn_id=turn, because_tropes=["Heist"], because_title="The Martian")

    after = _record(session, work_id, turn_id=turn, because_tropes=None, because_title=None, because_supplied=True)

    assert (after["because_tropes"], after["because_title"]) == (None, None)


# --- clear_dismissal, dismiss, undismiss ---------------------------------------------------------


def test_clear_dismissal_puts_a_lone_dismissal_back_to_suggested(session, work_id):
    pitch_id = _pitch(session, work_id, status="Dismissed", days_ago=100)
    before = _row(session, pitch_id)
    assert service.clear_dismissal(session, user_id=ME, work_id=work_id, now=NOW) is True
    session.commit()
    after = _row(session, pitch_id)
    assert _changed(before, after) == {"status", "verdict_at"}
    assert after["status"] == "Suggested" and after["verdict_at"] == NOW
    assert work_id not in _excluded(session)  # pitched 100 days ago: past the cooldown too


def test_clear_dismissal_sets_cleared_when_suggested_exists(session, work_id):
    """Prod can hold a Dismissed row NEWER than a Suggested one only through legacy
    writes; the unique index allows one Suggested row, so the dismissal goes inert."""
    suggested = _pitch(session, work_id, days_ago=300)
    dismissed = _pitch(session, work_id, status="Dismissed", days_ago=100)
    assert service.clear_dismissal(session, user_id=ME, work_id=work_id, now=NOW) is True
    session.commit()
    assert _row(session, dismissed)["status"] == "Cleared"
    assert _row(session, dismissed)["verdict_at"] == NOW
    assert _row(session, suggested)["status"] == "Suggested"
    assert work_id not in _excluded(session)


@pytest.mark.parametrize("latest", ["Suggested", "Cleared", "Read", "Removed"])
def test_clear_dismissal_is_a_noop_when_the_latest_verdict_is_not_a_dismissal(session, work_id, latest):
    older = _pitch(session, work_id, status="Dismissed", days_ago=300)
    newer = _pitch(session, work_id, status=latest, days_ago=100)
    before = (_row(session, older), _row(session, newer))
    assert service.clear_dismissal(session, user_id=ME, work_id=work_id, now=NOW) is False
    session.commit()
    assert (_row(session, older), _row(session, newer)) == before


def test_clear_dismissal_without_any_pitch_is_a_noop(session, work_id):
    assert service.clear_dismissal(session, user_id=ME, work_id=work_id, now=NOW) is False


def test_clear_dismissal_leaves_another_users_dismissal(session, work_id):
    other = make_user(session)
    session.commit()
    theirs = _pitch(session, work_id, user_id=other, status="Dismissed", days_ago=1)
    assert service.clear_dismissal(session, user_id=ME, work_id=work_id, now=NOW) is False
    session.commit()
    assert _row(session, theirs)["status"] == "Dismissed"


@pytest.mark.parametrize("source", ["chat", "reader", "import"])
def test_save_clears_dismissal(session, work_id, source):
    pitch_id = _pitch(session, work_id, status="Dismissed", days_ago=100)
    entry, created = toread.save(session, user_id=ME, work_id=work_id, source=source)
    session.commit()
    assert created is True
    assert _row(session, pitch_id)["status"] == "Suggested"
    assert _row(session, pitch_id)["verdict_at"] is not None

    # saved and later removed: not excluded forever
    toread.remove(session, user_id=ME, entry_id=entry.id)
    session.commit()
    assert work_id not in _excluded(session)


def test_save_of_a_book_already_on_the_list_still_clears_the_dismissal(session, work_id):
    session.add(ToRead(user_id=ME, work_id=work_id, source="reader", state="saved"))
    pitch_id = _pitch(session, work_id, status="Dismissed", days_ago=10)
    _entry, created = toread.save(session, user_id=ME, work_id=work_id, source="chat")
    session.commit()
    assert created is False
    assert _row(session, pitch_id)["status"] == "Suggested"


def test_save_leaves_a_non_dismissed_pitch_untouched(session, work_id):
    pitch_id = _pitch(session, work_id, days_ago=10)
    before = _row(session, pitch_id)
    toread.save(session, user_id=ME, work_id=work_id, source="chat", suggestion_id=pitch_id)
    session.commit()
    assert _row(session, pitch_id) == before


@pytest.mark.parametrize("status", ["Suggested", "Cleared", "Removed", "Read"])
def test_dismiss_marks_the_row_and_nothing_else(session, work_id, status):
    pitch_id = _pitch(session, work_id, status=status, days_ago=2)
    before = _row(session, pitch_id)
    row = service.dismiss(session, user_id=ME, pitch_id=pitch_id, now=NOW)
    session.commit()
    after = _row(session, pitch_id)
    assert row.id == pitch_id
    assert _changed(before, after) == {"status", "verdict_at"}
    assert after["status"] == "Dismissed" and after["verdict_at"] == NOW
    assert count(session, ToRead) == 0
    assert history_count(session) == 0
    assert work_id in _excluded(session)


def test_dismiss_is_idempotent(session, work_id):
    pitch_id = _pitch(session, work_id, days_ago=2)
    service.dismiss(session, user_id=ME, pitch_id=pitch_id, now=NOW)
    session.commit()
    once = _row(session, pitch_id)
    service.dismiss(session, user_id=ME, pitch_id=pitch_id, now=NOW + timedelta(hours=1))
    session.commit()
    assert _row(session, pitch_id) == once  # verdict_at keeps the first dismissal's time


@pytest.mark.parametrize("entry_state", ["saved", "reading"])
def test_dismiss_on_list_raises_and_changes_nothing(session, work_id, entry_state):
    pitch_id = _pitch(session, work_id, days_ago=2)
    entry, _ = toread.save(session, user_id=ME, work_id=work_id, source="chat", suggestion_id=pitch_id)
    if entry_state == "reading":
        toread.start(session, user_id=ME, entry_id=entry.id, fmt="ebook")
    session.commit()
    before = _row(session, pitch_id)
    entry_before = dict(session.execute(select(ToRead.__table__)).mappings().one())

    with pytest.raises(service.PitchOnList):
        service.dismiss(session, user_id=ME, pitch_id=pitch_id, now=NOW)
    session.rollback()

    assert _row(session, pitch_id) == before
    assert dict(session.execute(select(ToRead.__table__)).mappings().one()) == entry_before


@pytest.mark.parametrize("call", ["dismiss", "undismiss"])
def test_another_users_pitch_is_not_found(session, work_id, call):
    other = make_user(session)
    session.commit()
    theirs = _pitch(session, work_id, user_id=other, status="Dismissed" if call == "undismiss" else "Suggested")
    before = _row(session, theirs)
    with pytest.raises(service.PitchNotFound):
        getattr(service, call)(session, user_id=ME, pitch_id=theirs, now=NOW)
    with pytest.raises(service.PitchNotFound):
        getattr(service, call)(session, user_id=ME, pitch_id=uuid4(), now=NOW)
    session.rollback()
    assert _row(session, theirs) == before


def test_undismiss_puts_the_row_back(session, work_id):
    pitch_id = _pitch(session, work_id, days_ago=2)
    service.dismiss(session, user_id=ME, pitch_id=pitch_id, now=NOW)
    session.commit()
    before = _row(session, pitch_id)
    service.undismiss(session, user_id=ME, pitch_id=pitch_id, now=NOW + timedelta(minutes=1))
    session.commit()
    after = _row(session, pitch_id)
    assert _changed(before, after) == {"status", "verdict_at"}
    assert after["status"] == "Suggested"
    assert after["verdict_at"] == NOW + timedelta(minutes=1)


def test_undismiss_with_another_suggested_row_sets_cleared(session, work_id):
    dismissed = _pitch(session, work_id, status="Dismissed", days_ago=30)
    suggested = _pitch(session, work_id, days_ago=1)
    row = service.undismiss(session, user_id=ME, pitch_id=dismissed, now=NOW)
    session.commit()
    assert row.status == "Cleared"
    assert _row(session, dismissed)["status"] == "Cleared"
    assert _row(session, suggested)["status"] == "Suggested"


@pytest.mark.parametrize("status", ["Suggested", "Cleared", "Read", "Removed"])
def test_undismiss_of_a_row_that_is_not_dismissed_is_a_noop(session, work_id, status):
    pitch_id = _pitch(session, work_id, status=status, days_ago=2)
    before = _row(session, pitch_id)
    service.undismiss(session, user_id=ME, pitch_id=pitch_id, now=NOW)
    session.commit()
    assert _row(session, pitch_id) == before


def _wait_until_blocked(manager: DatabaseManager, thread: threading.Thread, holder: Session) -> None:
    """Barrier (the test_concurrent_trope_links pattern): return once a backend is
    lock-waiting on the holder's backend. Fails rather than degrade into a non-race."""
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
                pytest.fail("the second session finished without ever blocking: not a race")
            time.sleep(0.02)
    pytest.fail("the second session never blocked on the first")


@pytest.mark.parametrize("call", ["undismiss", "clear_dismissal"])
def test_undismiss_race_never_raises(manager, session, work_id, call):
    """Review Focus 2. One session has inserted a fresh 'Suggested' row for the work and
    not committed; another takes back a dismissal of the same work. The second cannot see
    the first's row, tries 'Suggested', blocks on uq_suggestions_active, and when the
    first commits must settle on 'Cleared' instead of raising."""
    dismissed = _pitch(session, work_id, status="Dismissed", days_ago=1)

    holder = Session(manager.engine)
    holder.add(Suggestions(user_id=ME, work_id=work_id, status="Suggested", suggested_at=NOW - timedelta(days=2)))
    holder.flush()  # uncommitted: holds the unique-index entry

    outcome: dict = {}

    def _take_back():
        s = Session(manager.engine)
        try:
            if call == "undismiss":
                service.undismiss(s, user_id=ME, pitch_id=dismissed, now=NOW)
            else:
                outcome["cleared"] = service.clear_dismissal(s, user_id=ME, work_id=work_id, now=NOW)
            s.commit()
        except Exception as e:  # noqa: BLE001 - the assertion below reports it
            outcome["error"] = e
            s.rollback()
        finally:
            s.close()

    thread = threading.Thread(target=_take_back)
    thread.start()
    try:
        _wait_until_blocked(manager, thread, holder)
        holder.commit()
    finally:
        holder.close()
        thread.join(timeout=_BLOCK_TIMEOUT_S)

    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")
    after = _row(session, dismissed)
    assert after["status"] == "Cleared"
    assert after["verdict_at"] == NOW
    statuses = sorted(session.execute(select(Suggestions.status)).scalars())
    assert statuses == ["Cleared", "Suggested"]


def test_save_racing_a_dismiss_ends_with_the_book_kept(manager, session, work_id):
    """A Save and a Not for me on the same book at the same moment. The dismiss holds the
    pitch row; the save has inserted its entry and waits on that row in clear_dismissal.
    When the dismiss commits, the save must see it and take it back: the reader's list
    entry never sits beside a live dismissal."""
    pitch_id = _pitch(session, work_id, days_ago=1)

    dismisser = Session(manager.engine)
    service.dismiss(dismisser, user_id=ME, pitch_id=pitch_id, now=NOW)  # row locked, uncommitted

    outcome: dict = {}

    def _save():
        s = Session(manager.engine)
        try:
            toread.save(s, user_id=ME, work_id=work_id, source="chat", suggestion_id=pitch_id)
            s.commit()
        except Exception as e:  # noqa: BLE001
            outcome["error"] = e
            s.rollback()
        finally:
            s.close()

    thread = threading.Thread(target=_save)
    thread.start()
    try:
        _wait_until_blocked(manager, thread, dismisser)
        dismisser.commit()
    finally:
        dismisser.close()
        thread.join(timeout=_BLOCK_TIMEOUT_S)

    assert "error" not in outcome, outcome.get("error")
    assert _row(session, pitch_id)["status"] == "Suggested"
    assert session.execute(select(ToRead.state)).scalars().all() == ["saved"]


def test_a_not_for_me_after_the_locked_hold_check_waits_and_is_never_taken_back(manager, session, work_id):
    """GH #392. present_recommendations judges a reader_asked pick with `dismissal_holds(lock=True)`
    and then calls `clear_dismissal`. A Not for me given in between must not land there and be
    taken back unjudged: it waits on the locked row, and lands after the presenting call."""
    pitch_id = _pitch(session, work_id, days_ago=1)  # on cooldown, not dismissed
    before = _row(session, pitch_id)

    presenter = Session(manager.engine)
    assert service.dismissal_holds(presenter, user_id=ME, work_id=work_id, lock=True) is False

    outcome: dict = {}

    def _dismiss():
        s = Session(manager.engine)
        try:
            service.dismiss(s, user_id=ME, pitch_id=pitch_id, now=NOW)
            s.commit()
        except Exception as e:  # noqa: BLE001 - the assertion below reports it
            outcome["error"] = e
            s.rollback()
        finally:
            s.close()

    thread = threading.Thread(target=_dismiss)
    thread.start()
    try:
        _wait_until_blocked(manager, thread, presenter)
        # what the presenting call does next, still holding the row
        outcome["cleared"] = service.clear_dismissal(presenter, user_id=ME, work_id=work_id, now=NOW)
        presenter.commit()
    finally:
        presenter.close()
        thread.join(timeout=_BLOCK_TIMEOUT_S)

    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")
    assert outcome["cleared"] is False
    after = _row(session, pitch_id)
    assert _changed(before, after) == {"status", "verdict_at"}
    assert (after["status"], after["verdict_at"]) == ("Dismissed", NOW)  # the reader's verdict stands
    assert session.execute(select(Suggestions.id)).scalars().all() == [pitch_id]
    assert count(session, ToRead) == 0 and history_count(session) == 0


def test_dismiss_racing_a_save_is_refused(manager, session, work_id):
    """The other order: the save holds the pitch rows (entry inserted, uncommitted); the
    dismiss waits on the row, then finds the committed entry and refuses."""
    pitch_id = _pitch(session, work_id, days_ago=1)

    saver = Session(manager.engine)
    toread.save(saver, user_id=ME, work_id=work_id, source="chat", suggestion_id=pitch_id)

    outcome: dict = {}

    def _dismiss():
        s = Session(manager.engine)
        try:
            service.dismiss(s, user_id=ME, pitch_id=pitch_id, now=NOW)
            s.commit()
            outcome["dismissed"] = True
        except service.PitchOnList:
            outcome["refused"] = True
            s.rollback()
        except Exception as e:  # noqa: BLE001
            outcome["error"] = e
            s.rollback()
        finally:
            s.close()

    thread = threading.Thread(target=_dismiss)
    thread.start()
    try:
        _wait_until_blocked(manager, thread, saver)
        saver.commit()
    finally:
        saver.close()
        thread.join(timeout=_BLOCK_TIMEOUT_S)

    assert outcome == {"refused": True}
    assert _row(session, pitch_id)["status"] == "Suggested"


# --- reads: chat rows ---------------------------------------------------------------------------


def test_recommendations_for_turns_order_and_scope(session):
    turn_a, turn_b, orphan = uuid4(), uuid4(), uuid4()
    first = make_work(session, "First Presented", "Zed Author")
    second = make_work(session, "Second Presented", "Amy Author")
    elsewhere = make_work(session, "Other Turn")
    unturned = make_work(session, "No Turn")
    session.commit()
    # inserted out of presentation order: turn_position decides, not insertion or time
    p_second = _pitch(session, second, turn_id=turn_a, turn_position=1, days_ago=0)
    p_first = _pitch(session, first, turn_id=turn_a, turn_position=0, days_ago=0)
    p_else = _pitch(session, elsewhere, turn_id=turn_b, turn_position=0)
    _pitch(session, unturned, turn_id=None)
    other = make_user(session)
    session.commit()
    _pitch(session, first, user_id=other, turn_id=turn_a, turn_position=0)

    result = service.recommendations_for_turns(session, user_id=ME, turn_ids=[turn_a, turn_b, orphan])

    assert set(result) == {turn_a, turn_b}
    assert result[turn_a] == [
        {
            "pitch_id": str(p_first),
            "work_id": str(first),
            "title": "First Presented",
            "authors": ["Zed Author"],
            "state": "none",
            "entry_id": None,
            "finished_on": None,
            "reason": None,
            "reason_choices": [],
        },
        {
            "pitch_id": str(p_second),
            "work_id": str(second),
            "title": "Second Presented",
            "authors": ["Amy Author"],
            "state": "none",
            "entry_id": None,
            "finished_on": None,
            "reason": None,
            "reason_choices": [],
        },
    ]
    assert [i["pitch_id"] for i in result[turn_b]] == [str(p_else)]
    assert service.recommendations_for_turns(session, user_id=ME, turn_ids=[]) == {}
    assert service.recommendations_for_turns(session, user_id=ME, turn_ids=[None]) == {}


def test_recommendations_carry_the_live_state(session):
    turn = uuid4()
    works = {name: make_work(session, name) for name in ("undecided", "saved", "reading", "finished", "dismissed")}
    session.commit()
    pitches = {name: _pitch(session, wid, turn_id=turn, turn_position=i) for i, (name, wid) in enumerate(works.items())}
    saved, _ = toread.save(session, user_id=ME, work_id=works["saved"], source="chat", suggestion_id=pitches["saved"])
    reading, _ = toread.save(session, user_id=ME, work_id=works["reading"], source="chat")
    toread.start(session, user_id=ME, entry_id=reading.id, fmt="audiobook")
    done, _ = toread.save(session, user_id=ME, work_id=works["finished"], source="chat")
    toread.mark_finished(session, user_id=ME, work_id=works["finished"])
    service.dismiss(session, user_id=ME, pitch_id=pitches["dismissed"], now=NOW)
    session.commit()

    items = service.recommendations_for_turns(session, user_id=ME, turn_ids=[turn])[turn]

    assert [(i["title"], i["state"], i["entry_id"]) for i in items] == [
        ("undecided", "none", None),
        ("saved", "saved", str(saved.id)),
        ("reading", "reading", str(reading.id)),
        ("finished", "finished", None),
        ("dismissed", "dismissed", None),
    ]
    assert service.rec_item(session, session.get(Suggestions, pitches["saved"])) == items[1]


def test_a_book_saved_again_after_finishing_shows_the_active_entry(session, work_id):
    turn = uuid4()
    _pitch(session, work_id, turn_id=turn, turn_position=0)
    toread.save(session, user_id=ME, work_id=work_id, source="chat")
    toread.mark_finished(session, user_id=ME, work_id=work_id)
    again, _ = toread.save(session, user_id=ME, work_id=work_id, source="reader")
    session.commit()
    (item,) = service.recommendations_for_turns(session, user_id=ME, turn_ids=[turn])[turn]
    assert (item["state"], item["entry_id"]) == ("saved", str(again.id))


def test_another_users_entry_does_not_colour_my_row(session, work_id):
    turn = uuid4()
    _pitch(session, work_id, turn_id=turn, turn_position=0)
    other = make_user(session)
    toread.save(session, user_id=other, work_id=work_id, source="reader")
    session.commit()
    (item,) = service.recommendations_for_turns(session, user_id=ME, turn_ids=[turn])[turn]
    assert (item["state"], item["entry_id"]) == ("none", None)


def _finished_on(session, turn) -> list[tuple[str, str | None]]:
    session.expire_all()
    return [
        (i["title"], i["finished_on"])
        for i in service.recommendations_for_turns(session, user_id=ME, turn_ids=[turn])[turn]
    ]


def test_a_row_marks_a_book_the_reader_finished_by_their_history_when_shown(session):
    """GH #282: the row says a pick is a re-read from the reader's history as it is when the
    row is read, as the "because" line is, so nothing is stored on the pitch."""
    turn = uuid4()
    reread = make_work(session, "The Hollow Orrery", "Ida Quill")
    fresh = make_work(session, "Unsung Gears", "Ida Quill Two")
    session.commit()
    _pitch(session, reread, turn_id=turn, turn_position=0)
    _pitch(session, fresh, turn_id=turn, turn_position=1)
    other = make_user(session)
    # another reader's history never marks my row
    make_read(session, reread, date(2020, 2, 2), user_id=other)
    make_read(session, fresh, date(2021, 3, 3), user_id=other)
    session.commit()
    assert _finished_on(session, turn) == [("The Hollow Orrery", None), ("Unsung Gears", None)]

    make_read(session, reread, date(2019, 4, 4))
    make_read(session, reread, date(2021, 5, 3), fmt="audiobook")  # the latest finish of any edition
    session.commit()
    assert _finished_on(session, turn) == [("The Hollow Orrery", "2021-05-03"), ("Unsung Gears", None)]
    pitch = session.execute(select(Suggestions).where(Suggestions.work_id == reread)).scalar_one()
    assert service.rec_item(session, pitch)["finished_on"] == "2021-05-03"


def test_a_row_marks_a_duplicate_work_of_a_book_the_reader_finished(session):
    turn = uuid4()
    read_copy = make_work(session, "The Mercy of Clocks", "James S. A. Quill")
    pitched_copy = make_work(session, "The Mercy of Clocks", "James S.A. Quill")
    same_title_other_book = make_work(session, "The Mercy of Clocks", "Someone Else")
    session.commit()
    make_read(session, read_copy, date(2020, 6, 1))
    _pitch(session, pitched_copy, turn_id=turn, turn_position=0)
    _pitch(session, same_title_other_book, turn_id=turn, turn_position=1)

    assert _finished_on(session, turn) == [("The Mercy of Clocks", "2020-06-01"), ("The Mercy of Clocks", None)]


def test_a_book_finished_after_it_was_pitched_is_not_marked(session, manager, monkeypatch):
    """The normal success path: pitched, saved, then finished, through the real history write
    (two_phase.add_read_event writes the read and finishes the entry in one transaction). The
    book was new when it was offered, so its row shows Finished and no re-read mark."""
    from agentic_librarian.core.user_context import as_user
    from agentic_librarian.enrichment import two_phase

    monkeypatch.setattr(two_phase, "db_manager", manager)
    turn = uuid4()
    work = make_work(session, "Pitched Then Read", "Ida Quill")
    session.commit()
    pitch_id = _pitch(session, work, turn_id=turn, turn_position=0, days_ago=30)
    toread.save(session, user_id=ME, work_id=work, source="chat", suggestion_id=pitch_id)
    session.commit()

    with as_user(ME):
        event = two_phase.add_read_event(work, completed=NOW.date(), rating=None, notes=None, fmt="ebook")

    assert event["to_read_resolved"] is True
    session.expire_all()
    assert history_count(session) == 1  # the finish really is in the reader's history
    (item,) = service.recommendations_for_turns(session, user_id=ME, turn_ids=[turn])[turn]
    assert (item["state"], item["finished_on"]) == ("finished", None)
    assert service.rec_item(session, session.get(Suggestions, pitch_id))["finished_on"] is None


def test_a_row_keeps_the_mark_of_a_read_before_the_pitch_when_read_again_after(session):
    turn = uuid4()
    before_pitch = (NOW - timedelta(days=4 * 365)).date()
    work = make_work(session, "Read Twice", "Ida Quill")
    imported = make_work(session, "Imported Later", "Ida Quill Two")
    session.commit()
    _pitch(session, work, turn_id=turn, turn_position=0, days_ago=30)
    _pitch(session, imported, turn_id=turn, turn_position=1, days_ago=30)
    make_read(session, work, before_pitch)
    make_read(session, work, (NOW + timedelta(days=5)).date(), fmt="audiobook")
    # a history import after the pitch, of a finish after the pitch, does not mark the old row
    make_read(session, imported, (NOW - timedelta(days=10)).date())
    session.commit()

    assert _finished_on(session, turn) == [("Read Twice", before_pitch.isoformat()), ("Imported Later", None)]


def test_rows_look_up_history_in_a_fixed_number_of_queries(session, manager):
    """One history lookup for every row of every turn, never one per row."""
    from sqlalchemy import event

    def _count(turn_ids) -> int:
        statements = []

        def _on(conn, cursor, statement, *args):
            statements.append(statement)

        event.listen(manager.engine, "before_cursor_execute", _on)
        try:
            session.expire_all()
            service.recommendations_for_turns(session, user_id=ME, turn_ids=turn_ids)
        finally:
            event.remove(manager.engine, "before_cursor_execute", _on)
        return len(statements)

    small, large = uuid4(), [uuid4() for _ in range(3)]
    work = make_work(session, "Only Book")
    session.commit()
    make_read(session, work, date(2020, 1, 1))
    _pitch(session, work, turn_id=small, turn_position=0)
    for index, turn in enumerate(large):
        for position in range(3):
            wid = make_work(session, f"Book {index}-{position}")
            session.commit()
            make_read(session, wid, date(2019, 1, 1))
            _pitch(session, wid, turn_id=turn, turn_position=position)

    assert _count([small]) == _count(large)


# --- reads: the app note --------------------------------------------------------------------------


def _conversation(session, user_id=ME):
    conv = Conversation(user_id=user_id)
    session.add(conv)
    session.commit()
    return conv.id


def _assistant_message(session, conversation_id, turn_id, at):
    session.add(
        Message(conversation_id=conversation_id, role="assistant", content="reply", turn_id=turn_id, created_at=at)
    )
    session.commit()


def test_thread_state_skips_orphan_turns_and_marks_changed(session):
    conv = _conversation(session)
    turn, failed_turn = uuid4(), uuid4()
    quiet = make_work(session, "Quiet", "A One")
    tapped = make_work(session, "Tapped", "B Two")
    kept = make_work(session, "Kept", "C Three")
    orphan = make_work(session, "Orphan")
    session.commit()
    replied_at = NOW - timedelta(minutes=30)
    pitched_at = replied_at - timedelta(seconds=20)
    for position, wid in enumerate((quiet, tapped, kept)):
        session.add(
            Suggestions(
                user_id=ME,
                work_id=wid,
                status="Suggested",
                turn_id=turn,
                turn_position=position,
                suggested_at=pitched_at,
            )
        )
    # a turn that failed after pitching: no message carries its id
    session.add(
        Suggestions(user_id=ME, work_id=orphan, status="Suggested", turn_id=failed_turn, suggested_at=pitched_at)
    )
    session.commit()
    _assistant_message(session, conv, turn, replied_at)

    tapped_pitch = session.execute(select(Suggestions.id).where(Suggestions.work_id == tapped)).scalar_one()
    service.dismiss(session, user_id=ME, pitch_id=tapped_pitch, now=NOW - timedelta(minutes=5))
    toread.save(session, user_id=ME, work_id=kept, source="chat")  # updated_at = wall clock, after replied_at
    session.commit()

    items = service.thread_state(session, user_id=ME, conversation_id=conv, since=replied_at)

    assert items == [
        {"work_id": str(quiet), "title": "Quiet", "authors": ["A One"], "outcome": "no response yet", "changed": False},
        {
            "work_id": str(tapped),
            "title": "Tapped",
            "authors": ["B Two"],
            "outcome": "marked Not for me",
            "changed": True,
        },
        {"work_id": str(kept), "title": "Kept", "authors": ["C Three"], "outcome": "saved to To Read", "changed": True},
    ]
    # with no earlier reply to compare against, nothing is "changed"
    fresh = service.thread_state(session, user_id=ME, conversation_id=conv, since=None)
    assert [i["changed"] for i in fresh] == [False, False, False]


def test_thread_state_is_newest_first_and_capped(session):
    conv = _conversation(session)
    for n in range(25):
        turn = uuid4()
        wid = make_work(session, f"Book {n:02d}")
        session.add(
            Suggestions(
                user_id=ME,
                work_id=wid,
                status="Suggested",
                turn_id=turn,
                turn_position=0,
                suggested_at=NOW - timedelta(hours=25 - n),
            )
        )
        session.commit()
        _assistant_message(session, conv, turn, NOW - timedelta(hours=25 - n))

    items = service.thread_state(session, user_id=ME, conversation_id=conv, since=None)
    assert [i["title"] for i in items] == [f"Book {n:02d}" for n in range(24, 4, -1)]
    assert len(service.thread_state(session, user_id=ME, conversation_id=conv, since=None, limit=3)) == 3


def test_thread_state_is_scoped_to_the_conversation_and_the_user(session, work_id):
    mine, other_conv = _conversation(session), _conversation(session)
    turn = uuid4()
    _pitch(session, work_id, turn_id=turn, turn_position=0)
    _assistant_message(session, other_conv, turn, NOW)
    assert service.thread_state(session, user_id=ME, conversation_id=mine, since=None) == []
    assert len(service.thread_state(session, user_id=ME, conversation_id=other_conv, since=None)) == 1

    # another reader asking about my conversation, or pitched in a turn id that collides, sees nothing
    stranger = make_user(session)
    session.commit()
    assert service.thread_state(session, user_id=stranger, conversation_id=other_conv, since=None) == []
    _pitch(session, work_id, user_id=stranger, turn_id=turn, turn_position=0)
    assert len(service.thread_state(session, user_id=ME, conversation_id=other_conv, since=None)) == 1
    assert service.thread_state(session, user_id=stranger, conversation_id=other_conv, since=None) == []


def test_latest_pitch_and_get_pitch(session, work_id):
    old = _pitch(session, work_id, status="Read", days_ago=400)
    new = _pitch(session, work_id, days_ago=1)
    assert service.latest_pitch(session, user_id=ME, work_id=work_id).id == new
    assert service.get_pitch(session, user_id=ME, pitch_id=old).id == old
    other = make_user(session)
    session.commit()
    assert service.latest_pitch(session, user_id=other, work_id=work_id) is None
    with pytest.raises(service.PitchNotFound):
        service.get_pitch(session, user_id=other, pitch_id=old)


def test_thread_state_lists_a_turns_books_in_row_order_even_when_presented_in_two_calls(session):
    """Found by the adversarial pass. A turn presents A and C, then (a refused pick replaced)
    D in a second call a few seconds later. The rows show A, C, D by position; the note must
    list them the same way, or "save the third one" resolves to the wrong book. Across
    replies the newest reply comes first."""
    conv = _conversation(session)
    old_turn, new_turn = uuid4(), uuid4()
    works = {name: make_work(session, name) for name in ("Older", "A", "C", "D")}
    session.commit()
    first_call = NOW - timedelta(minutes=10)
    for name, turn, position, at in (
        ("Older", old_turn, 0, NOW - timedelta(hours=2)),
        ("D", new_turn, 2, first_call + timedelta(seconds=8)),  # the second call: later suggested_at
        ("A", new_turn, 0, first_call),
        ("C", new_turn, 1, first_call),
    ):
        session.add(
            Suggestions(
                user_id=ME,
                work_id=works[name],
                status="Suggested",
                turn_id=turn,
                turn_position=position,
                suggested_at=at,
            )
        )
    session.commit()
    _assistant_message(session, conv, old_turn, NOW - timedelta(hours=2))
    _assistant_message(session, conv, new_turn, first_call + timedelta(seconds=30))

    note_order = [i["title"] for i in service.thread_state(session, user_id=ME, conversation_id=conv, since=None)]
    row_order = [
        i["title"] for i in service.recommendations_for_turns(session, user_id=ME, turn_ids=[new_turn])[new_turn]
    ]

    assert row_order == ["A", "C", "D"]
    assert note_order == ["A", "C", "D", "Older"]


def test_thread_state_ignores_a_user_message_that_carries_a_turn_id(session, work_id):
    """Only assistant messages tie a turn to a reply; a pitch is listed once however many
    messages carry its turn id."""
    conv = _conversation(session)
    turn = uuid4()
    _pitch(session, work_id, turn_id=turn, turn_position=0)
    session.add(Message(conversation_id=conv, role="user", content="q", turn_id=turn))
    session.commit()
    assert service.thread_state(session, user_id=ME, conversation_id=conv, since=None) == []
    _assistant_message(session, conv, turn, NOW)
    assert len(service.thread_state(session, user_id=ME, conversation_id=conv, since=None)) == 1


# --- a saved book is a reason too (2026-12-16) ---------------------------------------------------


def _save(session, title, *, user_id=ME, state="saved", work_id=None, author=None):
    wid = work_id or make_work(session, title, author)
    session.add(ToRead(user_id=user_id, work_id=wid, source="reader", state=state))
    session.commit()
    return wid


def test_validate_because_keeps_a_title_on_the_to_read_list(session, work_id):
    _save(session, "Saved For Later")
    assert _validated_title(session, work_id, "saved  for LATER") == "Saved For Later"
    hit = service.history_titles(session, user_id=ME, titles=["Saved For Later"])["saved for later"]
    assert hit.saved is True and hit.rating is None


@pytest.mark.parametrize(
    ("state", "expected"), [("saved", "Listed"), ("reading", "Listed"), ("finished", None), ("removed", None)]
)
def test_validate_because_counts_only_entries_still_on_the_list(session, work_id, state, expected):
    _save(session, "Listed", state=state)
    assert _validated_title(session, work_id, "Listed") == expected


def test_validate_because_ignores_another_readers_saved_book(session, work_id):
    other = make_user(session)
    _save(session, "Theirs To Read", user_id=other)
    assert _validated_title(session, work_id, "Theirs To Read") is None
    assert _validated_title(session, work_id, "Theirs To Read", user_id=other) == "Theirs To Read"


def test_validate_because_never_names_the_pitched_book_even_when_saved(session):
    wid = _save(session, "Saved And Pitched")
    assert _validated_title(session, wid, "Saved And Pitched") is None


@pytest.mark.parametrize("rating", [1, 2])
def test_history_decides_a_low_rating_wins_over_a_saved_entry(session, work_id, rating):
    wid = _read(session, "Read And Saved", rating=rating)
    _save(session, "Read And Saved", work_id=wid)
    assert _validated_title(session, work_id, "Read And Saved") is None


def test_a_book_both_read_and_saved_gets_the_history_kind(session, work_id):
    wid = _read(session, "Read And Saved", rating=5)
    _save(session, "Read And Saved", work_id=wid)
    hit = service.history_titles(session, user_id=ME, titles=["Read And Saved"])["read and saved"]
    assert hit.saved is False and hit.rating == 5
    assert service.because_line({"read and saved": hit}, "Read And Saved") == ("Read And Saved", "loved")


def test_two_saved_works_sharing_a_title_name_the_most_recently_saved(session, work_id):
    older = _save(session, "Twin Title", author="First Author")
    newer = _save(session, "Twin Title", author="Second Author")
    hit = service.history_titles(session, user_id=ME, titles=["Twin Title"])["twin title"]
    assert hit.work_id == newer != older


def test_the_saved_lookup_runs_only_for_titles_history_did_not_find(session, work_id):
    from sqlalchemy import event

    _read(session, "Already Read", rating=5)
    _save(session, "On The List")
    seen: list[str] = []

    def record(_c, _cur, statement, *_r):
        seen.append(statement)

    event.listen(session.get_bind(), "before_cursor_execute", record)
    try:
        service.history_titles(session, user_id=ME, titles=["Already Read"])
        assert len(seen) == 1
        seen.clear()
        found = service.history_titles(session, user_id=ME, titles=["Already Read", "On The List", "Nowhere"])
        assert len(seen) == 2
    finally:
        event.remove(session.get_bind(), "before_cursor_execute", record)
    assert sorted(found) == ["already read", "on the list"]
