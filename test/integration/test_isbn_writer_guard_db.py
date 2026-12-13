"""GH #145, end to end at the database: what each writer stores when a catalog source hands
back a record for another book. A real ScoutManager merges fake scout records, and the real
persist code writes the work and the edition."""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import create_engine, text

from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.scouts import metadata_scout as md_scout

pytestmark = pytest.mark.db_integration

BOOK_1_ISBN = "9780000001451"
BOOK_2_ISBN = "9780000001452"
NEWER_ISBN = "9780000001453"


class _CatalogScout(md_scout.BaseScout):
    catalog_record = True

    def __init__(self, data: dict):
        super().__init__()
        self.data = data

    def search(self, title, author, **kwargs):
        return dict(self.data)


def _manager(*records: dict) -> md_scout.ScoutManager:
    manager = md_scout.ScoutManager()
    for priority, record in enumerate(records, start=1):
        manager.register_scout(_CatalogScout(record), priority=priority)
    return manager


BOOK_1 = {
    "title": "Beware of Chicken",
    "contributors": [
        {"name": "Casualfarmer", "role": "Author"},
        {"name": "Book One Illustrator", "role": "Illustrator"},
    ],
    "isbn_13": BOOK_1_ISBN,
    "page_count": 500,
    "audio_minutes": 900,
    "description": "About book one.",
    "genres": {"book-one-genre"},
    "moods": {"book-one-mood"},
    "publication_date": "2022-05-01",
    "original_publication_date": "2021-01-01",
}
BOOK_2 = {
    "title": "Beware of Chicken 2",
    "contributors": [{"name": "Casualfarmer", "role": "Author"}],
    "isbn_13": BOOK_2_ISBN,
    "page_count": 620,
    "description": "About book two.",
    "genres": {"fantasy"},
    "moods": {"cozy"},
    "publication_date": "2023-06-06",
    "original_publication_date": "2022-01-01",
}


@pytest.fixture
def manager(db_url, monkeypatch):
    db = DatabaseManager(db_url)
    monkeypatch.setattr(two_phase, "db_manager", db)
    yield db
    db.engine.dispose()


@pytest.fixture
def engine(db_url):
    eng = create_engine(db_url)
    yield eng
    eng.dispose()


def _catalog(engine) -> dict[str, list[dict]]:
    """Every row a scout record can reach, with every column."""
    with engine.connect() as connection:
        return {
            name: [dict(row) for row in connection.execute(text(f"SELECT * FROM {name} ORDER BY 1")).mappings()]
            for name in ("works", "editions", "authors", "work_contributors", "tropes", "work_tropes")
        }


def _stored(engine, work_id) -> dict:
    with engine.connect() as connection:
        work = connection.execute(text("SELECT * FROM works WHERE id = :id"), {"id": work_id}).mappings().one()
        edition = (
            connection.execute(text("SELECT * FROM editions WHERE work_id = :id"), {"id": work_id}).mappings().one()
        )
        contributors = connection.execute(
            text(
                "SELECT a.name, wc.role FROM work_contributors wc JOIN authors a ON a.id = wc.author_id "
                "WHERE wc.work_id = :id ORDER BY a.name"
            ),
            {"id": work_id},
        ).all()
    return {
        "title": work["title"],
        "description": work["description"],
        "genres": sorted(work["genres"] or []),
        "moods": sorted(work["moods"] or []),
        "original_publication_year": work["original_publication_year"],
        "contributors": [tuple(row) for row in contributors],
        "format": edition["format"],
        "isbn_13": edition["isbn_13"],
        "page_count": edition["page_count"],
        "audio_minutes": edition["audio_minutes"],
        "publication_date": edition["publication_date"],
    }


def _book_2_as_stored() -> dict:
    return {
        "title": "Beware of Chicken 2",
        "description": "About book two.",
        "genres": ["Fantasy"],
        "moods": ["Cozy"],
        "original_publication_year": 2022,
        "contributors": [("Casualfarmer", "Author")],
        "format": "ebook",
        "isbn_13": BOOK_2_ISBN,
        "page_count": 620,
        "audio_minutes": None,
        "publication_date": date(2023, 6, 6),
    }


def test_fast_pass_creates_nothing_when_the_only_record_is_another_book(manager, engine, monkeypatch):
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _manager(BOOK_1))
    before = _catalog(engine)

    assert two_phase.enrich_fast("Beware of Chicken 2", "Casualfarmer", "ebook") is None

    assert _catalog(engine) == before
    assert before["works"] == [] and before["editions"] == [] and before["authors"] == []


