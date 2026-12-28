"""Rating past books against a real database (GH #334, ADR-121): which books come up and in what
order, skips, clearing, and what a rating changes for the reader profile. Made-up readers."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, insert, select, text
from sqlalchemy.dialects import postgresql

from agentic_librarian.api import history_reads
from agentic_librarian.api import main as api_main
from agentic_librarian.api.auth import AuthenticatedUser, get_current_user
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID
from agentic_librarian.db.models import Author, Edition, ReadingHistory, User, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.reader_profile import ranking, reads

pytestmark = pytest.mark.db_integration

ME = DEFAULT_USER_ID
FRIEND = UUID("00000000-0000-4000-8000-000000000002")


@pytest.fixture
def manager(db_url, monkeypatch) -> Iterator[DatabaseManager]:
    m = DatabaseManager(db_url)
    monkeypatch.setattr(api_main, "db_manager", m)
    with m.get_session() as session:
        session.add(User(id=FRIEND, email="friend@example.com"))
    yield m
    m.engine.dispose()


@pytest.fixture
def client(manager) -> Iterator[TestClient]:
    api_main.app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(id=ME, email=DEFAULT_USER_EMAIL)
    yield TestClient(api_main.app)
    api_main.app.dependency_overrides.pop(get_current_user, None)


class Shelf:
    """Adds made-up books and reads, and finds them again by title."""

    def __init__(self, manager: DatabaseManager) -> None:
        self.manager = manager
        self.authors: dict[str, UUID] = {}
        self.works: dict[str, UUID] = {}

    def read(
        self, title: str, by: str | tuple[str, ...], on: str, rating: int | None = None, *,
        fmt: str = "ebook", user: UUID = ME,
    ) -> str:  # fmt: skip
        """Log one read (adding the book when it is new) and return its entry id."""
        with self.manager.get_session() as session:
            if title not in self.works:
                work = Work(title=title)
                session.add(work)
                session.flush()
                self.works[title] = work.id
                for name in (by,) if isinstance(by, str) else by:
                    if name not in self.authors:
                        author = Author(name=name)
                        session.add(author)
                        session.flush()
                        self.authors[name] = author.id
                    session.add(WorkContributor(work_id=work.id, author_id=self.authors[name], role="Author"))
                session.flush()
            work_id = self.works[title]
            edition_id = session.scalar(select(Edition.id).where(Edition.work_id == work_id, Edition.format == fmt))
            if edition_id is None:
                edition = Edition(work_id=work_id, format=fmt)
                session.add(edition)
                session.flush()
                edition_id = edition.id
            entry = ReadingHistory(
                edition_id=edition_id, user_id=user, date_completed=date.fromisoformat(on), user_rating=rating
            )
            session.add(entry)
            session.flush()
            return str(entry.id)

    def row(self, entry_id: str) -> tuple:
        """(rating, skipped?, finished, notes, format) as stored."""
        with self.manager.get_session() as session:
            return tuple(
                session.execute(
                    select(
                        ReadingHistory.user_rating,
                        ReadingHistory.rating_skipped_at.is_not(None),
                        ReadingHistory.date_completed,
                        ReadingHistory.user_notes,
                        Edition.format,
                    )
                    .join(Edition, Edition.id == ReadingHistory.edition_id)
                    .where(ReadingHistory.id == UUID(entry_id))
                ).one()
            )


@pytest.fixture
def shelf(manager) -> Shelf:
    return Shelf(manager)


def _ask(client: TestClient, **params) -> dict:
    response = client.get("/api/history/unrated", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _titles(client: TestClient, **params) -> list[str]:
    return [book["title"] for book in _ask(client, **params)["books"]]


def _counts(client: TestClient) -> tuple[int, int, int]:
    answer = _ask(client, limit=0)
    assert answer["books"] == []
    return answer["rated"], answer["unrated"], answer["skipped"]


def _rate(client: TestClient, entry_id: str, rating: int | None) -> dict:
    response = client.patch(f"/api/history/{entry_id}", json={"rating": rating})
    assert response.status_code == 200, response.text
    return response.json()


def _skip(client: TestClient, entry_id: str) -> None:
    response = client.post(f"/api/history/{entry_id}/skip-rating")
    assert response.status_code == 200, response.text
    assert response.json() == {"id": entry_id, "skipped": True}


# --- order --------------------------------------------------------------------------------------


def test_newest_first_with_one_book_by_each_author_before_a_second(client, shelf):
    shelf.read("Ashfall 3", "Ines Calder", "2026-10-01")
    shelf.read("Ashfall 2", "Ines Calder", "2026-09-01")
    shelf.read("Ashfall 1", "Ines Calder", "2026-08-01")
    shelf.read("Saltglass", "Peregrine Holt", "2026-07-01")
    shelf.read("Lantern Two", "Odile Varnay", "2026-06-01")
    shelf.read("Lantern One", "Odile Varnay", "2020-06-01")
    assert _titles(client) == ["Ashfall 3", "Saltglass", "Lantern Two", "Ashfall 2", "Lantern One", "Ashfall 1"]


def test_an_author_with_a_rating_comes_after_the_others(client, shelf):
    shelf.read("Known, newest", "Ines Calder", "2026-12-01")
    shelf.read("Known, rated long ago", "Ines Calder", "2015-01-01", 2)
    shelf.read("Unknown, old", "Peregrine Holt", "2019-01-01")
    assert _titles(client) == ["Unknown, old", "Known, newest"]


def test_every_rated_book_of_an_author_counts_as_a_turn(client, shelf):
    shelf.read("Two rated", "Ines Calder", "2026-12-01")
    shelf.read("Calder, rated", "Ines Calder", "2015-01-01", 2)
    shelf.read("Calder, rated too", "Ines Calder", "2014-01-01", 5)
    shelf.read("One rated", "Peregrine Holt", "2020-01-01")
    shelf.read("Holt, rated", "Peregrine Holt", "2013-01-01", 4)
    shelf.read("None rated", "Odile Varnay", "2001-01-01")
    assert _titles(client) == ["None rated", "One rated", "Two rated"]


def test_a_rated_book_by_two_authors_counts_for_both(client, shelf):
    """Which of two authors a book is filed under is arbitrary, so a rating must count for each."""
    shelf.read("Written together", ("Ines Calder", "Peregrine Holt"), "2026-12-02", 4)
    shelf.read("Calder alone", "Ines Calder", "2026-12-01")
    shelf.read("Holt alone", "Peregrine Holt", "2026-11-30")
    shelf.read("Varnay", "Odile Varnay", "2001-01-01")
    assert _titles(client) == ["Varnay", "Calder alone", "Holt alone"]


def test_a_book_with_several_authors_or_none_comes_up_once(client, shelf):
    shelf.read("Three hands", ("Ines Calder", "Peregrine Holt", "Odile Varnay"), "2026-01-02")
    shelf.read("No author on record", (), "2026-01-01")
    shelf.read("Nor on this one", (), "2025-01-01")
    answer = _ask(client)
    assert [b["title"] for b in answer["books"]] == ["Three hands", "No author on record", "Nor on this one"]
    assert sorted(answer["books"][0]["authors"]) == ["Ines Calder", "Odile Varnay", "Peregrine Holt"]
    assert answer["unrated"] == 3


def test_pages_follow_on_when_dates_are_equal(client, shelf):
    """An import that knows only the year gives many books one date."""
    for n in range(9):
        shelf.read(f"Undated {n}", f"Author {n}", "2019-01-01")
    pages = [_titles(client, limit=4, offset=offset) for offset in (0, 4, 8, 12)]
    assert [len(page) for page in pages] == [4, 4, 1, 0]
    assert len({title for page in pages for title in page}) == 9


@pytest.mark.parametrize("answers", ["rate", "skip", "rate and skip in turn"])
def test_answering_a_book_does_not_reorder_the_ones_after_it(client, shelf, answers):
    """The screen fetches the next page after some answers; it must follow on from the first, for an
    author's second and third book as for the first."""
    for n in range(4, 0, -1):
        shelf.read(f"Calder {n}", "Ines Calder", f"2026-12-0{n}")
    for n in range(3, 0, -1):
        shelf.read(f"Holt {n}", "Peregrine Holt", f"2020-0{n}-01")
    shelf.read("Varnay", "Odile Varnay", "2010-01-01")
    books = _ask(client)["books"]
    order = [b["title"] for b in books]
    assert order == ["Calder 4", "Holt 3", "Varnay", "Calder 3", "Holt 2", "Calder 2", "Holt 1", "Calder 1"]
    for n, book in enumerate(books):
        if answers == "rate" or (answers != "skip" and n % 2 == 0):
            _rate(client, book["id"], 4)
        else:
            _skip(client, book["id"])
        assert _titles(client) == order[n + 1 :]


