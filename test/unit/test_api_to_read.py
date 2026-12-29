"""To Read API without a database: auth on every route, the pure request validation
(Review Focus 3 and 4), the error mapping, and the payload shape. Routes executing against
Postgres are in test/integration/test_api_to_read_db.py (db_integration)."""

from __future__ import annotations

import contextlib
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from agentic_librarian.api import auth
from agentic_librarian.api import main as api_main
from agentic_librarian.api import to_read as api
from agentic_librarian.pitches import service as pitches
from agentic_librarian.toread import service

TODAY = date(2026, 12, 10)
USER_ID = uuid4()


# --- auth -------------------------------------------------------------------------------------

_ENTRY = "00000000-0000-0000-0000-000000000001"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/to-read"),
        ("post", "/api/to-read"),
        ("post", f"/api/to-read/{_ENTRY}/start"),
        ("post", f"/api/to-read/{_ENTRY}/put-back"),
        ("post", f"/api/to-read/{_ENTRY}/remove"),
        ("post", f"/api/to-read/{_ENTRY}/restore"),
        ("post", f"/api/to-read/{_ENTRY}/finish"),
    ],
)
def test_every_route_requires_auth(method, path):
    client = TestClient(api_main.app)
    kwargs = {"json": {}} if method == "post" else {}
    assert getattr(client, method)(path, **kwargs).status_code == 401


# --- _resolve_finish: Review Focus 4 ------------------------------------------------------------


def _finish(entry_format="ebook", **body):
    return api._resolve_finish(api.FinishRequest(**body), entry_format, TODAY)


def _detail(excinfo) -> str:
    assert excinfo.value.status_code == 422
    assert isinstance(excinfo.value.detail, str)  # a sentence, not Pydantic's list
    return excinfo.value.detail


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"date_completed": "2026-12-10"}, date(2026, 12, 10)),
        ({"date_completed": "1900-01-01"}, date(1900, 1, 1)),
        ({"year": 2019}, date(2019, 1, 1)),
        ({"year": 1900}, date(1900, 1, 1)),
        ({"year": 2026}, date(2026, 1, 1)),
        ({"year": "2019"}, date(2019, 1, 1)),
        # exact date wins over year — including over a year that would be refused alone
        ({"date_completed": "2021-03-04", "year": 2019}, date(2021, 3, 4)),
        ({"date_completed": "2021-03-04", "year": 1492}, date(2021, 3, 4)),
        # an empty date is "not given", so the year decides
        ({"date_completed": "", "year": 2020}, date(2020, 1, 1)),
    ],
)
def test_finish_date_resolution(body, expected):
    completed, rating, fmt = _finish(**body)
    assert (completed, rating, fmt) == (expected, None, "ebook")


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ({}, "A year is enough"),
        ({"date_completed": None, "year": None}, "A year is enough"),
        ({"date_completed": "", "year": ""}, "A year is enough"),
        ({"year": 1899}, "between 1900 and 2026"),
        ({"year": 2027}, "between 1900 and 2026"),
        ({"year": 0}, "between 1900 and 2026"),
        ({"year": -2020}, "between 1900 and 2026"),
        ({"year": 2020.5}, "between 1900 and 2026"),
        ({"year": True}, "between 1900 and 2026"),
        ({"year": "twenty"}, "between 1900 and 2026"),
        # str.isdigit() accepts these, int() does not: must be a 422, not a 500
        ({"year": "²"}, "between 1900 and 2026"),
        ({"year": "①②③④"}, "between 1900 and 2026"),
        ({"date_completed": "2026-12-11"}, "in the future"),
        ({"date_completed": "2030-01-01"}, "in the future"),
        ({"date_completed": "1899-12-31"}, "1900 or later"),
        ({"date_completed": "12/10/2026"}, "YYYY-MM-DD"),
        ({"date_completed": "2026-02-30"}, "YYYY-MM-DD"),
        ({"date_completed": "yesterday"}, "YYYY-MM-DD"),
    ],
)
def test_finish_date_refusals_are_readable(body, fragment):
    with pytest.raises(HTTPException) as excinfo:
        _finish(**body)
    assert fragment in _detail(excinfo)


@pytest.mark.parametrize("rating", [1, 3, 5, None])
def test_finish_accepts_a_rating_from_1_to_5_or_none(rating):
    assert _finish(year=2020, rating=rating)[1] == rating


