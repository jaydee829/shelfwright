"""To Read API against real Postgres (GH #160/#129): every route as the frontend calls it,
asserting the response AND what is in to_read, suggestions, reading_history and messages
afterwards."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agentic_librarian.api import auth
from agentic_librarian.api import main as api_main
from agentic_librarian.api import to_read as api
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID
from agentic_librarian.db.models import Conversation, Message, ReadingHistory, Suggestions, ToRead
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.toread import service
from test.integration.toread_helpers import (
    count,
    history_count,
    make_read,
    make_suggestion,
    make_user,
    make_work,
    message_count,
    snapshot,
    suggestion_status,
)

pytestmark = pytest.mark.db_integration

ME = DEFAULT_USER_ID
_OLD = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def manager(db_url, monkeypatch):
    m = DatabaseManager(db_url)
    monkeypatch.setattr(api, "db_manager", m)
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
def _a_message_already_exists(manager):
    """One pre-existing chat message, so "no route adds a message" is a real count check
    rather than 0 == 0 on an empty table."""
    with manager.get_session() as s:
        conversation = Conversation(user_id=ME)
        s.add(conversation)
        s.flush()
        s.add(Message(conversation_id=conversation.id, role="user", content="hello"))


def _work(manager, title="Piranesi", author="Susanna Clarke", **kwargs):
    with manager.get_session() as s:
        return make_work(s, title, author, **kwargs)


def _saved(manager, work_id, *, user_id=ME, source="reader", suggestion_id=None, start_fmt=False, created_at=_OLD):
    with manager.get_session() as s:
        entry, _ = service.save(s, user_id=user_id, work_id=work_id, source=source, suggestion_id=suggestion_id)
        if start_fmt is not False:
            service.start(s, user_id=user_id, entry_id=entry.id, fmt=start_fmt)
        s.flush()
        s.execute(ToRead.__table__.update().where(ToRead.id == entry.id).values(created_at=created_at, updated_at=_OLD))
        return str(entry.id)


def _row(manager, entry_id) -> dict:
    with manager.get_session() as s:
        return snapshot(s, entry_id)


def _counts(manager) -> dict:
    with manager.get_session() as s:
        return {
            "to_read": count(s, ToRead),
            "history": history_count(s),
            "messages": message_count(s),
            "suggestions": count(s, Suggestions),
        }


# --- GET ----------------------------------------------------------------------------------------


def test_get_splits_reading_and_saved_and_serializes_every_field(client, manager):
    pitched = _work(
        manager,
        "Pitched",
        "A. Author",
        genres=["Fantasy", "Mystery"],
        tropes=[("labyrinth", 0.9, "core"), ("fantasy", 1.0, None), ("solitude", 0.8, "also")],
    )
    in_hand = _work(manager, "In Hand", "B. Author")
    imported = _work(manager, "Imported", "C. Author")
    with manager.get_session() as s:
        sid = make_suggestion(s, pitched, justification="A house of endless halls.")
        make_read(s, pitched, date(2019, 5, 1), rating=4)
        make_read(s, pitched, date(2017, 1, 1), rating=2)
    pitched_id = _saved(manager, pitched, source="chat", suggestion_id=sid, created_at=_OLD + timedelta(days=2))
    imported_id = _saved(manager, imported, source="import", created_at=_OLD + timedelta(days=1))
    in_hand_id = _saved(manager, in_hand, start_fmt="audiobook")
    done = _work(manager, "Done", "D. Author")
    gone = _work(manager, "Gone", "E. Author")
    _saved(manager, done)
    gone_id = _saved(manager, gone)
    with manager.get_session() as s:
        service.mark_finished(s, user_id=ME, work_id=done)
        service.remove(s, user_id=ME, entry_id=gone_id)
    before = _counts(manager)

    resp = client.get("/api/to-read")

    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"reading", "saved"}
    assert [e["id"] for e in body["reading"]] == [in_hand_id]
    assert [e["id"] for e in body["saved"]] == [pitched_id, imported_id]  # newest first
    reading = body["reading"][0]
    assert (reading["state"], reading["format"], reading["source"]) == ("reading", "audiobook", "reader")
    assert reading["started_at"] is not None
    card = body["saved"][0]
    assert card == {
        "id": pitched_id,
        "work_id": str(pitched),
        "title": "Pitched",
        "series": [],
        "authors": ["A. Author"],
        "genres": ["Fantasy", "Mystery"],
        "source": "chat",
        "state": "saved",
        "format": None,
        "started_at": None,
        "created_at": card["created_at"],
        "justification": "A house of endless halls.",
        "because_tropes": None,
        "because_title": None,
        "because_kind": None,
        "tropes": ["labyrinth", "solitude", "fantasy"],
        "read_status": "reread",
        "last_read": "2019-05-01",
        "rating": 4,
    }
    assert datetime.fromisoformat(card["created_at"]) == _OLD + timedelta(days=2)
    unread = body["saved"][1]
    assert (unread["source"], unread["justification"], unread["tropes"]) == ("import", None, [])
    assert (unread["read_status"], unread["last_read"], unread["rating"]) == ("new", None, None)
    assert _counts(manager) == before  # a read-only route


def test_get_is_empty_for_a_new_reader(client):
    assert client.get("/api/to-read").json() == {"reading": [], "saved": []}


def test_get_never_shows_another_readers_entries_or_reads(client, manager):
    work_id = _work(manager)
    with manager.get_session() as s:
        other = make_user(s)
        make_read(s, work_id, date(2020, 1, 1), user_id=other, rating=5)
    _saved(manager, work_id, user_id=other)
    assert client.get("/api/to-read").json() == {"reading": [], "saved": []}

    mine = _saved(manager, work_id)
    (card,) = client.get("/api/to-read").json()["saved"]
    assert card["id"] == mine
    assert (card["read_status"], card["last_read"], card["rating"]) == ("new", None, None)


# --- GET: "why this rec" (GH #68) ----------------------------------------------------------------

_SEVEN = [
    ("labyrinth", 0.95, "j"),
    ("solitude", 0.9, "j"),
    ("memory loss", 0.8, "j"),
    ("unreliable narrator", 0.7, "j"),
    ("found manuscript", 0.6, "j"),
    ("academia", 0.5, "j"),
    ("fantasy", 1.0, None),
]
_TOP_FIVE = ["labyrinth", "solitude", "memory loss", "unreliable narrator", "found manuscript"]


def _pitched(manager, work_id, *, because_tropes=None, because_title=None, user_id=ME):
    with manager.get_session() as s:
        row = Suggestions(
            work_id=work_id,
            user_id=user_id,
            status="Suggested",
            context="chat",
            justification="A house of endless halls.",
            because_tropes=because_tropes,
            because_title=because_title,
        )
        s.add(row)
        s.flush()
        return row.id


def _read_book(manager, title, *, rating=None, user_id=ME, completed=date(2023, 3, 1)):
    with manager.get_session() as s:
        work_id = make_work(s, title)
        make_read(s, work_id, completed, user_id=user_id, rating=rating)
        return work_id


def _why(card) -> tuple:
    return card["because_tropes"], card["because_title"], card["because_kind"]


def test_entry_returns_because_fields_from_linked_pitch(client, manager):
    work_id = _work(manager, tropes=_SEVEN)
    _read_book(manager, "Jonathan Strange & Mr Norrell", rating=5)
    sid = _pitched(
        manager, work_id, because_tropes=["solitude", "academia"], because_title="Jonathan Strange & Mr Norrell"
    )
    entry_id = _saved(manager, work_id, source="chat", suggestion_id=sid)
    before = _counts(manager)

    (card,) = client.get("/api/to-read").json()["saved"]

    assert card["id"] == entry_id
    assert _why(card) == (["solitude", "academia"], "Jonathan Strange & Mr Norrell", "loved")
    # Review Focus 4: 'academia' ranks sixth, and still shows, among the first chips
    assert card["tropes"] == ["solitude", "academia", "labyrinth", "memory loss", "unreliable narrator"]
    assert card["justification"] == "A house of endless halls."
    assert _counts(manager) == before  # a read-only route


@pytest.mark.parametrize(
    ("rating", "expected"),
    [
        (5, ("Echoed Book", "loved")),
        (4, ("Echoed Book", "loved")),
        (3, ("Echoed Book", "read")),
        (None, ("Echoed Book", "read")),
        (2, (None, None)),
        (1, (None, None)),
    ],
)
def test_because_line_follows_the_readers_current_rating(client, manager, rating, expected):
    """Owner decision 2026-12-10, on the route the card reads and on the single-entry
    payload every transition returns."""
    work_id = _work(manager, tropes=_SEVEN)
    _read_book(manager, "Echoed Book", rating=rating)
    sid = _pitched(manager, work_id, because_title="Echoed Book")
    entry_id = _saved(manager, work_id, source="chat", suggestion_id=sid)

    (card,) = client.get("/api/to-read").json()["saved"]
    started = client.post(f"/api/to-read/{entry_id}/start", json={"format": "ebook"}).json()

    assert (card["because_title"], card["because_kind"]) == expected
    assert (started["because_title"], started["because_kind"]) == expected


def test_because_line_changes_when_the_reader_rates_the_book_later(client, manager):
    """The kind is computed at read time: nothing stored says "loved"."""
    work_id = _work(manager, tropes=_SEVEN)
    echoed = _read_book(manager, "Echoed Book", rating=None, completed=date(2020, 1, 1))
    sid = _pitched(manager, work_id, because_title="Echoed Book")
    _saved(manager, work_id, source="chat", suggestion_id=sid)

    def line():
        (card,) = client.get("/api/to-read").json()["saved"]
        return card["because_title"], card["because_kind"]

    assert line() == ("Echoed Book", "read")
    with manager.get_session() as s:
        make_read(s, echoed, date(2024, 1, 1), rating=5)
    assert line() == ("Echoed Book", "loved")
    with manager.get_session() as s:
        make_read(s, echoed, date(2025, 1, 1), rating=1)
    assert line() == (None, None)
    with manager.get_session() as s:
        assert s.execute(select(Suggestions.because_title).where(Suggestions.id == sid)).scalar_one() == "Echoed Book"


def test_because_line_never_uses_another_readers_history(client, manager):
    work_id = _work(manager, tropes=_SEVEN)
    with manager.get_session() as s:
        other = make_user(s)
    _read_book(manager, "Only They Read It", rating=5, user_id=other)
    sid = _pitched(manager, work_id, because_title="Only They Read It")
    _saved(manager, work_id, source="chat", suggestion_id=sid)

    (card,) = client.get("/api/to-read").json()["saved"]

    assert (card["because_title"], card["because_kind"]) == (None, None)


@pytest.mark.parametrize(
    ("in_history", "stored_reason"),
    [("Fourth Wing (The Empyrean, #1)", "Fourth Wing"), ("Fourth Wing", "Fourth Wing (The Empyrean, #1)")],
)
def test_because_line_shows_when_the_history_title_differs_by_its_series_label(
    client, manager, in_history, stored_reason
):
    """GH #285: the reason is stored as a title and matched by title. A works-merge that gave
    the surviving work the labelled title (or an import that stored it) blanked the line. The
    card names the book as the catalog holds it now; the stored reason is not rewritten."""
    work_id = _work(manager, tropes=_SEVEN)
    _read_book(manager, in_history, rating=5)
    sid = _pitched(manager, work_id, because_title=stored_reason)
    _saved(manager, work_id, source="chat", suggestion_id=sid)

    (card,) = client.get("/api/to-read").json()["saved"]

    assert (card["because_title"], card["because_kind"]) == (in_history, "loved")
    with manager.get_session() as s:
        assert s.execute(select(Suggestions.because_title).where(Suggestions.id == sid)).scalar_one() == stored_reason


def test_because_line_stays_blank_for_a_book_whose_title_only_begins_alike(client, manager):
    work_id = _work(manager, tropes=_SEVEN)
    _read_book(manager, "Mistborn: Secret History", rating=5)
    sid = _pitched(manager, work_id, because_title="Mistborn")
    _saved(manager, work_id, source="chat", suggestion_id=sid)

    (card,) = client.get("/api/to-read").json()["saved"]

    assert (card["because_title"], card["because_kind"]) == (None, None)


def test_because_line_never_uses_another_readers_labelled_copy(client, manager):
    work_id = _work(manager, tropes=_SEVEN)
    with manager.get_session() as s:
        other = make_user(s)
    _read_book(manager, "Fourth Wing (The Empyrean, #1)", rating=5, user_id=other)
    sid = _pitched(manager, work_id, because_title="Fourth Wing")
    _saved(manager, work_id, source="chat", suggestion_id=sid)

    (card,) = client.get("/api/to-read").json()["saved"]

    assert (card["because_title"], card["because_kind"]) == (None, None)


@pytest.mark.parametrize("source", ["reader", "import", "chat"])
def test_entry_because_fields_null_without_pitch(client, manager, source):
    """Review Focus 3: reader-added, imported, and pitched-before-this-release entries
    carry nulls and the same five tropes as before."""
    work_id = _work(manager, tropes=_SEVEN)
    sid = _pitched(manager, work_id) if source == "chat" else None
    _saved(manager, work_id, source=source, suggestion_id=sid)

    (card,) = client.get("/api/to-read").json()["saved"]

    assert _why(card) == (None, None, None)
    assert card["tropes"] == _TOP_FIVE


def test_because_trope_no_longer_on_work_is_dropped(client, manager):
    work_id = _work(manager, tropes=_SEVEN)
    sid = _pitched(manager, work_id, because_tropes=["Clockwork", "Labyrinth"])
    _saved(manager, work_id, source="chat", suggestion_id=sid)

    (card,) = client.get("/api/to-read").json()["saved"]

    assert card["because_tropes"] == ["labyrinth"]  # matched ignoring case, spelled as the catalog does
    assert card["tropes"] == _TOP_FIVE


def test_reader_added_entry_later_linked_to_pitch_gets_because_fields(client, manager):
    """The reader added the book themselves, then saved it from a chat row: the entry
    keeps its first origin and gains the pitch's reasons."""
    work_id = _work(manager, tropes=_SEVEN)
    _read_book(manager, "Echoed Book", rating=4)
    entry_id = _saved(manager, work_id, source="reader")
    sid = _pitched(manager, work_id, because_tropes=["academia"], because_title="Echoed Book")

    saved = client.post("/api/to-read", json={"pitch_id": str(sid)})
    (card,) = client.get("/api/to-read").json()["saved"]

    assert saved.status_code == 200 and saved.json()["id"] == entry_id == card["id"]
    assert card["source"] == "reader"
    assert _why(card) == (["academia"], "Echoed Book", "loved")
    assert _why(saved.json()) == _why(card)
    assert card["tropes"][0] == "academia"


