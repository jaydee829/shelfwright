"""The Librarian's pitch-memory tools against real Postgres (GH #163): present_recommendations,
recall_pitches, save_to_read, get_to_read_list, and the changed update_reading_status /
update_suggestion_status. Each test asserts all three tables the tools could touch
(`suggestions`, `to_read`, `reading_history`), because the failure class here is a tool
that reports the right thing and writes the wrong one."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from agentic_librarian.core import turn_context
from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user
from agentic_librarian.db.models import (
    Author,
    Conversation,
    Edition,
    Message,
    ReadingHistory,
    Suggestions,
    ToRead,
    Trope,
    Work,
    WorkContributor,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.ideas.turn_state import Given, TurnState
from agentic_librarian.mcp import server as mcp_server
from agentic_librarian.mcp.server import RecommendationPick
from agentic_librarian.pitches import service as pitches_service
from agentic_librarian.toread import service as toread
from test.integration.toread_helpers import count, history_count, make_read, make_user, make_work

pytestmark = pytest.mark.db_integration

ME = DEFAULT_USER_ID
_FIXTURE = json.loads((Path(__file__).parent.parent / "data" / "trope_embeddings.json").read_text())
_WHY = "A tight heist with a crew you will root for."
_LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def manager(db_url, monkeypatch):
    m = DatabaseManager(db_url)
    monkeypatch.setattr(mcp_server, "db_manager", m)
    monkeypatch.setattr(two_phase, "db_manager", m)
    yield m
    m.engine.dispose()


def _work(manager, title="Pitched Book", author=None) -> str:
    """A catalog work. A second book by an author already in the catalog shares the author
    row (author names are unique), as two volumes of one series do."""
    name = author or f"{title} Author"
    with manager.get_session() as s:
        known = s.execute(select(Author).where(Author.name == name)).scalar_one_or_none()
        if known is None:
            return str(make_work(s, title, name))
        work = Work(title=title)
        s.add(work)
        s.flush()
        s.add(WorkContributor(work_id=work.id, author_id=known.id, role="Author"))
        s.flush()
        return str(work.id)


def _pitches(manager, user_id=ME) -> list[dict]:
    with manager.get_session() as s:
        rows = s.execute(
            select(Suggestions.__table__)
            .where(Suggestions.user_id == user_id)
            .order_by(Suggestions.turn_position, Suggestions.suggested_at)
        )
        return [dict(r) for r in rows.mappings()]


def _entries(manager, user_id=ME) -> list[dict]:
    with manager.get_session() as s:
        return [dict(r) for r in s.execute(select(ToRead.__table__).where(ToRead.user_id == user_id)).mappings()]


def _seed_pitch(manager, work_id, *, status="Suggested", days_ago=0.0, user_id=ME, **columns) -> dict:
    with manager.get_session() as s:
        row = Suggestions(
            user_id=user_id,
            work_id=work_id,
            status=status,
            context="chat",
            justification=columns.pop("justification", "An older reason."),
            suggested_at=datetime.now(UTC) - timedelta(days=days_ago),
            **columns,
        )
        s.add(row)
        s.flush()
        return dict(s.execute(select(Suggestions.__table__).where(Suggestions.id == row.id)).mappings().one())


def _title(work_id) -> str:
    """The catalog title of a work, as the Librarian would have it from a tool result."""
    uuid_obj = mcp_server._parse_uuid(work_id)
    if uuid_obj is None:
        return "No Such Title"
    with mcp_server.db_manager.get_session() as s:
        return s.execute(select(Work.title).where(Work.id == uuid_obj)).scalar_one_or_none() or "No Such Title"


def _pick(work_id, justification=_WHY, **extra) -> dict:
    """A pick as the Librarian must send it (ADR-073): the id and, unless the test says
    otherwise, that work's own title."""
    extra.setdefault("title", _title(work_id))
    return {"work_id": work_id, "justification": justification, **extra}


def _set_status(work_id, status, **extra) -> str:
    extra.setdefault("title", _title(work_id))
    return mcp_server.update_suggestion_status(work_id, status, **extra)


def _save(work_id, **extra) -> str:
    extra.setdefault("title", _title(work_id))
    return mcp_server.save_to_read(work_id, **extra)


def _no_side_effects(manager):
    assert _entries(manager) == []
    with manager.get_session() as s:
        assert history_count(s) == 0


# --- present_recommendations -------------------------------------------------------------------


def test_present_records_pitches_in_order_and_never_creates_to_read_entry(manager):
    first, second = _work(manager, "First"), _work(manager, "Second")
    conversation, turn = uuid4(), uuid4()

    with as_turn(conversation, turn):
        out = mcp_server.present_recommendations([_pick(first), _pick(second, "A slow first contact.")])

    assert out == {
        "presented": [
            {
                "work_id": first,
                "title": "First",
                "authors": ["First Author"],
                "state": "none",
                "because_tropes": [],
                "because_title": None,
                "re_read": False,
                "finished_on": None,
            },
            {
                "work_id": second,
                "title": "Second",
                "authors": ["Second Author"],
                "state": "none",
                "because_tropes": [],
                "because_title": None,
                "re_read": False,
                "finished_on": None,
            },
        ],
        "refused": [],
    }
    rows = _pitches(manager)
    assert [(str(r["work_id"]), r["turn_position"], r["justification"]) for r in rows] == [
        (first, 0, _WHY),
        (second, 1, "A slow first contact."),
    ]
    for r in rows:
        assert (r["status"], r["context"], r["turn_id"], r["conversation_id"]) == (
            "Suggested",
            "chat",
            turn,
            conversation,
        )
        assert r["verdict_at"] is None
    _no_side_effects(manager)


def test_present_same_turn_recall_is_not_refused(manager):
    """Review Focus 1: a second call in the same turn (the retry after a refused pick or a
    too-long justification) must not be refused by the pitch's own cooldown, must not add a
    row, and must not move the book's position."""
    first, second, third = _work(manager, "First"), _work(manager, "Second"), _work(manager, "Third")
    turn = uuid4()

    with as_turn(uuid4(), turn):
        mcp_server.present_recommendations([_pick(first), _pick(second)])
        again = mcp_server.present_recommendations([_pick(second, "Shorter."), _pick(third)])

    assert again["refused"] == []
    assert [p["title"] for p in again["presented"]] == ["Second", "Third"]
    rows = _pitches(manager)
    assert [(str(r["work_id"]), r["turn_position"]) for r in rows] == [(first, 0), (second, 1), (third, 2)]
    assert rows[1]["justification"] == "Shorter."
    assert {r["turn_id"] for r in rows} == {turn}


@pytest.mark.parametrize(
    "status,days_ago,reason",
    [("Suggested", 3, "cooldown"), ("Dismissed", 3, "dismissed"), ("Dismissed", 400, "dismissed")],
)
def test_present_refuses_cooldown_and_dismissed_without_reader_asked(manager, status, days_ago, reason):
    work_id = _work(manager)
    before = _seed_pitch(manager, work_id, status=status, days_ago=days_ago, turn_id=uuid4(), turn_position=0)

    with as_turn(uuid4(), uuid4()):  # a LATER turn
        out = mcp_server.present_recommendations([_pick(work_id)])

    assert out["presented"] == []
    (refusal,) = out["refused"]
    assert (refusal["work_id"], refusal["reason"]) == (work_id, reason)
    assert "reader_asked=true" in refusal["message"]
    assert _pitches(manager) == [before]  # suggested_at, turn_id and everything else untouched
    _no_side_effects(manager)


@pytest.mark.parametrize("status,days_ago", [("Suggested", 3), ("Dismissed", 3), ("Dismissed", 400)])
def test_present_reader_asked_clears_dismissal_and_repitches(manager, status, days_ago):
    work_id = _work(manager)
    old_turn = uuid4()
    before = _seed_pitch(manager, work_id, status=status, days_ago=days_ago, turn_id=old_turn, turn_position=4)
    conversation, turn = uuid4(), uuid4()

    # GH #392: a Not for me is lifted only when the reader wrote the title, as here
    with as_turn(conversation, turn, reader_message="Could I see Pitched Book after all?"):
        out = mcp_server.present_recommendations([_pick(work_id, "You asked for it.", reader_asked=True)])
        owed = dict(turn_context.pending_moves())

    assert out == {
        "presented": [
            {
                "work_id": work_id,
                "title": "Pitched Book",
                "authors": ["Pitched Book Author"],
                "state": "none",
                "because_tropes": [],
                "because_title": None,
                "re_read": False,
                "finished_on": None,
            }
        ],
        "refused": [],
    }
    (row,) = _pitches(manager)  # the same row, refreshed: never a second one
    assert row["id"] == before["id"]
    assert row["status"] == "Suggested"
    # GH #293: the row stays where it is shown; the turn owes its move to the reply it has
    # not stored yet (test_chat_api.py drives the whole turn)
    assert (row["turn_id"], row["conversation_id"], row["turn_position"]) == (old_turn, None, 4)
    assert owed == {before["id"]: 0}
    assert row["justification"] == "You asked for it."
    assert row["suggested_at"] > before["suggested_at"]
    assert (row["verdict_at"] is not None) is (status == "Dismissed")
    _no_side_effects(manager)


def test_a_retry_in_the_turn_that_repitched_a_book_is_not_refused_and_keeps_its_place(manager):
    """GH #293. The re-pitched row still carries the earlier reply's turn id, so the rules
    that ask "pitched in this turn?" go by what the turn re-pitched: the retry that shortens
    a refused justification is not refused by the cooldown the first call restarted, keeps
    the reasons it does not resend, and takes no second position; a later book in the turn
    takes the next one."""
    asked, fresh, later = _troped_work(manager, "Asked Again"), _work(manager, "Fresh"), _work(manager, "Later")
    _history(manager, "The Martian", rating=5)
    old_turn, old_conversation = uuid4(), uuid4()
    before = _seed_pitch(
        manager, asked, days_ago=3, turn_id=old_turn, conversation_id=old_conversation, turn_position=4
    )
    turn = uuid4()

    with as_turn(uuid4(), turn):
        first = mcp_server.present_recommendations(
            [
                _pick(asked, "x" * 501, reader_asked=True, because_tropes=["Heist"], because_title="The Martian"),
                _pick(fresh),
            ]
        )
        retry = mcp_server.present_recommendations([_pick(asked, "A short one.")])  # no reader_asked, no reasons
        third = mcp_server.present_recommendations([_pick(later)])
        owed = dict(turn_context.pending_moves())

    assert first["refused"] == [] and "note" in first["presented"][0]
    assert retry["refused"] == []
    (item,) = retry["presented"]
    assert "note" not in item
    assert (item["because_tropes"], item["because_title"]) == (["Heist"], "The Martian")
    assert third["refused"] == []
    rows = {str(r["work_id"]): r for r in _pitches(manager)}
    assert set(rows) == {asked, fresh, later}
    row = rows[asked]
    assert row["id"] == before["id"]
    assert (row["turn_id"], row["conversation_id"], row["turn_position"]) == (old_turn, old_conversation, 4)
    assert (row["justification"], row["because_tropes"], row["because_title"]) == (
        "A short one.",
        ["Heist"],
        "The Martian",
    )
    assert row["suggested_at"] > before["suggested_at"]
    assert owed == {before["id"]: 0}  # its place under the reply to come: first, where it was presented
    assert [(rows[w]["turn_id"], rows[w]["turn_position"]) for w in (fresh, later)] == [(turn, 1), (turn, 2)]
    assert _entries(manager) == []


def test_a_repitch_in_a_later_turn_without_reader_asked_is_still_refused(manager):
    """The same-turn exemption is for the turn that re-pitched the row, no other."""
    work_id = _work(manager)
    _seed_pitch(manager, work_id, days_ago=3, turn_id=uuid4(), turn_position=0)

    with as_turn(uuid4(), uuid4()):
        accepted = mcp_server.present_recommendations([_pick(work_id, reader_asked=True)])
    with as_turn(uuid4(), uuid4()):
        refused = mcp_server.present_recommendations([_pick(work_id)])
        owed = dict(turn_context.pending_moves())

    assert accepted["refused"] == []
    assert [(r["work_id"], r["reason"]) for r in refused["refused"]] == [(work_id, "cooldown")]
    assert owed == {}


