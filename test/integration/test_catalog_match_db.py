"""GH #285 at the database: a book looked up again with its author or title written differently
is the work the catalog already holds.

`enrich_fast` and the `enrich_and_persist_work` tool run for real against Postgres, with a fake
fast tier that WOULD answer with a record: if the lookup misses, the pass creates a second work
and the test fails on the rows. Each test asserts every row the pass can write (works, authors,
contributor links, editions, tropes and their links). Made-up books, except the published
titles of the required negative case."""

from __future__ import annotations

from datetime import date, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user
from agentic_librarian.db.models import (
    Author,
    Edition,
    ReadingHistory,
    Trope,
    User,
    Work,
    WorkContributor,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.mcp import server as mcp_server
from agentic_librarian.scouts import metadata_scout as md_scout

pytestmark = pytest.mark.db_integration

TITLE = "The Mercy of Tides"
AUTHOR = "Jamie S. A. Carrow"


class Catalog:
    """The fast tier: answers every request with a plain record, and remembers what was asked."""

    def __init__(self):
        self.asked: list[tuple[str, str]] = []
        # What the merge adds for a book the sources know under other titles (GH #285).
        self.other_titles: list[str] = []
        self.also_credited: list[str] = []

    def enrich(self, title, author, format="ebook", **kwargs):
        self.asked.append((title, author))
        record = {
            "title": title,
            "contributors": [{"name": name, "role": "Author"} for name in (author, *self.also_credited)],
            "genres": ["fantasy"],
            "moods": [],
            "isbn_13": "9780000000024",
            "source_priority": ["HardcoverScout"],
        }
        return {**record, "other_titles": list(self.other_titles)} if self.other_titles else record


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
        # A kind-of-book label, the shape of prod's "First Lie Wins" / "First Lie Wins: A Novel".
        ("First Lie Told: A Novel", "First Lie Told"),
        ("First Lie Told", "First Lie Told: A Novel"),
        ("First Lie Told: A Novel (The Cindermarch, #1)", "first lie told"),
        ("First Lie Told - Stories", "First Lie Told"),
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
        # The closed list that drops ": A Novel" drops this label too; it is another book.
        ("Emberwing", "Emberwing: A Graphic Novel"),
        ("Emberwing: A Graphic Novel", "Emberwing"),
        ("Emberwing: A Graphic Novel", "Emberwing: A Novel"),
        # PR #306 review: labels off the lookup's exact list, and label against label.
        ("Emberwing", "Emberwing: A Prequel Novella"),
        ("Emberwing: Special Edition", "Emberwing"),
        ("Emberwing: A Star Wars Story", "Emberwing"),
        ("Emberwing: A Novel", "Emberwing: A Memoir"),
        ("Emberwing (The Cindermarch, #1)", "Emberwing: A Novel"),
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


# --- a book published under two titles ---------------------------------------------------------------

UK, US = "The Lantern Tide", "Midnight Ferry"


@pytest.mark.parametrize(("stored", "asked"), [(US, UK), (UK, US), (f"{US} (Low Tide, #1)", UK)])
def test_a_book_stored_under_its_other_title_is_found_after_the_scouts(db, engine, catalog, stored, asked):
    """The first lookup cannot know the other title; the scouts' accepted records name it, and
    the re-check under the creation lock finds the stored work. Nothing is written."""
    existing_id = _seed(db, title=stored)
    catalog.other_titles = ["Die Laternenflut", US, UK]
    before = _state(engine)

    assert two_phase.enrich_fast(asked, "Jamie S.A. Carrow", "ebook") == (existing_id, False)

    assert catalog.asked == [(asked, "Jamie S.A. Carrow")]  # the scouts did run
    assert _state(engine) == before


def test_a_new_book_asked_for_under_each_of_its_titles_is_one_work(db, engine, catalog):
    catalog.other_titles = [US, UK]
    first_id, created = two_phase.enrich_fast(UK, AUTHOR, "ebook")
    after_first = _state(engine)

    assert two_phase.enrich_fast(US, "Jamie S.A. Carrow", "ebook") == (first_id, False)

    assert created is True
    assert [title for _id, title, *_rest in after_first["works"]] == [UK]  # stored as asked for
    assert _state(engine) == after_first


@pytest.mark.parametrize("stored", ["Midnight Ferry: The Crossing", "Midnight Ferry 2", "Midnight"])
def test_another_book_whose_title_only_begins_like_the_other_title_is_left_alone(db, engine, catalog, stored):
    existing_id = _seed(db, title=stored)
    catalog.other_titles = [US]
    before = _state(engine)

    work_id, created = two_phase.enrich_fast(UK, AUTHOR, "ebook")

    assert created is True and work_id != existing_id
    after = _state(engine)
    assert sorted(title for _id, title, *_rest in after["works"]) == sorted([stored, UK])
    assert after["authors"] == before["authors"]
    for table in ("works", "contributors", "editions", "work_tropes"):
        assert [row for row in after[table] if existing_id in row] == before[table]


def test_the_other_title_of_another_authors_book_is_not_this_book(db, engine, catalog):
    existing_id = _seed(db, title=US, author="Rowan Pell")
    catalog.other_titles = [US]

    work_id, created = two_phase.enrich_fast(UK, AUTHOR, "ebook")

    assert created is True and work_id != existing_id


class SplitTitleSource(md_scout.BaseScout):
    """A catalog source that gives a subtitle apart from the title, as Google Books and Open
    Library do: asked for "Mistborn: Secret History" it answers title "Mistborn", subtitle
    "Secret History"."""

    catalog_record = True

    def search(self, title, author, **kwargs):
        head, _colon, subtitle = title.partition(": ")
        return {
            "title": head,
            "subtitle": subtitle,
            "contributors": [{"name": author, "role": "Author"}],
            "genres": ["fantasy"],
            "moods": [],
            "page_count": 160,
        }


def test_a_subtitled_book_is_not_attached_to_the_book_whose_title_it_begins_with(db, engine, monkeypatch):
    """PR #306 review (a), HIGH, with the REAL scout merge and `record_guard.other_titles` (the
    cases above hand `other_titles` in ready-made): the source's bare `title` field was offered
    as another title, and the request for the novella was attached to the stored novel. As on
    main, a new work is created and the stored one is untouched."""
    existing_id = _seed(db, title="Mistborn", author="Brandon Sanderson")
    before = _state(engine)
    scouts = md_scout.ScoutManager()
    scouts.register_scout(SplitTitleSource(), priority=1)
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: scouts)

    work_id, created = two_phase.enrich_fast("Mistborn: Secret History", "Brandon Sanderson", "ebook")

    assert created is True and work_id != existing_id
    after = _state(engine)
    assert sorted(title for _id, title, *_rest in after["works"]) == ["Mistborn", "Mistborn: Secret History"]
    assert after["authors"] == before["authors"]
    for table in ("works", "contributors", "editions", "work_tropes"):
        assert [row for row in after[table] if existing_id in row] == before[table]