def test_the_list_costs_one_extra_query_for_any_number_of_because_lines(client, manager):
    """history_titles is one query for the whole list, and none when no entry has a line."""
    from sqlalchemy import event

    for n in range(3):
        work_id = _work(manager, f"Book {n}", f"Author {n}", tropes=_SEVEN)
        _saved(manager, work_id, source="reader")
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    event.listen(manager.engine, "before_cursor_execute", record)
    try:
        client.get("/api/to-read")
        without = len(statements)
        statements.clear()
        for n in range(3):
            _read_book(manager, f"Echoed {n}", rating=5)
        with manager.get_session() as s:
            for n, entry in enumerate(s.execute(select(ToRead).order_by(ToRead.created_at)).scalars()):
                entry.suggestion_id = _pitched(manager, entry.work_id, because_title=f"Echoed {n}")
        statements.clear()
        body = client.get("/api/to-read").json()
        with_lines = len(statements)
    finally:
        event.remove(manager.engine, "before_cursor_execute", record)

    assert sorted(c["because_title"] for c in body["saved"]) == ["Echoed 0", "Echoed 1", "Echoed 2"]
    assert with_lines == without + 1


# --- POST /to-read ------------------------------------------------------------------------------


def test_add_by_work_id_saves_a_reader_entry(client, manager):
    work_id = _work(manager)
    before = _counts(manager)

    resp = client.post("/api/to-read", json={"work_id": str(work_id)})

    assert resp.status_code == 200
    body = resp.json()
    assert (body["work_id"], body["title"], body["source"], body["state"]) == (
        str(work_id),
        "Piranesi",
        "reader",
        "saved",
    )
    assert body["created"] is True
    row = _row(manager, body["id"])
    assert (row["user_id"], row["work_id"], row["source"], row["state"]) == (ME, work_id, "reader", "saved")
    assert (row["format"], row["started_at"], row["resolved_at"], row["suggestion_id"]) == (None, None, None, None)
    assert _counts(manager) == {**before, "to_read": before["to_read"] + 1}