def test_a_repitch_with_no_turn_leaves_the_row_under_its_reply(manager):
    """GH #293: with no turn (the CLI, the Claude backend) there is no reply to move the row
    to, so it stays under the reply that shows it instead of losing its turn."""
    work_id = _work(manager)
    old_turn, old_conversation = uuid4(), uuid4()
    before = _seed_pitch(
        manager, work_id, days_ago=3, turn_id=old_turn, conversation_id=old_conversation, turn_position=2
    )

    out = mcp_server.present_recommendations([_pick(work_id, "You asked for it.", reader_asked=True)])

    assert out["refused"] == [] and [p["work_id"] for p in out["presented"]] == [work_id]
    (row,) = _pitches(manager)
    assert row["id"] == before["id"]
    assert (row["turn_id"], row["conversation_id"], row["turn_position"]) == (old_turn, old_conversation, 2)
    assert (row["justification"], row["status"]) == ("You asked for it.", "Suggested")
    assert row["suggested_at"] > before["suggested_at"]
    _no_side_effects(manager)


def test_present_readmits_a_pitch_after_the_cooldown(manager, monkeypatch):
    monkeypatch.delenv("PITCH_COOLDOWN_DAYS", raising=False)
    work_id = _work(manager)
    before = _seed_pitch(manager, work_id, days_ago=61)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(work_id)])

    assert out["refused"] == []
    (row,) = _pitches(manager)
    assert row["id"] == before["id"] and row["suggested_at"] > before["suggested_at"]


def test_present_mixed_batch(manager):
    """One garbage id, one unknown UUID, one cooled-down book and one valid: the valid one
    is still presented, and exactly one row is written."""
    valid, cooled = _work(manager, "Valid"), _work(manager, "Cooled")
    cooled_before = _seed_pitch(manager, cooled, days_ago=2)
    unknown = str(uuid4())

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations(
            [_pick("The Daughters' War"), _pick(unknown), _pick(cooled), _pick(valid)]
        )

    assert [p["work_id"] for p in out["presented"]] == [valid]
    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [
        ("The Daughters' War", "invalid_work_id"),
        (unknown, "unknown_work"),
        (cooled, "cooldown"),
    ]
    assert all(r["message"] for r in out["refused"])
    rows = {str(r["work_id"]): r for r in _pitches(manager)}
    assert set(rows) == {valid, cooled}
    assert rows[cooled] == cooled_before
    assert rows[valid]["turn_position"] == 0  # refused picks do not consume a position
    _no_side_effects(manager)


def test_present_refuses_a_mistyped_id_and_names_the_handed_book_of_its_title(manager):
    """GH #420: an id with one character wrong, sent with the title of a book find_books handed over in the
    turn, is refused as unknown_work with a message naming that book; the other picks are presented, and
    nothing is written for the refused one."""
    whiteout, other = _work(manager, "Whiteout"), _work(manager, "Strike Me Down")
    state = TurnState()
    state.hand_over(
        lambda _before: [
            Given(UUID(whiteout), "Whiteout", ("Whiteout Author",)),
            Given(UUID(other), "Strike Me Down", ("Strike Me Down Author",)),
        ]
    )
    mistyped, unknown = str(uuid4()), str(uuid4())

    with as_turn(uuid4(), uuid4(), search_state=state):
        out = mcp_server.present_recommendations(
            [_pick(mistyped, title="Whiteout"), _pick(other), _pick(unknown, title="The Paris Vendetta")]
        )

    assert [p["work_id"] for p in out["presented"]] == [other]
    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [
        (mistyped, "unknown_work"),
        (unknown, "unknown_work"),
    ]
    hinted, plain = (r["message"] for r in out["refused"])
    assert f"find_books handed over 'Whiteout' by Whiteout Author as {whiteout} in this turn" in hinted
    assert plain == mcp_server._REFUSALS["unknown_work"]
    rows = _pitches(manager)
    assert [(str(r["work_id"]), r["turn_position"], r["justification"]) for r in rows] == [(other, 0, _WHY)]
    _no_side_effects(manager)


def test_present_accepts_dicts_and_models(manager):
    as_dict, as_model = _work(manager, "From Claude"), _work(manager, "From ADK")

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations(
            [_pick(as_dict), RecommendationPick(work_id=as_model, title="From ADK", justification="Typed.")]
        )

    assert [p["title"] for p in out["presented"]] == ["From Claude", "From ADK"]
    assert [r["justification"] for r in _pitches(manager)] == [_WHY, "Typed."]


@pytest.mark.parametrize("picks", [[], [None], [42]])
def test_present_with_nothing_usable_writes_nothing(manager, picks):
    out = mcp_server.present_recommendations(picks)
    assert out["presented"] == []
    assert "error" not in out
    assert _pitches(manager) == []


@pytest.mark.parametrize("picks", [None, "a string", 7, '[{"work_id": "x", "justification": "y"}]'])
def test_present_says_so_when_picks_is_not_a_list(manager, picks):
    """An empty success here would leave the model recommending in prose with no rows and
    no idea why."""
    out = mcp_server.present_recommendations(picks)
    assert out["presented"] == [] and out["refused"] == []
    assert out["error"] == "Nothing was presented: picks must be a list of {work_id, title, justification} objects."
    assert _pitches(manager) == []


@pytest.mark.parametrize("as_model", [False, True])
def test_present_accepts_one_book_sent_bare(manager, as_model):
    work_id = _work(manager)
    pick = RecommendationPick(work_id=work_id, title="Pitched Book", justification=_WHY) if as_model else _pick(work_id)
    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations(pick)
    assert [p["work_id"] for p in out["presented"]] == [work_id]
    assert len(_pitches(manager)) == 1


def test_present_calls_for_one_reader_run_one_at_a_time(manager):
    """Found by the adversarial pass. The model can issue several present_recommendations
    calls in one turn in parallel; each would read the same "next position". They are
    serialized per reader: with the reader's presenting lock held elsewhere, a call waits,
    and once released it takes the next free position."""
    import threading
    import time

    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from agentic_librarian.db.get_or_create import advisory_xact_lock

    first, second = _work(manager, "First"), _work(manager, "Second")
    conversation, turn = uuid4(), uuid4()
    with as_turn(conversation, turn):
        mcp_server.present_recommendations([_pick(first)])

    holder = Session(manager.engine)
    assert advisory_xact_lock(holder, mcp_server.PRESENT_LOCK_NAMESPACE, str(ME)) is True
    holder_pid = holder.connection().exec_driver_sql("SELECT pg_backend_pid()").scalar()
    result: dict = {}

    def _present():
        with as_user(ME), as_turn(conversation, turn):
            result["out"] = mcp_server.present_recommendations([_pick(second)])

    thread = threading.Thread(target=_present)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        blocked = False
        with manager.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as probe:
            while time.monotonic() < deadline and thread.is_alive():
                blocked = bool(
                    probe.execute(
                        text(
                            "SELECT count(*) FROM pg_stat_activity "
                            "WHERE wait_event_type = 'Lock' AND :holder = ANY(pg_blocking_pids(pid))"
                        ),
                        {"holder": holder_pid},
                    ).scalar()
                )
                if blocked:
                    break
                time.sleep(0.02)
        assert blocked, "the second call never waited for the reader's presenting lock"
        assert "out" not in result
    finally:
        holder.rollback()
        holder.close()
        thread.join(timeout=15)

    assert [p["title"] for p in result["out"]["presented"]] == ["Second"]
    assert [(str(r["work_id"]), r["turn_position"]) for r in _pitches(manager)] == [(first, 0), (second, 1)]


def test_another_readers_presenting_lock_does_not_block_mine(manager):
    from sqlalchemy.orm import Session

    from agentic_librarian.db.get_or_create import advisory_xact_lock

    work_id = _work(manager)
    with manager.get_session() as s:
        other = make_user(s)
    holder = Session(manager.engine)
    try:
        advisory_xact_lock(holder, mcp_server.PRESENT_LOCK_NAMESPACE, str(other))
        out = mcp_server.present_recommendations([_pick(work_id)])
    finally:
        holder.rollback()
        holder.close()
    assert [p["work_id"] for p in out["presented"]] == [work_id]


def test_present_without_turn_context_writes_null_turn(manager):
    """The CLI and the Claude backend run tools with no turn: the pitch is still recorded
    (it cools down) but belongs to no reply, so it has no position either."""
    work_id = _work(manager)

    out = mcp_server.present_recommendations([_pick(work_id)])

    assert [p["work_id"] for p in out["presented"]] == [work_id]
    (row,) = _pitches(manager)
    assert (row["turn_id"], row["conversation_id"], row["turn_position"]) == (None, None, None)
    # and a second call, still with no turn, is a later pitch: refused, not "same turn"
    again = mcp_server.present_recommendations([_pick(work_id)])
    assert [r["reason"] for r in again["refused"]] == ["cooldown"]


def test_present_overlong_justification_not_stored_and_noted(manager):
    work_id = _work(manager)
    turn = uuid4()

    with as_turn(uuid4(), turn):
        out = mcp_server.present_recommendations([_pick(work_id, "x" * 501)])
        (item,) = out["presented"]
        assert "NOT stored" in item["note"] and "present_recommendations" in item["note"]
        (row,) = _pitches(manager)
        assert row["justification"] is None  # nothing stored, not a truncated prefix

        retry = mcp_server.present_recommendations([_pick(work_id, "A short one.")])

    assert "note" not in retry["presented"][0]
    (row,) = _pitches(manager)
    assert (row["justification"], row["turn_position"], row["turn_id"]) == ("A short one.", 0, turn)


def test_present_keeps_an_existing_justification_when_the_new_one_is_refused(manager):
    work_id = _work(manager)
    _seed_pitch(manager, work_id, days_ago=90)

    with as_turn(uuid4(), uuid4()):
        mcp_server.present_recommendations([_pick(work_id, "y" * 900)])

    assert _pitches(manager)[0]["justification"] == "An older reason."


@pytest.mark.parametrize("reading", [False, True])
def test_present_on_list_book_reports_saved_state(manager, reading):
    work_id = _work(manager)
    with manager.get_session() as s:
        entry, _ = toread.save(s, user_id=ME, work_id=work_id, source="reader")
        if reading:
            toread.start(s, user_id=ME, entry_id=entry.id, fmt="ebook")
    before = _entries(manager)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(work_id)])

    assert out["refused"] == []
    assert out["presented"][0]["state"] == ("reading" if reading else "saved")
    assert _entries(manager) == before  # presenting never changes the list


def test_present_the_same_book_twice_in_one_call_is_one_row(manager):
    work_id = _work(manager)
    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(work_id), _pick(work_id, "Again.")])
    assert len(out["presented"]) == 1
    assert len(_pitches(manager)) == 1


def test_present_caps_a_call_at_ten_books(manager):
    ids = [_work(manager, f"Book {n:02d}", f"Author {n:02d}") for n in range(12)]
    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(i) for i in ids])
    assert [p["work_id"] for p in out["presented"]] == ids[:10]
    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(ids[10], "too_many"), (ids[11], "too_many")]
    assert len(_pitches(manager)) == 10


def test_present_is_user_scoped(manager):
    """Another reader's dismissal and fresh pitch of the same book do not refuse mine, and
    my pitch leaves their rows alone."""
    work_id = _work(manager)
    with manager.get_session() as s:
        other = make_user(s)
    theirs = _seed_pitch(manager, work_id, user_id=other, status="Dismissed", days_ago=1)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(work_id)])

    assert out["refused"] == []
    assert len(_pitches(manager)) == 1
    assert _pitches(manager, other) == [theirs]


# --- present_recommendations: already_read (#193) --------------------------------------------------


def _read(manager, work_id, days_ago, *, user_id=ME, fmt="ebook") -> None:
    """A finished read of one edition (by format) of the work."""
    with manager.get_session() as s:
        make_read(s, mcp_server._parse_uuid(work_id), date.today() - timedelta(days=days_ago), user_id=user_id, fmt=fmt)


def _history_rows(manager) -> int:
    with manager.get_session() as s:
        return history_count(s)


@pytest.mark.parametrize(
    "reads,refused",
    [
        pytest.param([("ebook", 30)], True, id="finished_30_days_ago"),
        pytest.param([("ebook", 3 * 365)], False, id="finished_3_years_ago"),
        pytest.param([], False, id="never_read"),
        pytest.param([("ebook", 730)], True, id="finished_two_years_to_the_day"),
        pytest.param([("ebook", 731)], False, id="finished_a_day_past_two_years"),
        # history rows are per edition: the latest finish of ANY edition decides
        pytest.param([("ebook", 3 * 365), ("audiobook", 30)], True, id="old_ebook_recent_audiobook"),
        pytest.param([("ebook", 30), ("audiobook", 3 * 365)], True, id="recent_ebook_old_audiobook"),
        pytest.param([("ebook", 3 * 365), ("audiobook", 4 * 365)], False, id="both_editions_long_ago"),
    ],
)
def test_present_refuses_a_book_finished_less_than_two_years_ago(manager, reads, refused):
    work_id = _work(manager)
    for fmt, days_ago in reads:
        _read(manager, work_id, days_ago, fmt=fmt)
    history_before = _history_rows(manager)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(work_id)])

    if refused:
        assert out == {
            "presented": [],
            "refused": [
                {"work_id": work_id, "reason": "already_read", "message": mcp_server._REFUSALS["already_read"]}
            ],
        }
        assert _pitches(manager) == []
    else:
        assert out["refused"] == []
        assert [p["work_id"] for p in out["presented"]] == [work_id]
        assert [(str(r["work_id"]), r["turn_position"]) for r in _pitches(manager)] == [(work_id, 0)]
    assert _entries(manager) == []
    assert _history_rows(manager) == history_before


