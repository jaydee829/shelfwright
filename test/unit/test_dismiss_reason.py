"""The optional reason of a Not for me (GH #372 slice 1, ADR-138) without a database: the shape a request must have,
the card's choices, what counts as "on the book", what the chat rows and the Critic's read carry, and the route.
Everything that executes against Postgres is in test/integration/test_dismiss_reason_db.py (db_integration)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from agentic_librarian.api import auth
from agentic_librarian.api import main as api_main
from agentic_librarian.api import pitches as api
from agentic_librarian.pitches import service

_PITCH = "00000000-0000-0000-0000-000000000001"
THINGS = service.BookThings(
    tropes=["Love Triangle", "Enemies to Lovers", "Slow Burn", "Found Family"],
    authors=["Ada Writer", "Bea Coauthor", "Cy Third"],
    narrators=["Nia Voice"],
)


# --- the shape of a request ---------------------------------------------------------------------


@pytest.mark.parametrize("reason", ["kind", "read_elsewhere"])
def test_a_reason_without_a_thing_is_taken_as_it_is(reason):
    assert service.parse_reason(reason, None) == (reason, None)


def test_one_thing_carries_what_it_was():
    about = {"what": "trope", "name": "Love Triangle"}
    assert service.parse_reason("one_thing", about) == ("one_thing", {"what": "trope", "name": "Love Triangle"})


@pytest.mark.parametrize(
    "reason",
    [None, "", "Kind", "dislike", "too_long", 3, ["kind"], {"reason": "kind"}],
)
def test_an_unknown_reason_is_refused(reason):
    with pytest.raises(service.ReasonRefused) as refused:
        service.parse_reason(reason, None)
    assert str(refused.value) == service.UNKNOWN_REASON


@pytest.mark.parametrize("reason", ["kind", "read_elsewhere"])
def test_only_one_thing_may_name_a_thing(reason):
    with pytest.raises(service.ReasonRefused) as refused:
        service.parse_reason(reason, {"what": "author", "name": "Ada Writer"})
    assert str(refused.value) == service.ABOUT_NOT_ALLOWED


def test_one_thing_without_what_it_was_is_refused():
    with pytest.raises(service.ReasonRefused) as refused:
        service.parse_reason("one_thing", None)
    assert str(refused.value) == service.ABOUT_MISSING


@pytest.mark.parametrize(
    "about",
    [
        "Love Triangle",
        ["trope", "Love Triangle"],
        {"what": "genre", "name": "Fantasy"},
        {"what": "Trope", "name": "Love Triangle"},
        {"what": "trope"},
        {"what": "trope", "name": ""},
        {"what": "trope", "name": "   "},
        {"what": "trope", "name": 7},
        {"what": "trope", "name": "x" * (service.MAX_ABOUT_NAME_CHARS + 1)},
        {"what": "trope", "name": "Love\x00Triangle"},
        {"what": "trope", "name": "Love Triangle", "extra": "x"},
    ],
)
def test_a_thing_of_the_wrong_shape_is_refused(about):
    with pytest.raises(service.ReasonRefused) as refused:
        service.parse_reason("one_thing", about)
    assert str(refused.value) == service.ABOUT_BAD_SHAPE


# --- what is on the book ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "given,stored",
    [
        ({"what": "trope", "name": "love  triangle "}, {"what": "trope", "name": "Love Triangle"}),
        ({"what": "trope", "name": "Found Family"}, {"what": "trope", "name": "Found Family"}),  # 4th: on the book
        ({"what": "author", "name": "CY THIRD"}, {"what": "author", "name": "Cy Third"}),  # 3rd: on the book
        ({"what": "narrator", "name": "nia voice"}, {"what": "narrator", "name": "Nia Voice"}),
        ({"what": "length", "name": "too long"}, {"what": "length", "name": "Too long"}),
    ],
)
def test_a_thing_on_the_book_is_stored_as_the_catalog_spells_it(given, stored):
    assert service.about_on_book(given, THINGS) == stored


@pytest.mark.parametrize(
    "about",
    [
        {"what": "trope", "name": "Chosen One"},  # not on this book
        {"what": "trope", "name": "Ada Writer"},  # an author is not a story element
        {"what": "author", "name": "Nia Voice"},  # the narrator is not an author
        {"what": "author", "name": "Other Author"},
        {"what": "narrator", "name": "Ada Writer"},
        {"what": "length", "name": "640 pages"},
    ],
)
def test_a_thing_that_is_not_on_the_book_is_refused(about):
    with pytest.raises(service.ReasonRefused) as refused:
        service.about_on_book(about, THINGS)
    assert str(refused.value) == service.ABOUT_NOT_ON_BOOK


def test_with_no_narrator_known_a_narrator_is_refused():
    things = service.BookThings(tropes=[], authors=["Ada Writer"], narrators=[])
    with pytest.raises(service.ReasonRefused):
        service.about_on_book({"what": "narrator", "name": "Nia Voice"}, things)


# --- the card's choices -------------------------------------------------------------------------


def test_the_choices_are_three_story_elements_two_authors_the_narrator_and_too_long():
    assert service.reason_choices(None, THINGS) == [
        {"what": "trope", "name": "Love Triangle"},
        {"what": "trope", "name": "Enemies to Lovers"},
        {"what": "trope", "name": "Slow Burn"},
        {"what": "author", "name": "Ada Writer"},
        {"what": "author", "name": "Bea Coauthor"},
        {"what": "narrator", "name": "Nia Voice"},
        {"what": "length", "name": "Too long"},
    ]


def test_the_librarians_reasons_for_the_pick_come_first_while_they_are_on_the_book():
    """The design: the story elements the Librarian gave as its reason for this pick first, then the book's top
    ones. A reason no longer on the book (a trope removed since, #377) is not offered."""
    choices = service.reason_choices(["found family", "Removed Since", "Slow Burn"], THINGS)
    assert [c["name"] for c in choices if c["what"] == "trope"] == ["Found Family", "Slow Burn", "Love Triangle"]


def test_several_narrators_offer_none_and_a_bare_book_offers_too_long():
    """The card's button says "The narrator"; with a full cast it could not say which one was meant."""
    cast = service.BookThings(tropes=[], authors=["Ada Writer"], narrators=["Nia Voice", "Ola Voice"])
    assert service.reason_choices(None, cast) == [
        {"what": "author", "name": "Ada Writer"},
        {"what": "length", "name": "Too long"},
    ]
    assert service.reason_choices(None, service.BookThings([], [], [])) == [{"what": "length", "name": "Too long"}]


def test_every_choice_offered_is_accepted_back():
    """The card sends back exactly a choice it was given; the server must take every one."""
    for choice in service.reason_choices(["Slow Burn"], THINGS):
        assert service.about_on_book(service.parse_reason("one_thing", choice)[1], THINGS) == choice


# --- reading it back ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status,reason,about,expected",
    [
        ("Dismissed", None, None, None),
        ("Dismissed", "kind", None, {"reason": "kind"}),
        ("Dismissed", "read_elsewhere", None, {"reason": "read_elsewhere"}),
        (
            "Dismissed",
            "one_thing",
            {"what": "author", "name": "Ada Writer"},
            {"reason": "one_thing", "about": {"what": "author", "name": "Ada Writer"}},
        ),
        ("Suggested", None, None, None),
    ],
)
def test_the_reason_reads_back_in_the_cards_shape(status, reason, about, expected):
    pitch = SimpleNamespace(status=status, dismiss_reason=reason, dismiss_about=about)
    assert service.reason_of(pitch) == expected