# --- the author row a new book is credited to ------------------------------------------------------


@pytest.mark.parametrize(
    ("stored_author", "asked_author"),
    [("C.G. Drewe", "CG Drewe"), ("CG Drewe", "C. G. Drewe"), ("Odile Le Marchant", "Odile LeMarchant")],
)
def test_a_new_book_by_an_author_spelled_another_way_is_credited_to_the_existing_row(
    db, engine, catalog, stored_author, asked_author
):
    """Before: a second author row beside the first, one per spelling. Now the new book's
    contributor link points at the existing row, whose stored name is unchanged."""
    existing_id = _seed(db, author=stored_author)
    before = _state(engine)
    ((author_id, _name),) = before["authors"]

    work_id, created = two_phase.enrich_fast("A Second Book", asked_author, "ebook")

    assert created is True and work_id != existing_id
    after = _state(engine)
    assert after["authors"] == [(author_id, stored_author)]
    assert [row for row in after["contributors"] if row[0] == work_id] == [(work_id, author_id, "Author")]
    assert [row for row in after["contributors"] if row[0] == existing_id] == [(existing_id, author_id, "Author")]
    assert sorted(title for _id, title, *_rest in after["works"]) == ["A Second Book", TITLE]


def test_two_spellings_of_one_author_in_one_record_are_one_credit(db, engine, catalog):
    """Two sources spell the author differently and the merge keeps both names: one stored
    author, one link, no contributor-key violation."""
    _seed(db, author="C.G. Drewe")
    ((author_id, _name),) = _state(engine)["authors"]
    catalog.also_credited = ["CG Drewe", "c.g. drewe"]

    work_id, created = two_phase.enrich_fast("A Second Book", "C. G. Drewe", "ebook")

    assert created is True
    after = _state(engine)
    assert after["authors"] == [(author_id, "C.G. Drewe")]
    assert [row for row in after["contributors"] if row[0] == work_id] == [(work_id, author_id, "Author")]