def test_add_twice_returns_the_same_entry_with_200(client, manager):
    """Review Focus 1, through the route: a double tap is two 200s and one row."""
    work_id = _work(manager)

    first = client.post("/api/to-read", json={"work_id": str(work_id)})
    second = client.post("/api/to-read", json={"work_id": str(work_id)})

    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json()["id"] == second.json()["id"]
    assert (first.json()["created"], second.json()["created"]) == (True, False)
    assert _counts(manager)["to_read"] == 1


def test_add_a_book_already_in_reading_returns_it_untouched(client, manager):
    work_id = _work(manager)
    entry_id = _saved(manager, work_id, source="chat", start_fmt="ebook")
    before = _row(manager, entry_id)

    resp = client.post("/api/to-read", json={"work_id": str(work_id)})

    assert (resp.status_code, resp.json()["id"], resp.json()["state"]) == (200, entry_id, "reading")
    assert resp.json()["created"] is False
    assert _row(manager, entry_id) == before


def test_add_an_unknown_work_id_is_404_and_saves_nothing(client, manager):
    before = _counts(manager)

    resp = client.post("/api/to-read", json={"work_id": str(uuid4())})

    assert resp.status_code == 404
    assert _counts(manager) == before


def test_add_by_title_and_author_resolves_through_the_fast_pass(client, manager, monkeypatch):
    work_id = _work(manager, "The Goblin Emperor", "Katherine Addison")
    calls, enqueued = [], []
    monkeypatch.setattr(two_phase, "_run_scouts", lambda *a, **k: pytest.fail("scouts ran for a catalog hit"))
    real = two_phase.enrich_fast
    monkeypatch.setattr(two_phase, "enrich_fast", lambda *a: (calls.append(a), real(*a))[1])
    monkeypatch.setattr(api, "enqueue_enrichment", lambda *a, **k: enqueued.append(a))
    before = _counts(manager)

    resp = client.post("/api/to-read", json={"title": "  the goblin emperor ", "author": "Katherine Addison"})

    assert resp.status_code == 200
    body = resp.json()
    assert (body["work_id"], body["source"], body["state"]) == (str(work_id), "reader", "saved")
    assert calls == [("the goblin emperor", "Katherine Addison", "ebook")]
    assert enqueued == []  # the work already existed: no deep pass to queue
    assert _counts(manager) == {**before, "to_read": before["to_read"] + 1}  # and no history