# --- books read more than once -------------------------------------------------------------------


def test_a_book_read_twice_comes_up_once_for_its_latest_read(client, shelf):
    shelf.read("The Lantern Road", "Odile Varnay", "2018-01-01", fmt="paperback")
    latest = shelf.read("The Lantern Road", "Odile Varnay", "2026-06-21", fmt="audiobook")
    answer = _ask(client)
    assert (answer["rated"], answer["unrated"], answer["skipped"]) == (0, 1, 0)
    (book,) = answer["books"]
    assert (book["id"], book["format"], book["date_completed"]) == (latest, "audiobook", "2026-06-21")
    assert (book["read_number"], book["read_count"]) == (2, 2)


@pytest.mark.parametrize("rated_read", ["2018-01-01", "2026-06-21"])
def test_a_rating_on_either_read_settles_the_book(client, shelf, rated_read):
    for on in ("2018-01-01", "2026-06-21"):
        shelf.read("The Lantern Road", "Odile Varnay", on, 3 if on == rated_read else None)
    assert _counts(client) == (1, 0, 0)
    assert _titles(client) == []


def test_history_says_which_read_each_row_is(client, shelf):
    shelf.read("Read thrice", "Odile Varnay", "2010-01-01", fmt="paperback")
    shelf.read("Read thrice", "Odile Varnay", "2026-01-01", fmt="audiobook")
    shelf.read("Read thrice", "Odile Varnay", "2018-01-01", fmt="paperback")
    shelf.read("Read once", "Ines Calder", "2017-01-01")
    shelf.read("Read once", "Ines Calder", "2016-01-01", user=FRIEND)  # not a read of mine
    rows = client.get("/api/history").json()
    assert [(r["title"], r["date_completed"], r["read_number"], r["read_count"]) for r in rows] == [
        ("Read thrice", "2026-01-01", 3, 3),
        ("Read thrice", "2018-01-01", 2, 3),
        ("Read once", "2017-01-01", 1, 1),
        ("Read thrice", "2010-01-01", 1, 3),
    ]
    # The number is of the book's reads, not of the page's: the other two are on earlier pages.
    (last,) = client.get("/api/history", params={"limit": 1, "offset": 3}).json()
    assert (last["read_number"], last["read_count"]) == (1, 3)


