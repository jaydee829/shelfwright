"""The series line and the title beside it, through every route that sends a book to a screen, and the
search that finds a book by its series (GH #300, ADR-125). CI only.

The rule is pinned without a database in test/unit/test_series_display.py. Here the real statements feed
it, and each page is asked for its number of statements. Real books and series; made-up readers."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select

from agentic_librarian.api import main as api_main
from agentic_librarian.api import to_read as to_read_api
from agentic_librarian.api.auth import AuthenticatedUser, get_current_user
from agentic_librarian.chat import transcript
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID, as_user
from agentic_librarian.db.models import (
    Author,
    Edition,
    ReadingHistory,
    Series,
    Suggestions,
    ToRead,
    User,
    Work,
    WorkContributor,
    WorkSeries,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.pitches import service as pitches
from agentic_librarian.series.display import LinkRow, book_on_screen, links_select, series_says
from agentic_librarian.series.names import series_key

pytestmark = pytest.mark.db_integration

ME = DEFAULT_USER_ID
FRIEND = UUID("00000000-0000-4000-8000-0000000000f1")
WING = "Fourth Wing (The Empyrean, #1)"


@pytest.fixture
def manager(db_url, monkeypatch) -> Iterator[DatabaseManager]:
    m = DatabaseManager(db_url)
    for module in (api_main, to_read_api, transcript):
        monkeypatch.setattr(module, "db_manager", m)
    with m.get_session() as s:
        s.add(User(id=FRIEND, email="friend@example.test"))
    yield m
    m.engine.dispose()


@pytest.fixture
def client(manager) -> Iterator[TestClient]:
    api_main.app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(id=ME, email=DEFAULT_USER_EMAIL)
    yield TestClient(api_main.app)
    api_main.app.dependency_overrides.pop(get_current_user, None)


class Shelf:
    """Seeds books with their series links, as the series writer stores them."""

    def __init__(self, manager: DatabaseManager) -> None:
        self.manager = manager
        self._day = date(2026, 6, 1)

    def series(self, name: str, books: int | None = None, **columns) -> UUID:
        with self.manager.get_session() as s:
            row = Series(name=name, match_key=series_key(name), main_books_count=books, **columns)
            s.add(row)
            s.flush()
            return row.id

    def book(self, title: str, *links: tuple) -> UUID:
        """A work with an author and its links: (series id, position) or (series id, first, last). A `last` of
        None is a set of which only the first volume is known."""
        with self.manager.get_session() as s:
            work, author = Work(title=title), Author(name=f"Author of {title}")
            s.add_all([work, author])
            s.flush()
            s.add(WorkContributor(work_id=work.id, author_id=author.id, role="Author"))
            for series_id, position, *last in links:
                s.add(
                    WorkSeries(
                        work_id=work.id,
                        series_id=series_id,
                        position=None if position is None else Decimal(position),
                        position_end=Decimal(last[0]) if last and last[0] else None,
                        is_compilation=bool(last),
                        source="hardcover",
                    )
                )
            return work.id

    def read(self, work_id: UUID, user_id: UUID = ME, rating: int | None = None) -> str:
        """Log a read, each a day older than the one before, so the newest is the first one logged."""
        self._day -= timedelta(days=1)
        with self.manager.get_session() as s:
            edition = s.scalar(select(Edition).where(Edition.work_id == work_id))
            if edition is None:
                edition = Edition(work_id=work_id, format="ebook")
                s.add(edition)
                s.flush()
            row = ReadingHistory(edition_id=edition.id, user_id=user_id, date_completed=self._day, user_rating=rating)
            s.add(row)
            s.flush()
            return str(row.id)

    def titles(self) -> set[str]:
        with self.manager.get_session() as s:
            return set(s.scalars(select(Work.title)))


@pytest.fixture
def shelf(manager) -> Shelf:
    return Shelf(manager)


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


def _shown(rows: list[dict]) -> list[tuple]:
    return [(r["title"], [(s["name"], s["number"]) for s in r["series"]]) for r in rows]


def _fixture_books(shelf: Shelf) -> dict[str, UUID]:
    """One book for each case the owner approved."""
    empyrean, watch, discworld = (
        shelf.series("The Empyrean", 5),
        shelf.series("City Watch", 8),
        shelf.series("Discworld", 41),
    )
    era, saga, cosmere = (
        shelf.series("Mistborn Era 2", 4),
        shelf.series("The Mistborn Saga", 7),
        shelf.series("The Cosmere", 30),
    )
    ruled_out = shelf.series("BookShots", 99, not_a_series_at=datetime(2026, 12, 25, tzinfo=UTC))
    return {
        "wing": shelf.book(WING, (empyrean, "1")),
        "guards": shelf.book("Guards! Guards!", (discworld, "8"), (watch, "1")),
        "alloy": shelf.book("The Alloy of Law (Mistborn, #4)", (cosmere, "8"), (era, "1"), (saga, "4")),
        "slow": shelf.book("The Slow Regard of Silent Things", (shelf.series("The Kingkiller Chronicle", 3), "2.5")),
        "camel": shelf.book("The Camel Club Box Set", (shelf.series("The Camel Club", 5), "1", "3")),
        "hag": shelf.book("Hag-Seed", (shelf.series("Hogarth Shakespeare"), None)),
        "hail": shelf.book("Project Hail Mary"),
        # The link that a ruling removes, as one written at the same moment leaves it.
        "cross": shelf.book("Cross Kill (BookShots, #1)", (ruled_out, "1")),
    }


SHOWN = {
    "wing": ("Fourth Wing", [("The Empyrean", "1")]),
    "guards": ("Guards! Guards!", [("City Watch", "1"), ("Discworld", "8")]),
    "alloy": ("The Alloy of Law", [("Mistborn Era 2", "1"), ("The Cosmere", "8")]),
    "slow": ("The Slow Regard of Silent Things", [("The Kingkiller Chronicle", "2.5")]),
    "camel": ("The Camel Club Box Set", [("The Camel Club", "1-3")]),
    "hag": ("Hag-Seed", [("Hogarth Shakespeare", None)]),
    "hail": ("Project Hail Mary", []),
    "cross": ("Cross Kill (BookShots, #1)", []),
}


# --- History, and the rating screen ---------------------------------------------------------------------


def test_history_and_the_rating_screen_show_the_series_and_store_nothing(client, shelf):
    books = _fixture_books(shelf)
    entries = {key: shelf.read(work_id) for key, work_id in books.items()}
    stored = shelf.titles()

    assert _shown(client.get("/api/history").json()) == [SHOWN[key] for key in books]
    to_rate = client.get("/api/history/unrated").json()["books"]
    assert sorted(_shown(to_rate)) == sorted(SHOWN.values())
    rated = client.patch(f"/api/history/{entries['wing']}", json={"rating": 5}).json()
    assert _shown([rated]) == [SHOWN["wing"]]
    assert shelf.titles() == stored


def test_a_page_of_history_costs_the_same_however_many_books_and_series_it_has(client, manager, shelf):
    one = shelf.book(WING, (shelf.series("The Empyrean", 5), "1"))
    shelf.read(one)
    with _statements(manager) as few:
        client.get("/api/history")
    with _statements(manager) as few_to_rate:
        client.get("/api/history/unrated")

    wide = [shelf.series(f"Series {n}", n + 1) for n in range(4)]
    for n in range(30):
        shelf.read(shelf.book(f"Book {n}", *((series_id, str(n + 1)) for series_id in wide)))

    with _statements(manager) as many:
        assert len(client.get("/api/history").json()) == 31
    with _statements(manager) as many_to_rate:
        assert len(client.get("/api/history/unrated").json()["books"]) == 20
    assert len(many) == len(few)
    assert len(many_to_rate) == len(few_to_rate)
    for page in (few, many, few_to_rate, many_to_rate):
        assert len([s for s in page if "work_series" in s]) == 1


def test_a_page_holds_no_other_readers_books(client, shelf):
    """ADR-048. A series ties my book to theirs in the catalog, and nowhere else."""
    empyrean = shelf.series("The Empyrean", 5)
    mine, theirs = shelf.book(WING, (empyrean, "1")), shelf.book("Iron Flame", (empyrean, "2"))
    shelf.read(mine)
    shelf.read(theirs, user_id=FRIEND)

    for path in ("/api/history", "/api/history?q=Empyrean", "/api/history?q=Iron", "/api/history?q=%232"):
        titles = [row["title"] for row in client.get(path).json()]
        assert titles == ([] if path.endswith(("Iron", "2")) else ["Fourth Wing"]), path
    assert [b["title"] for b in client.get("/api/history/unrated").json()["books"]] == ["Fourth Wing"]


# --- search ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "found"),
    [
        ("empyrean", {"wing", "flame"}),  # one has it in its stored title, the other only on the screen
        ("Fourth Wing (The Empyrean, #1)", {"wing"}),  # as imported
        ("Iron Flame (The Empyrean, #2)", {"flame"}),  # as imported, where the stored title is bare
        ("Fourth Wing", {"wing"}),
        ("The Empyrean #2", {"flame"}),  # as on the screen
        ("discworld yarros", set()),
        ("Mistborn", {"alloy"}),  # the series that is not one of the two shown
        ("Camel #1-3", {"camel"}),
        ("Kingkiller 2.5", {"slow"}),
        ("Shakespeare", {"hag"}),  # a book without a number
        ("%", set()),
        ("(", {"wing", "alloy", "cross"}),  # in the stored title; not every book in a series
        ("BookShots", {"cross"}),  # in the stored title; the row is no series
        ("bookshots #1", {"cross"}),
        ("City Watch #1 · Discworld #8", {"guards"}),  # copied from the screen
    ],
)
def test_a_book_is_found_by_its_series_and_by_its_title_as_imported(client, shelf, manager, typed, found):
    books = _fixture_books(shelf)
    with manager.get_session() as s:
        empyrean = s.scalar(select(Series.id).where(Series.name == "The Empyrean"))
    books["flame"] = shelf.book("Iron Flame", (empyrean, "2"))
    entries = {shelf.read(work_id): key for key, work_id in books.items()}

    rows = client.get("/api/history", params={"q": typed}).json()

    assert {entries[row["id"]] for row in rows} == found
    assert len(rows) == len(found)  # a book in three series is one row


@pytest.mark.parametrize(
    ("typed", "found"),
    [
        ("#1", {"one", "set", "open set", "stored 1"}),  # not 10, 12 or 0.1
        ("#2", {"two", "set"}),  # the set holds volume 2; 2.5 and 20 are other places
        ("#3", {"set"}),
        ("#4", set()),
        ("#2.5", {"novella"}),  # nothing says that a set of 1 to 3 holds it
        ("#1.0", {"one", "set", "open set"}),
        ("#10", {"ten"}),
        ("#12", {"stored 12"}),
        ("#20", {"twenty"}),
        ("#1-3", {"set"}),
        ("#1–3", {"set"}),
        ("#1-2", set()),
        ("#2.504", set()),  # not rounded to 2.5
        (f"#{'9' * 40}", set()),  # more digits than the column holds: no book, and no error
        ("Places #2", {"two", "set"}),
    ],
)
def test_a_number_finds_the_place_and_not_the_numbers_that_begin_with_it(client, shelf, typed, found):
    places = shelf.series("Places", 30)
    books = {
        "one": shelf.book("Any A", (places, "1")),
        "two": shelf.book("Any B", (places, "2")),
        "novella": shelf.book("Any C", (places, "2.5")),
        "ten": shelf.book("Any D (Places, #10)", (places, "10")),
        "twenty": shelf.book("Any E", (places, "20")),
        "tenth": shelf.book("Any F", (places, "0.1")),
        "set": shelf.book("Any G", (places, "1", "3")),
        "open set": shelf.book("Any H", (places, "1", None)),
        # Only the stored title knows of a series; the screen shows that title.
        "stored 1": shelf.book("Any I (Unlinked, #1)"),
        "stored 12": shelf.book("Any J (Unlinked, #12)"),
        "none": shelf.book("Any K"),
    }
    entries = {shelf.read(work_id): key for key, work_id in books.items()}

    rows = client.get("/api/history", params={"q": typed}).json()

    assert sorted(entries[row["id"]] for row in rows) == sorted(found)


def test_one_odd_title_does_not_take_the_page_away(client, manager, shelf):
    """A number longer than any column holds, from a reader's own file."""
    odd = f"Foo (Bar, #{'9' * 27})"
    shelf.read(shelf.book(WING, (shelf.series("The Empyrean", 5), "1")))
    entry = shelf.read(shelf.book(odd))
    with manager.get_session() as s:
        odd_work = s.scalar(select(Work.id).where(Work.title == odd))
    _saved(manager, odd_work)

    assert _shown(client.get("/api/history").json()) == [SHOWN["wing"], (odd, [])]
    assert _shown(client.get("/api/history/unrated").json()["books"]) == [SHOWN["wing"], (odd, [])]
    assert _shown([client.patch(f"/api/history/{entry}", json={"rating": 4}).json()]) == [(odd, [])]
    assert _shown(client.get("/api/to-read").json()["saved"]) == [(odd, [])]