@pytest.mark.parametrize("rating", [0, 6, -1, 4.5, "4", True])
def test_finish_refuses_other_ratings(rating):
    with pytest.raises(HTTPException) as excinfo:
        _finish(year=2020, rating=rating)
    assert "1 to 5" in _detail(excinfo)


@pytest.mark.parametrize(
    ("entry_format", "requested", "expected"),
    [
        ("audiobook", None, "audiobook"),  # Finished: the format chosen at Start reading
        (None, "paperback", "paperback"),  # imported currently-reading / I read this
        ("audiobook", "hardcover", "hardcover"),  # an explicit choice wins
        (None, " Ebook ", "ebook"),
        ("audiobook", "", "audiobook"),
        # GH #81: a known variant is the format it collapses to.
        (None, "e-book", "ebook"),
        (None, "Trade Paperback", "paperback"),
        ("ebook", "Audio CD", "audiobook"),
    ],
)
def test_finish_format_resolution(entry_format, requested, expected):
    assert _finish(entry_format, year=2020, format=requested)[2] == expected


@pytest.mark.parametrize(
    ("entry_format", "requested"),
    [(None, None), (None, ""), (None, "Unknown"), ("ebook", "Unknown"), (None, "vinyl"), (None, 3), ("Unknown", None)],
)
def test_finish_never_resolves_to_an_unknown_format(entry_format, requested):
    with pytest.raises(HTTPException) as excinfo:
        _finish(entry_format, year=2020, format=requested)
    assert "Choose a format" in _detail(excinfo)


def test_latest_today_is_one_day_ahead_of_utc(monkeypatch):
    """A reader east of UTC is on tomorrow's date for part of every day; their "finished
    today" must not be refused as the future."""

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 31, 23, 30, tzinfo=UTC)

    monkeypatch.setattr(api, "datetime", _Clock)

    assert api.latest_today() == date(2027, 1, 1)
    completed, _, _ = api._resolve_finish(api.FinishRequest(year=2027), "ebook", api.latest_today())
    assert completed == date(2027, 1, 1)


# --- _book_reference ----------------------------------------------------------------------------


def test_book_reference_by_work_id():
    work_id = uuid4()
    assert api._book_reference(api.AddToReadRequest(work_id=work_id)) == ("work", work_id)


def test_book_reference_by_title_and_author_is_trimmed():
    req = api.AddToReadRequest(title="  Piranesi ", author=" Susanna Clarke  ")
    assert api._book_reference(req) == ("title", ("Piranesi", "Susanna Clarke"))


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"title": "", "author": ""},
        {"title": "   ", "author": None},
        {"title": "Piranesi"},
        {"author": "Susanna Clarke"},
        {"title": "Piranesi", "author": "  "},
        {"work_id": str(uuid4()), "title": "Piranesi", "author": "Susanna Clarke"},
        {"work_id": str(uuid4()), "title": "Piranesi"},
    ],
)
def test_book_reference_refuses_anything_but_exactly_one_shape(body):
    with pytest.raises(HTTPException) as excinfo:
        api._book_reference(api.AddToReadRequest(**body))
    assert _detail(excinfo)


def test_add_request_ignores_unknown_fields():
    """Not extra='forbid': a later release may add a field to this same model (as #163
    added `pitch_id`), and an older server must not reject a newer client outright."""
    req = api.AddToReadRequest(work_id=uuid4(), some_future_field="x")
    assert api._book_reference(req)[0] == "work"


# --- routes with the service stubbed ------------------------------------------------------------


class _FakeManager:
    def __init__(self):
        self.session = object()

    @contextlib.contextmanager
    def get_session(self):
        yield SimpleNamespace(flush=lambda: None)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(api, "db_manager", _FakeManager())
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=USER_ID, email="reader@example.test"),
    )
    return TestClient(api_main.app)


def _raises(exc):
    def _move(*args, **kwargs):
        raise exc

    return _move


@pytest.mark.parametrize(
    ("route", "function", "body"),
    [
        ("start", "start", {"format": "ebook"}),
        ("put-back", "put_back", None),
        ("remove", "remove", None),
        ("restore", "restore", None),
    ],
)
@pytest.mark.parametrize(
    ("exc", "status"),
    [(service.EntryNotFound("x"), 404), (service.InvalidTransition("x"), 409)],
)
def test_service_refusals_map_to_404_and_409(client, monkeypatch, route, function, body, exc, status):
    monkeypatch.setattr(service, function, _raises(exc))

    resp = client.post(f"/api/to-read/{_ENTRY}/{route}", json=body)

    assert resp.status_code == status
    assert isinstance(resp.json()["detail"], str)