def test_two_reads_on_one_day_are_numbered_the_way_history_lists_them(client, shelf):
    for fmt in ("paperback", "audiobook"):
        shelf.read("Read and heard", "Ines Calder", "2020-02-02", fmt=fmt)
    first_shown, second_shown = client.get("/api/history").json()
    assert (first_shown["read_number"], second_shown["read_number"]) == (2, 1)
    (book,) = _ask(client)["books"]
    assert book["id"] == first_shown["id"]


# --- rating and clearing -------------------------------------------------------------------------


def test_a_rating_alone_changes_nothing_else_and_null_clears_it(client, shelf):
    entry = shelf.read("Saltglass", "Peregrine Holt", "2024-05-06", fmt="hardcover")
    client.patch(f"/api/history/{entry}", json={"notes": "keep me"})

    answer = _rate(client, entry, 4)
    assert (answer["rating"], answer["notes"], answer["format"]) == (4, "keep me", "hardcover")
    assert shelf.row(entry) == (4, False, date(2024, 5, 6), "keep me", "hardcover")
    assert _counts(client) == (1, 0, 0)

    assert _rate(client, entry, None)["rating"] is None
    assert shelf.row(entry) == (None, False, date(2024, 5, 6), "keep me", "hardcover")
    assert _counts(client) == (0, 1, 0)
    assert _titles(client) == ["Saltglass"]


def test_saving_the_same_rating_twice_is_harmless(client, shelf):
    """A save whose answer was lost is sent again."""
    entry = shelf.read("Saltglass", "Peregrine Holt", "2024-05-06")
    assert _rate(client, entry, 4)["rating"] == _rate(client, entry, 4)["rating"] == 4
    assert _counts(client) == (1, 0, 0)


def test_a_stored_zero_is_not_a_rating(client, shelf):
    shelf.read("Imported with a 0", "Peregrine Holt", "2024-05-06", 0)
    assert _counts(client) == (0, 1, 0)
    (book,) = _ask(client)["books"]
    (row,) = client.get("/api/history").json()
    assert (book["title"], book["rating"]) == (row["title"], row["rating"]) == ("Imported with a 0", None)


