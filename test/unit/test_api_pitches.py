"""Pitch routes without a database (GH #163): auth, registration, and the request-shape
rule for POST /to-read's third shape. Routes executing against Postgres are in
test/integration/test_api_pitches_db.py (db_integration)."""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from agentic_librarian.api import main as api_main
from agentic_librarian.api import pitches as api
from agentic_librarian.api import to_read as to_read_api

_PITCH = "00000000-0000-0000-0000-000000000001"


@pytest.mark.parametrize("action", ["dismiss", "undismiss"])
def test_pitch_routes_require_auth(action):
    assert TestClient(api_main.app).post(f"/api/pitches/{_PITCH}/{action}").status_code == 401


@pytest.mark.parametrize("action", ["dismiss", "undismiss"])
def test_pitch_routes_exist_under_api_only_and_are_post_only(action):
    """Under /api (#151), and a tap changes state, so a GET (a link prefetch, a crawler)
    must never do it. 401 proves the route exists; 405 that the method does not."""
    client = TestClient(api_main.app)
    assert client.post(f"/api/pitches/{_PITCH}/{action}").status_code == 401
    assert client.get(f"/api/pitches/{_PITCH}/{action}").status_code in (404, 405)
    assert client.post(f"/pitches/{_PITCH}/{action}").status_code == 405  # only the SPA's GET catch-all


def test_the_lifespan_hands_the_shared_pool_to_the_pitch_routes():
    import inspect

    assert "pitches_api.set_db_manager(shared)" in inspect.getsource(api_main.lifespan)
    assert callable(api.set_db_manager)


def test_book_reference_by_pitch_id():
    pitch_id = uuid4()
    assert to_read_api._book_reference(to_read_api.AddToReadRequest(pitch_id=pitch_id)) == ("pitch", pitch_id)


@pytest.mark.parametrize(
    "body",
    [
        {"pitch_id": str(uuid4()), "work_id": str(uuid4())},
        {"pitch_id": str(uuid4()), "title": "Piranesi", "author": "Susanna Clarke"},
        {"pitch_id": str(uuid4()), "title": "Piranesi"},
        {"pitch_id": str(uuid4()), "author": "Susanna Clarke"},
        {"pitch_id": str(uuid4()), "work_id": str(uuid4()), "title": "Piranesi", "author": "Susanna Clarke"},
    ],
)
def test_post_to_read_rejects_two_shapes(body):
    with pytest.raises(HTTPException) as excinfo:
        to_read_api._book_reference(to_read_api.AddToReadRequest(**body))
    assert excinfo.value.status_code == 422


def test_blank_title_and_author_beside_a_pitch_id_is_still_one_shape():
    req = to_read_api.AddToReadRequest(pitch_id=uuid4(), title="  ", author="")
    assert to_read_api._book_reference(req)[0] == "pitch"


def test_a_verdict_answers_the_state_without_a_history_lookup(monkeypatch):
    """GH #282: the routes answer the live state, so rec_item must not run the re-read lookup. A row that is not
    shown as Not for me answers no reason and no choices, and costs no lookup for them (GH #372)."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from uuid import uuid4

    from agentic_librarian.api import pitches as api
    from agentic_librarian.pitches import service

    lookup = MagicMock(return_value={})
    monkeypatch.setattr(service, "completion_dates", lookup)
    db = MagicMock()
    monkeypatch.setattr(api, "db_manager", db)
    session = db.get_session.return_value.__enter__.return_value
    pitch = SimpleNamespace(id=uuid4(), user_id=uuid4(), work_id=uuid4(), status="Suggested", suggested_at=None)

    out = api._verdict(pitch.user_id, pitch.id, lambda s: pitch)

    assert out == {"pitch_id": str(pitch.id), "state": "none", "reason": None, "reason_choices": []}
    lookup.assert_not_called()
    # the title, the authors and the list entry: three statements, none of them history or the card's choices
    assert session.execute.call_count == 3
