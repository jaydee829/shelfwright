"""GH #285 at the database: a book looked up again with its author or title written differently
is the work the catalog already holds.

`enrich_fast` and the `enrich_and_persist_work` tool run for real against Postgres, with a fake
fast tier that WOULD answer with a record: if the lookup misses, the pass creates a second work
and the test fails on the rows. Each test asserts every row the pass can write (works, authors,
contributor links, editions, tropes and their links). Made-up books, except the published
titles of the required negative case."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text

from agentic_librarian.db.models import Author, Edition, Trope, Work, WorkContributor, WorkTrope
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.mcp import server as mcp_server

pytestmark = pytest.mark.db_integration

TITLE = "The Mercy of Tides"
AUTHOR = "Jamie S. A. Carrow"


class Catalog:
    """The fast tier: answers every request with a plain record, and remembers what was asked."""

    def __init__(self):
        self.asked: list[tuple[str, str]] = []

    def enrich(self, title, author, format="ebook", **kwargs):
        self.asked.append((title, author))
        return {
            "title": title,
            "contributors": [{"name": author, "role": "Author"}],
            "genres": ["fantasy"],
            "moods": [],
            "isbn_13": "9780000000024",
            "source_priority": ["HardcoverScout"],
        }


@pytest.fixture
def db(db_url, monkeypatch):
    manager = DatabaseManager(db_url)
    monkeypatch.setattr(two_phase, "db_manager", manager)
    yield manager
    manager.engine.dispose()


@pytest.fixture
def catalog(monkeypatch):
    fake = Catalog()
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: fake)
    return fake


@pytest.fixture
def engine(db_url):
    eng = create_engine(db_url)
    yield eng
    eng.dispose()


def _seed(manager, title: str = TITLE, author: str = AUTHOR):
    """One catalog work as an import and its deep pass leave it: an author, an edition with
    its ISBN, and a trope link."""
    with manager.get_session() as session:
        writer = session.query(Author).filter_by(name=author).first() or Author(name=author)
        work = Work(title=title, description="Stored description.", genres=["Fantasy"])
        session.add_all([writer, work])
        session.flush()
        session.add(WorkContributor(work_id=work.id, author_id=writer.id, role="Author"))
        session.add(Edition(work_id=work.id, format="ebook", isbn_13="9780000000017", page_count=412))
        trope = session.query(Trope).filter_by(name="Found Family").first() or Trope(name="Found Family")
        session.add(trope)
        session.flush()
        session.add(WorkTrope(work_id=work.id, trope_id=trope.id, relevance_score=0.9, justification="Stored."))
        session.flush()
        return work.id


def _state(engine) -> dict:
    """Every row the fast pass can write, column-explicit."""
    queries = {
        "works": "SELECT id, title, description, genres, moods, original_publication_year FROM works ORDER BY id",
        "authors": "SELECT id, name FROM authors ORDER BY id",
        "contributors": "SELECT work_id, author_id, role FROM work_contributors ORDER BY work_id, author_id, role",
        "editions": (
            "SELECT id, work_id, format, isbn_13, page_count, audio_minutes, publication_date FROM editions ORDER BY id"
        ),
        "tropes": "SELECT id, name FROM tropes ORDER BY id",
        "work_tropes": (
            "SELECT work_id, trope_id, relevance_score, justification FROM work_tropes ORDER BY work_id, trope_id"
        ),
    }
    with engine.connect() as connection:
        return {name: [tuple(row) for row in connection.execute(text(sql))] for name, sql in queries.items()}


# --- the author's name ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "asked_author", ["Jamie S.A. Carrow", "Jamie S A Carrow", "JAMIE SA CARROW", " jamie s. a. carrow. "]
)
def test_a_differently_punctuated_author_name_finds_the_existing_work(db, engine, catalog, asked_author):
    existing_id = _seed(db)
    before = _state(engine)

    assert two_phase.enrich_fast(TITLE, asked_author, "ebook") == (existing_id, False)

    assert catalog.asked == []  # found before any scout ran
    assert _state(engine) == before


def test_the_tool_returns_the_existing_work_id_and_queues_no_deep_pass(db, engine, catalog, monkeypatch):
    existing_id = _seed(db)
    before = _state(engine)
    queued = []
    monkeypatch.setattr(mcp_server, "enqueue_enrichment", lambda *args, **kwargs: queued.append(args))

    assert mcp_server.enrich_and_persist_work(TITLE, "Jamie S.A. Carrow") == str(existing_id)

    assert queued == []
    assert catalog.asked == []
    assert _state(engine) == before


def test_another_author_of_the_same_title_is_a_new_work(db, engine, catalog):
    existing_id = _seed(db)

    work_id, created = two_phase.enrich_fast(TITLE, "Rowan Pell", "ebook")

    assert created is True and work_id != existing_id
    state = _state(engine)
    assert sorted(title for _id, title, *_rest in state["works"]) == [TITLE, TITLE]
    assert sorted(name for _id, name in state["authors"]) == [AUTHOR, "Rowan Pell"]


# --- the title -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stored", "asked"),
    [
        ("Emberwing (The Cindermarch, #1)", "Emberwing"),
        ("Emberwing", "emberwing (The Cindermarch, #1)"),
        ("The Knave and the Tide  (The Stonewater Kingdom, #2)", "The Knave and the Tide"),
        ("Mr. Finch's 24-Hour Bookshop", "Mr Finch’s 24 Hour Bookshop"),
        ("火花", "  火花 "),
        # PR #295 review: pairs the rule accepts that the first version's SQL narrowing (the
        # title's ASCII letters and digits) kept out of the candidates. The first is the shape
        # of a real prod pair.
        ("Butcher & Blackbird (The Ruinous Love Trilogy, #1)", "Butcher and Blackbird"),
        ("The Road of Bones (Tundra, #1)", "Road of Bones"),
        ("Les Misérables", "Les Miserables"),
    ],
)
def test_a_series_label_or_punctuation_in_the_title_finds_the_existing_work(db, engine, catalog, stored, asked):
    existing_id = _seed(db, title=stored)
    before = _state(engine)

    assert two_phase.enrich_fast(asked, "Jamie S.A. Carrow", "ebook") == (existing_id, False)

    assert catalog.asked == []
    assert _state(engine) == before


@pytest.mark.parametrize(
    ("stored", "asked"),
    [
        ("Mistborn", "Mistborn: Secret History"),
        ("Mistborn: Secret History", "Mistborn"),
        ("Emberwing (The Cindermarch, #1)", "Emberwing (The Cindermarch, #2)"),
    ],
)
def test_a_subtitle_or_another_volume_is_a_new_work_by_the_same_author(db, engine, catalog, stored, asked):
    """Two different books by one author: the second is created, on the author row that exists."""
    existing_id = _seed(db, title=stored, author="Brandon Sanderson")
    before = _state(engine)

    work_id, created = two_phase.enrich_fast(asked, "Brandon Sanderson", "ebook")

    assert created is True and work_id != existing_id
    assert catalog.asked == [(asked, "Brandon Sanderson")]
    after = _state(engine)
    assert sorted(title for _id, title, *_rest in after["works"]) == sorted([stored, asked])
    assert after["authors"] == before["authors"]  # no second author row
    # The stored work keeps its rows as they were.
    for table in ("works", "contributors", "editions", "work_tropes"):
        assert [row for row in after[table] if existing_id in row] == before[table]


def test_the_bare_title_resolves_to_the_bare_work_while_the_catalog_holds_both(db, engine, catalog):
    """The pairs prod holds until they are merged: each spelling keeps resolving to its own
    work, whatever order the rows come back in."""
    labelled_id = _seed(db, title="Emberwing (The Cindermarch, #1)")
    bare_id = _seed(db, title="Emberwing")
    before = _state(engine)

    assert two_phase.enrich_fast("emberwing", "Jamie S.A. Carrow", "ebook") == (bare_id, False)
    assert two_phase.enrich_fast("Emberwing (The Cindermarch, #1)", AUTHOR, "ebook") == (labelled_id, False)

    assert catalog.asked == []
    assert _state(engine) == before


def test_a_second_request_for_a_new_book_in_another_spelling_finds_the_first(db, engine, catalog):
    """What the Librarian did in the eval runs: the same new book asked for twice in one
    conversation, punctuated differently. One work, one author row."""
    first_id, first_created = two_phase.enrich_fast(TITLE, "Jamie S.A. Carrow", "ebook")
    after_first = _state(engine)

    assert two_phase.enrich_fast(f"{TITLE} (Saltmarsh, #1)", AUTHOR, "ebook") == (first_id, False)

    assert first_created is True
    assert catalog.asked == [(TITLE, "Jamie S.A. Carrow")]
    assert _state(engine) == after_first
    assert [name for _id, name in after_first["authors"]] == ["Jamie S.A. Carrow"]


def test_an_accent_or_spacing_in_the_stored_author_name_finds_the_existing_work(db, engine, catalog):
    """PR #295 review: every author name is folded in Python, so the stored spelling may
    differ by what SQL could not fold."""
    existing_id = _seed(db, author="Zoë Okafor-Reyes")
    _seed(db, title="Another Book", author="Rowan Pell")
    before = _state(engine)

    assert two_phase.enrich_fast(TITLE, "Zoe Okafor Reyes", "ebook") == (existing_id, False)
    assert two_phase.enrich_fast(TITLE, "ZOE OKAFORREYES", "ebook") == (existing_id, False)

    assert catalog.asked == []
    assert _state(engine) == before


def test_two_spellings_of_a_new_book_end_as_one_work(db, engine, catalog):
    """PR #295 review: the re-check under the creation lock runs the same lookup, so the
    spellings the first version's SQL kept apart ("&" and "and", a leading article, an accent)
    must find the work the first request made."""
    first_id, created = two_phase.enrich_fast("Butcher & Blackbird (The Ruinous Love Trilogy, #1)", AUTHOR, "ebook")
    after_first = _state(engine)

    for title in ("Butcher and Blackbird", "The Butcher and Blackbird", "butcher & blackbird"):
        assert two_phase.enrich_fast(title, "Jamie S.A. Carrow", "ebook") == (first_id, False)

    assert created is True
    assert len(catalog.asked) == 1
    assert _state(engine) == after_first


def test_the_lookup_matches_a_role_only_when_asked_to(db):
    """The eval seeding asks for a contributor credited as Author; the app takes any credit."""
    with db.get_session() as session:
        writer = Author(name="Rowan Pell")
        work = Work(title="Translated Tides")
        session.add_all([writer, work])
        session.flush()
        session.add(WorkContributor(work_id=work.id, author_id=writer.id, role="Translator"))
        session.flush()
        work_id = work.id

    with db.get_session() as session:
        assert two_phase.find_existing_works(session, "translated tides", "Rowan Pell") == [work_id]
        assert two_phase.find_existing_works(session, "translated tides", "Rowan Pell", role="Author") == []
        assert two_phase.find_existing_works(session, "translated tides", "Nobody") == []
        assert two_phase.find_existing_works(session, "translated tides", "  ") == []


def test_the_author_spelled_as_asked_is_the_one_whose_book_is_returned(db, engine, catalog):
    """PR #295 re-review: two authors whose names fold alike, each with a book of this title.
    The ids are random, so this passes by luck half the time on the old ranking; the unit test
    drives both id orders."""
    the_others = _seed(db, title="Autumn", author="A. Li Smith")
    hers = _seed(db, title="Autumn", author="Ali Smith")
    before = _state(engine)

    assert two_phase.enrich_fast("autumn!", "  ali   SMITH ", "ebook") == (hers, False)
    assert two_phase.enrich_fast("Autumn", "a. li smith", "ebook") == (the_others, False)

    assert catalog.asked == []
    assert _state(engine) == before