def test_add_a_newly_created_work_queues_the_deep_pass_for_the_reader(client, manager, monkeypatch):
    work_id = _work(manager, "Brand New", "New Author")
    enqueued = []
    monkeypatch.setattr(two_phase, "enrich_fast", lambda title, author, fmt: (work_id, True))
    monkeypatch.setattr(api, "enqueue_enrichment", lambda wid, user_id=None: enqueued.append((wid, user_id)))

    resp = client.post("/api/to-read", json={"title": "Brand New", "author": "New Author"})

    assert resp.status_code == 200
    assert enqueued == [(str(work_id), str(ME))]


def test_add_survives_a_failed_enqueue(client, manager, monkeypatch):
    work_id = _work(manager, "Brand New", "New Author")
    monkeypatch.setattr(two_phase, "enrich_fast", lambda title, author, fmt: (work_id, True))

    def _boom(*args, **kwargs):
        raise RuntimeError("cloud tasks is down")

    monkeypatch.setattr(api, "enqueue_enrichment", _boom)

    resp = client.post("/api/to-read", json={"title": "Brand New", "author": "New Author"})

    assert resp.status_code == 200
    assert _counts(manager)["to_read"] == 1


def test_add_an_unresolvable_title_is_422_and_saves_nothing(client, manager, monkeypatch):
    """Review Focus 3."""
    monkeypatch.setattr(two_phase, "enrich_fast", lambda title, author, fmt: None)
    before = _counts(manager)

    resp = client.post("/api/to-read", json={"title": "No Such Book", "author": "Nobody"})

    assert resp.status_code == 422
    assert resp.json() == {"detail": "We couldn't find that book. Check the title and author."}
    assert _counts(manager) == before