def test_a_series_that_is_ruled_out_finds_no_book(client, shelf):
    ruled_out = shelf.series("BookShots", 99, not_a_series_at=datetime(2026, 12, 25, tzinfo=UTC))
    shelf.read(shelf.book("Cross Kill", (ruled_out, "1")))
    assert client.get("/api/history", params={"q": "bookshots"}).json() == []


@pytest.mark.parametrize(
    "place", [("1",), ("10",), ("100",), ("2.5",), ("0.1",), ("0",), ("1", "3"), ("0.5", "10"), (None,)]
)
def test_search_reads_a_series_and_its_number_as_the_screen_writes_them(manager, shelf, place):
    """Two pieces of code write "The Empyrean #2.5", one in Python and one in SQL. They must agree, with the
    one exception below."""
    work = shelf.book("Any Book", (shelf.series("Any Series", 5), *place))
    with manager.get_session() as s:
        ((name, number),) = [
            (line["name"], line["number"])
            for line in book_on_screen("Any Book", [LinkRow(*s.execute(links_select([work])).one())]).series
        ]
        written = f"{name} #{number}" if number else name
        # No wildcards: the whole text, and nothing around it.
        assert s.scalar(select(Work.id).where(series_says(Work.id, written))) == work


def test_a_set_of_unknown_length_is_found_by_its_first_volume_which_the_screen_does_not_show(manager, shelf):
    work = shelf.book("Any Set", (shelf.series("Any Series", 5), "1", None))
    with manager.get_session() as s:
        shown = book_on_screen("Any Set", [LinkRow(*s.execute(links_select([work])).one())])
        assert shown.series == [{"name": "Any Series", "number": None}]
        assert s.scalar(select(Work.id).where(series_says(Work.id, "Any Series #1"))) == work