def test_present_reader_asked_presents_a_book_finished_recently(manager):
    work_id = _work(manager)
    _read(manager, work_id, 30)
    turn = uuid4()

    with as_turn(uuid4(), turn, reader_message="Can you show me Pitched Book again?"):
        out = mcp_server.present_recommendations([_pick(work_id, "You asked about it.", reader_asked=True)])

    assert out["refused"] == []
    assert [p["work_id"] for p in out["presented"]] == [work_id]
    (row,) = _pitches(manager)
    assert (str(row["work_id"]), row["turn_id"], row["turn_position"], row["justification"]) == (
        work_id,
        turn,
        0,
        "You asked about it.",
    )
    assert _entries(manager) == []
    assert _history_rows(manager) == 1


def test_present_already_read_does_not_block_the_other_picks(manager):
    fresh, recent, reread = _work(manager, "Fresh"), _work(manager, "Recent"), _work(manager, "Reread")
    _read(manager, recent, 30)
    _read(manager, reread, 3 * 365)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(fresh), _pick(recent), _pick(reread)])

    assert [p["title"] for p in out["presented"]] == ["Fresh", "Reread"]
    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(recent, "already_read")]
    assert [(str(r["work_id"]), r["turn_position"]) for r in _pitches(manager)] == [(fresh, 0), (reread, 1)]
    assert _entries(manager) == []
    assert _history_rows(manager) == 2


def test_present_refuses_a_saved_book_finished_recently(manager):
    """Unlike cooldown and Not for me, a To Read entry does not lift already_read: a book
    saved and then finished (or finished and saved again) is still one they just read."""
    work_id = _work(manager)
    with manager.get_session() as s:
        toread.save(s, user_id=ME, work_id=mcp_server._parse_uuid(work_id), source="reader")
    _read(manager, work_id, 30)
    before = _entries(manager)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(work_id)])

    assert out["presented"] == []
    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(work_id, "already_read")]
    assert _pitches(manager) == []
    assert _entries(manager) == before


def _duplicate_pair(manager, *, second_author="James S.A. Corey"):
    """The catalog's second work for one book: the reader's history is on `first`; `second`
    is the copy the model presents (same title, the author spelled differently)."""
    first = _work(manager, "The Mercy of Gods", "James S. A. Corey")
    second = _work(manager, "The Mercy of Gods", second_author)
    return first, second


@pytest.mark.parametrize(
    "days_ago,refused",
    [(30, True), (730, True), (731, False)],
    ids=["finished_recently", "two_years_to_the_day", "a_day_past_two_years"],
)
def test_present_refuses_a_duplicate_work_of_a_book_finished_recently(manager, days_ago, refused):
    read_work, duplicate = _duplicate_pair(manager)
    _read(manager, read_work, days_ago)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(duplicate)])

    if refused:
        assert out["presented"] == []
        assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(duplicate, "already_read")]
        assert _pitches(manager) == []
    else:
        assert out["refused"] == []
        assert [p["work_id"] for p in out["presented"]] == [duplicate]


def test_present_a_title_shared_with_a_different_author_is_not_refused(manager):
    read_work = _work(manager, "Shared Title", "First Author")
    other_book = _work(manager, "Shared Title", "Second Author")
    _read(manager, read_work, 30)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(other_book)])

    assert out["refused"] == []
    assert [p["work_id"] for p in out["presented"]] == [other_book]


def test_present_refuses_a_saved_pick_whose_duplicate_was_finished_recently(manager):
    read_work, duplicate = _duplicate_pair(manager)
    with manager.get_session() as s:
        toread.save(s, user_id=ME, work_id=mcp_server._parse_uuid(duplicate), source="reader")
    _read(manager, read_work, 30)
    before = _entries(manager)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(duplicate)])

    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(duplicate, "already_read")]
    assert _pitches(manager) == []
    assert _entries(manager) == before


def test_present_a_dismissed_pick_whose_duplicate_was_read_reports_dismissed(manager):
    read_work, duplicate = _duplicate_pair(manager)
    _seed_pitch(manager, duplicate, status="Dismissed", days_ago=1)
    _read(manager, read_work, 30)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(duplicate)])

    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(duplicate, "dismissed")]


def test_present_reader_asked_presents_a_pick_whose_duplicate_was_read_recently(manager):
    read_work, duplicate = _duplicate_pair(manager)
    _read(manager, read_work, 30)

    with as_turn(uuid4(), uuid4(), reader_message="I want to reread The Mercy of Gods"):
        out = mcp_server.present_recommendations([_pick(duplicate, reader_asked=True)])

    assert out["refused"] == []
    assert [p["work_id"] for p in out["presented"]] == [duplicate]


def test_present_two_read_duplicates_one_old_one_recent_is_refused(manager):
    """The latest finish across every matching work decides."""
    old_copy, pick = _duplicate_pair(manager)
    recent_copy = _work(manager, "The Mercy of Gods", "James S A Corey")
    _read(manager, old_copy, 3 * 365)
    _read(manager, recent_copy, 30)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(pick)])

    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(pick, "already_read")]
    assert _pitches(manager) == []


def test_present_another_readers_read_of_the_duplicate_does_not_refuse_mine(manager):
    read_work, duplicate = _duplicate_pair(manager)
    with manager.get_session() as s:
        other = make_user(s)
    _read(manager, read_work, 30, user_id=other)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(duplicate)])

    assert out["refused"] == []
    assert [p["work_id"] for p in out["presented"]] == [duplicate]


def test_present_duplicate_and_original_in_one_call_both_refuse_from_one_history_lookup(manager):
    read_work, duplicate = _duplicate_pair(manager)
    fresh = _work(manager, "Fresh", "Fresh Author")
    _read(manager, read_work, 30)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(read_work), _pick(duplicate), _pick(fresh)])

    assert [p["work_id"] for p in out["presented"]] == [fresh]
    assert sorted((r["work_id"], r["reason"]) for r in out["refused"]) == sorted(
        [(read_work, "already_read"), (duplicate, "already_read")]
    )
    assert [(str(r["work_id"]), r["turn_position"]) for r in _pitches(manager)] == [(fresh, 0)]


def test_present_another_readers_recent_read_does_not_refuse_mine(manager):
    work_id = _work(manager)
    with manager.get_session() as s:
        other = make_user(s)
    _read(manager, work_id, 30, user_id=other)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(work_id)])

    assert out["refused"] == []
    assert [p["work_id"] for p in out["presented"]] == [work_id]
    assert len(_pitches(manager)) == 1
    assert _pitches(manager, other) == []


# --- present_recommendations: re-reads stated from history, reader_asked needs the title (GH #282) --


def _conversation_with(manager, *texts, user_id=ME):
    """A conversation of `user_id` whose stored reader messages are `texts`."""
    with manager.get_session() as s:
        conv = Conversation(user_id=user_id)
        s.add(conv)
        s.flush()
        start = datetime.now(UTC) - timedelta(hours=1)
        for index, text in enumerate(texts):
            # explicit times: one transaction would give every row the same now()
            at = start + timedelta(minutes=2 * index)
            s.add(Message(conversation_id=conv.id, role="user", content=text, created_at=at))
            s.add(
                Message(
                    conversation_id=conv.id,
                    role="assistant",
                    content="A reply naming Pitched Book.",
                    created_at=at + timedelta(minutes=1),
                )
            )
        s.flush()
        return conv.id


def test_present_says_a_book_finished_long_ago_is_a_reread_and_its_row_agrees(manager):
    reread, fresh = _work(manager, "Old Read"), _work(manager, "New Book")
    _read(manager, reread, 3 * 365)
    turn = uuid4()

    with as_turn(uuid4(), turn):
        out = mcp_server.present_recommendations([_pick(reread), _pick(fresh)])

    finished = (date.today() - timedelta(days=3 * 365)).isoformat()
    assert [(p["title"], p["re_read"], p["finished_on"]) for p in out["presented"]] == [
        ("Old Read", True, finished),
        ("New Book", False, None),
    ]
    assert out["refused"] == []
    with manager.get_session() as s:
        rows = pitches_service.recommendations_for_turns(s, user_id=ME, turn_ids=[turn])[turn]
    assert [(r["title"], r["finished_on"]) for r in rows] == [("Old Read", finished), ("New Book", None)]
    assert [(str(r["work_id"]), r["turn_position"]) for r in _pitches(manager)] == [(reread, 0), (fresh, 1)]
    assert _entries(manager) == []
    assert _history_rows(manager) == 1


def test_present_marks_a_duplicate_work_of_a_book_finished_long_ago(manager):
    """The real matcher end to end: the reader's history is on the other copy of the book."""
    read_work, duplicate = _duplicate_pair(manager)
    _read(manager, read_work, 3 * 365)
    turn = uuid4()

    with as_turn(uuid4(), turn):
        out = mcp_server.present_recommendations([_pick(duplicate)])

    finished = (date.today() - timedelta(days=3 * 365)).isoformat()
    assert [(p["work_id"], p["re_read"], p["finished_on"]) for p in out["presented"]] == [(duplicate, True, finished)]
    with manager.get_session() as s:
        (row,) = pitches_service.recommendations_for_turns(s, user_id=ME, turn_ids=[turn])[turn]
    assert (row["work_id"], row["finished_on"]) == (duplicate, finished)


def test_present_reader_asked_with_the_title_in_an_earlier_message_presents_a_recent_read(manager):
    work_id = _work(manager)
    _read(manager, work_id, 30)
    conversation = _conversation_with(manager, "I finished Pitched Book last month.", "Show it to me again?")

    with as_turn(conversation, uuid4(), reader_message="yes please"):
        out = mcp_server.present_recommendations([_pick(work_id, reader_asked=True)])

    assert out["refused"] == []
    assert [(p["work_id"], p["re_read"]) for p in out["presented"]] == [(work_id, True)]
    assert len(_pitches(manager)) == 1
    assert _entries(manager) == []
    assert _history_rows(manager) == 1


def test_present_reader_asked_with_only_the_series_named_refuses_and_writes_nothing(manager):
    work_id = _work(manager, "Unsung Gears", "Ida Quill")
    _read(manager, work_id, 30)
    dismissed = _seed_pitch(manager, work_id, status="Dismissed", days_ago=100)
    conversation = _conversation_with(manager, "I love the Brass Cycle books.")

    with as_turn(conversation, uuid4(), reader_message="What's the next Brass Cycle book I should read?"):
        out = mcp_server.present_recommendations([_pick(work_id, reader_asked=True)])

    assert out == {
        "presented": [],
        "refused": [
            {"work_id": work_id, "reason": "already_read", "message": mcp_server._unnamed_read(dismissed=True)}
        ],
    }
    # nothing written, and reader_asked did not take back the Not for me
    assert _pitches(manager) == [dismissed]
    assert _entries(manager) == []
    assert _history_rows(manager) == 1


def test_present_reader_asked_does_not_count_another_readers_words(manager):
    work_id = _work(manager)
    _read(manager, work_id, 30)
    with manager.get_session() as s:
        other = make_user(s)
    theirs = _conversation_with(manager, "Show me Pitched Book again", user_id=other)

    with as_turn(theirs, uuid4(), reader_message="what should I read next?"):
        out = mcp_server.present_recommendations([_pick(work_id, reader_asked=True)])

    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(work_id, "already_read")]
    assert _pitches(manager) == []


def test_present_reader_asked_refuses_when_the_reader_named_a_sequel_by_the_same_author(manager):
    work_id = _work(manager, "The Glass Orchard", "Ida Quill")
    _work(manager, "The Glass Orchard Returns", "Ida Quill")  # same author row: a sibling
    _read(manager, work_id, 30)

    with as_turn(uuid4(), uuid4(), reader_message="I'd love The Glass Orchard Returns next"):
        out = mcp_server.present_recommendations([_pick(work_id, reader_asked=True)])

    assert out == {
        "presented": [],
        "refused": [{"work_id": work_id, "reason": "already_read", "message": mcp_server._UNNAMED_READ}],
    }
    assert _pitches(manager) == []


