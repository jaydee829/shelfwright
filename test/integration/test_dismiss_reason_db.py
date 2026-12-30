"""The optional reason of a Not for me (GH #372 slice 1, ADR-138) on Postgres. CI only.

Every write test reads the whole `suggestions` row before and after and names exactly the columns that moved
(CLAUDE.md rule 1): giving a reason moves `dismiss_reason` and `dismiss_about` only; every take-back moves the status,
`verdict_at` and both reason columns. The database's own CHECKs are exercised directly. And the schema BEFORE
migration c5d6e7f8a9b0 (rule 11): the works merge and the dedup gate run there. Made-up readers and books."""

from __future__ import annotations

import importlib.util
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agentic_librarian.api import auth
from agentic_librarian.api import main as api_main
from agentic_librarian.api import pitches as pitches_api
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID
from agentic_librarian.db.models import (
    Author,
    Edition,
    Narrator,
    Suggestions,
    ToRead,
    Work,
    WorkContributor,
    edition_narrators,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import dedup_backfill as db_
from agentic_librarian.pitches import service
from agentic_librarian.toread import service as toread
from alembic import command
from test.integration.toread_helpers import count, history_count, make_user, make_work, message_count

pytestmark = pytest.mark.db_integration

ME = DEFAULT_USER_ID
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
_BLOCK_TIMEOUT_S = 15
_REPO = Path(__file__).resolve().parents[2]
PRE = "a3b4c5d6e7f8"  # the revision before the reason columns
REASON_COLUMNS = {"dismiss_reason", "dismiss_about"}
CHECK_NAMES = {
    "ck_suggestions_dismiss_reason",
    "ck_suggestions_dismiss_reason_only_dismissed",
    "ck_suggestions_dismiss_about_with_one_thing",
    "ck_suggestions_dismiss_about_shape",
}
LOVE_TRIANGLE = {"what": "trope", "name": "Love Triangle"}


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
    """A book with three story elements (by relevance), one author and one narrator on its audiobook."""
    wid = make_work(
        session,
        "Glass Orchard",
        "Ada Writer",
        tropes=[("Love Triangle", 0.9, "x"), ("Slow Burn", 0.7, "x"), ("Small Town", 0.4, "x"), ("Heist", 0.2, "x")],
    )
    edition = Edition(work_id=wid, format="audiobook")
    narrator = Narrator(name="Nia Voice")
    session.add_all([edition, narrator])
    session.flush()
    session.execute(edition_narrators.insert().values(edition_id=edition.id, narrator_id=narrator.id))
    session.commit()
    return wid


def _pitch(session, work_id, *, status="Suggested", days_ago=1.0, user_id=ME, **columns):
    row = Suggestions(
        user_id=user_id,
        work_id=work_id,
        status=status,
        context="chat",
        justification="Because it fits.",
        turn_id=uuid4(),
        turn_position=0,
        suggested_at=NOW - timedelta(days=days_ago),
        verdict_at=NOW - timedelta(days=days_ago) if status == "Dismissed" else None,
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


def _give(session, pitch_id, reason, about=None, user_id=ME):
    row = service.set_dismiss_reason(session, user_id=user_id, pitch_id=pitch_id, reason=reason, about=about)
    session.commit()
    return row


# --- giving, changing and reading back a reason --------------------------------------------------


@pytest.mark.parametrize(
    "reason,about,stored_about",
    [
        ("kind", None, None),
        ("read_elsewhere", None, None),
        ("one_thing", {"what": "trope", "name": "love triangle"}, LOVE_TRIANGLE),
        ("one_thing", {"what": "trope", "name": "Heist"}, {"what": "trope", "name": "Heist"}),  # on it, not offered
        ("one_thing", {"what": "author", "name": "Ada Writer"}, {"what": "author", "name": "Ada Writer"}),
        ("one_thing", {"what": "narrator", "name": "Nia Voice"}, {"what": "narrator", "name": "Nia Voice"}),
        ("one_thing", {"what": "length", "name": "Too long"}, {"what": "length", "name": "Too long"}),
    ],
)
def test_a_reason_is_stored_on_the_dismissed_row_and_nothing_else_moves(session, work_id, reason, about, stored_about):
    pitch_id = _pitch(session, work_id, status="Dismissed")
    before = _row(session, pitch_id)

    _give(session, pitch_id, reason, about)

    after = _row(session, pitch_id)
    assert _changed(before, after) == ({"dismiss_reason", "dismiss_about"} if about else {"dismiss_reason"})
    assert (after["dismiss_reason"], after["dismiss_about"]) == (reason, stored_about)
    assert (after["status"], after["verdict_at"]) == ("Dismissed", before["verdict_at"])  # the verdict stands
    assert count(session, ToRead) == 0 and history_count(session) == 0 and message_count(session) == 0
    assert work_id in service.dismissed_work_ids(session, user_id=ME)


def test_a_new_reason_replaces_the_old_and_its_thing_goes_with_it(session, work_id):
    pitch_id = _pitch(session, work_id, status="Dismissed")
    _give(session, pitch_id, "one_thing", LOVE_TRIANGLE)
    _give(session, pitch_id, "one_thing", {"what": "author", "name": "Ada Writer"})
    assert _row(session, pitch_id)["dismiss_about"] == {"what": "author", "name": "Ada Writer"}

    _give(session, pitch_id, "kind")

    after = _row(session, pitch_id)
    assert (after["dismiss_reason"], after["dismiss_about"]) == ("kind", None)
    # SQL NULL, not the JSON value null (none_as_null): the shape CHECK and `IS NULL` both depend on it.
    assert session.execute(
        text("SELECT dismiss_about IS NULL FROM suggestions WHERE id = :id"), {"id": pitch_id}
    ).scalar()


def test_the_row_reads_its_reason_and_the_cards_choices_back(session, work_id):
    turn = uuid4()
    pitch_id = _pitch(session, work_id, status="Dismissed", turn_id=turn, because_tropes=["Heist", "Gone Trope"])
    _give(session, pitch_id, "one_thing", {"what": "narrator", "name": "nia voice"})

    (item,) = service.recommendations_for_turns(session, user_id=ME, turn_ids=[turn])[turn]

    assert item["state"] == "dismissed"
    assert item["reason"] == {"reason": "one_thing", "about": {"what": "narrator", "name": "Nia Voice"}}
    assert item["reason_choices"] == [
        {"what": "trope", "name": "Heist"},  # the Librarian's reason for the pick first
        {"what": "trope", "name": "Love Triangle"},
        {"what": "trope", "name": "Slow Burn"},
        {"what": "author", "name": "Ada Writer"},
        {"what": "narrator", "name": "Nia Voice"},
        {"what": "length", "name": "Too long"},
    ]
    session.expire_all()
    assert service.rec_item(session, session.get(Suggestions, pitch_id)) == item


def test_a_row_not_shown_as_not_for_me_carries_no_reason_or_choices(session, work_id):
    turn = uuid4()
    _pitch(session, work_id, turn_id=turn)
    (item,) = service.recommendations_for_turns(session, user_id=ME, turn_ids=[turn])[turn]
    assert (item["state"], item["reason"], item["reason_choices"]) == ("none", None, [])


# --- refusals: nothing is stored -----------------------------------------------------------------


@pytest.mark.parametrize("status", ["Suggested", "Cleared", "Read", "Removed"])
def test_a_row_that_is_not_dismissed_is_refused_and_unchanged(session, work_id, status):
    pitch_id = _pitch(session, work_id, status=status)
    before = _row(session, pitch_id)
    with pytest.raises(service.PitchNotDismissed):
        service.set_dismiss_reason(session, user_id=ME, pitch_id=pitch_id, reason="kind", about=None)
    session.rollback()
    assert _row(session, pitch_id) == before


@pytest.mark.parametrize(
    "about",
    [
        {"what": "trope", "name": "Chosen One"},
        {"what": "author", "name": "Bea Other"},  # the author of another book
        {"what": "author", "name": "Nia Voice"},  # the narrator is not an author
        {"what": "narrator", "name": "Ada Writer"},
    ],
)
def test_a_thing_not_on_the_book_is_refused_and_unchanged(session, work_id, about):
    make_work(session, "Another Book", "Bea Other", tropes=[("Chosen One", 1.0, "x")])
    session.commit()
    pitch_id = _pitch(session, work_id, status="Dismissed")
    _give(session, pitch_id, "kind")
    before = _row(session, pitch_id)
    with pytest.raises(service.ReasonRefused):
        service.set_dismiss_reason(session, user_id=ME, pitch_id=pitch_id, reason="one_thing", about=about)
    session.rollback()
    assert _row(session, pitch_id) == before


def test_a_trope_the_owner_removed_is_not_on_the_book(session, work_id):
    session.execute(text("UPDATE tropes SET status = 'rejected' WHERE name = 'Slow Burn'"))
    session.commit()
    pitch_id = _pitch(session, work_id, status="Dismissed")
    with pytest.raises(service.ReasonRefused):
        service.set_dismiss_reason(
            session, user_id=ME, pitch_id=pitch_id, reason="one_thing", about={"what": "trope", "name": "Slow Burn"}
        )
    session.rollback()
    assert _row(session, pitch_id)["dismiss_reason"] is None


def test_another_readers_pitch_is_not_found_and_unchanged(session, work_id):
    other = make_user(session)
    session.commit()
    theirs = _pitch(session, work_id, status="Dismissed", user_id=other)
    before = _row(session, theirs)
    for pitch_id in (theirs, uuid4()):
        with pytest.raises(service.PitchNotFound):
            service.set_dismiss_reason(session, user_id=ME, pitch_id=pitch_id, reason="kind", about=None)
    session.rollback()
    assert _row(session, theirs) == before


# --- every take-back clears it -------------------------------------------------------------------


def test_undo_takes_the_reason_with_the_not_for_me(session, work_id):
    pitch_id = _pitch(session, work_id, status="Dismissed")
    _give(session, pitch_id, "one_thing", LOVE_TRIANGLE)
    before = _row(session, pitch_id)

    service.undismiss(session, user_id=ME, pitch_id=pitch_id, now=NOW)
    session.commit()

    after = _row(session, pitch_id)
    assert _changed(before, after) == {"status", "verdict_at", "dismiss_reason", "dismiss_about"}
    assert (after["status"], after["verdict_at"], after["dismiss_reason"], after["dismiss_about"]) == (
        "Suggested",
        NOW,
        None,
        None,
    )


def test_undo_to_cleared_beside_a_newer_pitch_clears_it_too(session, work_id):
    dismissed = _pitch(session, work_id, status="Dismissed", days_ago=30)
    _give(session, dismissed, "kind")
    suggested = _pitch(session, work_id, days_ago=1)
    newer_before = _row(session, suggested)

    service.undismiss(session, user_id=ME, pitch_id=dismissed, now=NOW)
    session.commit()

    after = _row(session, dismissed)
    assert (after["status"], after["verdict_at"], after["dismiss_reason"], after["dismiss_about"]) == (
        "Cleared",
        NOW,
        None,
        None,
    )
    assert _row(session, suggested) == newer_before


@pytest.mark.parametrize("source", ["chat", "reader"])
def test_save_clears_the_reason_with_the_dismissal(session, work_id, source):
    pitch_id = _pitch(session, work_id, status="Dismissed")
    _give(session, pitch_id, "read_elsewhere")
    before = _row(session, pitch_id)

    toread.save(session, user_id=ME, work_id=work_id, source=source)
    session.commit()

    after = _row(session, pitch_id)
    assert _changed(before, after) == {"status", "verdict_at", "dismiss_reason"}
    assert (after["status"], after["dismiss_reason"], after["dismiss_about"]) == ("Suggested", None, None)


def test_clear_dismissal_clears_the_reason(session, work_id):
    """The path of Add a book, an import and the Librarian lifting a Not for me (PR #393)."""
    pitch_id = _pitch(session, work_id, status="Dismissed")
    _give(session, pitch_id, "one_thing", {"what": "length", "name": "Too long"})

    assert service.clear_dismissal(session, user_id=ME, work_id=work_id, now=NOW) is True
    session.commit()

    after = _row(session, pitch_id)
    assert (after["status"], after["verdict_at"], after["dismiss_reason"], after["dismiss_about"]) == (
        "Suggested",
        NOW,
        None,
        None,
    )


def test_a_later_not_for_me_starts_with_no_reason(session, work_id):
    pitch_id = _pitch(session, work_id, status="Dismissed")
    _give(session, pitch_id, "kind")
    service.undismiss(session, user_id=ME, pitch_id=pitch_id, now=NOW)
    session.commit()

    service.dismiss(session, user_id=ME, pitch_id=pitch_id, now=NOW + timedelta(minutes=1))
    session.commit()

    after = _row(session, pitch_id)
    assert (after["status"], after["dismiss_reason"], after["dismiss_about"]) == ("Dismissed", None, None)


def test_a_second_tap_on_not_for_me_keeps_the_reason(session, work_id):
    pitch_id = _pitch(session, work_id, status="Dismissed")
    _give(session, pitch_id, "kind")
    before = _row(session, pitch_id)
    service.dismiss(session, user_id=ME, pitch_id=pitch_id, now=NOW)
    session.commit()
    assert _row(session, pitch_id) == before


# --- the database's own rules --------------------------------------------------------------------


@pytest.mark.parametrize(
    "status,reason,about,constraint",
    [
        ("Suggested", "kind", None, "ck_suggestions_dismiss_reason_only_dismissed"),
        ("Cleared", "read_elsewhere", None, "ck_suggestions_dismiss_reason_only_dismissed"),
        ("Dismissed", "dislike", None, "ck_suggestions_dismiss_reason"),
        (
            "Dismissed",
            "kind",
            '{"what": "trope", "name": "Love Triangle"}',
            "ck_suggestions_dismiss_about_with_one_thing",
        ),
        (
            "Dismissed",
            None,
            '{"what": "trope", "name": "Love Triangle"}',
            "ck_suggestions_dismiss_about_with_one_thing",
        ),
        ("Dismissed", "one_thing", None, "ck_suggestions_dismiss_about_with_one_thing"),
        ("Dismissed", "one_thing", '{"what": "genre", "name": "Fantasy"}', "ck_suggestions_dismiss_about_shape"),
        ("Dismissed", "one_thing", '{"name": "Fantasy"}', "ck_suggestions_dismiss_about_shape"),
        ("Dismissed", "one_thing", '{"what": "trope"}', "ck_suggestions_dismiss_about_shape"),
        ("Dismissed", "one_thing", '{"what": "trope", "name": 3}', "ck_suggestions_dismiss_about_shape"),
        ("Dismissed", "one_thing", '{"what": "trope", "name": "  "}', "ck_suggestions_dismiss_about_shape"),
        ("Dismissed", "one_thing", '["trope", "Love Triangle"]', "ck_suggestions_dismiss_about_shape"),
        ("Dismissed", "one_thing", "null", "ck_suggestions_dismiss_about_shape"),
    ],
)
def test_the_database_refuses_a_reason_the_rules_do_not_allow(session, work_id, status, reason, about, constraint):
    pitch_id = _pitch(session, work_id, status=status)
    with pytest.raises(IntegrityError) as refused:
        session.execute(
            text(
                "UPDATE suggestions SET dismiss_reason = :reason, dismiss_about = CAST(:about AS jsonb) WHERE id = :id"
            ),
            {"reason": reason, "about": about, "id": pitch_id},
        )
    session.rollback()
    assert constraint in str(refused.value)


def test_a_status_change_that_forgets_the_reason_fails(session, work_id):
    """The design's safety rule: a code path that takes back a Not for me without clearing its reason fails loudly."""
    pitch_id = _pitch(session, work_id, status="Dismissed")
    _give(session, pitch_id, "kind")
    with pytest.raises(IntegrityError) as refused:
        session.execute(text("UPDATE suggestions SET status = 'Suggested' WHERE id = :id"), {"id": pitch_id})
    session.rollback()
    assert "ck_suggestions_dismiss_reason_only_dismissed" in str(refused.value)


def test_the_migrated_schema_has_the_columns_and_the_checks_by_name(session):
    found = inspect(session.connection())
    columns = {c["name"]: c for c in found.get_columns("suggestions")}
    assert {name: str(columns[name]["type"]) for name in REASON_COLUMNS} == {
        "dismiss_reason": "TEXT",
        "dismiss_about": "JSONB",
    }
    assert all(columns[name]["nullable"] and columns[name]["default"] is None for name in REASON_COLUMNS)
    assert {c["name"] for c in found.get_check_constraints("suggestions")} >= CHECK_NAMES


# --- what the Critic is told ---------------------------------------------------------------------


def test_the_critics_read_skips_read_it_before_the_limit_and_carries_the_reason(session):
    read_it = make_work(session, "Read Already", genres=["Mystery"])
    kind = make_work(session, "Not My Kind", genres=["Thriller"])
    plain = make_work(session, "No Reason", genres=["Horror"])
    session.commit()
    p_plain = _pitch(session, plain, status="Dismissed", days_ago=3)
    p_kind = _pitch(session, kind, status="Dismissed", days_ago=2)
    p_read = _pitch(session, read_it, status="Dismissed", days_ago=1)  # the newest
    _give(session, p_kind, "kind")
    _give(session, p_read, "read_elsewhere")
    assert p_plain

    one = session.execute(service.dismissed_books_select(ME, 1)).all()
    every = session.execute(service.dismissed_books_select(ME, 10)).all()

    assert [tuple(r) for r in one] == [("Not My Kind", ["Thriller"], "kind", None)]
    assert [r[0] for r in every] == ["Not My Kind", "No Reason"]
    assert every[1][2:] == (None, None)
    # Still held back from suggestions: "I've read it" is a Not for me.
    assert read_it in service.excluded_work_ids(session, user_id=ME, now=NOW)


def test_a_newer_row_hides_an_older_rows_reason(session, work_id):
    older = _pitch(session, work_id, status="Dismissed", days_ago=30)
    _give(session, older, "kind")
    newer = _pitch(session, work_id, status="Dismissed", days_ago=1)

    rows = session.execute(service.dismissed_books_select(ME, 10)).all()

    assert [tuple(r) for r in rows] == [("Glass Orchard", None, None, None)]
    assert _row(session, older)["dismiss_reason"] == "kind" and newer


# --- a reason racing an Undo ---------------------------------------------------------------------


def _wait_until_blocked(manager: DatabaseManager, thread: threading.Thread, holder: Session) -> None:
    """Return once a backend is lock-waiting on the holder's (test_pitch_service_db's barrier)."""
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


def test_a_reason_given_while_an_undo_holds_the_row_waits_and_is_refused(manager, session, work_id):
    """The Undo locks the row and commits; the reason, which waited on the same row lock, then sees a row that is no
    longer a Not for me and stores nothing (no stale reason, no CHECK failure)."""
    pitch_id = _pitch(session, work_id, status="Dismissed")

    holder = Session(manager.engine)
    service.undismiss(holder, user_id=ME, pitch_id=pitch_id, now=NOW)  # holds the row lock, uncommitted

    outcome: dict = {}

    def _reason():
        s = Session(manager.engine)
        try:
            service.set_dismiss_reason(s, user_id=ME, pitch_id=pitch_id, reason="kind", about=None)
            s.commit()
            outcome["stored"] = True
        except Exception as e:  # noqa: BLE001 - the assertion below reports it
            outcome["error"] = e
            s.rollback()
        finally:
            s.close()

    thread = threading.Thread(target=_reason)
    thread.start()
    try:
        _wait_until_blocked(manager, thread, holder)
        holder.commit()
    finally:
        holder.close()
        thread.join(timeout=_BLOCK_TIMEOUT_S)

    assert not thread.is_alive()
    assert isinstance(outcome.get("error"), service.PitchNotDismissed), outcome
    after = _row(session, pitch_id)
    assert (after["status"], after["dismiss_reason"], after["dismiss_about"]) == ("Suggested", None, None)


def test_an_undo_after_a_reason_waits_and_clears_it(manager, session, work_id):
    pitch_id = _pitch(session, work_id, status="Dismissed")

    holder = Session(manager.engine)
    service.set_dismiss_reason(holder, user_id=ME, pitch_id=pitch_id, reason="kind", about=None)  # uncommitted

    outcome: dict = {}

    def _undo():
        s = Session(manager.engine)
        try:
            service.undismiss(s, user_id=ME, pitch_id=pitch_id, now=NOW)
            s.commit()
        except Exception as e:  # noqa: BLE001 - the assertion below reports it
            outcome["error"] = e
            s.rollback()
        finally:
            s.close()

    thread = threading.Thread(target=_undo)
    thread.start()
    try:
        _wait_until_blocked(manager, thread, holder)
        holder.commit()
    finally:
        holder.close()
        thread.join(timeout=_BLOCK_TIMEOUT_S)

    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")
    after = _row(session, pitch_id)
    assert (after["status"], after["dismiss_reason"], after["dismiss_about"]) == ("Suggested", None, None)


# --- the route -----------------------------------------------------------------------------------


@pytest.fixture
def client(manager, monkeypatch):
    monkeypatch.setattr(pitches_api, "db_manager", manager)
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=ME, email=DEFAULT_USER_EMAIL),
    )
    return TestClient(api_main.app)


