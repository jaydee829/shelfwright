"""GH #145, end to end at the database: what each ISBN writer stores when the scouts hand
back a record for another book. A real ScoutManager merges fake scout records, and the real
persist code writes the edition."""

from __future__ import annotations

import pytest

from agentic_librarian.db.models import Edition, Work
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.scouts import metadata_scout as md_scout

pytestmark = pytest.mark.db_integration

BOOK_1_ISBN = "9780000001451"
BOOK_2_ISBN = "9780000001452"
EARLIER_ISBN = "9780000001453"


class _FakeScout(md_scout.BaseScout):
    def __init__(self, data: dict):
        super().__init__()
        self.data = data

    def search(self, title, author, **kwargs):
        return dict(self.data)


def _manager(record: dict) -> md_scout.ScoutManager:
    manager = md_scout.ScoutManager()
    manager.register_scout(_FakeScout(record), priority=1)
    return manager


def _record(title: str, isbn: str, pages: int) -> dict:
    return {
        "title": title,
        "contributors": [{"name": "Casualfarmer", "role": "Author"}],
        "isbn_13": isbn,
        "page_count": pages,
        "description": f"About {title}.",
        "genres": {"fantasy"},
    }


BOOK_1 = _record("Beware of Chicken", BOOK_1_ISBN, 500)
BOOK_2 = _record("Beware of Chicken 2", BOOK_2_ISBN, 620)


@pytest.fixture
def manager(db_url, monkeypatch):
    db = DatabaseManager(db_url)
    monkeypatch.setattr(two_phase, "db_manager", db)
    yield db
    db.engine.dispose()


def _edition(db: DatabaseManager, work_id, fmt: str) -> dict:
    with db.get_session() as session:
        work = session.get(Work, work_id)
        edition = session.query(Edition).filter_by(work_id=work_id, format=fmt).one()
        return {
            "title": work.title,
            "description": work.description,
            "isbn_13": edition.isbn_13,
            "page_count": edition.page_count,
        }


@pytest.mark.parametrize(
    ("record", "expected_isbn"),
    [pytest.param(BOOK_1, None, id="record_is_book_1"), pytest.param(BOOK_2, BOOK_2_ISBN, id="record_is_the_book")],
)
def test_fast_pass_stores_the_isbn_only_of_the_book_asked_for(manager, monkeypatch, record, expected_isbn):
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _manager(record))

    work_id, created = two_phase.enrich_fast("Beware of Chicken 2", "Casualfarmer", "ebook")

    assert created is True
    assert _edition(manager, work_id, "ebook") == {
        "title": "Beware of Chicken 2",
        "description": record["description"],
        "isbn_13": expected_isbn,
        "page_count": record["page_count"],
    }
    with manager.get_session() as session:
        assert session.query(Edition).count() == 1


@pytest.mark.parametrize(
    ("record", "expected_isbn"),
    [
        pytest.param(BOOK_1, EARLIER_ISBN, id="record_is_book_1_keeps_what_was_stored"),
        pytest.param(BOOK_2, BOOK_2_ISBN, id="record_is_the_book"),
    ],
)
def test_completion_pass_stores_the_isbn_only_of_the_book_asked_for(manager, monkeypatch, record, expected_isbn):
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _manager({**BOOK_2, "isbn_13": EARLIER_ISBN}))
    work_id, _created = two_phase.enrich_fast("Beware of Chicken 2", "Casualfarmer", "ebook")
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: _manager(record))

    assert two_phase.complete_edition(work_id, "ebook") == "done"

    stored = _edition(manager, work_id, "ebook")
    assert stored["isbn_13"] == expected_isbn
    # Only the ISBN is guarded: the rest of the record still merges, as it did before.
    assert stored["page_count"] == record["page_count"]


def test_completion_pass_leaves_a_blank_isbn_blank_when_the_record_is_another_book(manager, monkeypatch):
    """The state the repair tool leaves behind: a later completion must not refill it wrongly."""
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _manager(BOOK_1))
    work_id, _created = two_phase.enrich_fast("Beware of Chicken 2", "Casualfarmer", "ebook")
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: _manager(BOOK_1))

    assert two_phase.complete_edition(work_id, "ebook") == "done"

    assert _edition(manager, work_id, "ebook")["isbn_13"] is None