def test_present_reader_asked_a_longer_title_by_another_author_does_not_interfere(manager):
    work_id = _work(manager, "The Glass Orchard", "Ida Quill")
    _work(manager, "The Glass Orchard Returns", "Someone Else")
    _read(manager, work_id, 30)

    with as_turn(uuid4(), uuid4(), reader_message="I'd love The Glass Orchard Returns next"):
        out = mcp_server.present_recommendations([_pick(work_id, reader_asked=True)])

    assert out["refused"] == []
    assert [p["work_id"] for p in out["presented"]] == [work_id]


def test_present_reader_asked_reads_only_the_window_the_model_sees(manager, monkeypatch):
    """The title was written, but longer ago than the history the model is seeded with."""
    monkeypatch.setenv("CHAT_HISTORY_SEED_LIMIT", "2")
    work_id = _work(manager)
    _read(manager, work_id, 30)
    # each reader message is followed by a reply, so the window holds only the newest pair
    conversation = _conversation_with(manager, "Show me Pitched Book again", "anything else?")

    with as_turn(conversation, uuid4(), reader_message="ok"):
        out = mcp_server.present_recommendations([_pick(work_id, reader_asked=True)])

    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(work_id, "already_read")]
    assert _pitches(manager) == []


def test_present_reader_asked_without_a_turn_cannot_lift_already_read(manager):
    work_id = _work(manager)
    _read(manager, work_id, 30)

    out = mcp_server.present_recommendations([_pick(work_id, reader_asked=True)])

    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(work_id, "already_read")]
    assert _pitches(manager) == []


# --- present_recommendations: reader_asked lifts a Not for me only when the reader named it (GH #392) --


def _present_asked(manager, *work_ids, wrote: str, earlier: tuple[str, ...] = ()):
    """Present `work_ids` with reader_asked in a later turn of a conversation in which the reader
    wrote `earlier` and now `wrote`; returns (result, moves the turn owes)."""
    conversation = _conversation_with(manager, *earlier) if earlier else uuid4()
    with as_turn(conversation, uuid4(), reader_message=wrote):
        out = mcp_server.present_recommendations([_pick(w, reader_asked=True) for w in work_ids])
        return out, dict(turn_context.pending_moves())


def test_present_reader_asked_on_an_unnamed_dismissed_book_refuses_and_keeps_the_not_for_me(manager):
    work_id = _work(manager)
    before = _seed_pitch(manager, work_id, status="Dismissed", days_ago=3, turn_id=uuid4(), turn_position=0)

    out, owed = _present_asked(
        manager, work_id, wrote="Something like that one, but funnier?", earlier=("I want a heist book.",)
    )

    assert out == {
        "presented": [],
        "refused": [
            {"work_id": work_id, "reason": "dismissed", "message": mcp_server._unnamed_dismissal("Pitched Book")}
        ],
    }
    # the very row, every column: still Dismissed, its verdict time and suggested_at untouched, no new row
    assert _pitches(manager) == [before]
    assert owed == {}
    _no_side_effects(manager)


@pytest.mark.parametrize(
    ("title", "wrote", "siblings", "named"),
    [
        ("The Glass Orchard", "I'd love The Glass Orchard Returns next", ["The Glass Orchard Returns"], False),
        ("The Glass Orchard", "Fine, show me The Glass Orchard after all", ["The Glass Orchard Returns"], True),
        ("Brass Saga: The Long Tide", "More Brass Saga, please", ["Brass Saga: Low Water"], False),
        (
            "Brass Saga: The Long Tide",
            "Can I have Brass Saga: The Long Tide after all?",
            ["Brass Saga: Low Water"],
            True,
        ),
    ],
    ids=["a_sequel_named", "its_title_named", "only_its_series_named", "its_full_title_named"],
)
def test_present_reader_asked_names_a_dismissed_book_as_it_names_a_recent_read(manager, title, wrote, siblings, named):
    """The same matcher, with the same sibling titles, as the recent-read check (names_title)."""
    work_id = _work(manager, title, "Ida Quill")
    for sibling in siblings:
        _work(manager, sibling, "Ida Quill")  # same author row: a sibling
    before = _seed_pitch(manager, work_id, status="Dismissed", days_ago=100, turn_id=uuid4(), turn_position=1)

    out, owed = _present_asked(manager, work_id, wrote=wrote)

    if named:
        assert out["refused"] == [] and [p["work_id"] for p in out["presented"]] == [work_id]
        (row,) = _pitches(manager)
        assert row["id"] == before["id"]
        assert row["status"] == "Suggested"
        assert row["verdict_at"] is not None
        assert row["suggested_at"] > before["suggested_at"]
        assert owed == {before["id"]: 0}
    else:
        assert out == {
            "presented": [],
            "refused": [{"work_id": work_id, "reason": "dismissed", "message": mcp_server._unnamed_dismissal(title)}],
        }
        assert _pitches(manager) == [before]
        assert owed == {}
    _no_side_effects(manager)


def test_present_reader_asked_lifts_a_cooldown_without_the_title(manager):
    """Pinned so GH #392 cannot spread: a book that is only on cooldown is lifted by the flag."""
    work_id = _work(manager)
    old_turn = uuid4()
    before = _seed_pitch(manager, work_id, days_ago=3, turn_id=old_turn, turn_position=2)

    out, owed = _present_asked(manager, work_id, wrote="Something like that one, but funnier?")

    assert out["refused"] == [] and [p["work_id"] for p in out["presented"]] == [work_id]
    (row,) = _pitches(manager)
    assert row["id"] == before["id"]
    assert (row["status"], row["verdict_at"]) == ("Suggested", None)
    assert (row["turn_id"], row["turn_position"]) == (old_turn, 2)
    assert row["suggested_at"] > before["suggested_at"]
    assert owed == {before["id"]: 0}
    _no_side_effects(manager)


@pytest.mark.parametrize("named", [False, True])
def test_present_reader_asked_on_a_dismissed_recent_read_gives_one_refusal(manager, named):
    """Both holds need the title, so one already_read refusal says what lifts both."""
    work_id = _work(manager)
    _read(manager, work_id, 30)
    before = _seed_pitch(manager, work_id, status="Dismissed", days_ago=100)

    out, _owed = _present_asked(manager, work_id, wrote="Show me Pitched Book again" if named else "Anything else?")

    if named:
        assert out["refused"] == [] and [(p["work_id"], p["re_read"]) for p in out["presented"]] == [(work_id, True)]
        (row,) = _pitches(manager)
        assert (row["id"], row["status"]) == (before["id"], "Suggested") and row["verdict_at"] is not None
    else:
        assert out == {
            "presented": [],
            "refused": [
                {"work_id": work_id, "reason": "already_read", "message": mcp_server._unnamed_read(dismissed=True)}
            ],
        }
        assert _pitches(manager) == [before]
    assert _entries(manager) == []
    assert _history_rows(manager) == 1


@pytest.mark.parametrize(
    "earlier",
    ["Can I have Pitched Book after all?", "Pitched Book isn't for me"],
    ids=["asked_for_by_title_before", "turned_down_by_title_before"],
)
def test_present_reader_asked_a_title_in_an_earlier_message_does_not_lift_a_not_for_me(manager, earlier):
    """The owner's decision (29 Dec 2026, "only the latest message"): the stored conversation
    names the book, the message just sent is a plain yes; the Not for me stands."""
    work_id = _work(manager)
    before = _seed_pitch(manager, work_id, status="Dismissed", days_ago=3, turn_id=uuid4(), turn_position=0)

    out, owed = _present_asked(manager, work_id, wrote="yes please", earlier=(earlier,))

    assert out == {
        "presented": [],
        "refused": [
            {"work_id": work_id, "reason": "dismissed", "message": mcp_server._unnamed_dismissal("Pitched Book")}
        ],
    }
    assert _pitches(manager) == [before]
    assert owed == {}
    _no_side_effects(manager)


def test_present_reader_asked_a_dismissed_recent_read_named_turns_ago_stays_not_for_me(manager):
    """Both holds, two windows. The title three turns ago lifts the recent-read hold (the
    conversation counts there, as before); the latest message does not name the book, so the
    Not for me stands and the pick is refused as dismissed, with nothing written."""
    work_id = _work(manager)
    _read(manager, work_id, 30)
    before = _seed_pitch(manager, work_id, status="Dismissed", days_ago=100)

    out, owed = _present_asked(manager, work_id, wrote="yes", earlier=("Show me Pitched Book again", "go on", "ok"))

    assert out == {
        "presented": [],
        "refused": [
            {"work_id": work_id, "reason": "dismissed", "message": mcp_server._unnamed_dismissal("Pitched Book")}
        ],
    }
    assert _pitches(manager) == [before]
    assert owed == {}
    assert _entries(manager) == []
    assert _history_rows(manager) == 1


def test_present_reader_asked_refuses_only_the_unnamed_dismissed_book_of_two(manager):
    dismissed, fine = _work(manager, "Turned Down"), _work(manager, "Fresh Find")
    before = _seed_pitch(manager, dismissed, status="Dismissed", days_ago=10)

    out, _owed = _present_asked(manager, dismissed, fine, wrote="Something new, please")

    assert [p["work_id"] for p in out["presented"]] == [fine]
    assert out["refused"] == [
        {"work_id": dismissed, "reason": "dismissed", "message": mcp_server._unnamed_dismissal("Turned Down")}
    ]
    rows = {str(r["work_id"]): r for r in _pitches(manager)}
    assert set(rows) == {dismissed, fine}
    assert rows[dismissed] == before
    assert (rows[fine]["status"], rows[fine]["turn_position"], rows[fine]["verdict_at"]) == ("Suggested", 0, None)
    _no_side_effects(manager)


@pytest.mark.parametrize(
    ("older", "newer", "held"),
    [("Dismissed", "Suggested", False), ("Cleared", "Dismissed", True)],
    ids=["dismissed_then_a_newer_pitch", "taken_back_then_dismissed_again"],
)
def test_present_reader_asked_goes_by_the_latest_row_of_the_book(manager, monkeypatch, older, newer, held):
    """The latest row by suggested_at decides, as block_reason's rule does. Both states are ones
    production holds: a book logged again by `log_suggestion` after a Not for me (a new
    'Suggested' row), and a Not for me taken back to 'Cleared' beside another row that was later
    dismissed. The newer row is past the cooldown, so only a Not for me can hold the book."""
    monkeypatch.delenv("PITCH_COOLDOWN_DAYS", raising=False)
    work_id = _work(manager)
    old = _seed_pitch(manager, work_id, status=older, days_ago=300)
    new = _seed_pitch(manager, work_id, status=newer, days_ago=100)

    out, _owed = _present_asked(manager, work_id, wrote="Something like that one, but funnier?")

    rows = {r["id"]: r for r in _pitches(manager)}
    assert rows[old["id"]] == old  # the older row is never touched
    if held:
        assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(work_id, "dismissed")]
        assert out["presented"] == []
        assert rows == {old["id"]: old, new["id"]: new}
    else:
        assert out["refused"] == [] and [p["work_id"] for p in out["presented"]] == [work_id]
        assert set(rows) == {old["id"], new["id"]}  # the newer row is pitched again, no third row
        assert rows[new["id"]]["status"] == "Suggested" and rows[new["id"]]["verdict_at"] is None
        assert rows[new["id"]]["suggested_at"] > new["suggested_at"]
    _no_side_effects(manager)


# --- present_recommendations: "why this rec" (GH #68) ---------------------------------------------


def _troped_work(manager, title="Pitched Book") -> str:
    with manager.get_session() as s:
        tropes = [("Found Family", 0.9, "j"), ("Heist", 0.8, "j"), ("Slow Burn", 0.7, None)]
        return str(make_work(s, title, tropes=tropes))


def _history(manager, title, *, rating=None, user_id=ME) -> None:
    with manager.get_session() as s:
        make_read(s, make_work(s, title), date(2024, 5, 1), user_id=user_id, rating=rating)


