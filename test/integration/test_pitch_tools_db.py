"""The Librarian's pitch-memory tools against real Postgres (GH #163): present_recommendations,
recall_pitches, save_to_read, get_to_read_list, and the changed update_reading_status /
update_suggestion_status. Each test asserts all three tables the tools could touch
(`suggestions`, `to_read`, `reading_history`), because the failure class here is a tool
that reports the right thing and writes the wrong one."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import select

from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user
from agentic_librarian.db.models import Suggestions, ToRead, Trope, WorkTrope
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.mcp import server as mcp_server
from agentic_librarian.mcp.server import RecommendationPick
from agentic_librarian.toread import service as toread
from test.integration.toread_helpers import count, history_count, make_user, make_work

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
    with manager.get_session() as s:
        return str(make_work(s, title, author or f"{title} Author"))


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
            justification="An older reason.",
            suggested_at=datetime.now(UTC) - timedelta(days=days_ago),
            **columns,
        )
        s.add(row)
        s.flush()
        return dict(s.execute(select(Suggestions.__table__).where(Suggestions.id == row.id)).mappings().one())


def _pick(work_id, justification=_WHY, **extra) -> dict:
    return {"work_id": work_id, "justification": justification, **extra}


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
            {"work_id": first, "title": "First", "state": "none"},
            {"work_id": second, "title": "Second", "state": "none"},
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

    with as_turn(conversation, turn):
        out = mcp_server.present_recommendations([_pick(work_id, "You asked for it.", reader_asked=True)])

    assert out == {"presented": [{"work_id": work_id, "title": "Pitched Book", "state": "none"}], "refused": []}
    (row,) = _pitches(manager)  # the same row, refreshed: never a second one
    assert row["id"] == before["id"]
    assert row["status"] == "Suggested"
    assert (row["turn_id"], row["conversation_id"], row["turn_position"]) == (turn, conversation, 0)
    assert row["justification"] == "You asked for it."
    assert row["suggested_at"] > before["suggested_at"]
    assert (row["verdict_at"] is not None) is (status == "Dismissed")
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


def test_present_accepts_dicts_and_models(manager):
    as_dict, as_model = _work(manager, "From Claude"), _work(manager, "From ADK")

    with as_turn(uuid4(), uuid4()):
        out = mcp_server.present_recommendations(
            [_pick(as_dict), RecommendationPick(work_id=as_model, justification="Typed.")]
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
    assert out["error"] == "Nothing was presented: picks must be a list of {work_id, justification} objects."
    assert _pitches(manager) == []


@pytest.mark.parametrize("as_model", [False, True])
def test_present_accepts_one_book_sent_bare(manager, as_model):
    work_id = _work(manager)
    pick = RecommendationPick(work_id=work_id, justification=_WHY) if as_model else _pick(work_id)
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


def test_save_to_read_links_pitch_and_clears_dismissal(manager):
    work_id = _work(manager)
    pitch = _seed_pitch(manager, work_id, status="Dismissed", days_ago=5)

    reply = mcp_server.save_to_read(work_id)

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
    with manager.get_session() as s:
        assert history_count(s) == 0


def test_save_to_read_twice_is_one_entry(manager):
    work_id = _work(manager)
    mcp_server.save_to_read(work_id)
    (before,) = _entries(manager)

    reply = mcp_server.save_to_read(work_id)

    assert reply == "'Pitched Book' is already on the To Read list — nothing to do."
    assert _entries(manager) == [before]


def test_save_to_read_without_a_pitch_saves_with_no_link(manager):
    work_id = _work(manager)
    mcp_server.save_to_read(work_id)
    (entry,) = _entries(manager)
    assert (entry["source"], entry["suggestion_id"]) == ("chat", None)
    assert _pitches(manager) == []  # saving never invents a pitch


def test_save_to_read_for_an_unknown_work_writes_nothing(manager):
    missing = str(uuid4())
    assert mcp_server.save_to_read(missing) == f"Error: no work exists with id {missing}."
    _no_side_effects(manager)


def test_save_to_read_never_links_another_users_pitch(manager):
    work_id = _work(manager)
    with manager.get_session() as s:
        other = make_user(s)
    theirs = _seed_pitch(manager, work_id, user_id=other, status="Dismissed")

    mcp_server.save_to_read(work_id)

    assert _entries(manager)[0]["suggestion_id"] is None
    assert _pitches(manager, other) == [theirs]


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

    reply = mcp_server.update_suggestion_status(work_id, "Removed")

    assert reply == f"Took work {work_id} off the To Read list."
    (entry,) = _entries(manager)
    assert entry["state"] == "removed" and entry["resolved_at"] is not None
    assert _pitches(manager) == [pitch]  # neutral: the pitch is exactly as it was
    with manager.get_session() as s:
        assert history_count(s) == 0

    assert mcp_server.update_suggestion_status(work_id, "removed") == (
        f"Work {work_id} is not on the To Read list — nothing to do."
    )
    assert _pitches(manager) == [pitch]


def test_dismissed_marks_the_pitch_and_takes_the_book_off_the_list(manager):
    """Open question 2 of the plan: "not for me", said in words about a listed book,
    removes the entry AND records the dismissal."""
    work_id = _work(manager)
    pitch = _seed_pitch(manager, work_id, days_ago=1)
    with manager.get_session() as s:
        toread.save(s, user_id=ME, work_id=work_id, source="chat", suggestion_id=pitch["id"])

    reply = mcp_server.update_suggestion_status(work_id, "Dismissed")

    assert reply == f"Marked work {work_id} as Not for me. It was also taken off the To Read list."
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

    assert mcp_server.update_suggestion_status(work_id, "dismissed") == f"Marked work {work_id} as Not for me."
    assert _pitches(manager)[0]["status"] == "Dismissed"
    assert _entries(manager) == []


def test_dismissed_with_an_entry_but_no_pitch_only_removes(manager):
    work_id = _work(manager)
    with manager.get_session() as s:
        toread.save(s, user_id=ME, work_id=work_id, source="reader")

    assert mcp_server.update_suggestion_status(work_id, "Dismissed") == f"Took work {work_id} off the To Read list."
    assert _entries(manager)[0]["state"] == "removed"
    assert _pitches(manager) == []


@pytest.mark.parametrize("status", ["Dismissed", "Removed"])
def test_update_suggestion_status_with_nothing_to_do_writes_nothing(manager, status):
    work_id = _work(manager)
    reply = mcp_server.update_suggestion_status(work_id, status)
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

    mcp_server.update_suggestion_status(work_id, status)

    assert _pitches(manager, other) == [theirs]
    assert _entries(manager, other) == their_entries
    with manager.get_session() as s:
        assert count(s, Suggestions) == 1