# --- start / put-back / remove / restore ----------------------------------------------------------


def test_start_put_back_remove_restore_round_trip(client, manager):
    work_id = _work(manager)
    with manager.get_session() as s:
        sid = make_suggestion(s, work_id)
    entry_id = _saved(manager, work_id, source="chat", suggestion_id=sid)
    base = _counts(manager)

    started = client.post(f"/api/to-read/{entry_id}/start", json={"format": "audiobook"})
    assert started.status_code == 200
    assert (started.json()["id"], started.json()["state"], started.json()["format"]) == (
        entry_id,
        "reading",
        "audiobook",
    )
    assert started.json()["started_at"] is not None
    row = _row(manager, entry_id)
    assert (row["state"], row["format"]) == ("reading", "audiobook")
    assert row["started_at"] is not None

    put_back = client.post(f"/api/to-read/{entry_id}/put-back")
    assert (put_back.status_code, put_back.json()["state"], put_back.json()["started_at"]) == (200, "saved", None)
    row = _row(manager, entry_id)
    assert (row["state"], row["started_at"], row["format"]) == ("saved", None, "audiobook")

    removed = client.post(f"/api/to-read/{entry_id}/remove")
    assert (removed.status_code, removed.json()["state"]) == (200, "removed")
    row = _row(manager, entry_id)
    assert row["state"] == "removed"
    assert row["resolved_at"] is not None
    with manager.get_session() as s:
        assert suggestion_status(s, sid) == "Suggested"  # Remove is neutral: the pitch is untouched
    assert client.get("/api/to-read").json() == {"reading": [], "saved": []}

    restored = client.post(f"/api/to-read/{entry_id}/restore")
    assert (restored.status_code, restored.json()["state"]) == (200, "saved")
    row = _row(manager, entry_id)
    assert (row["state"], row["resolved_at"]) == ("saved", None)
    with manager.get_session() as s:
        assert suggestion_status(s, sid) == "Suggested"
    assert [e["id"] for e in client.get("/api/to-read").json()["saved"]] == [entry_id]

    # None of the four wrote history, a message, or another row.
    assert _counts(manager) == base


