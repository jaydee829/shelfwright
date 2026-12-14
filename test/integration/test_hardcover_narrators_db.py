"""GH #193: Hardcover's audio edition credits reach the database as EDITION narrators.

Before, a Hardcover "Narrator" credit (book-level, the only kind the scout read) went into
`contributors`, which persist stores as a work credit, while edition narrators came only from
the now-removed Custom Search scout. This drives the real ScoutManager merge and the real
persist with a replayed Hardcover answer."""

from __future__ import annotations

import pytest

from agentic_librarian.db.models import Edition, Narrator, Work
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.etl.persist import persist_enriched_work
from agentic_librarian.scouts import metadata_scout as md_scout
from agentic_librarian.scouts.trope_manager import TropeManager

TITLE = "Whispers Under Ground"
AUTHOR = "Ben Aaronovitch"
EDITION_NARRATOR = "Kobna Holdbrook-Smith"
BOOK_LEVEL_NARRATOR = "A Book Level Reader"


def _hardcover_answers() -> list[dict]:
    """Search, then book: shapes as Hardcover sent them in the 2026-12-14 trial."""
    search = {
        "data": {
            "search": {
                "results": {
                    "hits": [
                        {"document": {"id": "432534", "title": TITLE, "author_names": [AUTHOR], "users_read_count": 9}}
                    ]
                }
            }
        }
    }
    audible = {
        "title": TITLE,
        "isbn_13": "9781780628493",
        "edition_format": "Audible",
        "pages": None,
        "audio_seconds": 36720,
        "release_date": "2012-07-26",
        "users_count": 3,
        "country": None,
        "language": {"code2": "en"},
        "reading_format": {"format": "Listened"},
        "contributions": [
            {"author": {"name": AUTHOR}, "contribution": "Author"},
            {"author": {"name": EDITION_NARRATOR}, "contribution": "Narrator"},
        ],
    }
    book = {
        "title": TITLE,
        "description": "The third Rivers of London novel.",
        "pages": 432,
        "release_date": "2012-07-26",
        "contributions": [
            {"author": {"name": AUTHOR}, "contribution": "Author"},
            # A book-level narrator credit: it must become neither a work credit nor, while the
            # edition credits its own narrator, an edition narrator.
            {"author": {"name": BOOK_LEVEL_NARRATOR}, "contribution": "Narrator"},
        ],
        "moods": [],
        "genres": [],
        "editions": [audible],
        "audio_editions": [audible],
    }
    return [search, {"data": {"books": [book]}}]


@pytest.mark.db_integration
def test_hardcover_narrators_land_on_the_audiobook_edition_not_the_work(db_url, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    hardcover = md_scout.HardcoverScout(api_key="replayed")
    answers = _hardcover_answers()
    monkeypatch.setattr(hardcover, "_make_request", lambda method, url, **kwargs: answers.pop(0))
    manager = md_scout.ScoutManager()
    manager.register_scout(hardcover, priority=1)

    # The fast pass's own row builder; no fallback tropes, so no embedding is needed.
    row = two_phase._run_scouts(manager, title=TITLE, author=AUTHOR, fmt="audiobook", write_fallback_tropes=False)
    assert row is not None

    dbm = DatabaseManager(db_url)
    with dbm.get_session() as session:
        work = persist_enriched_work(session, row, TropeManager(session=session))
        session.flush()
        work_id = work.id

    with dbm.get_session() as session:
        work = session.get(Work, work_id)
        assert {(c.author.name, c.role) for c in work.contributors} == {(AUTHOR, "Author")}
        (edition,) = session.query(Edition).filter_by(work_id=work_id).all()
        assert edition.format == "audiobook"
        assert [n.name for n in edition.narrators] == [EDITION_NARRATOR]
        assert edition.audio_minutes == 612
        assert edition.isbn_13 == "9781780628493"
        # Nothing of the book-level credit was stored anywhere.
        assert session.query(Narrator).filter_by(name=BOOK_LEVEL_NARRATOR).count() == 0