@pytest.mark.parametrize("body", [{}, {"format": None}, {"format": ""}, {"format": "Unknown"}, {"format": "vinyl"}])
def test_start_requires_one_of_the_four_formats_before_touching_the_service(client, monkeypatch, body):
    monkeypatch.setattr(service, "start", _raises(AssertionError("service reached with a bad format")))

    resp = client.post(f"/api/to-read/{_ENTRY}/start", json=body)

    assert resp.status_code == 422
    assert "Choose a format" in resp.json()["detail"]


def test_start_passes_the_normalized_format_and_the_callers_identity(client, monkeypatch):
    seen = {}

    def _start(session, *, user_id, entry_id, fmt):
        seen.update(user_id=user_id, entry_id=str(entry_id), fmt=fmt)
        return SimpleNamespace(work_id=uuid4())

    monkeypatch.setattr(service, "start", _start)
    # The edition the start makes sure of (GH #304) has its own tests: test_edition_fill.py.
    monkeypatch.setattr(api.edition_fill, "ensure", lambda session, *, work_id, fmt: False)
    monkeypatch.setattr(api, "_load_payload", lambda session, user_id, entry_id: {"id": str(entry_id)})

    resp = client.post(f"/api/to-read/{_ENTRY}/start", json={"format": " Audiobook "})

    assert resp.status_code == 200
    assert resp.json() == {"id": _ENTRY}
    assert seen == {"user_id": USER_ID, "entry_id": _ENTRY, "fmt": "audiobook"}


def test_finish_on_someone_elses_entry_is_404_and_writes_no_history(client, monkeypatch):
    monkeypatch.setattr(service, "get_entry", _raises(service.EntryNotFound("x")))
    monkeypatch.setattr(api.two_phase, "add_read_event", _raises(AssertionError("history written")))

    resp = client.post(f"/api/to-read/{_ENTRY}/finish", json={"year": 2020, "format": "ebook"})

    assert resp.status_code == 404


@pytest.mark.parametrize("state", ["finished", "removed"])
def test_finish_on_a_resolved_entry_is_409_and_writes_no_history(client, monkeypatch, state):
    entry = SimpleNamespace(state=state, work_id=uuid4(), format="ebook")
    monkeypatch.setattr(service, "get_entry", lambda *a, **k: entry)
    monkeypatch.setattr(api.two_phase, "add_read_event", _raises(AssertionError("history written")))

    resp = client.post(f"/api/to-read/{_ENTRY}/finish", json={"year": 2020})

    assert resp.status_code == 409


@pytest.mark.parametrize("body", [{}, {"year": 1850}, {"date_completed": "2999-01-01"}, {"year": 2020, "rating": 9}])
def test_finish_with_bad_input_is_422_and_writes_no_history(client, monkeypatch, body):
    entry = SimpleNamespace(state="reading", work_id=uuid4(), format="ebook")
    monkeypatch.setattr(service, "get_entry", lambda *a, **k: entry)
    monkeypatch.setattr(api.two_phase, "add_read_event", _raises(AssertionError("history written")))

    resp = client.post(f"/api/to-read/{_ENTRY}/finish", json=body)

    assert resp.status_code == 422
    assert isinstance(resp.json()["detail"], str)


def test_add_by_title_that_does_not_resolve_is_422_and_saves_nothing(client, monkeypatch):
    """Review Focus 3."""
    monkeypatch.setattr(api.two_phase, "enrich_fast", lambda title, author, fmt: None)
    monkeypatch.setattr(service, "save", _raises(AssertionError("an entry was saved for an unresolved book")))

    resp = client.post("/api/to-read", json={"title": "No Such Book", "author": "Nobody"})

    assert resp.status_code == 422
    assert resp.json() == {"detail": "We couldn't find that book. Check the title and author."}


