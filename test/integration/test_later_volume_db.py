"""The reader's place in a series, and the refusal of later volumes, against Postgres (GH #300, ADR-118).

CI only. The rule is pinned without a database in test/unit/test_series_place.py and the tool's decision
in test/unit/test_later_volume.py; here the real statement feeds them, and every table the tool could
touch is compared before and after a refusal (CLAUDE.md rule 1). Books, series and readers are invented.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, select

from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user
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
from agentic_librarian.enrichment import two_phase
from agentic_librarian.mcp import server as mcp_server
from agentic_librarian.series.names import series_key
from agentic_librarian.series.place import NextVolume, SameVolume, SeriesPlace, read_places, unplaced_reads

pytestmark = pytest.mark.db_integration

ME = DEFAULT_USER_ID
FRIEND = UUID("00000000-0000-4000-8000-0000000000f1")
_WHY = "A slow siege and a crew worth rooting for."
_LONG_AGO = date(2019, 5, 1)
_TABLES = (Suggestions, ToRead, ReadingHistory, Series, WorkSeries, Work, Edition)


@pytest.fixture
def manager(db_url, monkeypatch) -> Iterator[DatabaseManager]:
    m = DatabaseManager(db_url)
    monkeypatch.setattr(mcp_server, "db_manager", m)
    monkeypatch.setattr(two_phase, "db_manager", m)
    with m.get_session() as s:
        s.add(User(id=FRIEND, email="friend@example.test"))
    yield m
    m.engine.dispose()


class Shelf:
    """Seeds one author's books with their series links, as the series writer stores them."""

    def __init__(self, manager: DatabaseManager) -> None:
        self.manager = manager
        self.author = uuid4()
        with manager.get_session() as s:
            s.add(Author(id=self.author, name="Ada Vane"))

    def series(self, name: str, **columns) -> UUID:
        """A series row. With no `order_*` value given it is as a lookup creates it: undecided."""
        with self.manager.get_session() as s:
            row = Series(name=name, match_key=series_key(name), **columns)
            s.add(row)
            s.flush()
            return row.id

    def someone_else(self, name: str) -> UUID:
        with self.manager.get_session() as s:
            row = Author(name=name)
            s.add(row)
            s.flush()
            return row.id

    def book(
        self,
        title: str,
        *links: tuple,
        read_by: tuple[UUID, ...] = (),
        read_on: date = _LONG_AGO,
        credits: tuple[tuple[UUID, str], ...] = (),
    ) -> UUID:
        """A work with an edition and its links: (series id, position) or (series id, first, last). By the
        shelf's author unless `credits`, (author id, role) each, says otherwise."""
        with self.manager.get_session() as s:
            work = Work(title=title)
            s.add(work)
            s.flush()
            edition = Edition(work_id=work.id, format="ebook")
            s.add(edition)
            for author, role in credits or ((self.author, "Author"),):
                s.add(WorkContributor(work_id=work.id, author_id=author, role=role))
            s.flush()
            for series_id, position, *last in links:
                s.add(
                    WorkSeries(
                        work_id=work.id,
                        series_id=series_id,
                        position=None if position is None else Decimal(position),
                        position_end=Decimal(last[0]) if last else None,
                        is_compilation=bool(last),
                        source="hardcover",
                    )
                )
            for reader in read_by:
                s.add(ReadingHistory(edition_id=edition.id, user_id=reader, date_completed=read_on))
            return work.id


@pytest.fixture
def shelf(manager) -> Shelf:
    return Shelf(manager)


def _rows(manager) -> dict[str, list[tuple]]:
    """Every row of every table the tool could touch."""
    with manager.get_session() as s:
        return {
            model.__tablename__: sorted((tuple(row) for row in s.execute(select(model.__table__))), key=repr)
            for model in _TABLES
        }