# --- To Read --------------------------------------------------------------------------------------------


def _saved(manager: DatabaseManager, work_id: UUID, *, state: str = "saved", because: str | None = None) -> None:
    with manager.get_session() as s:
        pitch = Suggestions(
            work_id=work_id, user_id=ME, status="Suggested", justification="It fits.", because_title=because
        )
        s.add(pitch)
        s.flush()
        s.add(ToRead(user_id=ME, work_id=work_id, source="chat", state=state, suggestion_id=pitch.id))


def test_the_to_read_list_shows_the_series_and_the_because_line_without_one(client, manager, shelf):
    books = _fixture_books(shelf)
    shelf.read(books["wing"], rating=5)
    with manager.get_session() as s:
        empyrean = s.scalar(select(Series.id).where(Series.name == "The Empyrean"))
    flame = shelf.book("Iron Flame (The Empyrean, #2)", (empyrean, "2"))
    _saved(manager, flame, because=WING)
    with _statements(manager) as one:
        (card,) = client.get("/api/to-read").json()["saved"]
    assert _shown([card]) == [("Iron Flame", [("The Empyrean", "2")])]
    assert (card["because_title"], card["because_kind"]) == ("Fourth Wing", "loved")

    for key in ("guards", "camel", "hag", "hail", "alloy"):
        _saved(manager, books[key], because=WING, state="reading" if key == "guards" else "saved")
    with _statements(manager) as six:
        listed = client.get("/api/to-read").json()

    assert _shown(listed["reading"]) == [SHOWN["guards"]]
    expected = [("Iron Flame", [("The Empyrean", "2")]), *(SHOWN[key] for key in ("camel", "hag", "hail", "alloy"))]
    assert sorted(_shown(listed["saved"])) == sorted(expected)
    assert len(six) == len(one)
    assert len([s for s in six if "work_series" in s]) == 1