@pytest.mark.parametrize("created", [True, False])
def test_save_by_pitch_says_whether_this_request_created_the_entry(client, monkeypatch, created):
    """GH #309: a chat row offers Undo only for an entry its own Save created. A save that found
    the entry already there (saved meanwhile in another tab) must say so, or Undo removes it."""
    pitch_id, work_id, entry_id = uuid4(), uuid4(), uuid4()
    saves = []

    def _get_pitch(session, *, user_id, pitch_id):
        assert user_id == USER_ID
        return SimpleNamespace(id=pitch_id, work_id=work_id)

    def _save(session, *, user_id, work_id, source, suggestion_id):
        saves.append((user_id, work_id, source, suggestion_id))
        return SimpleNamespace(id=entry_id), created

    monkeypatch.setattr(pitches, "get_pitch", _get_pitch)
    monkeypatch.setattr(service, "save", _save)
    monkeypatch.setattr(
        api, "_load_payload", lambda session, user_id, entry_id: {"id": str(entry_id), "state": "saved"}
    )
    monkeypatch.setattr(api, "enqueue_enrichment", _raises(AssertionError("a catalog work was queued for enrichment")))

    resp = client.post("/api/to-read", json={"pitch_id": str(pitch_id)})

    assert resp.status_code == 200
    assert resp.json() == {"id": str(entry_id), "state": "saved", "created": created}
    assert saves == [(USER_ID, work_id, "chat", pitch_id)]


@pytest.mark.parametrize(
    "body", [{}, {"title": "Only A Title"}, {"work_id": str(uuid4()), "title": "x", "author": "y"}]
)
def test_add_with_a_malformed_reference_is_422_before_any_lookup(client, monkeypatch, body):
    monkeypatch.setattr(api.two_phase, "enrich_fast", _raises(AssertionError("scouts ran")))
    monkeypatch.setattr(service, "save", _raises(AssertionError("saved")))

    resp = client.post("/api/to-read", json=body)

    assert resp.status_code == 422
    assert isinstance(resp.json()["detail"], str)


# --- payload ------------------------------------------------------------------------------------


def _trope(name, relevance, justification):
    return SimpleNamespace(
        trope=SimpleNamespace(name=name, status="approved"), relevance_score=relevance, justification=justification
    )


