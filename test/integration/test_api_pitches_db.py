"""Pitch routes against real Postgres (GH #163): Save by pitch id, Not for me and its Undo,
as the chat rows call them. Each test asserts the response AND what is in `suggestions`,
`to_read`, `reading_history` and `messages` afterwards: a tap must never cost a chat turn
or write history."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agentic_librarian.api import auth
from agentic_librarian.api import main as api_main
from agentic_librarian.api import pitches as pitches_api
from agentic_librarian.api import to_read as to_read_api
from agentic_librarian.core import budgets
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID
from agentic_librarian.db.models import Conversation, Message, Suggestions, ToRead
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.toread import service as toread
from test.integration.toread_helpers import history_count, make_user, make_work, message_count

pytestmark = pytest.mark.db_integration

ME = DEFAULT_USER_ID


@pytest.fixture
def manager(db_url, monkeypatch):
    m = DatabaseManager(db_url)
    monkeypatch.setattr(pitches_api, "db_manager", m)
    monkeypatch.setattr(to_read_api, "db_manager", m)
    monkeypatch.setattr(two_phase, "db_manager", m)
    yield m
    m.engine.dispose()


@pytest.fixture
def client(manager, monkeypatch):
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=ME, email=DEFAULT_USER_EMAIL),
    )
    return TestClient(api_main.app)


@pytest.fixture(autouse=True)
def _a_turn_already_happened(manager):
    """One pre-existing user message today, so "a tap adds no message and costs no turn"
    compares real counts rather than 0 == 0."""
    with manager.get_session() as s:
        conversation = Conversation(user_id=ME)
        s.add(conversation)
        s.flush()
        s.add(Message(conversation_id=conversation.id, role="user", content="hello", created_at=datetime.now(UTC)))


def _pitch(manager, *, status="Suggested", user_id=ME, title="Piranesi", days_ago=1.0, work_id=None) -> tuple[str, str]:
    with manager.get_session() as s:
        work_id = work_id or make_work(s, title, f"{title} Author")
        row = Suggestions(
            user_id=user_id,
            work_id=work_id,
            status=status,
            context="chat",
            justification="A house of endless halls.",
            turn_id=uuid4(),
            turn_position=0,
            suggested_at=datetime.now(UTC) - timedelta(days=days_ago),
        )
        s.add(row)
        s.flush()
        return str(row.id), str(work_id)


def _pitch_row(manager, pitch_id) -> dict:
    with manager.get_session() as s:
        return dict(s.execute(select(Suggestions.__table__).where(Suggestions.id == pitch_id)).mappings().one())


def _entries(manager, user_id=ME) -> list[dict]:
    with manager.get_session() as s:
        return [dict(r) for r in s.execute(select(ToRead.__table__).where(ToRead.user_id == user_id)).mappings()]


def _counts(manager) -> tuple[int, int, int]:
    with manager.get_session() as s:
        return message_count(s), history_count(s), budgets.chat_turns_today(s, ME)


# --- POST /to-read {pitch_id} -------------------------------------------------------------------


def test_save_by_pitch_creates_a_chat_entry_linked_to_the_pitch(client, manager):
    pitch_id, work_id = _pitch(manager)
    before = _pitch_row(manager, pitch_id)

    resp = client.post("/api/to-read", json={"pitch_id": pitch_id})

    assert resp.status_code == 200
    body = resp.json()
    assert (body["work_id"], body["title"], body["source"], body["state"]) == (work_id, "Piranesi", "chat", "saved")
    assert body["justification"] == "A house of endless halls."
    (entry,) = _entries(manager)
    assert (str(entry["id"]), str(entry["work_id"]), entry["source"], entry["state"], str(entry["suggestion_id"])) == (
        body["id"],
        work_id,
        "chat",
        "saved",
        pitch_id,
    )
    assert _pitch_row(manager, pitch_id) == before  # saving records no verdict on the pitch


def test_save_by_pitch_twice_returns_same_entry(client, manager):
    """Review Focus 2: a double tap is one entry and two 200s."""
    pitch_id, _ = _pitch(manager)

    first = client.post("/api/to-read", json={"pitch_id": pitch_id})
    second = client.post("/api/to-read", json={"pitch_id": pitch_id})

    assert (first.status_code, second.status_code) == (200, 200)
    assert (first.json()["created"], second.json()["created"]) == (True, False)
    assert {**first.json(), "created": None} == {**second.json(), "created": None}
    assert len(_entries(manager)) == 1


def test_a_stale_save_of_a_book_saved_meanwhile_reports_it_found_the_entry(client, manager):
    """GH #309: tab B saved the pitch (entry E) after tab A loaded the reply. A's Save returns E
    and says it did not create it, so A's row offers no Undo that would remove B's save."""
    pitch_id, work_id = _pitch(manager)
    with manager.get_session() as s:
        entry, created = toread.save(s, user_id=ME, work_id=UUID(work_id), source="chat", suggestion_id=UUID(pitch_id))
        s.flush()
        entry_id = str(entry.id)  # captured while the session is open
    assert created is True
    (before,) = _entries(manager)
    pitch_before = _pitch_row(manager, pitch_id)
    counts_before = _counts(manager)

    resp = client.post("/api/to-read", json={"pitch_id": pitch_id})

    assert resp.status_code == 200
    body = resp.json()
    assert (body["id"], body["created"], body["state"], body["source"]) == (entry_id, False, "saved", "chat")
    assert _entries(manager) == [before]  # one active entry, untouched
    assert _pitch_row(manager, pitch_id) == pitch_before
    assert _counts(manager) == counts_before


def test_save_by_pitch_of_a_reader_added_book_keeps_its_source_and_gains_the_link(client, manager):
    pitch_id, work_id = _pitch(manager)
    with manager.get_session() as s:
        toread.save(s, user_id=ME, work_id=work_id, source="reader")

    resp = client.post("/api/to-read", json={"pitch_id": pitch_id})

    assert (resp.status_code, resp.json()["source"]) == (200, "reader")
    (entry,) = _entries(manager)
    assert (entry["source"], str(entry["suggestion_id"])) == ("reader", pitch_id)


def test_save_by_pitch_clears_dismissal_and_links_pitch(client, manager):
    pitch_id, _ = _pitch(manager, status="Dismissed")

    resp = client.post("/api/to-read", json={"pitch_id": pitch_id})

    assert resp.status_code == 200
    row = _pitch_row(manager, pitch_id)
    assert row["status"] == "Suggested" and row["verdict_at"] is not None
    assert str(_entries(manager)[0]["suggestion_id"]) == pitch_id


def test_save_by_an_older_pitch_clears_a_newer_dismissal_of_the_same_book(client, manager):
    """Two rows for one book: the reader saves from the older reply after dismissing the
    newer one. The save is about the book, so the latest verdict is taken back."""
    old_pitch, work_id = _pitch(manager, status="Read", days_ago=400)
    new_pitch, _ = _pitch(manager, status="Dismissed", work_id=work_id, days_ago=2)

    assert client.post("/api/to-read", json={"pitch_id": old_pitch}).status_code == 200

    assert _pitch_row(manager, new_pitch)["status"] == "Suggested"
    assert _pitch_row(manager, old_pitch)["status"] == "Read"


# --- dismiss / undismiss ------------------------------------------------------------------------


def test_dismiss_then_undismiss_round_trip(client, manager):
    pitch_id, _ = _pitch(manager)
    before = _pitch_row(manager, pitch_id)

    dismissed = client.post(f"/api/pitches/{pitch_id}/dismiss")

    # The card's choices come with it (GH #372), so the reason row needs no second call.
    choices = [{"what": "author", "name": "Piranesi Author"}, {"what": "length", "name": "Too long"}]
    assert (dismissed.status_code, dismissed.json()) == (
        200,
        {"pitch_id": pitch_id, "state": "dismissed", "reason": None, "reason_choices": choices},
    )
    row = _pitch_row(manager, pitch_id)
    assert row["status"] == "Dismissed" and row["verdict_at"] is not None
    assert {k for k in before if before[k] != row[k]} == {"status", "verdict_at"}
    again = client.post(f"/api/pitches/{pitch_id}/dismiss")  # a double tap
    assert (again.status_code, again.json()["state"]) == (200, "dismissed")
    assert _pitch_row(manager, pitch_id) == row

    undone = client.post(f"/api/pitches/{pitch_id}/undismiss")

    assert (undone.status_code, undone.json()) == (
        200,
        {"pitch_id": pitch_id, "state": "none", "reason": None, "reason_choices": []},
    )
    assert _pitch_row(manager, pitch_id)["status"] == "Suggested"
    assert _entries(manager) == []


@pytest.mark.parametrize("reading", [False, True])
def test_dismiss_on_listed_book_is_409_and_changes_nothing(client, manager, reading):
    pitch_id, work_id = _pitch(manager)
    with manager.get_session() as s:
        entry, _ = toread.save(s, user_id=ME, work_id=work_id, source="chat")
        if reading:
            toread.start(s, user_id=ME, entry_id=entry.id, fmt="ebook")
    before = (_pitch_row(manager, pitch_id), _entries(manager))

    resp = client.post(f"/api/pitches/{pitch_id}/dismiss")

    assert resp.status_code == 409
    assert resp.json() == {"detail": "That book is on your To Read list."}
    assert (_pitch_row(manager, pitch_id), _entries(manager)) == before


def test_undismiss_with_other_suggested_row_sets_cleared(client, manager):
    """Review Focus 2: never a 500 from uq_suggestions_active."""
    dismissed, work_id = _pitch(manager, status="Dismissed", days_ago=30)
    suggested, _ = _pitch(manager, work_id=work_id, days_ago=1)

    resp = client.post(f"/api/pitches/{dismissed}/undismiss")

    assert (resp.status_code, resp.json()) == (
        200,
        {"pitch_id": dismissed, "state": "none", "reason": None, "reason_choices": []},
    )
    assert _pitch_row(manager, dismissed)["status"] == "Cleared"
    assert _pitch_row(manager, suggested)["status"] == "Suggested"


def test_undismiss_reports_the_live_state(client, manager):
    """The row's state after Undo is whatever is true now: a book that got onto the list
    in between (dismissed pitch beside an active entry) comes back as saved."""
    pitch_id, work_id = _pitch(manager, status="Dismissed")
    with manager.get_session() as s:
        s.add(ToRead(user_id=ME, work_id=work_id, source="reader", state="saved"))

    resp = client.post(f"/api/pitches/{pitch_id}/undismiss")

    assert (resp.status_code, resp.json()["state"]) == (200, "saved")


def test_undismiss_of_a_pitch_that_is_not_dismissed_changes_nothing(client, manager):
    pitch_id, _ = _pitch(manager)
    before = _pitch_row(manager, pitch_id)
    resp = client.post(f"/api/pitches/{pitch_id}/undismiss")
    assert (resp.status_code, resp.json()["state"]) == (200, "none")
    assert _pitch_row(manager, pitch_id) == before


# --- scoping and cost ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", ["save", "dismiss", "undismiss"])
@pytest.mark.parametrize("whose", ["another_reader", "nobody"])
def test_foreign_pitch_is_404(client, manager, route, whose):
    if whose == "another_reader":
        with manager.get_session() as s:
            other = make_user(s)
        pitch_id, _ = _pitch(manager, user_id=other, status="Dismissed" if route == "undismiss" else "Suggested")
        before = _pitch_row(manager, pitch_id)
    else:
        pitch_id, before = str(uuid4()), None

    if route == "save":
        resp = client.post("/api/to-read", json={"pitch_id": pitch_id})
    else:
        resp = client.post(f"/api/pitches/{pitch_id}/{route}")

    assert resp.status_code == 404
    assert isinstance(resp.json()["detail"], str)
    assert _entries(manager) == []
    if before is not None:
        assert _pitch_row(manager, pitch_id) == before
        assert _entries(manager, before["user_id"]) == []


@pytest.mark.parametrize("pitch_id", ["not-a-uuid", "123"])
@pytest.mark.parametrize("action", ["dismiss", "undismiss"])
def test_a_malformed_pitch_id_is_422(client, pitch_id, action):
    assert client.post(f"/api/pitches/{pitch_id}/{action}").status_code == 422


def test_pitch_routes_add_no_message_and_no_history(client, manager):
    """Review Focus 5: Save, Not for me and both Undos leave `messages`, `reading_history`
    and today's chat-turn count exactly as they were."""
    save_pitch, _ = _pitch(manager, title="Saved One")
    dismiss_pitch, _ = _pitch(manager, title="Dismissed One")
    before = _counts(manager)
    assert before[0] == 1 and before[2] == 1  # the fixture's message: a real baseline

    saved = client.post("/api/to-read", json={"pitch_id": save_pitch})
    assert client.post(f"/api/to-read/{saved.json()['id']}/remove").status_code == 200  # the row's Undo
    assert client.post(f"/api/pitches/{dismiss_pitch}/dismiss").status_code == 200
    assert client.post(f"/api/pitches/{dismiss_pitch}/undismiss").status_code == 200
    assert client.post(f"/api/pitches/{save_pitch}/dismiss").status_code == 200

    assert _counts(manager) == before


def test_undo_of_a_save_returns_the_row_to_undecided(client, manager):
    """Save then Undo (PR 1's remove): the pitch is untouched, the row reads `none` again,
    and the book may then be dismissed."""
    pitch_id, _ = _pitch(manager)
    before = _pitch_row(manager, pitch_id)
    entry_id = client.post("/api/to-read", json={"pitch_id": pitch_id}).json()["id"]

    assert client.post(f"/api/to-read/{entry_id}/remove").status_code == 200

    assert _pitch_row(manager, pitch_id) == before
    assert client.post(f"/api/pitches/{pitch_id}/dismiss").json()["state"] == "dismissed"