def test_restore_returns_a_started_book_to_reading(client, manager):
    entry_id = _saved(manager, _work(manager), start_fmt="paperback")
    client.post(f"/api/to-read/{entry_id}/remove")

    restored = client.post(f"/api/to-read/{entry_id}/restore")

    assert (restored.json()["state"], restored.json()["format"]) == ("reading", "paperback")
    assert [e["id"] for e in client.get("/api/to-read").json()["reading"]] == [entry_id]


@pytest.mark.parametrize(
    ("state", "route", "body"),
    [
        ("reading", "start", {"format": "ebook"}),
        ("finished", "start", {"format": "ebook"}),
        ("saved", "put-back", None),
        ("removed", "remove", None),
        ("saved", "restore", None),
        ("finished", "finish", {"year": 2020, "format": "ebook"}),
        ("removed", "finish", {"year": 2020, "format": "ebook"}),
    ],
)
def test_illegal_transition_is_409_and_changes_nothing(client, manager, state, route, body):
    """Review Focus 5, through the routes."""
    work_id = _work(manager)
    entry_id = _saved(manager, work_id)
    with manager.get_session() as s:
        if state == "reading":
            service.start(s, user_id=ME, entry_id=entry_id, fmt="ebook")
        elif state == "finished":
            service.mark_finished(s, user_id=ME, work_id=work_id)
        elif state == "removed":
            service.remove(s, user_id=ME, entry_id=entry_id)
    before, counts = _row(manager, entry_id), _counts(manager)

    resp = client.post(f"/api/to-read/{entry_id}/{route}", json=body)

    assert resp.status_code == 409
    assert isinstance(resp.json()["detail"], str)
    assert _row(manager, entry_id) == before
    assert _counts(manager) == counts


def test_restore_is_409_when_the_book_was_saved_again(client, manager):
    work_id = _work(manager)
    old_id = _saved(manager, work_id)
    client.post(f"/api/to-read/{old_id}/remove")
    newer = client.post("/api/to-read", json={"work_id": str(work_id)}).json()["id"]
    before = _row(manager, old_id)

    resp = client.post(f"/api/to-read/{old_id}/restore")

    assert resp.status_code == 409
    assert _row(manager, old_id) == before
    assert [e["id"] for e in client.get("/api/to-read").json()["saved"]] == [newer]


@pytest.mark.parametrize(
    ("route", "body"),
    [
        ("start", {"format": "ebook"}),
        ("put-back", None),
        ("remove", None),
        ("restore", None),
        ("finish", {"year": 2020, "format": "ebook"}),
    ],
)
@pytest.mark.parametrize("their_state", ["saved", "reading", "removed"])
def test_another_readers_entry_is_404_on_every_route(client, manager, route, body, their_state):
    work_id = _work(manager)
    with manager.get_session() as s:
        other = make_user(s)
    theirs = _saved(manager, work_id, user_id=other, start_fmt="ebook" if their_state == "reading" else False)
    if their_state == "removed":
        with manager.get_session() as s:
            service.remove(s, user_id=other, entry_id=theirs)
    before, counts = _row(manager, theirs), _counts(manager)

    resp = client.post(f"/api/to-read/{theirs}/{route}", json=body)

    assert resp.status_code == 404
    assert _row(manager, theirs) == before
    assert _counts(manager) == counts


def test_a_malformed_entry_id_is_422(client):
    assert client.post("/api/to-read/not-a-uuid/remove").status_code == 422


# --- finish -------------------------------------------------------------------------------------


