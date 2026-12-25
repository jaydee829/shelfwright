"""GH #241 at the database: an impossible publication date is stored as no date, and the rest of
the row is stored all the same.

`persist_enriched_work` and `ScoutManager.enrich` run for real against Postgres. Each test reads
back every column the row promised: the work's year, and the edition's date, ISBN and pages.
"Today" is fixed."""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import create_engine, text

from agentic_librarian.core import publication_dates
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl.persist import persist_enriched_work
from agentic_librarian.scouts import metadata_scout as md_scout

pytestmark = pytest.mark.db_integration

TODAY = date(2026, 12, 23)


class _NullManager:
    def standardize_trope(self, *a, **k):
        return None

    def get_or_create_fallback_trope(self, *a, **k):
        return None


@pytest.fixture(autouse=True)
def _frozen_today(monkeypatch):
    monkeypatch.setattr(publication_dates, "_today", lambda: TODAY)


@pytest.fixture
def engine(db_url):
    eng = create_engine(db_url)
    yield eng
    eng.dispose()


def _row(**fields) -> dict:
    return {
        "Title": "Meditations",
        "Author_1": "Marcus Aurelius",
        "format": "ebook",
        "skip_enrichment": False,
        "date_completed": None,
        "write_fallback_tropes": False,
        "source_priority": ["HardcoverScout"],
        "isbn_13": "9780000000017",
        "page_count": 254,
        **fields,
    }


def _persist(db_url, row: dict) -> None:
    manager = DatabaseManager(db_url)
    try:
        with manager.get_session() as session:
            assert persist_enriched_work(session, row, _NullManager()) is not None
    finally:
        manager.engine.dispose()


def _stored(engine) -> list[tuple]:
    sql = (
        "SELECT w.title, w.original_publication_year, e.format, e.isbn_13, e.page_count, e.publication_date "
        "FROM works w JOIN editions e ON e.work_id = w.id ORDER BY w.title, e.format"
    )
    with engine.connect() as connection:
        return [tuple(r) for r in connection.execute(text(sql))]


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("2019-12-16", date(2019, 12, 16)),
        (date(2019, 12, 16), date(2019, 12, 16)),
        ("2027-06-01", date(2027, 6, 1)),  # a pre-order
        ("2034-10-10", None),
        ("0006-01-01", None),
        ("0180-01-01", None),
        ("06.05.2025", None),  # before the guard, text like this failed the whole write
        (float("nan"), None),
    ],
)
def test_the_edition_is_stored_with_a_plausible_date_or_none(db_url, engine, given, stored):
    _persist(db_url, _row(original_publication_year=180, publication_date=given))

    # The ancient work year stays whatever became of the edition's date.
    assert _stored(engine) == [("Meditations", 180, "ebook", "9780000000017", 254, stored)]


@pytest.mark.parametrize(("year", "stored"), [(2034, None), (2027, 2027), (-380, -380), (float("nan"), None)])
def test_a_work_year_past_the_horizon_is_stored_as_none(db_url, engine, year, stored):
    _persist(db_url, _row(original_publication_year=year, publication_date="2019-12-16"))

    assert _stored(engine) == [("Meditations", stored, "ebook", "9780000000017", 254, date(2019, 12, 16))]


def test_a_later_pass_does_not_bring_a_refused_year_or_date_in(db_url, engine):
    """The deep pass re-persists the same work: a future year must not replace the stored
    one, and the existing edition keeps its date."""
    _persist(db_url, _row(original_publication_year=180, publication_date="2019-12-16"))

    _persist(db_url, _row(original_publication_year=2034, publication_date="2034-10-10"))

    assert _stored(engine) == [("Meditations", 180, "ebook", "9780000000017", 254, date(2019, 12, 16))]


def test_scouted_dates_reach_the_row_only_when_plausible(db_url, engine):
    """From the scouts' merge to the row: the first source's impossible date and year are
    dropped, the second source's are stored."""

    def scout(name: str, **record):
        def search(self, title, author, **kwargs):
            return {"title": title, "contributors": [{"name": author, "role": "Author"}], **record}

        return type(name, (md_scout.BaseScout,), {"search": search})()

    manager = md_scout.ScoutManager()
    manager.register_scout(
        scout("HardcoverScout", publication_date="2034-10-10", original_publication_date="2034-10-10"), priority=1
    )
    manager.register_scout(
        scout("OpenLibraryScout", publication_date="2019-12-16", original_publication_date="0180", page_count=254),
        priority=2,
    )
    enriched = manager.enrich("Meditations", "Marcus Aurelius", format="ebook")

    assert enriched["source_priority"] == ["HardcoverScout", "OpenLibraryScout"]

    _persist(db_url, _row(**enriched))

    assert _stored(engine) == [("Meditations", 180, "ebook", "9780000000017", 254, date(2019, 12, 16))]