@pytest.mark.parametrize(
    "records",
    [pytest.param((BOOK_1, BOOK_2), id="first_source_wrong"), pytest.param((BOOK_2, BOOK_1), id="second_source_wrong")],
)
def test_fast_pass_stores_only_the_agreeing_sources_record(manager, engine, monkeypatch, records):
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _manager(*records))

    work_id, created = two_phase.enrich_fast("Beware of Chicken 2", "Casualfarmer", "ebook")

    assert created is True
    assert _stored(engine, work_id) == _book_2_as_stored()
    after = _catalog(engine)
    assert len(after["works"]) == 1 and len(after["editions"]) == 1
    assert [author["name"] for author in after["authors"]] == ["Casualfarmer"]


def test_completion_pass_leaves_a_correct_edition_alone_when_the_record_is_another_book(manager, engine, monkeypatch):
    """Before the guard, book 1's page count and ISBN overwrote the stored ones here."""
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _manager(BOOK_2))
    work_id, _created = two_phase.enrich_fast("Beware of Chicken 2", "Casualfarmer", "ebook")
    before = _catalog(engine)
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: _manager(BOOK_1))

    assert two_phase.complete_edition(work_id, "ebook") == "empty"

    assert _catalog(engine) == before
    assert _stored(engine, work_id) == _book_2_as_stored()


def test_completion_pass_merges_the_agreeing_sources_record(manager, engine, monkeypatch):
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _manager(BOOK_2))
    work_id, _created = two_phase.enrich_fast("Beware of Chicken 2", "Casualfarmer", "ebook")
    newer = {**BOOK_2, "isbn_13": NEWER_ISBN, "page_count": 624}
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: _manager(BOOK_1, newer))

    assert two_phase.complete_edition(work_id, "ebook") == "done"

    assert _stored(engine, work_id) == {**_book_2_as_stored(), "isbn_13": NEWER_ISBN, "page_count": 624}


# --- GH #201: the ISBN cross-check, end to end ----------------------------------------------------


class _Verifier(md_scout.BaseScout):
    """A source that only answers ISBN lookups (Open Library's place in the order)."""

    isbn_lookup_order = 0

    def __init__(self, answers: dict):
        super().__init__()
        self.answers = answers

    def search(self, title, author, **kwargs):
        return {}

    def lookup_isbn(self, isbn):
        return self.answers.get(isbn)


def _checked_manager(record: dict, answers: dict) -> md_scout.ScoutManager:
    manager = _manager(record)
    manager.register_scout(_Verifier(answers), priority=len(manager.scouts) + 1)
    return manager


BOOK_2_AT_ANOTHER_SOURCE = {"title": "Beware of Chicken 2", "contributors": [{"name": "Casualfarmer"}]}
BOOK_1_AT_ANOTHER_SOURCE = {"title": "Beware of Chicken", "contributors": [{"name": "Casualfarmer"}]}


@pytest.mark.parametrize(
    ("answers", "stored_isbn"),
    [
        pytest.param({BOOK_2_ISBN: BOOK_2_AT_ANOTHER_SOURCE}, BOOK_2_ISBN, id="confirmed"),
        pytest.param({}, BOOK_2_ISBN, id="unconfirmed_kept"),
        pytest.param({BOOK_2_ISBN: BOOK_1_AT_ANOTHER_SOURCE}, None, id="refuted_left_blank"),
    ],
)
def test_fast_pass_stores_the_cross_checked_isbn_and_the_rest_of_the_record(
    manager, engine, monkeypatch, answers, stored_isbn
):
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _checked_manager(BOOK_2, answers))

    work_id, created = two_phase.enrich_fast("Beware of Chicken 2", "Casualfarmer", "ebook")

    assert created is True
    assert _stored(engine, work_id) == {**_book_2_as_stored(), "isbn_13": stored_isbn}
    after = _catalog(engine)
    assert len(after["works"]) == 1 and len(after["editions"]) == 1


def test_completion_pass_keeps_the_stored_isbn_when_the_new_one_is_refuted(manager, engine, monkeypatch):
    """A refuted ISBN is not merged; the edition's stored one is not blanked either (the
    merge only fills or replaces with a value)."""
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _manager(BOOK_2))
    work_id, _created = two_phase.enrich_fast("Beware of Chicken 2", "Casualfarmer", "ebook")
    newer = {**BOOK_2, "isbn_13": NEWER_ISBN, "page_count": 624}
    monkeypatch.setattr(
        two_phase,
        "create_completion_scout_manager",
        lambda: _checked_manager(newer, {NEWER_ISBN: BOOK_1_AT_ANOTHER_SOURCE}),
    )

    assert two_phase.complete_edition(work_id, "ebook") == "done"

    assert _stored(engine, work_id) == {**_book_2_as_stored(), "page_count": 624}