def test_an_entry_deleted_meanwhile_is_a_404_and_nothing_is_written(client, shelf, manager):
    """Another tab, or another device, deleted the entry this one still shows."""
    entry = shelf.read("Gone", "Peregrine Holt", "2024-05-06")
    assert client.delete(f"/api/history/{entry}").status_code == 200
    assert client.patch(f"/api/history/{entry}", json={"rating": 4}).status_code == 404
    assert client.post(f"/api/history/{entry}/skip-rating").status_code == 404
    with manager.get_session() as session:
        assert session.query(ReadingHistory.id).count() == 0


# --- skips ---------------------------------------------------------------------------------------


def test_a_skipped_book_is_counted_and_listed_apart_and_keeps_no_rating(client, shelf):
    entry = shelf.read("Forgotten", "Peregrine Holt", "2012-05-06")
    shelf.read("Remembered", "Ines Calder", "2011-05-06")
    _skip(client, entry)
    _skip(client, entry)  # sent twice
    assert shelf.row(entry)[:2] == (None, True)
    assert _counts(client) == (0, 1, 1)
    assert _titles(client) == ["Remembered"]
    assert _titles(client, skipped=True) == ["Forgotten"]


def test_a_skip_outlives_the_latest_read_but_not_a_new_one(client, shelf):
    shelf.read("The Lantern Road", "Odile Varnay", "2012-01-01")
    latest = shelf.read("The Lantern Road", "Odile Varnay", "2018-01-01")
    _skip(client, latest)
    # The entry is deleted as a mistake: the book is still one the reader does not remember.
    assert client.delete(f"/api/history/{latest}").status_code == 200
    assert _counts(client) == (0, 0, 1)
    # It is read again: now there is something to say about it.
    again = shelf.read("The Lantern Road", "Odile Varnay", "2026-01-01")
    assert _counts(client) == (0, 1, 0)
    assert [b["id"] for b in _ask(client)["books"]] == [again]


def test_rating_a_skipped_book_forgets_the_skip_on_every_read(client, shelf):
    older = shelf.read("The Lantern Road", "Odile Varnay", "2012-01-01")
    latest = shelf.read("The Lantern Road", "Odile Varnay", "2018-01-01")
    other = shelf.read("Also forgotten", "Ines Calder", "2018-01-02")
    _skip(client, latest)
    _skip(client, other)
    _rate(client, older, 5)
    assert _counts(client) == (1, 0, 1)
    assert [shelf.row(e)[1] for e in (older, latest, other)] == [False, False, True]
    # Cleared, it is a book without a rating again, not a skipped one.
    _rate(client, older, None)
    assert _counts(client) == (0, 1, 1)


def test_saving_the_edit_page_without_a_rating_keeps_the_skip(client, shelf):
    """The edit page always sends a rating, null when there is none."""
    entry = shelf.read("Forgotten", "Peregrine Holt", "2012-05-06")
    _skip(client, entry)
    client.patch(f"/api/history/{entry}", json={"rating": None, "notes": "from the edit page"})
    assert _counts(client) == (0, 0, 1)


# --- another reader ------------------------------------------------------------------------------


def test_another_readers_ratings_and_skips_never_show(client, shelf):
    mine = shelf.read("Shared", "Peregrine Holt", "2020-01-01")
    theirs = shelf.read("Shared", "Peregrine Holt", "2021-01-01", 5, user=FRIEND)
    shelf.read("Only theirs", "Ines Calder", "2022-01-01", user=FRIEND)
    shelf.read("Mine, same author as a book they rated", "Peregrine Holt", "2019-01-01")
    shelf.read("Mine", "Odile Varnay", "2001-01-01")
    assert _counts(client) == (0, 3, 0)
    # Holt is not an author I have rated, whatever the friend did.
    assert _titles(client) == ["Shared", "Mine", "Mine, same author as a book they rated"]

    _skip(client, mine)
    assert shelf.row(theirs)[:2] == (5, False)
    _rate(client, mine, 2)
    assert shelf.row(theirs)[:2] == (5, False)


def test_another_readers_entry_can_be_neither_rated_nor_skipped(client, shelf):
    theirs = shelf.read("Shared", "Peregrine Holt", "2021-01-01", user=FRIEND)
    mine = shelf.read("Shared", "Peregrine Holt", "2020-01-01")
    assert client.post(f"/api/history/{theirs}/skip-rating").status_code == 404
    assert client.patch(f"/api/history/{theirs}", json={"rating": 1}).status_code == 404
    assert shelf.row(theirs)[:2] == (None, False)
    assert shelf.row(mine)[:2] == (None, False)