def test_present_stores_validated_because_fields(manager):
    """Review Focus 1 and 2: the catalog's names are stored, a trope of another book and a
    paraphrase are dropped, and the title is this reader's. Everything else the tool
    promises about the row is unchanged by the new fields."""
    work_id = _troped_work(manager)
    _history(manager, "The Martian", rating=5)
    conversation, turn = uuid4(), uuid4()

    with as_turn(conversation, turn):
        out = mcp_server.present_recommendations(
            [
                _pick(
                    work_id,
                    because_tropes=["found  family", "Chosen Family", "HEIST", "Space Opera"],
                    because_title="the martian",
                )
            ]
        )

    assert out == {
        "presented": [
            {
                "work_id": work_id,
                "title": "Pitched Book",
                "authors": ["Pitched Book Author"],
                "state": "none",
                "because_tropes": ["Found Family", "Heist"],
                "because_title": "The Martian",
                # the pitched book is not in the reader's history (The Martian is a different work)
                "re_read": False,
                "finished_on": None,
            }
        ],
        "refused": [],
    }
    (row,) = _pitches(manager)
    assert (row["because_tropes"], row["because_title"]) == (["Found Family", "Heist"], "The Martian")
    assert (row["justification"], row["status"], row["context"]) == (_WHY, "Suggested", "chat")
    assert (row["turn_id"], row["conversation_id"], row["turn_position"]) == (turn, conversation, 0)
    assert row["verdict_at"] is None
    assert _entries(manager) == []
    with manager.get_session() as s:
        assert history_count(s) == 1  # the seeded read; presenting wrote none


@pytest.mark.parametrize("as_model", [False, True])
def test_present_reports_kept_because_fields(manager, as_model):
    """What comes back is what was kept, per book, for both argument shapes."""
    kept, dropped = _troped_work(manager, "Kept"), _troped_work(manager, "Dropped")
    _history(manager, "Loved One", rating=4)
    picks = [
        _pick(kept, because_tropes=["Slow Burn"], because_title="Loved One"),
        _pick(dropped, because_tropes=["Not A Trope"], because_title="Never Read It"),
    ]
    if as_model:
        picks = [RecommendationPick(**p) for p in picks]

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations(picks)

    assert [(p["title"], p["because_tropes"], p["because_title"]) for p in out["presented"]] == [
        ("Kept", ["Slow Burn"], "Loved One"),
        ("Dropped", [], None),
    ]
    rows = _pitches(manager)
    assert [(r["because_tropes"], r["because_title"]) for r in rows] == [(["Slow Burn"], "Loved One"), (None, None)]


@pytest.mark.parametrize(
    "because",
    [
        {"because_tropes": "Found Family"},
        {"because_tropes": {"name": "Found Family"}},
        {"because_tropes": [None, 7, ["Heist"]]},
        {"because_tropes": [f"Trope {n}" for n in range(50)]},
        {"because_title": "x" * 2000},
        # the driver refuses these outright; they must not take the whole call down
        {"because_title": "Dune\x00"},
        {"because_title": "Dune \ud800"},
        {"because_title": ["The Martian"]},
        {"because_title": 7},
        {"because_tropes": None, "because_title": None},
    ],
)
def test_present_bad_because_does_not_refuse_pick(manager, because):
    """Review Focus 5: a malformed or unverifiable reason drops that field, stores NULL
    (never an empty list) and still presents the book with its justification."""
    work_id = _troped_work(manager)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(work_id, **because)])

    assert out["refused"] == [] and "error" not in out
    (item,) = out["presented"]
    assert (item["work_id"], item["because_tropes"], item["because_title"]) == (work_id, [], None)
    (row,) = _pitches(manager)
    assert (row["because_tropes"], row["because_title"], row["justification"]) == (None, None, _WHY)


def test_present_keeps_at_most_three_because_tropes(manager):
    with manager.get_session() as s:
        names = ["Alpha", "Bravo", "Charlie", "Delta", "Echo"]
        work_id = str(make_work(s, "Many Tropes", tropes=[(n, 0.5, "j") for n in names]))

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(work_id, because_tropes=list(reversed(names)))])

    assert out["presented"][0]["because_tropes"] == ["Echo", "Delta", "Charlie"]
    assert _pitches(manager)[0]["because_tropes"] == ["Echo", "Delta", "Charlie"]


@pytest.mark.parametrize(("rating", "kept"), [(5, True), (3, True), (None, True), (2, False), (1, False)])
def test_present_because_title_follows_the_readers_rating(manager, rating, kept):
    work_id = _troped_work(manager)
    _history(manager, "Rated Book", rating=rating)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(work_id, because_title="Rated Book")])

    expected = "Rated Book" if kept else None
    assert out["presented"][0]["because_title"] == expected
    assert _pitches(manager)[0]["because_title"] == expected


def test_present_because_title_from_another_readers_history_is_dropped(manager):
    work_id = _troped_work(manager)
    with manager.get_session() as s:
        other = make_user(s)
    _history(manager, "Their Favourite", rating=5, user_id=other)

    with as_turn(uuid4(), uuid4()):
        mine = mcp_server.present_recommendations([_pick(work_id, because_title="Their Favourite")])
    with as_user(other), as_turn(uuid4(), uuid4()):
        theirs = mcp_server.present_recommendations([_pick(work_id, because_title="Their Favourite")])

    assert mine["presented"][0]["because_title"] is None
    assert theirs["presented"][0]["because_title"] == "Their Favourite"
    assert _pitches(manager)[0]["because_title"] is None
    assert _pitches(manager, other)[0]["because_title"] == "Their Favourite"


def test_a_later_repitch_without_reasons_clears_the_old_ones(manager):
    """Review Focus 5, through the tool: stale reasons must not outlive their pitch."""
    work_id = _troped_work(manager)
    _seed_pitch(manager, work_id, days_ago=90, because_tropes=["Heist"], because_title="An Old Favourite")

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(work_id, "A new reason.")])

    assert (out["presented"][0]["because_tropes"], out["presented"][0]["because_title"]) == ([], None)
    (row,) = _pitches(manager)
    assert (row["because_tropes"], row["because_title"], row["justification"]) == (None, None, "A new reason.")


@pytest.mark.parametrize(
    "resent",
    [{}, {"because_tropes": [], "because_title": ""}, {"because_title": "   "}, {"because_tropes": '["Heist"]'}],
)
def test_the_shorter_justification_retry_keeps_the_reasons_it_does_not_resend(manager, resent):
    work_id = _troped_work(manager)
    _history(manager, "The Martian", rating=5)

    with as_turn(uuid4(), uuid4()):
        first = mcp_server.present_recommendations(
            [_pick(work_id, "x" * 501, because_tropes=["Heist"], because_title="The Martian")]
        )
        retry = mcp_server.present_recommendations([_pick(work_id, "A short one.", **resent)])

    assert "note" in first["presented"][0]
    (item,) = retry["presented"]
    assert "note" not in item
    assert (item["because_tropes"], item["because_title"]) == (["Heist"], "The Martian")
    (row,) = _pitches(manager)
    assert (row["because_tropes"], row["because_title"], row["justification"]) == (
        ["Heist"],
        "The Martian",
        "A short one.",
    )


def test_one_shot_log_suggestion_does_not_create_to_read_entry(manager):
    """The CLI one-shot path still records its pick, with no turn and no list entry."""
    work_id = _work(manager)

    reply = mcp_server.log_suggestion(work_id, "recommendation", _WHY)

    assert reply == f"Logged suggestion for work {work_id}."
    (row,) = _pitches(manager)
    assert (row["status"], row["justification"], row["turn_id"]) == ("Suggested", _WHY, None)
    _no_side_effects(manager)


def test_one_shot_log_suggestion_again_restarts_the_cooldown(manager):
    work_id = _work(manager)
    before = _seed_pitch(manager, work_id, days_ago=90)

    reply = mcp_server.log_suggestion(work_id, "recommendation", _WHY)

    assert reply.startswith("Already an active suggestion")
    (row,) = _pitches(manager)
    assert row["suggested_at"] > before["suggested_at"]
    assert row["justification"] == "An older reason."  # an existing rationale is never overwritten
    assert mcp_server.get_excluded_work_ids() == {work_id}


# --- recall_pitches ----------------------------------------------------------------------------


def _trope_work(manager, title, tropes) -> str:
    with manager.get_session() as s:
        work_id = make_work(s, title, f"{title} Author")
        for name in tropes:
            trope = s.execute(select(Trope).where(Trope.name == name)).scalar_one_or_none()
            if trope is None:
                trope = Trope(name=name, embedding=_FIXTURE[name])
                s.add(trope)
                s.flush()
            s.add(WorkTrope(work_id=work_id, trope_id=trope.id, justification=f"{title} embodies {name}."))
        return str(work_id)


def _fake_embedding(self, text):
    return _FIXTURE[text]


def _recall(description, **kwargs):
    with (
        patch("agentic_librarian.mcp.server.TropeManager._get_embedding", _fake_embedding),
        patch("agentic_librarian.mcp.server._warm_embeddings", lambda texts: None),
    ):
        return mcp_server.recall_pitches(description, **kwargs)