def test_an_author_two_rows_answer_to_gets_a_row_of_its_own_as_before(db, engine, catalog):
    """Never a guess between two rows: the reviewed author repair merges them."""
    _seed(db, author="C.G. Drewe")
    _seed(db, title="Another Book", author="CG Drewe")
    before = _state(engine)

    work_id, created = two_phase.enrich_fast("A Third Book", "C. G. Drewe", "ebook")

    assert created is True
    after = _state(engine)
    assert sorted(name for _id, name in after["authors"]) == ["C. G. Drewe", "C.G. Drewe", "CG Drewe"]
    (new_author,) = [author_id for author_id, name in after["authors"] if name == "C. G. Drewe"]
    assert [row for row in after["contributors"] if row[0] == work_id] == [(work_id, new_author, "Author")]
    assert [row for row in after["contributors"] if row[0] != work_id] == before["contributors"]


@pytest.mark.parametrize(
    ("stored_author", "asked_author"),
    [
        ("C.G. Drewe", "C.J. Drewe"),  # another initial
        # PR #306 review: one author to the lookup's fold; not to the rule that shares a row.
        ("J. O. Walton", "Jo Walton"),
        ("A. Li Smith", "Ali Smith"),
        ("Renée Ostrander", "Renee Ostrander"),
    ],
)
def test_a_name_that_is_not_the_stored_one_respaced_gets_a_row_of_its_own(
    db, engine, catalog, stored_author, asked_author
):
    existing_id = _seed(db, author=stored_author)
    before = _state(engine)

    work_id, created = two_phase.enrich_fast("A Second Book", asked_author, "ebook")

    assert created is True and work_id != existing_id
    after = _state(engine)
    assert sorted(name for _id, name in after["authors"]) == sorted([stored_author, asked_author])
    (new_author,) = [author_id for author_id, name in after["authors"] if name == asked_author]
    assert [row for row in after["contributors"] if row[0] == work_id] == [(work_id, new_author, "Author")]
    assert [row for row in after["contributors"] if row[0] == existing_id] == before["contributors"]


# --- check_reading_history reads the reader's history by the same rule ------------------------------


@pytest.fixture
def tools(db, monkeypatch):
    monkeypatch.setattr(mcp_server, "db_manager", db)
    return mcp_server


def _read(manager, work_id, *, on: date, rating=None, fmt="ebook", user_id=DEFAULT_USER_ID) -> None:
    with manager.get_session() as session:
        edition = session.query(Edition).filter_by(work_id=work_id, format=fmt).first()
        if edition is None:
            edition = Edition(work_id=work_id, format=fmt)
            session.add(edition)
            session.flush()
        session.add(ReadingHistory(edition_id=edition.id, user_id=user_id, date_completed=on, user_rating=rating))