# --- a reader with a long history ----------------------------------------------------------------


@contextmanager
def _statements(manager: DatabaseManager) -> Iterator[list[str]]:
    seen: list[str] = []

    def record(_conn, _cursor, statement, *_rest) -> None:
        seen.append(statement)

    event.listen(manager.engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(manager.engine, "before_cursor_execute", record)


def _long_history(manager: DatabaseManager, books: int) -> None:
    """`books` unrated books by about a third as many authors, one in ten read twice."""
    authors = [{"id": uuid4(), "name": f"Author {n}"} for n in range(books // 3)]
    works = [{"id": uuid4(), "title": f"Book {n}"} for n in range(books)]
    editions = [{"id": uuid4(), "work_id": w["id"], "format": "ebook"} for w in works]
    entries = [
        {"id": uuid4(), "edition_id": e["id"], "user_id": ME, "date_completed": date(2026, 12, 1) - timedelta(days=n)}
        for n, e in enumerate(editions)
    ]
    entries += [
        {**entry, "id": uuid4(), "date_completed": entry["date_completed"] - timedelta(days=5000)}
        for entry in entries[::10]
    ]
    links = [
        {"work_id": w["id"], "author_id": authors[n % len(authors)]["id"], "role": "Author"}
        for n, w in enumerate(works)
    ]
    with manager.engine.begin() as connection:
        for model, rows in (
            (Author, authors), (Work, works), (Edition, editions), (ReadingHistory, entries), (WorkContributor, links),
        ):  # fmt: skip
            connection.execute(insert(model.__table__), rows)
        connection.execute(text("ANALYZE"))


def test_eleven_hundred_unrated_books_cost_a_small_answer_and_a_fast_query(client, manager):
    _long_history(manager, 30)
    with _statements(manager) as few:
        _ask(client)
    with manager.engine.begin() as connection:
        connection.execute(text("DELETE FROM reading_history"))
        connection.execute(text("TRUNCATE authors, works CASCADE"))
    _long_history(manager, 1100)

    with _statements(manager) as many:
        response = client.get("/api/history/unrated")
    answer = response.json()
    assert answer["unrated"] == 1100
    assert len(answer["books"]) == 20
    assert len(response.content) < 20_000
    # The number of statements does not grow with the history.
    assert len(many) == len(few)
    with _statements(manager) as counting:
        assert _counts(client) == (0, 1100, 0)
    assert len([s for s in counting if "reading_history" in s]) == 1

    # A wide margin over the few milliseconds expected: this catches a plan that has gone
    # quadratic, not a slow machine.
    for statement in (
        history_reads.books_to_rate_select(ME, skipped=False, limit=20, offset=0),
        history_reads.books_to_rate_select(ME, skipped=False, limit=20, offset=1080),
        history_reads.rating_counts_select(ME),
    ):
        sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        with manager.engine.connect() as connection:
            (plan,) = connection.execute(text(f"EXPLAIN (ANALYZE, FORMAT JSON) {sql}")).scalar_one()
        assert plan["Execution Time"] < 500


# --- what a rating teaches ------------------------------------------------------------------------


def test_a_rating_reaches_the_reader_profile_at_once(client, shelf, manager):
    """The rating screen says that ratings teach the Librarian from the next request. The profile
    is read from these rows each time it is asked for, so there is nothing to rebuild."""

    def profile() -> dict:
        with manager.get_session() as session:
            return ranking.build_profile(reads.load_inputs(session, ME))

    entries = [shelf.read(f"Book {n}", f"Author {n}", f"2024-01-{n + 1:02d}") for n in range(15)]
    assert (profile()["books_rated"], profile()["basis"]) == (0, "reads_only")
    for n, entry in enumerate(entries[:4]):
        _rate(client, entry, 5)
        assert (profile()["books_rated"], profile()["basis"]) == (n + 1, "reads_only")
    _rate(client, entries[4], 1)
    assert (profile()["books_rated"], profile()["basis"]) == (5, "ratings")
    _skip(client, entries[5])
    assert profile()["books_rated"] == 5
    _rate(client, entries[4], None)
    assert (profile()["books_rated"], profile()["basis"]) == (4, "reads_only")