def test_recall_pitches_includes_cooled_down_and_flags_dismissed(manager, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    names = list(_FIXTURE)
    romance = _trope_work(manager, "A Courtship", ["enemies to lovers"])
    other = _trope_work(manager, "Something Else", [n for n in names if n != "enemies to lovers"][:1])
    listed = _trope_work(manager, "On My List", ["enemies to lovers"])
    unpitched = _trope_work(manager, "Never Pitched", ["enemies to lovers"])
    _seed_pitch(manager, romance, status="Dismissed", days_ago=2)  # dismissed AND recent
    _seed_pitch(manager, other, days_ago=1)  # inside the cooldown
    pitched_listed = _seed_pitch(manager, listed, days_ago=200)
    with manager.get_session() as s:
        toread.save(s, user_id=ME, work_id=listed, source="chat", suggestion_id=pitched_listed["id"])
    before = _pitches(manager)

    results = _recall("enemies to lovers")

    by_title = {r["title"]: r for r in results}
    assert set(by_title) == {"A Courtship", "Something Else", "On My List"}
    assert unpitched not in {r["work_id"] for r in results}
    assert results[-1]["title"] == "Something Else"  # the off-topic pitch ranks last
    assert by_title["A Courtship"] == {
        "work_id": romance,
        "title": "A Courtship",
        "authors": ["A Courtship Author"],
        "justification": "An older reason.",
        "pitched_at": by_title["A Courtship"]["pitched_at"],
        "status": "dismissed",
        "on_list": False,
        "tropes": ["enemies to lovers"],
    }
    assert (by_title["Something Else"]["status"], by_title["Something Else"]["on_list"]) == ("pitched", False)
    assert (by_title["On My List"]["status"], by_title["On My List"]["on_list"]) == ("pitched", True)
    assert _pitches(manager) == before  # a read: nothing written
    assert len(_recall("enemies to lovers", limit=1)) == 1


def test_recall_pitches_reports_the_latest_verdict_per_work(manager, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    work_id = _trope_work(manager, "Twice Pitched", ["enemies to lovers"])
    _seed_pitch(manager, work_id, status="Dismissed", days_ago=300)
    _seed_pitch(manager, work_id, status="Suggested", days_ago=100)

    (only,) = _recall("enemies to lovers")

    assert (only["work_id"], only["status"]) == (work_id, "pitched")


def test_recall_pitches_is_user_scoped(manager, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    work_id = _trope_work(manager, "Theirs", ["enemies to lovers"])
    with manager.get_session() as s:
        other = make_user(s)
    _seed_pitch(manager, work_id, user_id=other)

    assert _recall("enemies to lovers") == []
    with as_user(other):
        assert [r["title"] for r in _recall("enemies to lovers")] == ["Theirs"]


def test_recall_pitches_falls_back_to_newest_first_when_embedding_fails(manager, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    older = _trope_work(manager, "Older", ["enemies to lovers"])
    newer = _trope_work(manager, "Newer", ["enemies to lovers"])
    _seed_pitch(manager, older, days_ago=9)
    _seed_pitch(manager, newer, days_ago=1)

    def _boom(self, text):
        raise RuntimeError("embedding service down")

    with (
        patch("agentic_librarian.mcp.server.TropeManager._get_embedding", _boom),
        patch("agentic_librarian.mcp.server._warm_embeddings", lambda texts: None),
    ):
        results = mcp_server.recall_pitches("anything at all")

    assert [r["title"] for r in results] == ["Newer", "Older"]


# --- save_to_read ------------------------------------------------------------------------------


def _changed(before: dict, after: dict) -> set[str]:
    return {k for k in before if before[k] != after[k]}


def test_save_to_read_links_pitch_and_clears_dismissal(manager):
    work_id = _work(manager)
    pitch = _seed_pitch(manager, work_id, status="Dismissed", days_ago=5)

    reply = _save(work_id)

    assert reply == "Saved 'Pitched Book' to the To Read list."
    (entry,) = _entries(manager)
    assert (str(entry["work_id"]), entry["source"], entry["state"], entry["suggestion_id"]) == (
        work_id,
        "chat",
        "saved",
        pitch["id"],
    )
    (row,) = _pitches(manager)
    assert row["status"] == "Suggested" and row["verdict_at"] is not None
    assert _changed(pitch, row) == {"status", "verdict_at"}
    with manager.get_session() as s:
        assert history_count(s) == 0


def test_save_to_read_with_no_pitch_records_one_and_links_it(manager):
    """The owner's report: a book saved by request, never presented, had no reason on its
    card. The save is now the pitch: one pitch row, one entry, linked, carrying the reason
    and the turn, so the book also gets its row under the reply."""
    work_id = _troped_work(manager)
    _history(manager, "The Martian", rating=5)
    conversation, turn = uuid4(), uuid4()

    with as_turn(conversation, turn):
        reply = _save(
            work_id,
            justification=_WHY,
            because_tropes=["heist", "Not A Trope"],
            because_title="the martian",
        )

    assert reply == (
        "Saved 'Pitched Book' to the To Read list. Reasons on its card: tropes ['Heist'], because of 'The Martian'."
    )
    (row,) = _pitches(manager)
    (entry,) = _entries(manager)
    assert (str(entry["work_id"]), entry["source"], entry["state"], entry["suggestion_id"]) == (
        work_id,
        "chat",
        "saved",
        row["id"],
    )
    assert (row["status"], row["context"], row["justification"]) == ("Suggested", "chat", _WHY)
    assert (row["because_tropes"], row["because_title"]) == (["Heist"], "The Martian")
    assert (row["turn_id"], row["conversation_id"], row["turn_position"]) == (turn, conversation, 0)
    assert row["verdict_at"] is None
    with manager.get_session() as s:
        assert history_count(s) == 1  # the seeded read; a save writes none


def test_save_to_read_without_a_reason_still_records_the_pitch(manager):
    """No justification and no turn (the Claude backend): the pitch row exists, empty, so a
    later call can fill it."""
    work_id = _work(manager)

    assert _save(work_id) == "Saved 'Pitched Book' to the To Read list."

    (row,) = _pitches(manager)
    assert (row["justification"], row["because_tropes"], row["because_title"]) == (None, None, None)
    assert (row["turn_id"], row["conversation_id"], row["turn_position"]) == (None, None, None)
    assert _entries(manager)[0]["suggestion_id"] == row["id"]


def test_save_created_pitch_takes_the_turns_next_position(manager):
    presented, saved = _work(manager, "Presented"), _work(manager, "Saved By Request")
    turn = uuid4()

    with as_turn(uuid4(), turn):
        mcp_server.present_recommendations([_pick(presented)])
        _save(saved, justification="You asked for it.")

    assert [(str(r["work_id"]), r["turn_position"], r["turn_id"]) for r in _pitches(manager)] == [
        (presented, 0, turn),
        (saved, 1, turn),
    ]
    assert [str(e["work_id"]) for e in _entries(manager)] == [saved]  # presenting saved nothing


def test_save_to_read_keeps_an_existing_pitchs_words(manager):
    """A book that was presented keeps the reason it was presented with, its place under
    its own reply and its cooldown clock; the save only links to it."""
    work_id = _troped_work(manager)
    pitch = _seed_pitch(manager, work_id, days_ago=3, turn_id=uuid4(), turn_position=2, because_tropes=["Found Family"])

    with as_turn(uuid4(), uuid4()):
        reply = _save(work_id, justification="A different reason.", because_tropes=["Heist"])

    assert reply == (
        "Saved 'Pitched Book' to the To Read list. Reasons on its card: tropes ['Found Family'], because of None."
    )
    assert _pitches(manager) == [pitch]
    assert _entries(manager)[0]["suggestion_id"] == pitch["id"]


def test_save_to_read_fills_what_an_existing_pitch_lacks(manager):
    work_id = _troped_work(manager)
    pitch = _seed_pitch(manager, work_id, days_ago=3, justification=None, turn_id=uuid4(), turn_position=0)

    with as_turn(uuid4(), uuid4()):
        _save(work_id, justification=_WHY, because_tropes=["Heist"])

    (row,) = _pitches(manager)
    assert _changed(pitch, row) == {"justification", "because_tropes"}
    assert (row["justification"], row["because_tropes"]) == (_WHY, ["Heist"])
    assert _entries(manager)[0]["suggestion_id"] == pitch["id"]


def test_save_to_read_overlong_justification_still_saves_and_says_so(manager):
    work_id = _work(manager)

    reply = _save(work_id, justification="x" * 501)

    assert reply.startswith("Saved 'Pitched Book' to the To Read list. But the justification was NOT stored")
    assert "Call save_to_read again" in reply
    (row,) = _pitches(manager)
    assert row["justification"] is None  # nothing stored, not a truncated prefix
    (entry,) = _entries(manager)
    assert entry["suggestion_id"] == row["id"]

    retry = _save(work_id, justification="A short one.")

    assert retry == "'Pitched Book' is already on the To Read list. Its card now has the reason you gave."
    (after,) = _pitches(manager)
    assert _changed(row, after) == {"justification"} and after["justification"] == "A short one."
    assert _entries(manager) == [entry]


@pytest.mark.parametrize(
    "because",
    [
        {"because_tropes": "Found Family"},
        {"because_tropes": ["Not A Trope", None, 7]},
        {"because_tropes": [f"Trope {n}" for n in range(50)]},
        {"because_title": "Never Read It"},
        {"because_title": "x" * 2000},
        {"because_title": "Dune\x00"},
        {"because_title": ["The Martian"]},
        {"because_tropes": None, "because_title": None},
    ],
)
def test_save_to_read_bad_because_does_not_block_the_save(manager, because):
    work_id = _troped_work(manager)

    reply = _save(work_id, justification=_WHY, **because)

    assert reply.startswith("Saved 'Pitched Book' to the To Read list.")
    assert "Error" not in reply
    (row,) = _pitches(manager)
    assert (row["justification"], row["because_tropes"], row["because_title"]) == (_WHY, None, None)
    assert _entries(manager)[0]["suggestion_id"] == row["id"]


def test_save_to_read_twice_is_one_entry_and_one_pitch(manager):
    work_id = _work(manager)
    with as_turn(uuid4(), uuid4()):
        _save(work_id, justification=_WHY)
    (before,) = _entries(manager)
    (pitch,) = _pitches(manager)

    with as_turn(uuid4(), uuid4()):  # a later turn
        reply = _save(work_id, justification="Said again, differently.")

    assert reply == "'Pitched Book' is already on the To Read list — nothing to do."
    assert _entries(manager) == [before]
    assert _pitches(manager) == [pitch]


def test_save_to_read_gives_a_reader_added_book_its_reason(manager):
    """A book already on the list with no pitch (added by hand, or saved before this
    change): the entry is not duplicated and keeps its source, and gains the reason."""
    work_id = _work(manager)
    with manager.get_session() as s:
        toread.save(s, user_id=ME, work_id=work_id, source="reader")
    (before,) = _entries(manager)

    reply = _save(work_id, justification=_WHY)

    assert reply == "'Pitched Book' is already on the To Read list. Its card now has the reason you gave."
    (row,) = _pitches(manager)
    (entry,) = _entries(manager)
    assert row["justification"] == _WHY
    # updated_at moves with the link: it is what marks the row "changed" in the app note
    assert _changed(before, entry) == {"suggestion_id", "updated_at"}
    assert entry["updated_at"] > before["updated_at"]
    assert (entry["suggestion_id"], entry["source"]) == (row["id"], "reader")


@pytest.mark.parametrize("justification", [["a reason"], 7])
def test_save_to_read_with_a_justification_that_is_not_text_still_saves(manager, justification):
    work_id = _work(manager)
    assert _save(work_id, justification=justification) == "Saved 'Pitched Book' to the To Read list."
    (row,) = _pitches(manager)
    assert row["justification"] is None
    assert _entries(manager)[0]["suggestion_id"] == row["id"]


@pytest.mark.parametrize("status", ["Cleared", "Read", "Removed"])
def test_save_to_read_links_a_latest_pitch_of_any_status(manager, status):
    """A pitch the reader already resolved is still the book's pitch: the entry links to
    it, an empty justification is filled, and no second row is written (so the book gets
    no new row under this reply; ADR-073 residual)."""
    work_id = _work(manager)
    pitch = _seed_pitch(manager, work_id, status=status, days_ago=200, justification=None)

    with as_turn(uuid4(), uuid4()):
        reply = _save(work_id, justification=_WHY)

    assert reply == "Saved 'Pitched Book' to the To Read list."
    (row,) = _pitches(manager)
    assert _changed(pitch, row) == {"justification"} and row["justification"] == _WHY
    assert _entries(manager)[0]["suggestion_id"] == pitch["id"]


def test_save_to_read_for_an_unknown_work_writes_nothing(manager):
    missing = str(uuid4())
    assert _save(missing) == f"Error: no work exists with id {missing}."
    assert _pitches(manager) == []
    _no_side_effects(manager)


def test_save_to_read_never_links_another_users_pitch(manager):
    work_id = _work(manager)
    with manager.get_session() as s:
        other = make_user(s)
    theirs = _seed_pitch(manager, work_id, user_id=other, status="Dismissed")

    _save(work_id)

    (mine,) = _pitches(manager)
    assert mine["id"] != theirs["id"] and mine["user_id"] == ME
    assert _entries(manager)[0]["suggestion_id"] == mine["id"]
    assert _pitches(manager, other) == [theirs]
    assert _entries(manager, other) == []


# --- the title check (ADR-073) -------------------------------------------------------------------

CRESS = "Cress (The Lunar Chronicles, #3)"
MEYER = "Marissa Meyer"


@pytest.mark.parametrize(
    "status,days_ago,reader_asked",
    [("Suggested", 90, False), ("Suggested", 90, True), ("Dismissed", 5, True), ("Suggested", 1, True)],
)
def test_present_refuses_a_pick_whose_title_is_another_book(manager, status, days_ago, reader_asked):
    """Nothing is written for a mismatched pick: no new row, no refreshed `suggested_at` or
    `turn_id`, and reader_asked does not clear a dismissal on the way to the refusal."""
    cress = _work(manager, CRESS, MEYER)
    before = _seed_pitch(manager, cress, status=status, days_ago=days_ago, turn_id=uuid4(), turn_position=1)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(cress, title="Cinder", reader_asked=reader_asked)])

    assert out["presented"] == []
    (refusal,) = out["refused"]
    assert (refusal["work_id"], refusal["reason"]) == (cress, "title_mismatch")
    assert refusal["message"].startswith(f"work_id {cress} is '{CRESS}', but you called it 'Cinder'.")
    assert "enrich_and_persist_work" in refusal["message"]
    assert _pitches(manager) == [before]
    _no_side_effects(manager)


@pytest.mark.parametrize("title", [None, "", "   ", 7, ["Valid"]])
def test_present_refuses_a_pick_with_no_title(manager, title):
    work_id = _work(manager, "Valid")

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([{"work_id": work_id, "title": title, "justification": _WHY}])
        no_key = mcp_server.present_recommendations([{"work_id": work_id, "justification": _WHY}])

    for result in (out, no_key):
        assert result["presented"] == []
        assert [(r["work_id"], r["reason"]) for r in result["refused"]] == [(work_id, "missing_title")]
        assert "'title'" in result["refused"][0]["message"]
    assert _pitches(manager) == []
    _no_side_effects(manager)


def test_present_title_refusals_do_not_block_the_other_picks(manager):
    cress, valid, untitled = _work(manager, CRESS, MEYER), _work(manager, "Valid"), _work(manager, "Untitled")

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations(
            [_pick(cress, title="Cinder"), _pick(untitled, title=""), _pick(valid, title="valid")]
        )

    assert [(p["work_id"], p["title"]) for p in out["presented"]] == [(valid, "Valid")]
    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [
        (cress, "title_mismatch"),
        (untitled, "missing_title"),
    ]
    (row,) = _pitches(manager)
    assert (str(row["work_id"]), row["turn_position"]) == (valid, 0)  # refusals take no position
    _no_side_effects(manager)


@pytest.mark.parametrize("given", ["Cress", "cress (the lunar chronicles, #3)", "CRESS  (The Lunar Chronicles #3)"])
def test_present_echoes_the_catalog_title_and_authors(manager, given):
    """The short form passes, and what comes back is the catalog's title and author: the
    model sees which book it actually put a row under."""
    cress = _work(manager, CRESS, MEYER)

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(cress, title=given)])

    assert out["refused"] == []
    (item,) = out["presented"]
    assert (item["work_id"], item["title"], item["authors"]) == (cress, CRESS, [MEYER])
    assert len(_pitches(manager)) == 1


def test_present_same_id_with_a_wrong_then_a_right_title_is_one_row(manager):
    cress = _work(manager, CRESS, MEYER)
    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(cress, title="Cinder"), _pick(cress, title="Cress")])
    assert [r["reason"] for r in out["refused"]] == ["title_mismatch"]
    assert [p["title"] for p in out["presented"]] == [CRESS]
    assert len(_pitches(manager)) == 1