def _history(manager) -> list[tuple]:
    with manager.get_session() as s:
        rows = s.query(ReadingHistory).filter_by(user_id=ME).order_by(ReadingHistory.date_completed).all()
        return [(str(r.id), r.date_completed, r.user_rating, r.edition.format, r.edition.work_id) for r in rows]


def test_finished_uses_the_format_chosen_at_start(client, manager):
    work_id = _work(manager)
    with manager.get_session() as s:
        sid = make_suggestion(s, work_id)
    entry_id = _saved(manager, work_id, source="chat", suggestion_id=sid, start_fmt="audiobook")
    messages = _counts(manager)["messages"]

    resp = client.post(f"/api/to-read/{entry_id}/finish", json={"date_completed": "2026-12-01", "rating": 5})

    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"entry", "history_id", "read_number", "already_logged"}
    assert (body["read_number"], body["already_logged"]) == (1, False)
    assert (body["entry"]["id"], body["entry"]["state"]) == (entry_id, "finished")
    assert (body["entry"]["read_status"], body["entry"]["last_read"], body["entry"]["rating"]) == (
        "reread",
        "2026-12-01",
        5,
    )
    assert _history(manager) == [(body["history_id"], date(2026, 12, 1), 5, "audiobook", work_id)]
    row = _row(manager, entry_id)
    assert row["state"] == "finished"
    assert row["resolved_at"] is not None
    with manager.get_session() as s:
        assert suggestion_status(s, sid) == "Read"
    assert client.get("/api/to-read").json() == {"reading": [], "saved": []}
    assert _counts(manager)["messages"] == messages


def test_i_read_this_with_a_year_alone_is_stored_as_january_first(client, manager):
    work_id = _work(manager)
    entry_id = _saved(manager, work_id)

    resp = client.post(f"/api/to-read/{entry_id}/finish", json={"year": 2019, "format": "paperback"})

    assert resp.status_code == 200
    assert _history(manager) == [(resp.json()["history_id"], date(2019, 1, 1), None, "paperback", work_id)]
    assert _row(manager, entry_id)["state"] == "finished"


def test_exact_date_wins_over_year(client, manager):
    work_id = _work(manager)
    entry_id = _saved(manager, work_id)

    resp = client.post(
        f"/api/to-read/{entry_id}/finish",
        json={"year": 2019, "date_completed": "2021-03-04", "format": "ebook"},
    )

    assert resp.status_code == 200
    assert [h[1] for h in _history(manager)] == [date(2021, 3, 4)]


def test_finish_already_logged_resolves_the_entry_without_a_second_history_row(client, manager):
    """Review Focus 2, through the route."""
    work_id = _work(manager)
    with manager.get_session() as s:
        existing = make_read(s, work_id, date(2026, 12, 1), fmt="ebook", rating=3)
    entry_id = _saved(manager, work_id, start_fmt="ebook")

    resp = client.post(f"/api/to-read/{entry_id}/finish", json={"date_completed": "2026-12-01", "rating": 5})

    assert resp.status_code == 200
    body = resp.json()
    assert (body["already_logged"], body["read_number"], body["history_id"]) == (True, 1, str(existing))
    assert body["entry"]["state"] == "finished"
    assert _history(manager) == [(str(existing), date(2026, 12, 1), 3, "ebook", work_id)]  # untouched
    assert _row(manager, entry_id)["state"] == "finished"


def test_finish_a_reread_counts_the_read_number(client, manager):
    work_id = _work(manager)
    with manager.get_session() as s:
        make_read(s, work_id, date(2018, 6, 1))
    entry_id = _saved(manager, work_id, start_fmt="ebook")

    body = client.post(f"/api/to-read/{entry_id}/finish", json={"date_completed": "2026-12-01"}).json()

    assert (body["read_number"], body["already_logged"]) == (2, False)
    assert len(_history(manager)) == 2


@pytest.mark.parametrize("start_fmt", [None, False], ids=["imported-reading-no-format", "saved-no-format"])
def test_finish_requires_a_format_when_the_entry_has_none(client, manager, start_fmt):
    work_id = _work(manager)
    entry_id = _saved(manager, work_id, source="import", start_fmt=start_fmt)
    before, counts = _row(manager, entry_id), _counts(manager)

    refused = client.post(f"/api/to-read/{entry_id}/finish", json={"date_completed": "2026-12-01"})

    assert refused.status_code == 422
    assert "Choose a format" in refused.json()["detail"]
    assert _row(manager, entry_id) == before
    assert _counts(manager) == counts

    accepted = client.post(
        f"/api/to-read/{entry_id}/finish", json={"date_completed": "2026-12-01", "format": "hardcover"}
    )
    assert accepted.status_code == 200
    assert [(h[1], h[3]) for h in _history(manager)] == [(date(2026, 12, 1), "hardcover")]