# --- the rows under a chat reply ------------------------------------------------------------------------


def test_chat_rows_show_the_series_live_and_when_an_old_chat_is_loaded(client, manager, shelf):
    books = _fixture_books(shelf)
    first, second = uuid4(), uuid4()
    with as_user(ME):
        conversation = transcript.get_or_create_active_conversation().conversation_id
        transcript.append_message(conversation, "assistant", "one", turn_id=first)
        transcript.append_message(conversation, "assistant", "two", turn_id=second)
    with manager.get_session() as s:
        for turn, keys in ((first, ("wing",)), (second, ("guards", "alloy", "camel", "hail"))):
            for position, key in enumerate(keys):
                s.add(
                    Suggestions(
                        work_id=books[key], user_id=ME, status="Suggested", turn_id=turn, turn_position=position
                    )
                )

    with as_user(ME), _statements(manager) as one_row:
        live_first = transcript.turn_recommendations(first)
    with as_user(ME), _statements(manager) as four_rows:
        live_second = transcript.turn_recommendations(second)
    messages = client.get("/api/conversations/current").json()["messages"]

    assert _shown(live_first) == [SHOWN["wing"]]
    assert _shown(live_second) == [SHOWN[key] for key in ("guards", "alloy", "camel", "hail")]
    assert [m["recommendations"] for m in messages] == [live_first, live_second]
    assert len(one_row) == len(four_rows)
    assert len([s for s in four_rows if "work_series" in s]) == 1
    # What the model's calls are compared with, in the eval and in the app's own note, is the stored title.
    with manager.get_session() as s:
        (row,) = pitches.recommendations_for_turns(s, user_id=ME, turn_ids=[first])[first]
        assert row["title"] == WING
