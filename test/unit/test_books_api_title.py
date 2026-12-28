"""POST /books says which book the read went on (GH #300): a book held under its other title is in
the reader's History under that one. Routes against Postgres: test/integration/test_books_api.py."""

from __future__ import annotations

from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from agentic_librarian.api import books
from agentic_librarian.api.auth import AuthenticatedUser


@pytest.mark.parametrize(
    ("stored", "said"),
    [
        ("Midnight Riot", "Midnight Riot"),
        ("Rivers of London", "Rivers of London"),
        # The same title to the lookup: the reader's own words are kept, as before.
        ("Rivers of London (Rivers of London, #1)", "Rivers of London"),
        (None, "Rivers of London"),
    ],
)
def test_the_answer_names_the_book_the_read_is_on(monkeypatch, stored, said):
    work_id, logged = uuid4(), MagicMock()
    logged.return_value = {"read_number": 1, "already_logged": False, "pick_resolved": False, "title": stored}
    monkeypatch.setattr(books.two_phase, "enrich_fast", lambda *a: (work_id, False))
    monkeypatch.setattr(books.two_phase, "add_read_event", logged)
    monkeypatch.setattr(books, "enqueue_enrichment", lambda *a, **k: pytest.fail("a held book needs no deep pass"))
    user = AuthenticatedUser(id=uuid4(), email="reader@example.com")

    answer = books.add_book(books.AddBookRequest(title="Rivers of London", author="Ben Aaronovitch"), user)

    assert (answer["title"], answer["work_id"], answer["enrichment_enqueued"]) == (said, str(work_id), False)
    assert logged.call_args.args == (work_id,)
