"""GH #193: Hardcover's audio edition credits reach the database as EDITION narrators.

Before, a Hardcover "Narrator" credit (book-level, the only kind the scout read) went into
`contributors`, which persist stores as a work credit, while edition narrators came only from
the now-removed Custom Search scout. This drives the real ScoutManager merge and the real
persist with a replayed Hardcover answer."""

from __future__ import annotations

import pytest

from agentic_librarian.db.models import Author, Edition, Narrator, Work, WorkContributor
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
    assert row["narrator_source"] == "catalog"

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
        # Nothing of the book-level credit was stored anywhere: no narrator, no author, no credit.
        assert session.query(Narrator).filter_by(name=BOOK_LEVEL_NARRATOR).count() == 0
        assert session.query(Author).filter_by(name=BOOK_LEVEL_NARRATOR).count() == 0
        assert session.query(WorkContributor).join(Author).filter(Author.name == BOOK_LEVEL_NARRATOR).count() == 0
        assert session.query(Author).filter_by(name=EDITION_NARRATOR).count() == 0


# --- catalog narrators win across passes (GH #193 review) --------------------------------------------


def _row(narrators: list[str], source: str | None, **extra) -> dict:
    return {
        "Title": TITLE,
        "Author_1": AUTHOR,
        "format": "audiobook",
        "skip_enrichment": False,
        "date_completed": None,
        "contributors": [{"name": AUTHOR, "role": "Author"}],
        "narrator_names": narrators,
        "narrator_source": source,
        "write_fallback_tropes": False,
        **extra,
    }


def _persist(dbm: DatabaseManager, row: dict):
    with dbm.get_session() as session:
        work = persist_enriched_work(session, row, TropeManager(session=session))
        session.flush()
        return work.id


def _stored_narrators(dbm: DatabaseManager, work_id) -> list[str]:
    with dbm.get_session() as session:
        (edition,) = session.query(Edition).filter_by(work_id=work_id).all()
        return sorted(n.name for n in edition.narrators)


@pytest.mark.db_integration
def test_a_later_model_pass_never_adds_to_catalog_narrators(db_url, monkeypatch):
    # The fast pass stores Hardcover's narrator; the deep pass's DirectKnowledgeScout then names
    # another from memory (seen live: "Joe Eyre" for Paul Boehmer's "Assassin's Apprentice").
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    dbm = DatabaseManager(db_url)

    work_id = _persist(dbm, _row([EDITION_NARRATOR], "catalog"))
    assert _persist(dbm, _row(["Joe Eyre"], "model")) == work_id

    assert _stored_narrators(dbm, work_id) == [EDITION_NARRATOR]
    with dbm.get_session() as session:
        assert session.query(Narrator).filter_by(name="Joe Eyre").count() == 0


@pytest.mark.db_integration
def test_model_narrators_fill_an_edition_that_has_none(db_url, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    dbm = DatabaseManager(db_url)

    work_id = _persist(dbm, _row([], None))  # fast pass: Hardcover credited no narrator
    assert _stored_narrators(dbm, work_id) == []
    _persist(dbm, _row(["Joe Eyre"], "model"))

    assert _stored_narrators(dbm, work_id) == ["Joe Eyre"]


@pytest.mark.db_integration
def test_model_narrators_go_on_a_new_edition(db_url, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    dbm = DatabaseManager(db_url)

    work_id = _persist(dbm, _row(["Joe Eyre"], "model"))

    assert _stored_narrators(dbm, work_id) == ["Joe Eyre"]


@pytest.mark.db_integration
def test_catalog_narrators_still_add_to_an_edition_with_narrators(db_url, monkeypatch):
    # Which source stored the existing names is not recorded, so a catalog answer adds to them.
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    dbm = DatabaseManager(db_url)

    work_id = _persist(dbm, _row(["Joe Eyre"], "model"))
    _persist(dbm, _row([EDITION_NARRATOR], "catalog"))

    assert _stored_narrators(dbm, work_id) == sorted(["Joe Eyre", EDITION_NARRATOR])


@pytest.mark.db_integration
def test_a_spelling_variant_reuses_the_narrator_row_and_the_edition_keeps_one_narrator(db_url, monkeypatch):
    # GH #236: Hardcover writes "Kobna Holdbrook-Smith"; a model or a CSV writes it unhyphenated.
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    dbm = DatabaseManager(db_url)

    work_id = _persist(dbm, _row([EDITION_NARRATOR], "catalog"))
    _persist(dbm, _row(["kobna holdbrook smith", "Kobna Holdbrook–Smith"], None))

    assert _stored_narrators(dbm, work_id) == [EDITION_NARRATOR]
    with dbm.get_session() as session:
        assert [n.name for n in session.query(Narrator).all()] == [EDITION_NARRATOR]
        (edition,) = session.query(Edition).filter_by(work_id=work_id).all()
        # The rest of the edition is untouched by the second pass's narrators.
        assert edition.format == "audiobook"
        assert edition.isbn_13 is None


@pytest.mark.db_integration
def test_a_variant_on_another_book_reuses_the_row_and_a_namesake_does_not(db_url, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    dbm = DatabaseManager(db_url)
    first = _persist(dbm, _row([EDITION_NARRATOR], "catalog"))
    second = _persist(
        dbm,
        {
            **_row(["Kobna Holdbrook Smith", "Jane Holdbrook-Smith"], "catalog"),
            "Title": "Foxglove Summer",
            "contributors": [{"name": AUTHOR, "role": "Author"}],
        },
    )

    assert first != second
    assert _stored_narrators(dbm, second) == ["Jane Holdbrook-Smith", EDITION_NARRATOR]
    with dbm.get_session() as session:
        assert sorted(n.name for n in session.query(Narrator).all()) == ["Jane Holdbrook-Smith", EDITION_NARRATOR]


@pytest.mark.db_integration
def test_placeholder_narrators_are_never_stored(db_url, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    dbm = DatabaseManager(db_url)

    work_id = _persist(dbm, _row(["Full Cast", "Various Narrators", EDITION_NARRATOR, "Unknown"], "catalog"))

    assert _stored_narrators(dbm, work_id) == [EDITION_NARRATOR]
    with dbm.get_session() as session:
        assert (
            session.query(Narrator).filter(Narrator.name.in_(["Full Cast", "Various Narrators", "Unknown"])).count()
            == 0
        )


@pytest.mark.db_integration
def test_the_completion_pass_keeps_catalog_narrators_over_a_model(db_url, monkeypatch):
    """two_phase.complete_edition merges straight onto the edition; the same rule holds."""
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    dbm = DatabaseManager(db_url)
    work_id = _persist(dbm, _row([EDITION_NARRATOR], "catalog"))

    class _Completion:
        def enrich(self, title, author, format="Paperback", **kwargs):
            return {"narrator_names": ["Joe Eyre"], "narrator_source": "model", "source_priority": ["X"]}

    monkeypatch.setattr(two_phase, "db_manager", dbm)
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: _Completion())
    monkeypatch.setattr(two_phase, "_request_style_scout", lambda work_id: None)

    assert two_phase.complete_edition(work_id, "audiobook") == "done"
    assert _stored_narrators(dbm, work_id) == [EDITION_NARRATOR]