def test_present_same_id_with_a_right_then_a_wrong_title_refuses_the_second(manager):
    """Found by the adversarial pass: the duplicate skip ran before the title check, so
    Cress's id sent twice, as "Cress" and as "Cinder", dropped the Cinder pick without a
    word and the prose kept recommending a book with no row."""
    cress = _work(manager, CRESS, MEYER)
    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(cress, title="Cress"), _pick(cress, title="Cinder")])
    assert [p["title"] for p in out["presented"]] == [CRESS]
    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(cress, "title_mismatch")]
    assert len(_pitches(manager)) == 1


HOUSE = "Dune: House Atreides"


@pytest.mark.parametrize(
    "catalog_title,given,rival_title",
    [
        # book 1's title is the series name in front of another volume's colon
        (HOUSE, "Dune", "Dune"),
        (HOUSE, "Dune", "Dune (Dune, #1)"),
        # and the other way round: the id of book 1, named as a later volume
        ("Red Rising", "Red Rising: Golden Son", "Red Rising: Golden Son (Red Rising Saga, #2)"),
    ],
)
def test_a_colon_match_is_refused_when_the_title_is_another_catalog_book(manager, catalog_title, given, rival_title):
    """Found by the adversarial pass: by title alone "Dune" for "Dune: House Atreides" looks
    like "Babel" for "Babel: An Arcane History". The catalog decides: when the given title
    is another work's own title, the id is the wrong volume. Refused by all three tools,
    with the other work's id in the message, and nothing written."""
    sent, rival = _work(manager, catalog_title, "Shared Author"), _work(manager, rival_title, "Shared Author")
    _work(manager, "Dune Messiah", "Shared Author")  # shares the prefix, is not the given title
    with manager.get_session() as s:
        toread.save(s, user_id=ME, work_id=sent, source="reader")
    entries = _entries(manager)
    expected = (
        f"work_id {sent} is '{catalog_title}', but you called it '{given}', and '{rival_title}' is a different"
        f" book in the catalog (work_id {rival})"
    )

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(sent, title=given)])
        saved = _save(sent, title=given, justification=_WHY)
        dismissed = _set_status(sent, "Dismissed", title=given)

    assert out["presented"] == []
    assert out["refused"][0]["reason"] == "title_mismatch" and out["refused"][0]["message"].startswith(expected)
    assert saved.startswith(f"Error: not saved (title_mismatch): {expected}")
    assert dismissed.startswith(f"Error: nothing changed (title_mismatch): {expected}")
    assert _pitches(manager) == []
    assert _entries(manager) == entries


@pytest.mark.parametrize(
    "catalog_title,given,others",
    [
        ("Babel: Or the Necessity of Violence", "Babel", ["Babel-17", "Babel Tower"]),
        ("Babel", "Babel: An Arcane History", ["Babel-17"]),
        # RESIDUAL (ADR-073): the other volume is not in the catalog, so nothing says it exists
        (HOUSE, "Dune", ["Dune Messiah"]),
    ],
)
def test_a_colon_match_with_no_such_other_book_is_accepted(manager, catalog_title, given, others):
    work_id = _work(manager, catalog_title, "Shared Author")
    for other in others:
        _work(manager, other, "Shared Author")

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(work_id, title=given)])

    assert out["refused"] == []
    assert [(p["work_id"], p["title"]) for p in out["presented"]] == [(work_id, catalog_title)]


@pytest.mark.parametrize("title", ["100% Wolf", "Under_score", "Back\\slash"])
def test_a_title_with_like_wildcards_is_only_itself(manager, title):
    """The rival lookup is a LIKE prefix: % and _ in a title are text, not patterns."""
    work_id = _work(manager, f"{title}: A Subtitle", "Shared Author")
    _work(manager, "100 Wolves", "Shared Author")
    _work(manager, "UnderXscore", "Shared Author")
    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations([_pick(work_id, title=title)])
    assert out["refused"] == [] and len(out["presented"]) == 1


@pytest.mark.parametrize("status", ["Dismissed", "Removed"])
def test_update_suggestion_status_refuses_a_title_that_is_another_book(manager, status):
    """A dismissal has no expiry. "Cinder's not for me" with Cress's id changes nothing:
    Cress stays on the list and its pitch stays as it was."""
    cress = _work(manager, CRESS, MEYER)
    pitch = _seed_pitch(manager, cress, days_ago=1)
    with manager.get_session() as s:
        toread.save(s, user_id=ME, work_id=cress, source="chat", suggestion_id=pitch["id"])
    entries = _entries(manager)

    reply = _set_status(cress, status, title="Cinder")

    assert reply.startswith(
        f"Error: nothing changed (title_mismatch): work_id {cress} is '{CRESS}', but you called it 'Cinder'."
    )
    assert _pitches(manager) == [pitch]
    assert _entries(manager) == entries
    assert _set_status(cress, status, title="Cress").startswith(
        f"Marked '{CRESS}' as Not for me." if status == "Dismissed" else f"Took '{CRESS}' off the To Read list."
    )


def test_update_suggestion_status_for_an_unknown_work_changes_nothing(manager):
    missing = str(uuid4())
    assert _set_status(missing, "Dismissed") == f"Error: no work exists with id {missing}."
    assert _pitches(manager) == []
    _no_side_effects(manager)


@pytest.mark.parametrize("status", ["Suggested", "Dismissed"])
def test_save_to_read_refuses_a_title_that_is_another_book(manager, status):
    """Nothing at all is written: no entry, no pitch, and the dismissal is not cleared."""
    cress = _work(manager, CRESS, MEYER)
    before = _seed_pitch(manager, cress, status=status, days_ago=1)

    with as_turn(uuid4(), uuid4()):
        reply = _save(cress, title="Cinder", justification=_WHY, because_tropes=["Heist"])

    assert reply.startswith(
        f"Error: not saved (title_mismatch): work_id {cress} is '{CRESS}', but you called it 'Cinder'. Nothing was saved."
    )
    assert _pitches(manager) == [before]
    _no_side_effects(manager)


def test_save_to_read_mismatch_with_no_pitch_writes_no_pitch(manager):
    cress = _work(manager, CRESS, MEYER)
    assert _save(cress, title="Cinder", justification=_WHY).startswith("Error: not saved (title_mismatch)")
    assert _pitches(manager) == []
    _no_side_effects(manager)


@pytest.mark.parametrize("given", ["Cress", CRESS, "cress"])
def test_save_to_read_names_the_catalog_title_it_saved(manager, given):
    cress = _work(manager, CRESS, MEYER)
    assert _save(cress, title=given) == f"Saved '{CRESS}' to the To Read list."
    assert [str(e["work_id"]) for e in _entries(manager)] == [cress]


def test_the_cinder_and_cress_incident_cannot_be_replayed(manager):
    """2026-12-11, replayed through the tools. The catalog has Cress; the Librarian decides
    to recommend the first book of the series and names Cinder, with Cress's id.

    Then: no row for Cress under a reply about Cinder; once Cinder is in the catalog its
    own id and title present; and "add it to my To Read" cannot save Cress under Cinder's
    name. Only Cinder ends up on the list, with its reason."""
    neon, cress = _work(manager, "Neon Gods", "Katee Robert"), _work(manager, CRESS, MEYER)
    cinder_why = "A cyborg mechanic in New Beijing: Cinderella rebuilt from spare parts."
    first_turn, second_turn, third_turn = uuid4(), uuid4(), uuid4()
    conversation = uuid4()

    with as_turn(conversation, first_turn):
        out = mcp_server.present_recommendations([_pick(neon), _pick(cress, cinder_why, title="Cinder")])
    assert [p["title"] for p in out["presented"]] == ["Neon Gods"]
    assert [(r["work_id"], r["reason"]) for r in out["refused"]] == [(cress, "title_mismatch")]
    assert [str(r["work_id"]) for r in _pitches(manager)] == [neon]  # no Cress row describing Cinder

    cinder = _work(manager, "Cinder", MEYER)  # what enrich_and_persist_work returns an id for
    with as_turn(conversation, second_turn):
        out = mcp_server.present_recommendations([_pick(cinder, cinder_why, title="Cinder", reader_asked=True)])
    assert out["refused"] == []
    assert [(p["work_id"], p["title"], p["authors"]) for p in out["presented"]] == [(cinder, "Cinder", [MEYER])]
    pitched = _pitches(manager)
    assert {str(r["work_id"]): r["turn_id"] for r in pitched} == {neon: first_turn, cinder: second_turn}
    assert _entries(manager) == []

    with as_turn(conversation, third_turn):
        wrong = _save(cress, title="Cinder")
        right = _save(cinder, title="Cinder")
    assert wrong.startswith("Error: not saved (title_mismatch)")
    assert right == "Saved 'Cinder' to the To Read list."
    (entry,) = _entries(manager)  # Cinder only; Cress was never asked for
    (cinder_pitch,) = [r for r in _pitches(manager) if str(r["work_id"]) == cinder]
    assert (str(entry["work_id"]), entry["suggestion_id"]) == (cinder, cinder_pitch["id"])
    assert cinder_pitch["justification"] == cinder_why
    assert _pitches(manager) == pitched  # the saves wrote no pitch and moved none
    with manager.get_session() as s:
        assert history_count(s) == 0


# --- get_to_read_list --------------------------------------------------------------------------