def test_the_critics_read_carries_the_reason_and_leaves_out_read_it_before_the_limit():
    """The design: "I've read it" is no signal against similar books and takes none of the ten places."""
    reader = uuid4()
    statement = service.dismissed_books_select(reader, 10).compile(dialect=postgresql.dialect())
    sql = " ".join(str(statement).split())

    assert sql.startswith(
        "SELECT works.title, works.genres, suggestions.dismiss_reason, suggestions.dismiss_about FROM suggestions"
    )
    where, _, tail = sql.partition("ORDER BY")
    assert "suggestions.dismiss_reason IS DISTINCT FROM %(dismiss_reason_1)s" in where
    assert statement.params["dismiss_reason_1"] == "read_elsewhere"
    assert "LIMIT" in tail


# --- the route ----------------------------------------------------------------------------------


def test_the_reason_route_requires_auth_and_is_post_only_under_api():
    client = TestClient(api_main.app)
    assert client.post(f"/api/pitches/{_PITCH}/dismiss-reason", json={"reason": "kind"}).status_code == 401
    assert client.get(f"/api/pitches/{_PITCH}/dismiss-reason").status_code in (404, 405)
    assert client.post(f"/pitches/{_PITCH}/dismiss-reason", json={"reason": "kind"}).status_code == 405