@pytest.mark.parametrize(
    "body",
    [
        {"format": "ebook"},
        {"year": 1899, "format": "ebook"},
        {"year": 2999, "format": "ebook"},
        {"date_completed": "2999-01-01", "format": "ebook"},
        {"date_completed": "not-a-date", "format": "ebook"},
        {"year": 2020, "format": "Unknown"},
        {"year": 2020, "format": "ebook", "rating": 6},
    ],
)
def test_finish_bad_input_is_a_readable_422_and_writes_nothing(client, manager, body):
    """Review Focus 4, through the route."""
    entry_id = _saved(manager, _work(manager))
    before, counts = _row(manager, entry_id), _counts(manager)

    resp = client.post(f"/api/to-read/{entry_id}/finish", json=body)

    assert resp.status_code == 422
    assert isinstance(resp.json()["detail"], str)
    assert _row(manager, entry_id) == before
    assert _counts(manager) == counts


def test_finish_never_writes_unknown_as_a_format(client, manager):
    entry_id = _saved(manager, _work(manager), source="import", start_fmt=None)

    client.post(f"/api/to-read/{entry_id}/finish", json={"year": 2020, "format": "audiobook"})

    with manager.get_session() as s:
        formats = s.execute(select(ToRead.format)).scalars().all()
    assert "Unknown" not in [h[3] for h in _history(manager)]
    assert "Unknown" not in formats


def _listed_book(manager, title, *, state="saved", user_id=ME):
    with manager.get_session() as s:
        work_id = make_work(s, title)
        s.add(ToRead(user_id=user_id, work_id=work_id, source="reader", state=state))
        return work_id


def test_because_line_says_saved_for_a_book_on_the_list(client, manager):
    work_id = _work(manager, tropes=_SEVEN)
    _listed_book(manager, "Saved Echo")
    sid = _pitched(manager, work_id, because_title="Saved Echo")
    entry_id = _saved(manager, work_id, source="chat", suggestion_id=sid)

    (card,) = [c for c in client.get("/api/to-read").json()["saved"] if c["id"] == entry_id]
    started = client.post(f"/api/to-read/{entry_id}/start", json={"format": "ebook"}).json()

    assert (card["because_title"], card["because_kind"]) == ("Saved Echo", "saved")
    assert (started["because_title"], started["because_kind"]) == ("Saved Echo", "saved")


def test_a_saved_reason_follows_the_list_and_the_history_at_read_time(client, manager):
    work_id = _work(manager, tropes=_SEVEN)
    echo = _listed_book(manager, "Saved Echo")
    sid = _pitched(manager, work_id, because_title="Saved Echo")
    entry_id = _saved(manager, work_id, source="chat", suggestion_id=sid)

    def line():
        (card,) = [c for c in client.get("/api/to-read").json()["saved"] if c["id"] == entry_id]
        return card["because_title"], card["because_kind"]

    assert line() == ("Saved Echo", "saved")
    with manager.get_session() as s:
        s.execute(ToRead.__table__.update().where(ToRead.work_id == echo).values(state="removed"))
    assert line() == (None, None)  # removed and never read
    with manager.get_session() as s:
        make_read(s, echo, date(2025, 2, 1), rating=5)
    assert line() == ("Saved Echo", "loved")  # read since: history decides
    with manager.get_session() as s:
        make_read(s, echo, date(2025, 3, 1), rating=1)
    assert line() == (None, None)
    with manager.get_session() as s:
        assert s.execute(select(Suggestions.because_title).where(Suggestions.id == sid)).scalar_one() == "Saved Echo"


def test_another_readers_saved_book_is_no_reason(client, manager):
    work_id = _work(manager, tropes=_SEVEN)
    with manager.get_session() as s:
        other = make_user(s)
    _listed_book(manager, "Their Saved Book", user_id=other)
    sid = _pitched(manager, work_id, because_title="Their Saved Book")
    entry_id = _saved(manager, work_id, source="chat", suggestion_id=sid)

    (card,) = [c for c in client.get("/api/to-read").json()["saved"] if c["id"] == entry_id]
    assert (card["because_title"], card["because_kind"]) == (None, None)