def _friend(manager):
    with manager.get_session() as session:
        friend = User(email=f"{uuid4()}@example.test")
        session.add(friend)
        session.flush()
        return friend.id


UNREAD = {"status": "Unread", "is_re_read_candidate": True}
LABELLED = "Emberwing (The Cindermarch, #1)"


@pytest.mark.parametrize(
    ("stored", "asked"), [(LABELLED, "Emberwing"), ("Emberwing", LABELLED), ("Emberwing: A Novel", "emberwing")]
)
def test_a_read_on_a_work_stored_in_another_form_of_its_title_is_found(db, tools, stored, asked):
    """An imported history stores "Title (Series, #1)"; asked for by the bare title the tool
    said Unread, and the book could be offered again."""
    work_id = _seed(db, title=stored)
    finished = date.today() - timedelta(days=400)
    _read(db, work_id, on=finished, rating=4)

    assert tools.check_reading_history(asked, "Jamie S.A. Carrow") == {
        "status": "Read",
        "title": stored,
        "date_completed": finished.isoformat(),
        "years_since_completion": round(400 / 365.25, 2),
        "is_re_read_candidate": False,
        "rating": 4,
        "times_read": 1,
    }


def test_history_on_both_works_of_a_duplicate_pair_is_counted_once_each(db, tools):
    bare, labelled = _seed(db, title="Emberwing"), _seed(db, title=LABELLED)
    today = date.today()
    long_ago, on_both, latest = (today - timedelta(days=n) for n in (1500, 900, 30))
    _read(db, bare, on=long_ago, rating=3)
    _read(db, bare, on=on_both)
    _read(db, labelled, on=on_both, rating=5)
    _read(db, labelled, on=latest, rating=5, fmt="audiobook")

    expected = {
        "status": "Read",
        "title": LABELLED,
        "date_completed": latest.isoformat(),
        "years_since_completion": round(30 / 365.25, 2),
        "is_re_read_candidate": False,
        "rating": 5,
        "times_read": 3,
    }
    assert tools.check_reading_history("Emberwing", AUTHOR) == expected
    assert tools.check_reading_history(LABELLED, "Jamie S.A. Carrow") == expected


@pytest.mark.parametrize(
    ("stored", "asked"),
    [("Mistborn: Secret History", "Mistborn"), ("Mistborn", "Mistborn: Secret History"), (LABELLED, "Emberwing 2")],
)
def test_a_read_of_another_book_by_the_author_is_not_this_book(db, tools, stored, asked):
    _read(db, _seed(db, title=stored), on=date.today(), rating=5)

    assert tools.check_reading_history(asked, AUTHOR) == UNREAD


def test_only_the_calling_readers_reads_count_on_every_matching_work(db, tools):
    """Reader isolation across the wider match: a friend's read on the labelled copy is not
    mine, and mine on the bare copy is not theirs."""
    bare, labelled = _seed(db, title="Emberwing"), _seed(db, title=LABELLED)
    friend = _friend(db)
    mine, theirs = date.today() - timedelta(days=1000), date.today() - timedelta(days=10)
    _read(db, bare, on=mine)
    _read(db, labelled, on=theirs, rating=2, user_id=friend)

    my_reply = tools.check_reading_history(LABELLED, AUTHOR)
    with as_user(friend):
        their_reply = tools.check_reading_history("Emberwing", AUTHOR)
    with as_user(_friend(db)):
        nobody = tools.check_reading_history("Emberwing", AUTHOR)

    assert (my_reply["title"], my_reply["date_completed"], my_reply["rating"], my_reply["times_read"]) == (
        "Emberwing",
        mine.isoformat(),
        None,
        1,
    )
    assert my_reply["is_re_read_candidate"] is True
    assert (their_reply["title"], their_reply["date_completed"], their_reply["rating"], their_reply["times_read"]) == (
        LABELLED,
        theirs.isoformat(),
        2,
        1,
    )
    assert nobody == UNREAD