@contextmanager
def _statements(manager) -> Iterator[list[str]]:
    seen: list[str] = []

    def record(_conn, _cursor, statement, *_rest) -> None:
        seen.append(statement)

    event.listen(manager.engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(manager.engine, "before_cursor_execute", record)


def _pick(work_id: UUID, title: str, **extra) -> dict:
    return {"work_id": str(work_id), "title": title, "justification": _WHY, **extra}


def _present(*picks: dict, reader: UUID = ME, message: str | None = None, tool=None) -> dict:
    with as_user(reader), as_turn(uuid4(), uuid4(), reader_message=message):
        return (tool or mcp_server.present_recommendations_in_order)(list(picks))


def _outcome(out: dict) -> tuple[list[str], list[tuple[str, str]]]:
    assert "error" not in out, out
    return [p["work_id"] for p in out["presented"]], [(r["work_id"], r["reason"]) for r in out["refused"]]


def _places(manager, *work_ids: UUID, reader: UUID = ME) -> dict[UUID, tuple[SeriesPlace, ...]]:
    with manager.get_session() as s:
        return dict(read_places(s, user_id=reader, work_ids=work_ids))


# --- the read --------------------------------------------------------------------------------------------


def test_the_place_of_a_book_is_read_whole(manager, shelf) -> None:
    brass = shelf.series("Brass Cycle", main_books_count=5)
    shelf.book("Brass Rising", (brass, "1"), read_by=(ME,))
    second = shelf.book("The Brass Tide", (brass, "2"))
    third = shelf.book("Brass at Dusk", (brass, "3"))

    assert _places(manager, third) == {
        third: (
            SeriesPlace(
                series_id=brass,
                series="Brass Cycle",
                books=5,
                order_matters=True,
                position=Decimal("3.00"),
                position_end=None,
                highest_read=1,
                next=NextVolume(2, second, "The Brass Tide", held_back=False),
                is_next=False,
                ahead=True,
            ),
        )
    }


def test_reads_count_by_link_and_reader(manager, shelf) -> None:
    """An omnibus for its whole range, a duplicate work at one place, a novella for nothing, a re-read
    once, and never another reader's."""
    brass = shelf.series("Brass Cycle")
    shelf.book("The Brass Omnibus", (brass, "1", "3"), read_by=(ME,))
    shelf.book("Brass Interlude", (brass, "4.5"), read_by=(ME,))
    shelf.book("Brass Four", (brass, "4"), read_by=(FRIEND,))
    shelf.book("Brass Four (Brass Cycle, #4)", (brass, "4"))
    shelf.book("A Book of No Known Place", (brass, None), read_by=(ME, FRIEND))
    fifth = shelf.book("Brass Five", (brass, "5"))

    mine, theirs = (_places(manager, fifth, reader=reader)[fifth][0] for reader in (ME, FRIEND))
    assert (mine.highest_read, mine.next.number, mine.ahead) == (3, 4, True)
    assert (theirs.highest_read, theirs.next.number, theirs.ahead, theirs.is_next) == (4, 5, False, True)
    nobody = _places(manager, fifth, reader=uuid4())[fifth][0]
    assert (nobody.highest_read, nobody.next.number) == (None, 1)


def test_many_books_take_one_statement(manager, shelf) -> None:
    works = []
    for n in range(6):
        series = shelf.series(f"Series {n}")
        works += [shelf.book(f"Book {n}.{v}", (series, str(v))) for v in range(1, 5)]
    alone = shelf.book("Harbour of Glass")
    with manager.get_session() as s, _statements(manager) as seen:
        found = read_places(s, user_id=ME, work_ids=[*works, alone])
    assert len(seen) == 1
    assert set(found) == set(works)
    assert [found[work][0].ahead for work in works] == [False, True, True, True] * 6


def test_the_place_of_a_book_does_not_depend_on_the_books_asked_about_with_it(manager, shelf) -> None:
    """The next volume is held back by a series that only it is in, not the book asked about."""
    brass, whole = shelf.series("Brass Cycle"), shelf.series("The Whole Shelf")
    first = shelf.book("Brass Rising", (brass, "1"), (whole, "9"))
    third = shelf.book("Brass at Dusk", (brass, "3"))
    opener = shelf.book("Shelf Zero", (whole, "1"))

    alone = _places(manager, third)[third]
    assert alone[0].next == NextVolume(1, first, "Brass Rising", held_back=True)
    for beside in ((first,), (opener,), (first, opener)):
        assert _places(manager, third, *beside)[third] == alone
    message = _present(_pick(third, "Brass at Dusk"))["refused"][0]["message"]
    assert "held back too" in message and "Present only a replacement: a different book." in message


def test_unplaced_reads_are_this_readers_finished_books_of_the_author_with_no_series(manager, shelf) -> None:
    brass, coast = shelf.series("Brass Cycle"), shelf.series("Marrow Coast")
    other, narrator = shelf.someone_else("Ben Okoro"), shelf.someone_else("A Narrator")
    third = shelf.book("Brass at Dusk", (brass, "3"), credits=((shelf.author, "Author"), (narrator, "Narrator")))
    shelf.book("An Early Tale", read_by=(ME,), read_on=date(2018, 1, 1))
    shelf.book("The Brass Tide", read_by=(ME,), read_on=date(2024, 1, 1))
    # none of these: linked somewhere, not finished, the friend's, by somebody else, by the same narrator
    shelf.book("Tide Out", (coast, "1"), read_by=(ME,))
    shelf.book("Not Yet Read")
    shelf.book("Read by a Friend", read_by=(FRIEND,))
    shelf.book("Harbour of Glass", read_by=(ME,), credits=((other, "Author"),))
    shelf.book("Read Aloud", read_by=(ME,), credits=((other, "Author"), (narrator, "Narrator")))

    with manager.get_session() as s, _statements(manager) as seen:
        found = unplaced_reads(s, user_id=ME, work_ids=[third, uuid4()])
    assert found == {third: ("The Brass Tide", "An Early Tale")}  # the last one finished first
    assert len(seen) == 1


def test_a_volume_finished_under_another_title_is_read_for_that_reader_only(manager, shelf) -> None:
    """GH #413, the real pair: "Midnight Riot" finished, "Rivers of London" stored as another work at the same volume.
    Another reader's finish never counts, and the refusal writes nothing."""
    london = shelf.series("Rivers of London")
    riot = shelf.book("Midnight Riot", (london, "1"), read_by=(FRIEND,))
    rivers = shelf.book("Rivers of London", (london, "1"))
    shelf.book("Rivers of London: The Omnibus", (london, "1", "3"), read_by=(ME,))  # mine counts for me alone

    assert _places(manager, rivers, reader=FRIEND)[rivers][0].finished_here == (SameVolume(riot, "Midnight Riot"),)
    assert [read.title for read in _places(manager, rivers)[rivers][0].finished_here] == [
        "Rivers of London: The Omnibus"
    ]
    assert _places(manager, rivers, reader=uuid4())[rivers][0].finished_here == ()

    before = _rows(manager)
    out = _present(_pick(rivers, "Rivers of London"), reader=FRIEND)
    assert _outcome(out) == ([], [(str(rivers), "already_read")])
    assert f"'Midnight Riot' (work_id {riot})" in out["refused"][0]["message"]
    assert _rows(manager) == before


def test_a_row_ruled_not_a_series_says_nothing(manager, shelf) -> None:
    """The ruling removes the links; one written at the same moment must not hold a book back."""
    label = shelf.series("Best Of The Year", not_a_series_at=datetime.now(UTC))
    book = shelf.book("Harbour of Glass", (label, "7"))
    assert _places(manager, book) == {}
    assert _outcome(_present(_pick(book, "Harbour of Glass"))) == ([str(book)], [])


# --- the tool ------------------------------------------------------------------------------------------------


def test_a_refused_volume_changes_no_table(manager, shelf) -> None:
    brass = shelf.series("Brass Cycle")  # nobody has decided its order: "order matters"
    first = shelf.book("Brass Rising", (brass, "1"))
    third = shelf.book("Brass at Dusk", (brass, "3"))
    before = _rows(manager)

    out = _present(_pick(third, "Brass at Dusk", because_title="Brass Rising"))

    assert _outcome(out) == ([], [(str(third), "later_volume")])
    message = out["refused"][0]["message"]
    assert "volume 3 of 'Brass Cycle'" in message
    assert f"volume 1, 'Brass Rising' (work_id {first})" in message
    assert _rows(manager) == before


def test_the_rest_of_the_call_is_recorded_as_before(manager, shelf) -> None:
    brass = shelf.series("Brass Cycle")
    shelf.book("Brass Rising", (brass, "1"), read_by=(ME,))
    second = shelf.book("The Brass Tide", (brass, "2"))
    third = shelf.book("Brass at Dusk", (brass, "3"))
    alone = shelf.book("Harbour of Glass")
    before = _rows(manager)

    out = _present(
        _pick(third, "Brass at Dusk"),
        _pick(second, "The Brass Tide", justification="It leads on to Brass at Dusk."),
        _pick(alone, "Harbour of Glass"),
    )

    assert _outcome(out) == ([str(second), str(alone)], [(str(third), "later_volume")])
    after = _rows(manager)
    assert {name for name in after if after[name] != before[name]} == {"suggestions"}
    with manager.get_session() as s:
        pitched = s.execute(
            select(Suggestions.work_id, Suggestions.turn_position, Suggestions.justification, Suggestions.status)
            .where(Suggestions.user_id == ME)
            .order_by(Suggestions.turn_position)
        ).all()
    assert [tuple(row) for row in pitched] == [
        (second, 0, "It leads on to Brass at Dusk.", "Suggested"),
        (alone, 1, _WHY, "Suggested"),
    ]


@pytest.mark.parametrize(
    ("order", "refused"),
    [
        ({}, True),
        ({"order_matters": True, "order_decided_by": "scout"}, True),
        ({"order_matters": False, "order_decided_by": "owner"}, False),
    ],
    ids=["undecided", "matters", "does_not_matter"],
)
def test_the_series_order_flag_decides(manager, shelf, order, refused) -> None:
    series = shelf.series("Quiet Cases", **order)
    book = shelf.book("Case Nine", (series, "9"))
    presented, held = _outcome(_present(_pick(book, "Case Nine")))
    assert (presented, held) == (([], [(str(book), "later_volume")]) if refused else ([str(book)], []))


def test_ahead_in_one_of_two_series_is_enough(manager, shelf) -> None:
    """Shaped like a universe list over its parts: with the list's order off the opener stands, and the
    second book is refused by the part it is second in."""
    whole = shelf.series("The Whole Shelf", main_books_count=41, order_matters=False, order_decided_by="data")
    watch = shelf.series("The Night Shelf", main_books_count=8)
    opener = shelf.book("Guarded Shelves", (whole, "8"), (watch, "1"))
    second = shelf.book("Shelves at Arms", (whole, "15"), (watch, "2"))

    out = _present(_pick(opener, "Guarded Shelves"), _pick(second, "Shelves at Arms"))
    assert _outcome(out) == ([str(opener)], [(str(second), "later_volume")])
    assert "volume 2 of 'The Night Shelf'" in out["refused"][0]["message"]
    assert [p.series for p in _places(manager, second)[second]] == ["The Night Shelf", "The Whole Shelf"]


@pytest.mark.parametrize("state", ["saved", "reading"])
def test_a_later_volume_on_the_readers_list_is_refused_and_stays_there(manager, shelf, state) -> None:
    brass = shelf.series("Brass Cycle")
    first = shelf.book("Brass Rising", (brass, "1"))
    third = shelf.book("Brass at Dusk", (brass, "3"))
    with manager.get_session() as s:
        s.add(ToRead(user_id=ME, work_id=third, source="reader", state=state))
    before = _rows(manager)
    assert _outcome(_present(_pick(third, "Brass at Dusk"))) == ([], [(str(third), "later_volume")])
    assert _rows(manager) == before
    assert _outcome(_present(_pick(first, "Brass Rising"))) == ([str(first)], [])


def test_a_volume_being_read_now_is_still_the_next_one(manager, shelf) -> None:
    """Started is not finished: the book itself may be presented, the one after it may not yet."""
    brass = shelf.series("Brass Cycle")
    shelf.book("Brass Rising", (brass, "1"), read_by=(ME,))
    second = shelf.book("The Brass Tide", (brass, "2"))
    third = shelf.book("Brass at Dusk", (brass, "3"))
    with manager.get_session() as s:
        s.add(ToRead(user_id=ME, work_id=second, source="reader", state="reading", format="ebook"))
    out = _present(_pick(second, "The Brass Tide"), _pick(third, "Brass at Dusk"))
    assert _outcome(out) == ([str(second)], [(str(third), "later_volume")])
    assert out["presented"][0]["state"] == "reading"


def test_a_reread_and_an_earlier_volume_are_presented(manager, shelf) -> None:
    brass = shelf.series("Brass Cycle")
    first = shelf.book("Brass Rising", (brass, "1"), read_by=(ME,))
    second = shelf.book("The Brass Tide", (brass, "2"))
    shelf.book("Brass at Dusk", (brass, "3"), read_by=(ME,))
    out = _present(_pick(first, "Brass Rising"), _pick(second, "The Brass Tide"))
    assert _outcome(out) == ([str(first), str(second)], [])
    assert [item["re_read"] for item in out["presented"]] == [True, False]


def test_a_volume_read_in_an_unlinked_copy_is_a_reread_not_a_later_volume(manager, shelf) -> None:
    brass = shelf.series("Brass Cycle")
    shelf.book("Brass Rising", (brass, "1"))
    shelf.book("Brass at Dusk", read_by=(ME,))  # the copy they read, with no link
    linked = shelf.book("Brass at Dusk", (brass, "3"))
    out = _present(_pick(linked, "Brass at Dusk"))
    assert _outcome(out) == ([str(linked)], [])
    assert (out["presented"][0]["re_read"], out["presented"][0]["finished_on"]) == (True, _LONG_AGO.isoformat())


def test_the_title_written_by_the_reader_lifts_it_and_the_series_alone_does_not(manager, shelf) -> None:
    brass = shelf.series("Brass Cycle")
    shelf.book("Brass Rising", (brass, "1"))
    third = shelf.book("Brass at Dusk", (brass, "3"))
    with manager.get_session() as s:
        s.add(
            Suggestions(
                user_id=ME,
                work_id=third,
                status="Dismissed",
                justification="An older reason.",
                suggested_at=datetime.now(UTC) - timedelta(days=200),
            )
        )
    before = _rows(manager)
    asked = _pick(third, "Brass at Dusk", reader_asked=True)

    unnamed = _present(asked, message="What comes after Brass Rising in the Brass Cycle?")
    assert _outcome(unnamed) == ([], [(str(third), "later_volume")])
    assert "reader_asked does not apply" in unnamed["refused"][0]["message"]
    assert _rows(manager) == before  # the older Not for me is not taken back either

    named = _present(asked, message="Tell me about Brass at Dusk, a friend loved it")
    assert _outcome(named) == ([str(third)], [])
    with manager.get_session() as s:
        assert s.execute(select(Suggestions.status, Suggestions.justification)).all() == [("Suggested", _WHY)]


@pytest.fixture
def two_eras(shelf) -> dict[str, UUID]:
    """Shaped like Mistborn: the whole saga numbers the books through, each era has its own numbers, and the
    owner's name of the first era left its old one as an alias."""
    whole = shelf.series("The Brass Saga", main_books_count=4)
    one = shelf.series("Brass Era 1", main_books_count=2, alias_keys=[series_key("The Brass Saga: The First Two")])
    two = shelf.series("Brass Era 2", main_books_count=2)
    return {
        "Brass Rising": shelf.book("Brass Rising", (whole, "1"), (one, "1")),
        "The Brass Tide": shelf.book("The Brass Tide", (whole, "2"), (one, "2")),
        "Brass at Dusk": shelf.book("Brass at Dusk", (whole, "3"), (two, "1")),
        "Brass at Dawn": shelf.book("Brass at Dawn", (whole, "4"), (two, "2")),
    }


@pytest.mark.parametrize(
    ("message", "asked_for"),
    [
        ("Book 2 of the Brass Saga, please", "The Brass Tide"),
        ("Brass 2", "The Brass Tide"),  # the everyday name is the whole saga's
        ("the fourth Brass book", "Brass at Dawn"),
        ("Brass Era 1, book two", "The Brass Tide"),
        ("Brass Era 2 #2", "Brass at Dawn"),
        ("book 2 of Brass Era 2", "Brass at Dawn"),
        ("The Brass Saga: The First Two, volume II", "The Brass Tide"),
        ("I have read 2 Brass books", None),
        ("What is next in Brass Era 2?", None),
    ],
)
def test_the_series_and_the_number_the_reader_wrote_lift_exactly_that_volume(
    manager, two_eras, message, asked_for
) -> None:
    """Every later volume is sent as asked for, and code decides which of them was (ADR-128)."""
    later = [title for title in two_eras if title != "Brass Rising"]
    before = _rows(manager)
    out = _present(*(_pick(two_eras[title], title, reader_asked=True) for title in later), message=message)

    lifted = [str(two_eras[title]) for title in later if title == asked_for]
    held = [(str(two_eras[title]), "later_volume") for title in later if title != asked_for]
    assert _outcome(out) == (lifted, held)
    after = _rows(manager)
    assert {name for name in after if after[name] != before[name]} == ({"suggestions"} if lifted else set())
    with manager.get_session() as s:
        pitched = s.execute(select(Suggestions.work_id, Suggestions.turn_position, Suggestions.status)).all()
    assert [tuple(row) for row in pitched] == [(UUID(work), 0, "Suggested") for work in lifted]


def test_the_series_of_the_authors_other_books_are_read_and_no_one_elses(manager, shelf, two_eras) -> None:
    """The names tell "Brass" from "Brass Era 2". Read as stored: whole places only, dismissed rows left out."""
    other = shelf.someone_else("Ben Okoro")
    shelf.book("Tide Out", (shelf.series("Marrow Coast"), "1"), credits=((other, "Author"),))
    shelf.book("Harbour of Glass", (shelf.series("Quiet Cases", not_a_series_at=datetime.now(UTC)), "2"))
    with manager.get_session() as s, _statements(manager) as seen:
        volumes, names = mcp_server._series_volumes(s, two_eras["The Brass Tide"])
    assert sorted(volumes) == [(("brass",), 2), (("brass era 1", "brass saga the first two"), 2)]
    assert names == {"brass", "brass era 1", "brass saga the first two", "brass era 2"}
    assert len(seen) == 1


def test_a_volume_sent_as_asked_for_costs_one_statement_more_unless_its_title_was_written(manager, two_eras) -> None:
    pick = _pick(two_eras["The Brass Tide"], "The Brass Tide", reader_asked=True)

    def names_read(message: str, *picks: dict) -> int:
        with _statements(manager) as seen:
            _present(*picks, message=message)
        return len([statement for statement in seen if "match_key" in statement])

    assert names_read("The Brass Tide, please", pick) == 0
    assert (
        names_read("Brass 2, please", _pick(two_eras["Brass at Dusk"], "Brass at Dusk")) == 0
    )  # not sent as asked for
    assert names_read("Something new", pick) == 1
    assert names_read("Brass 2, please", pick) == 1


def test_a_finished_volume_nobody_linked_is_named_and_the_right_one_is_reached_by_its_title(manager, shelf) -> None:
    """The gap found in review: volumes 1 and 2 finished, 2 without a link, and 3 asked for by its series."""
    brass = shelf.series("Brass Cycle")
    shelf.book("Brass Rising", (brass, "1"), read_by=(ME,))
    shelf.book("The Brass Tide", read_by=(ME,))
    third = shelf.book("Brass at Dusk", (brass, "3"))
    before = _rows(manager)
    pick = _pick(third, "Brass at Dusk", reader_asked=True)

    refused = _present(pick, message="Which Brass Cycle book is next?")
    assert _outcome(refused) == ([], [(str(third), "later_volume")])
    message = refused["refused"][0]["message"]
    assert "a book they have finished: 'The Brass Tide'" in message and "enrich_and_persist_work" not in message
    assert _rows(manager) == before

    assert _outcome(_present(pick, message="Brass at Dusk, please")) == ([str(third)], [])


def test_a_next_volume_finished_in_an_unlinked_copy_is_not_sent_for(manager, shelf) -> None:
    brass = shelf.series("Brass Cycle")
    first = shelf.book("Brass Rising", (brass, "1"))
    shelf.book("Brass Rising", read_by=(ME,))
    third = shelf.book("Brass at Dusk", (brass, "3"))
    message = _present(_pick(third, "Brass at Dusk"))["refused"][0]["message"]
    assert "a book they have finished: 'Brass Rising'" in message
    assert str(first) not in message and "Present only a replacement: a different book." in message


@pytest.mark.parametrize("state", ["saved", "reading", "removed"])
def test_a_next_volume_on_this_readers_list_is_said_to_be_there(manager, shelf, state) -> None:
    brass = shelf.series("Brass Cycle")
    first = shelf.book("Brass Rising", (brass, "1"))
    third = shelf.book("Brass at Dusk", (brass, "3"))
    with manager.get_session() as s:
        taken_off = datetime.now(UTC) if state == "removed" else None
        s.add(ToRead(user_id=ME, work_id=first, source="reader", state=state, resolved_at=taken_off))
    before = _rows(manager)
    mine = _present(_pick(third, "Brass at Dusk"))["refused"][0]["message"]
    theirs = _present(_pick(third, "Brass at Dusk"), reader=FRIEND)["refused"][0]["message"]
    assert str(first) in mine and str(first) in theirs
    assert ("on their To Read list already" in mine) is (state != "removed")
    assert "To Read list" not in theirs
    assert _rows(manager) == before


def test_a_refusal_with_no_book_at_the_next_place_costs_one_statement_more(manager, shelf) -> None:
    picks = []
    for n in range(4):
        series = shelf.series(f"Series {n}")
        picks.append(_pick(shelf.book(f"Late Book {n}", (series, "5")), f"Late Book {n}"))
    with _statements(manager) as seen:
        out = _present(*picks)
    assert [reason for _work, reason in _outcome(out)[1]] == ["later_volume"] * 4
    assert len([s for s in seen if "work_series" in s]) == 2


def test_it_costs_one_statement_a_call_and_none_when_off(manager, shelf) -> None:
    brass = shelf.series("Brass Cycle")
    shelf.book("Brass Rising", (brass, "1"), read_by=(ME, FRIEND))
    second = shelf.book("The Brass Tide", (brass, "2"))
    others = [shelf.book(title) for title in ("Harbour of Glass", "The Quiet Signal")]
    picks = [
        _pick(second, "The Brass Tide"),
        _pick(others[0], "Harbour of Glass"),
        _pick(others[1], "The Quiet Signal"),
    ]

    with _statements(manager) as off:
        plain = _present(*picks, reader=ME, tool=mcp_server.present_recommendations)
    with _statements(manager) as on:
        ordered = _present(*picks, reader=FRIEND)

    assert plain == ordered  # the same books, the same reader's state: the same answer
    assert len(plain["presented"]) == 3
    assert [s for s in off if "work_series" in s] == []
    extra = [s for s in on if "work_series" in s]
    assert len(extra) == 1
    assert [s for s in on if s not in extra] == off


def test_off_a_later_volume_is_recorded_as_before(manager, shelf) -> None:
    brass = shelf.series("Brass Cycle")
    third = shelf.book("Brass at Dusk", (brass, "3"))
    out = _present(_pick(third, "Brass at Dusk"), tool=mcp_server.present_recommendations)
    assert _outcome(out) == ([str(third)], [])
    with manager.get_session() as s:
        assert s.execute(select(Suggestions.work_id, Suggestions.status)).all() == [(third, "Suggested")]