def test_get_to_read_list_reads_saved_entries_only(manager, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    saved = _trope_work(manager, "Saved", ["enemies to lovers"])
    reading = _trope_work(manager, "Reading", ["enemies to lovers"])
    removed = _trope_work(manager, "Removed", ["enemies to lovers"])
    bare_pitch = _trope_work(manager, "Only Pitched", ["enemies to lovers"])
    pitch = _seed_pitch(manager, saved, days_ago=1)
    _seed_pitch(manager, bare_pitch, days_ago=1)
    with manager.get_session() as s:
        other = make_user(s)
        toread.save(s, user_id=ME, work_id=saved, source="chat", suggestion_id=pitch["id"])
        started, _ = toread.save(s, user_id=ME, work_id=reading, source="reader")
        toread.start(s, user_id=ME, entry_id=started.id, fmt="ebook")
        gone, _ = toread.save(s, user_id=ME, work_id=removed, source="reader")
        toread.remove(s, user_id=ME, entry_id=gone.id)
        toread.save(s, user_id=other, work_id=bare_pitch, source="reader")

    with patch("agentic_librarian.mcp.server.TropeManager._get_embedding", _fake_embedding):
        ranked = mcp_server.get_to_read_list(target_tropes=["enemies to lovers"])
    unranked = mcp_server.get_to_read_list([], [])

    assert ranked == unranked
    (item,) = ranked
    assert item == {
        "id": saved,
        "title": "Saved",
        "justification": "An older reason.",
        "saved_at": item["saved_at"],
        "tropes": ["enemies to lovers"],
    }
    assert datetime.fromisoformat(item["saved_at"]).tzinfo is not None


@pytest.mark.parametrize("limit,expected", [(None, 3), ("2", 2), (2.0, 2), (-4, 0), ("lots", 3), (True, 3)])
def test_list_tools_tolerate_a_limit_that_is_not_an_integer(manager, limit, expected):
    """Models send null, strings and floats where an integer belongs. None may raise into
    the agent loop; an unusable one falls back to the default (5)."""
    ids = [_work(manager, f"Book {n}", f"Author {n}") for n in range(3)]
    with manager.get_session() as s:
        for work_id in ids:
            toread.save(s, user_id=ME, work_id=work_id, source="reader")
    for work_id in ids:
        _seed_pitch(manager, work_id, days_ago=1)

    assert len(mcp_server.get_to_read_list([], [], limit=limit)) == expected
    assert len(mcp_server.recall_pitches("", limit=limit)) == expected


def test_get_to_read_list_without_targets_is_newest_first_and_limited(manager):
    ids = [_work(manager, f"Book {n}", f"Author {n}") for n in range(4)]
    with manager.get_session() as s:
        for n, work_id in enumerate(ids):
            entry, _ = toread.save(s, user_id=ME, work_id=work_id, source="reader")
            s.execute(
                ToRead.__table__.update().where(ToRead.id == entry.id).values(created_at=_LONG_AGO + timedelta(days=n))
            )

    assert [r["title"] for r in mcp_server.get_to_read_list([], [], limit=2)] == ["Book 3", "Book 2"]
    # blank targets are no targets: no embedding is attempted
    with patch("agentic_librarian.mcp.server._warm_embeddings") as warm:
        assert [r["title"] for r in mcp_server.get_to_read_list(["", "  "], None, limit=1)] == ["Book 3"]
    warm.assert_called_once_with([])


def test_get_to_read_list_falls_back_to_newest_first_when_embedding_fails(manager, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    older, newer = _trope_work(manager, "Older", ["enemies to lovers"]), _trope_work(manager, "Newer", [])
    with manager.get_session() as s:
        first, _ = toread.save(s, user_id=ME, work_id=older, source="reader")
        s.execute(ToRead.__table__.update().where(ToRead.id == first.id).values(created_at=_LONG_AGO))
        toread.save(s, user_id=ME, work_id=newer, source="reader")

    def _boom(self, text):
        raise RuntimeError("embedding service down")

    with (
        patch("agentic_librarian.mcp.server.TropeManager._get_embedding", _boom),
        patch("agentic_librarian.mcp.server._warm_embeddings", lambda texts: None),
    ):
        results = mcp_server.get_to_read_list(target_tropes=["enemies to lovers"])

    assert [r["title"] for r in results] == ["Newer", "Older"]


def test_get_to_read_list_ranks_by_the_targets(manager, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    names = list(_FIXTURE)
    off_topic = _trope_work(manager, "Off Topic", [n for n in names if n != "enemies to lovers"][:1])
    on_topic = _trope_work(manager, "On Topic", ["enemies to lovers"])
    with manager.get_session() as s:
        toread.save(s, user_id=ME, work_id=on_topic, source="reader")
        toread.save(s, user_id=ME, work_id=off_topic, source="reader")

    with patch("agentic_librarian.mcp.server.TropeManager._get_embedding", _fake_embedding):
        ranked = mcp_server.get_to_read_list(target_tropes=["enemies to lovers"])
        top = mcp_server.get_to_read_list(target_tropes=["enemies to lovers"], limit=1)

    assert [r["title"] for r in ranked] == ["On Topic", "Off Topic"]
    assert [r["title"] for r in top] == ["On Topic"]


# --- update_reading_status ('reading') -----------------------------------------------------------


def test_update_reading_status_reading_asks_format_then_starts(manager):
    work_id = _work(manager)
    pitch = _seed_pitch(manager, work_id, days_ago=1)

    asked = mcp_server.update_reading_status("Pitched Book", "Pitched Book Author", "reading")

    assert asked == mcp_server.ASK_FORMAT_REPLY
    assert _entries(manager) == []  # nothing written while the format is unknown
    with manager.get_session() as s:
        assert history_count(s) == 0

    started = mcp_server.update_reading_status("Pitched Book", "Pitched Book Author", "Reading", format="Audiobook")

    assert started == "Marked 'Pitched Book' as reading (audiobook). It is under Reading now on the To Read list."
    (entry,) = _entries(manager)
    assert (str(entry["work_id"]), entry["source"], entry["state"], entry["format"]) == (
        work_id,
        "chat",
        "reading",
        "audiobook",
    )
    assert entry["started_at"] is not None
    assert entry["suggestion_id"] == pitch["id"]
    with manager.get_session() as s:
        assert history_count(s) == 0  # starting a book is never a history write
    assert _pitches(manager)[0]["status"] == "Suggested"

    again = mcp_server.update_reading_status("Pitched Book", "Pitched Book Author", "reading", format="ebook")
    assert again == "'Pitched Book' is already marked as reading."
    assert _entries(manager) == [entry]


def test_update_reading_status_reading_moves_a_saved_entry_and_keeps_its_source(manager):
    work_id = _work(manager)
    with manager.get_session() as s:
        toread.save(s, user_id=ME, work_id=work_id, source="reader")

    mcp_server.update_reading_status("Pitched Book", "Pitched Book Author", "reading", format="paperback")

    (entry,) = _entries(manager)
    assert (entry["source"], entry["state"], entry["format"]) == ("reader", "reading", "paperback")


def test_update_reading_status_reading_reuses_the_entrys_format(manager):
    """Started, put back, started again by saying so in chat: the format chosen the first
    time is on the entry, so the Librarian does not have to ask."""
    work_id = _work(manager)
    with manager.get_session() as s:
        entry, _ = toread.save(s, user_id=ME, work_id=work_id, source="reader")
        toread.start(s, user_id=ME, entry_id=entry.id, fmt="hardcover")
        toread.put_back(s, user_id=ME, entry_id=entry.id)

    reply = mcp_server.update_reading_status("Pitched Book", "Pitched Book Author", "reading")

    assert "(hardcover)" in reply
    assert _entries(manager)[0]["state"] == "reading"


def test_update_reading_status_reading_never_attaches_to_another_volume(manager):
    """ADR-073: 'reading' resolves the work from the title and author it is given. With only
    Cress in the catalog, "I've started Cinder" finds nothing and writes nothing; with both,
    it starts Cinder and leaves Cress and its pitch alone."""
    cress = _work(manager, CRESS, MEYER)
    cress_pitch = _seed_pitch(manager, cress, days_ago=1)

    missing = mcp_server.update_reading_status("Cinder", MEYER, "reading", format="ebook")

    assert missing == f"Work 'Cinder' by {MEYER} not found in database."
    assert _pitches(manager) == [cress_pitch]
    _no_side_effects(manager)

    cinder = _work(manager, "Cinder", MEYER)
    started = mcp_server.update_reading_status("  cinder ", "marissa meyer", "reading", format="ebook")

    assert started == "Marked 'Cinder' as reading (ebook). It is under Reading now on the To Read list."
    (entry,) = _entries(manager)
    assert (str(entry["work_id"]), entry["state"], entry["suggestion_id"]) == (cinder, "reading", None)
    assert _pitches(manager) == [cress_pitch]
    with manager.get_session() as s:
        assert history_count(s) == 0


def test_update_reading_status_finds_a_work_stored_with_its_series_label(manager, monkeypatch):
    """PR #295 review: the dead end. With only the Goodreads form stored, "I've started
    Emberwing" said 'not found'; the model's recovery, enrich_and_persist_work, returned the
    labelled work's id without creating a bare one; and the retry said 'not found' again, for
    ever. Both tools now resolve the work by one rule: the status lands on the labelled work,
    the reply names its stored title, and no work or author row is made."""
    labelled_title, stored_author = "Emberwing (The Cindermarch, #1)", "Jamie S. A. Carrow"
    labelled = _work(manager, labelled_title, stored_author)
    other = _work(manager, "Emberwing: Ashfall", stored_author)  # another book by the author
    scouted = []
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: scouted.append("scouts"))

    def catalog_rows() -> tuple[int, int]:
        with manager.get_session() as s:
            return count(s, Work), count(s, Author)

    before = catalog_rows()

    started = mcp_server.update_reading_status("Emberwing", "Jamie S.A. Carrow", "reading", format="ebook")

    assert started == f"Marked '{labelled_title}' as reading (ebook). It is under Reading now on the To Read list."
    (entry,) = _entries(manager)
    assert (str(entry["work_id"]), entry["state"], entry["format"]) == (labelled, "reading", "ebook")
    with manager.get_session() as s:
        assert history_count(s) == 0

    # The recovery the model used to be sent round: the same work, nothing scouted or created.
    assert mcp_server.enrich_and_persist_work("Emberwing", "Jamie S.A. Carrow") == labelled
    assert scouted == []

    finished_on = date.today() - timedelta(days=20)
    finished = mcp_server.update_reading_status(
        "emberwing", "Jamie SA Carrow", "read", date_completed=finished_on.isoformat()
    )

    assert finished == f"Successfully updated status for '{labelled_title}' to read."
    with manager.get_session() as s:
        ((read_work, read_format, read_on),) = s.execute(
            select(Edition.work_id, Edition.format, ReadingHistory.date_completed).join(
                ReadingHistory, ReadingHistory.edition_id == Edition.id
            )
        ).all()
    assert (str(read_work), read_format, read_on) == (labelled, "ebook", finished_on)
    (entry,) = _entries(manager)
    assert (str(entry["work_id"]), entry["state"]) == (labelled, "finished")
    assert catalog_rows() == before
    assert _pitches(manager) == []
    assert other != labelled


def test_update_reading_status_reading_for_an_unknown_book_writes_nothing(manager):
    reply = mcp_server.update_reading_status("No Such Book", "Nobody", "reading", format="ebook")
    assert reply == "Work 'No Such Book' by Nobody not found in database."
    _no_side_effects(manager)


def test_update_reading_status_read_uses_the_format_and_finishes_the_entry(manager):
    work_id = _work(manager)
    with manager.get_session() as s:
        entry, _ = toread.save(s, user_id=ME, work_id=work_id, source="reader")
        toread.start(s, user_id=ME, entry_id=entry.id, fmt="audiobook")

    reply = mcp_server.update_reading_status("Pitched Book", "Pitched Book Author", "read", year=2025)

    assert reply.startswith("Successfully updated status")
    assert _entries(manager)[0]["state"] == "finished"
    with manager.get_session() as s:
        from agentic_librarian.db.models import ReadingHistory

        (read,) = s.query(ReadingHistory).filter_by(user_id=ME).all()
        assert read.edition.format == "audiobook"  # the format chosen at Start reading, not "Unknown"
        assert read.date_completed.isoformat() == "2025-01-01"


# --- update_suggestion_status ---------------------------------------------------------------------


def test_removed_touches_no_suggestion_row(manager):
    work_id = _work(manager)
    pitch = _seed_pitch(manager, work_id, days_ago=1)
    with manager.get_session() as s:
        toread.save(s, user_id=ME, work_id=work_id, source="chat", suggestion_id=pitch["id"])

    reply = _set_status(work_id, "Removed")

    assert reply == "Took 'Pitched Book' off the To Read list."
    (entry,) = _entries(manager)
    assert entry["state"] == "removed" and entry["resolved_at"] is not None
    assert _pitches(manager) == [pitch]  # neutral: the pitch is exactly as it was
    with manager.get_session() as s:
        assert history_count(s) == 0

    assert _set_status(work_id, "removed") == ("'Pitched Book' is not on the To Read list — nothing to do.")
    assert _pitches(manager) == [pitch]


def test_dismissed_marks_the_pitch_and_takes_the_book_off_the_list(manager):
    """Open question 2 of the plan: "not for me", said in words about a listed book,
    removes the entry AND records the dismissal."""
    work_id = _work(manager)
    pitch = _seed_pitch(manager, work_id, days_ago=1)
    with manager.get_session() as s:
        toread.save(s, user_id=ME, work_id=work_id, source="chat", suggestion_id=pitch["id"])

    reply = _set_status(work_id, "Dismissed")

    assert reply == "Marked 'Pitched Book' as Not for me. It was also taken off the To Read list."
    assert _entries(manager)[0]["state"] == "removed"
    (row,) = _pitches(manager)
    assert row["status"] == "Dismissed" and row["verdict_at"] is not None
    changed = {k for k in pitch if pitch[k] != row[k]}
    assert changed == {"status", "verdict_at"}
    assert mcp_server.get_excluded_work_ids() == {work_id}
    with manager.get_session() as s:
        assert history_count(s) == 0


def test_dismissed_without_an_entry_marks_only_the_pitch(manager):
    work_id = _work(manager)
    _seed_pitch(manager, work_id, days_ago=1)

    assert _set_status(work_id, "dismissed") == "Marked 'Pitched Book' as Not for me."
    assert _pitches(manager)[0]["status"] == "Dismissed"
    assert _entries(manager) == []


def test_dismissed_with_an_entry_but_no_pitch_only_removes(manager):
    work_id = _work(manager)
    with manager.get_session() as s:
        toread.save(s, user_id=ME, work_id=work_id, source="reader")

    assert _set_status(work_id, "Dismissed") == "Took 'Pitched Book' off the To Read list."
    assert _entries(manager)[0]["state"] == "removed"
    assert _pitches(manager) == []


@pytest.mark.parametrize("status", ["Dismissed", "Removed"])
def test_update_suggestion_status_with_nothing_to_do_writes_nothing(manager, status):
    work_id = _work(manager)
    reply = _set_status(work_id, status)
    assert "nothing to do" in reply
    assert _pitches(manager) == []
    _no_side_effects(manager)


@pytest.mark.parametrize("status", ["Dismissed", "Removed"])
def test_update_suggestion_status_never_touches_another_user(manager, status):
    work_id = _work(manager)
    with manager.get_session() as s:
        other = make_user(s)
        toread.save(s, user_id=other, work_id=work_id, source="reader")
    theirs = _seed_pitch(manager, work_id, user_id=other, days_ago=1)
    their_entries = _entries(manager, other)

    _set_status(work_id, status)

    assert _pitches(manager, other) == [theirs]
    assert _entries(manager, other) == their_entries
    with manager.get_session() as s:
        assert count(s, Suggestions) == 1