def test_the_route_stores_a_reason_and_answers_the_rows_live_state(client, session, work_id):
    pitch_id = _pitch(session, work_id)
    assert client.post(f"/api/pitches/{pitch_id}/dismiss").status_code == 200

    resp = client.post(
        f"/api/pitches/{pitch_id}/dismiss-reason",
        json={"reason": "one_thing", "about": {"what": "trope", "name": "Slow Burn"}},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert (body["pitch_id"], body["state"]) == (str(pitch_id), "dismissed")
    assert body["reason"] == {"reason": "one_thing", "about": {"what": "trope", "name": "Slow Burn"}}
    assert {"what": "trope", "name": "Slow Burn"} in body["reason_choices"]
    row = _row(session, pitch_id)
    assert (row["dismiss_reason"], row["dismiss_about"]) == ("one_thing", {"what": "trope", "name": "Slow Burn"})

    undone = client.post(f"/api/pitches/{pitch_id}/undismiss").json()
    assert (undone["state"], undone["reason"], undone["reason_choices"]) == ("none", None, [])
    assert (_row(session, pitch_id)["dismiss_reason"], _row(session, pitch_id)["dismiss_about"]) == (None, None)


@pytest.mark.parametrize(
    "status,body,code,detail",
    [
        ("Suggested", {"reason": "kind"}, 409, pitches_api.NOT_DISMISSED_DETAIL),
        ("Dismissed", {"reason": "bored"}, 422, service.UNKNOWN_REASON),
        (
            "Dismissed",
            {"reason": "one_thing", "about": {"what": "author", "name": "Bea Other"}},
            422,
            service.ABOUT_NOT_ON_BOOK,
        ),
        ("Dismissed", {"reason": "kind", "about": LOVE_TRIANGLE}, 422, service.ABOUT_NOT_ALLOWED),
    ],
)
def test_the_route_refuses_with_a_plain_sentence_and_stores_nothing(
    client, session, work_id, status, body, code, detail
):
    pitch_id = _pitch(session, work_id, status=status)
    before = _row(session, pitch_id)

    resp = client.post(f"/api/pitches/{pitch_id}/dismiss-reason", json=body)

    assert (resp.status_code, resp.json()) == (code, {"detail": detail})
    assert _row(session, pitch_id) == before


def test_the_route_answers_404_for_another_readers_pitch(client, session, work_id):
    other = make_user(session)
    session.commit()
    theirs = _pitch(session, work_id, status="Dismissed", user_id=other)
    before = _row(session, theirs)
    resp = client.post(f"/api/pitches/{theirs}/dismiss-reason", json={"reason": "kind"})
    assert (resp.status_code, resp.json()) == (404, {"detail": pitches_api.PITCH_NOT_FOUND_DETAIL})
    assert _row(session, theirs) == before


# --- before the migration (rule 11) --------------------------------------------------------------

_spec = importlib.util.spec_from_file_location("clean_catalog_372", _REPO / "scripts" / "clean_catalog.py")
clean_catalog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(clean_catalog)
_ISBN = "9780000003720"


@pytest.fixture
def pre_migration(db_url, monkeypatch):
    """A manager on the test database taken back to the revision BEFORE c5d6e7f8a9b0, and returned to head whatever
    the test did. Absolute Alembic paths: a test here changes the working directory (test_series_pre_migration_db)."""
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    cfg = Config(str(_REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(_REPO / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.downgrade(cfg, PRE)
    try:
        m = DatabaseManager(db_url)
        try:
            yield m
        finally:
            m.engine.dispose()
    finally:
        command.upgrade(cfg, "head")


def _merge_pair_with_pitches(m: DatabaseManager) -> tuple:
    """Two works sharing an ISBN; the loser carries a Not for me and a live pitch. Seeded by SQL that names only the
    columns of the pre-migration table, as prod holds it."""
    with m.get_session() as s:
        author = Author(name="Casual Farmer")
        survivor = Work(title="Beware of Chicken", deep_enriched_at=NOW)
        loser = Work(title="Beware of Chicken")
        s.add_all([author, survivor, loser])
        s.flush()
        s.add_all(
            [
                WorkContributor(work_id=survivor.id, author_id=author.id, role="Author"),
                WorkContributor(work_id=loser.id, author_id=author.id, role="Author"),
                Edition(work_id=survivor.id, isbn_13=_ISBN, format="ebook"),
                Edition(work_id=loser.id, isbn_13=_ISBN, format="audiobook"),
            ]
        )
        s.flush()
        ids = (survivor.id, loser.id)
    with m.engine.begin() as connection:
        for status, days in (("Dismissed", 5), ("Suggested", 1)):
            connection.execute(
                text(
                    "INSERT INTO suggestions (id, work_id, user_id, suggested_at, status) "
                    "VALUES (:id, :work, :user, :at, :status)"
                ),
                {"id": uuid4(), "work": ids[1], "user": ME, "at": NOW - timedelta(days=days), "status": status},
            )
    return ids


def test_the_fixture_really_is_the_pre_migration_schema(pre_migration):
    with pre_migration.engine.connect() as connection:
        found = inspect(connection)
        assert not REASON_COLUMNS & {c["name"] for c in found.get_columns("suggestions")}
        assert not CHECK_NAMES & {c["name"] for c in found.get_check_constraints("suggestions")}
        assert "verdict_at" in {c["name"] for c in found.get_columns("suggestions")}
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == PRE


def test_the_works_merge_plans_and_applies_on_the_pre_migration_schema(
    pre_migration, tmp_path, monkeypatch, capsys, db_url
):
    """The operator's round trip through the real CLI: the loser's pitches move to the survivor, and nothing names a
    column that is not there."""
    survivor, loser = _merge_pair_with_pitches(pre_migration)
    monkeypatch.setattr(clean_catalog, "resolve_database_url", lambda: db_url)
    monkeypatch.setattr(clean_catalog, "is_prod_url", lambda url: True)
    monkeypatch.chdir(tmp_path)

    assert clean_catalog.main(["--merge-works"]) == 0
    (report,) = (tmp_path / "data" / "reports").glob("works-merge-*.txt")
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", str(report)]) == 0
    out = capsys.readouterr().out
    assert "REFUSING" not in out and "UndefinedColumn" not in out and "dismiss_" not in out
    assert f"  {'repoint_suggestion':32} 2" in out.splitlines()
    with pre_migration.engine.connect() as connection:
        moved = connection.execute(text("SELECT work_id, status FROM suggestions ORDER BY status")).all()
    assert moved == [(survivor, "Dismissed"), (survivor, "Suggested")]
    with pre_migration.get_session() as s:
        assert s.get(Work, loser) is None


def test_the_dedup_gate_plans_on_the_pre_migration_schema(pre_migration):
    _merge_pair_with_pitches(pre_migration)
    with pre_migration.get_session() as s:
        plan = db_.plan_dedup(s)
    assert isinstance(plan.summary(), dict)


def test_the_database_is_back_at_head_after_the_tests_above(db_url):
    m = DatabaseManager(db_url)
    try:
        cfg = Config(str(_REPO / "alembic.ini"))
        cfg.set_main_option("script_location", str(_REPO / "alembic"))
        head = ScriptDirectory.from_config(cfg).get_current_head()
        with m.engine.connect() as connection:
            assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == head
            assert {c["name"] for c in inspect(connection).get_columns("suggestions")} >= REASON_COLUMNS
    finally:
        m.engine.dispose()