def _fake_entry(**overrides):
    work = SimpleNamespace(
        title="Piranesi",
        genres=["Fantasy"],
        contributors=[
            SimpleNamespace(role="Author", author=SimpleNamespace(name="Susanna Clarke")),
            SimpleNamespace(role="Narrator", author=SimpleNamespace(name="Someone Else")),
        ],
        tropes=[
            _trope("fantasy", 1.0, None),  # a genre-slug fallback: ranked after real tropes
            _trope("unreliable narrator", 0.7, "j"),
            _trope("labyrinth", 0.95, "j"),
            _trope("found manuscript", 0.6, "j"),
            _trope("solitude", 0.9, "j"),
            _trope("memory loss", 0.8, "j"),
            _trope("academia", 0.5, "j"),
        ],
    )
    base = {
        "id": uuid4(),
        "work_id": uuid4(),
        "work": work,
        "source": "chat",
        "state": "reading",
        "format": "audiobook",
        "started_at": datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
        "created_at": datetime(2026, 11, 1, 9, 0, tzinfo=UTC),
        "suggestion": SimpleNamespace(
            justification="A house of endless halls.", because_tropes=None, because_title=None
        ),
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_entry_payload_shape():
    entry = _fake_entry()

    payload = api._entry_payload(entry, None)

    assert payload == {
        "id": str(entry.id),
        "work_id": str(entry.work_id),
        "title": "Piranesi",
        "series": [],
        "authors": ["Susanna Clarke"],
        "genres": ["Fantasy"],
        "source": "chat",
        "state": "reading",
        "format": "audiobook",
        "started_at": "2026-12-01T09:00:00+00:00",
        "created_at": "2026-11-01T09:00:00+00:00",
        "justification": "A house of endless halls.",
        "because_tropes": None,
        "because_title": None,
        "because_kind": None,
        # top five in display order: justified tropes by relevance; the slug fallback last
        "tropes": ["labyrinth", "solitude", "memory loss", "unreliable narrator", "found manuscript"],
        "read_status": "new",
        "last_read": None,
        "rating": None,
    }


def test_entry_payload_without_a_pitch_and_with_a_prior_read():
    entry = _fake_entry(suggestion=None, source="reader", state="saved", format=None, started_at=None)
    last_read = SimpleNamespace(date_completed=date(2019, 5, 1), user_rating=4)

    payload = api._entry_payload(entry, last_read)

    assert (payload["justification"], payload["because_tropes"], payload["because_title"]) == (None, None, None)
    assert (payload["format"], payload["started_at"]) == (None, None)
    assert (payload["read_status"], payload["last_read"], payload["rating"]) == ("reread", "2019-05-01", 4)


# --- payload: "why this rec" (GH #68) -------------------------------------------------------------

_PR1_TOP_FIVE = ["labyrinth", "solitude", "memory loss", "unreliable narrator", "found manuscript"]


def _pitch(because_tropes=None, because_title=None):
    return SimpleNamespace(justification="j", because_tropes=because_tropes, because_title=because_title)


def _hits(rating=5, title="Jonathan Strange & Mr Norrell"):
    return {" ".join(title.lower().split()): pitches.HistoryTitle(work_id=uuid4(), title=title, rating=rating)}


def _why(payload) -> tuple:
    return payload["because_tropes"], payload["because_title"], payload["because_kind"]


def test_entry_returns_because_fields_from_linked_pitch():
    pitch = _pitch(["solitude", "labyrinth"], "jonathan strange & mr norrell")

    payload = api._entry_payload(_fake_entry(suggestion=pitch), None, _hits())

    # highlighted names in display (ranked) order, not the order stored; the title as the
    # catalog spells it now
    assert _why(payload) == (["labyrinth", "solitude"], "Jonathan Strange & Mr Norrell", "loved")
    assert payload["tropes"] == _PR1_TOP_FIVE  # both were already the top two
    assert payload["justification"] == "j"


@pytest.mark.parametrize(
    ("rating", "expected"),
    [
        (5, ("Jonathan Strange & Mr Norrell", "loved")),
        (4, ("Jonathan Strange & Mr Norrell", "loved")),
        (3, ("Jonathan Strange & Mr Norrell", "read")),
        (None, ("Jonathan Strange & Mr Norrell", "read")),
        # rated 1 or 2 since the pitch: no line, and no title a client could still print
        (2, (None, None)),
        (1, (None, None)),
    ],
)
def test_because_kind_follows_the_readers_current_rating(rating, expected):
    pitch = _pitch(None, "Jonathan Strange & Mr Norrell")
    payload = api._entry_payload(_fake_entry(suggestion=pitch), None, _hits(rating))
    assert (payload["because_title"], payload["because_kind"]) == expected


def test_because_title_no_longer_in_the_readers_history_gives_no_line():
    pitch = _pitch(["labyrinth"], "Jonathan Strange & Mr Norrell")
    payload = api._entry_payload(_fake_entry(suggestion=pitch), None, {})
    assert _why(payload) == (["labyrinth"], None, None)


@pytest.mark.parametrize(
    "overrides",
    [
        {"suggestion": None, "source": "reader"},
        {"suggestion": None, "source": "import"},
        {"suggestion": _pitch(None, None)},  # pitched before the why-this-rec release
        {"suggestion": _pitch([], "")},
    ],
)
def test_entry_because_fields_null_without_pitch(overrides):
    """Review Focus 3: nothing to show means null (never an empty list or string) and the
    trope order of an entry without reasons is untouched."""
    payload = api._entry_payload(_fake_entry(**overrides), None, _hits())

    assert _why(payload) == (None, None, None)
    assert payload["tropes"] == _PR1_TOP_FIVE


def test_highlighted_trope_outside_top_five_is_first():
    """Review Focus 4: 'academia' ranks sixth and the 'fantasy' slug last; both must still
    appear, first, in ranked order, with five chips and no duplicate."""
    pitch = _pitch(["Fantasy", "ACADEMIA", "solitude"], None)

    payload = api._entry_payload(_fake_entry(suggestion=pitch), None, {})

    assert payload["because_tropes"] == ["solitude", "academia", "fantasy"]
    assert payload["tropes"] == ["solitude", "academia", "fantasy", "labyrinth", "memory loss"]
    assert len(payload["tropes"]) == len(set(payload["tropes"])) == 5


def test_because_trope_no_longer_on_work_is_dropped():
    """A trope later enrichment (or a works-merge) took off the book is neither
    highlighted nor shown."""
    pitch = _pitch(["clockwork", "labyrinth"], None)
    payload = api._entry_payload(_fake_entry(suggestion=pitch), None, {})
    assert payload["because_tropes"] == ["labyrinth"]
    assert payload["tropes"] == _PR1_TOP_FIVE

    gone = api._entry_payload(_fake_entry(suggestion=_pitch(["clockwork"], None)), None, {})
    assert gone["because_tropes"] is None
    assert gone["tropes"] == _PR1_TOP_FIVE


@pytest.mark.parametrize("stored", ["labyrinth", {"labyrinth": 1}, 7, [None, 3, ["labyrinth"]]])
def test_a_malformed_stored_because_tropes_value_is_ignored(stored):
    """The column is JSONB: a hand-edited or legacy value of the wrong shape must not
    break the list."""
    payload = api._entry_payload(_fake_entry(suggestion=_pitch(stored, None)), None, {})
    assert payload["because_tropes"] is None
    assert payload["tropes"] == _PR1_TOP_FIVE


def test_at_most_three_tropes_are_highlighted_whatever_is_stored():
    pitch = _pitch(["labyrinth", "solitude", "memory loss", "unreliable narrator", "academia"], None)
    payload = api._entry_payload(_fake_entry(suggestion=pitch), None, {})
    assert payload["because_tropes"] == ["labyrinth", "solitude", "memory loss"]
    assert payload["tropes"] == _PR1_TOP_FIVE


def test_add_a_work_that_vanishes_before_the_save_is_404_not_500(client, monkeypatch):
    """A works-merge deletes the work between the lookup and the save: the foreign key
    refuses the row. That is "not in the catalog", not a server fault."""
    from sqlalchemy.exc import IntegrityError

    monkeypatch.setattr(api.two_phase, "enrich_fast", lambda title, author, fmt: (uuid4(), False))
    monkeypatch.setattr(service, "save", _raises(IntegrityError("insert", {}, Exception("fk"))))

    resp = client.post("/api/to-read", json={"title": "Merged Away", "author": "Someone"})

    assert resp.status_code == 404
    assert resp.json() == {"detail": "That book is not in the catalog."}


# --- payload: the series, and titles without them (GH #300) ---------------------------------------


def _listed(entries, links, hits=None):
    """The payloads of `entries` over a mocked session, and how many statements about series it took."""
    session = MagicMock()
    session.execute.return_value.all.return_value = links
    payloads = api._payloads(session, entries, {}, hits or {})
    return payloads, session.execute.call_count


def _in_series(work_id, name, position, main_books):
    """One link as `series.display.links_select` returns it."""
    return (work_id, uuid4(), name, name.lower().removeprefix("the "), [], main_books, Decimal(position), None, False)


def _entry_titled(title, suggestion=None):
    entry = _fake_entry(suggestion=suggestion)
    entry.work.title = title
    return entry


def test_an_entry_carries_its_series_and_a_title_without_them():
    guards, flame = _entry_titled("Guards! Guards!"), _entry_titled("Iron Flame (The Empyrean, #2)")
    links = [
        _in_series(guards.work_id, "Discworld", "8.00", 41),
        _in_series(guards.work_id, "City Watch", "1.00", 8),
        _in_series(flame.work_id, "The Empyrean", "2.00", 5),
    ]

    payloads, statements = _listed([guards, flame], links)

    assert [(p["title"], p["series"]) for p in payloads] == [
        ("Guards! Guards!", [{"name": "City Watch", "number": "1"}, {"name": "Discworld", "number": "8"}]),
        ("Iron Flame", [{"name": "The Empyrean", "number": "2"}]),
    ]
    assert statements == 1


def test_the_because_line_names_a_book_as_the_screens_do():
    """The reader sees "Fourth Wing" in History, so the card says "Because you loved Fourth Wing". Its
    series comes from the same statement."""
    stored = "Fourth Wing (The Empyrean, #1)"
    hits = _hits(title=stored)
    (hit,) = hits.values()
    entry = _entry_titled("Iron Flame", _pitch(None, stored))

    (payload,), statements = _listed([entry], [_in_series(hit.work_id, "The Empyrean", "1", 5)], hits)

    assert (payload["because_title"], payload["because_kind"]) == ("Fourth Wing", "loved")
    assert (payload["title"], payload["series"]) == ("Iron Flame", [])
    assert statements == 1


def test_an_empty_list_asks_nothing_about_series():
    assert _listed([], []) == ([], 0)