@pytest.fixture
def signed_in(monkeypatch):
    me = uuid4()
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=me, email="reader@example.test"),
    )
    db = MagicMock()
    monkeypatch.setattr(api, "db_manager", db)
    return me, TestClient(api_main.app)


@pytest.mark.parametrize(
    "raised,status,detail",
    [
        (service.PitchNotFound("x"), 404, api.PITCH_NOT_FOUND_DETAIL),
        (service.PitchNotDismissed("x"), 409, api.NOT_DISMISSED_DETAIL),
        (service.ReasonRefused(service.ABOUT_NOT_ON_BOOK), 422, service.ABOUT_NOT_ON_BOOK),
    ],
)
def test_each_refusal_is_a_plain_sentence_with_its_status(signed_in, monkeypatch, raised, status, detail):
    _me, client = signed_in

    def refuse(*args, **kwargs):
        raise raised

    monkeypatch.setattr(service, "set_dismiss_reason", refuse)
    resp = client.post(f"/api/pitches/{_PITCH}/dismiss-reason", json={"reason": "kind"})
    assert (resp.status_code, resp.json()) == (status, {"detail": detail})


@pytest.mark.parametrize(
    "body",
    [{}, {"reason": None}, {"reason": 5}, {"reason": "one_thing", "about": "x"}, {"about": {"what": "length"}}],
)
def test_a_malformed_body_reaches_the_service_rule_not_pydantics_list(signed_in, monkeypatch, body):
    """The house rule for error bodies: a plain-string `detail` the frontend shows as-is, so the body is loosely typed
    and the service's one rule answers."""
    _me, client = signed_in
    resp = client.post(f"/api/pitches/{_PITCH}/dismiss-reason", json=body)
    assert resp.status_code == 422
    assert isinstance(resp.json()["detail"], str)


def test_a_saved_reason_answers_the_rows_live_state(signed_in, monkeypatch):
    me, client = signed_in
    pitch = SimpleNamespace(id=uuid4())
    seen = {}

    def store(session, *, user_id, pitch_id, reason, about):
        seen.update(user_id=user_id, pitch_id=str(pitch_id), reason=reason, about=about)
        return pitch

    item = {"state": "dismissed", "reason": {"reason": "kind"}, "reason_choices": [service.LENGTH_CHOICE]}
    monkeypatch.setattr(service, "set_dismiss_reason", store)
    monkeypatch.setattr(service, "rec_item", lambda session, p, history=None: {**item, "title": "T"})

    resp = client.post(f"/api/pitches/{_PITCH}/dismiss-reason", json={"reason": "kind", "about": None})

    assert resp.status_code == 200
    assert resp.json() == {"pitch_id": _PITCH, **item}
    assert seen == {"user_id": me, "pitch_id": _PITCH, "reason": "kind", "about": None}


def test_a_verdict_answers_the_reason_and_the_choices_without_a_history_lookup(monkeypatch):
    """GH #282 still holds: the routes answer the row's live state, never the re-read lookup. A dismissed row also
    answers its reason and the card's choices, so the card needs no second call after a Not for me."""
    lookup = MagicMock(return_value={})
    monkeypatch.setattr(service, "completion_dates", lookup)
    things = MagicMock(return_value={})
    monkeypatch.setattr(service, "book_things", things)
    db = MagicMock()
    monkeypatch.setattr(api, "db_manager", db)
    pitch = SimpleNamespace(
        id=uuid4(),
        user_id=uuid4(),
        work_id=uuid4(),
        status="Dismissed",
        suggested_at=None,
        because_tropes=None,
        dismiss_reason=None,
        dismiss_about=None,
    )
    things.return_value = {pitch.work_id: service.BookThings(["Slow Burn"], ["Ada Writer"], [])}

    out = api._verdict(pitch.user_id, pitch.id, lambda s: pitch)

    assert out == {
        "pitch_id": str(pitch.id),
        "state": "dismissed",
        "reason": None,
        "reason_choices": [
            {"what": "trope", "name": "Slow Burn"},
            {"what": "author", "name": "Ada Writer"},
            {"what": "length", "name": "Too long"},
        ],
    }
    lookup.assert_not_called()
