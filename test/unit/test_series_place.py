"""The reader's place in a series: read, next, ahead (GH #300, ADR-118).

Pure: `places` over rows as the one read returns them, and that read compiled for Postgres. The
read is executed in test/integration/test_later_volume_db.py. Every series, book and reader here
is invented; the shapes are the ones the design names (a universe list over its smaller series, an
omnibus, a novella between two volumes).
"""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.series import place, service
from agentic_librarian.series.names import SeriesLink, series_key
from agentic_librarian.series.place import (
    NextVolume,
    SameVolume,
    SeriesRow,
    places,
    places_of_new_book,
    refusing,
    same_volume_read,
    volumes_held,
)

BRASS = UUID("00000000-0000-4000-8000-0000000000a1")
COAST = UUID("00000000-0000-4000-8000-0000000000a2")
WORLD = UUID("00000000-0000-4000-8000-0000000000a3")
RIVERS = UUID("00000000-0000-4000-8000-0000000000b1")
NAMES = {BRASS: "Brass Cycle", COAST: "Marrow Coast", WORLD: "The Whole Shelf", RIVERS: "Rivers of London"}


def _d(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def _row(series: UUID, position: str | None, *, end: str | None = None, work: UUID | None = None, **more) -> SeriesRow:
    values = {
        "series_id": series,
        "series": NAMES[series],
        "main_books": None,
        "order_matters": True,
        "work_id": work or uuid4(),
        "title": f"{NAMES[series]} at {position}",
        "position": _d(position),
        "position_end": _d(end),
        "is_compilation": end is not None,
        "finished": False,
    }
    return SeriesRow(**{**values, **more})


def _read(series: UUID, position: str | None, **more) -> SeriesRow:
    return _row(series, position, finished=True, **more)


def _one(rows: list[SeriesRow], book: SeriesRow) -> place.SeriesPlace:
    (found,) = places([*rows, book], [book.work_id])[book.work_id]
    return found


# --- which main volumes a book holds ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("position", "end", "held"),
    [
        ("1", None, (1, 1)),
        ("7.00", None, (7, 7)),  # as Postgres returns a numeric(7, 2)
        ("10", None, (10, 10)),
        ("0", None, None),  # a prequel
        ("0.5", None, None),
        ("2.5", None, None),  # a novella between two volumes is not volume 2
        ("0.99", None, None),
        (None, None, None),  # in the series, place unknown
        ("1", "3", (1, 3)),
        ("0", "3", (1, 3)),
        ("0.5", "2.5", (1, 2)),
        ("2.5", "5", (3, 5)),
        ("2.1", "2.9", None),  # two novellas in one book hold no main volume
        ("1", "99999.99", (1, 99999)),  # the column's largest value: never walked number by number
    ],
)
def test_the_main_volumes_a_book_holds(position, end, held) -> None:
    assert volumes_held(_d(position), _d(end)) == held


# --- next and ahead ---------------------------------------------------------------------------------

_READS = {
    "nothing": ([], None, 1),
    "one_to_five": (["1", "2", "3", "4", "5"], 5, 6),
    "a_gap": (["1", "2", "5"], 5, 6),  # the volume after the HIGHEST one read
    "novella_after_five": (["5", "5.5"], 5, 6),
    "only_the_prequel": (["0"], None, 1),
    "only_a_novella": (["2.5"], None, 1),
    "no_position": ([None], None, 1),
    "two_works_at_one_position": (["2", "2"], 2, 3),
}


@pytest.mark.parametrize("read", _READS)
@pytest.mark.parametrize("position", ["0", "0.5", None, "1", "2", "2.5", "3", "5", "6", "6.5", "7", "9"])
def test_only_a_main_volume_past_the_next_one_is_ahead(read, position) -> None:
    positions, highest, following = _READS[read]
    book = _row(BRASS, position)
    found = _one([_read(BRASS, p) for p in positions], book)

    assert (found.highest_read, found.next.number) == (highest, following)
    main = position is not None and Decimal(position) == int(Decimal(position)) and Decimal(position) >= 1
    assert found.ahead is (main and Decimal(position) > following)
    assert found.is_next is (main and Decimal(position) == following)


@pytest.mark.parametrize(
    ("start", "end", "ahead", "is_next"),
    [
        ("1", "3", False, True),  # holds volume 3, the reader's next
        ("3", "5", False, True),  # begins at it
        ("4", "6", True, False),
        ("3.5", "6", True, False),  # begins with a novella, and its first main volume is the fourth
        ("1", "2", False, False),
    ],
)
def test_an_omnibus_as_a_pick_is_ahead_when_its_first_main_volume_is(start, end, ahead, is_next) -> None:
    found = _one([_read(BRASS, "1"), _read(BRASS, "2")], _row(BRASS, start, end=end))
    assert (found.ahead, found.is_next) == (ahead, is_next)


def test_an_omnibus_read_counts_for_every_volume_in_its_range() -> None:
    omnibus = _read(BRASS, "1", end="3")
    for position, ahead, is_next in (("2", False, False), ("4", False, True), ("5", True, False)):
        found = _one([omnibus], _row(BRASS, position))
        assert (found.highest_read, found.next.number, found.ahead, found.is_next) == (3, 4, ahead, is_next)


def test_a_reread_volume_is_behind_the_reader_and_not_ahead() -> None:
    third = _read(BRASS, "3")
    found = _one([_read(BRASS, "7")], third)
    assert (found.ahead, found.is_next, found.next.number) == (False, False, 8)


def test_another_series_reads_do_not_count() -> None:
    found = _one([_read(COAST, "1"), _read(COAST, "2")], _row(BRASS, "2"))
    assert (found.highest_read, found.ahead) == (None, True)


# --- a series whose order does not matter -------------------------------------------------------------


def test_a_series_whose_order_does_not_matter_never_objects_and_has_no_next() -> None:
    found = _one([_read(WORLD, "1", order_matters=False)], _row(WORLD, "30", order_matters=False))
    assert (found.order_matters, found.ahead, found.is_next) == (False, False, False)
    assert (found.highest_read, found.next) == (None, None)
    assert (found.series, found.position) == ("The Whole Shelf", Decimal("30"))


# --- a book in several series ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("small_order", "big_order", "refused_by"),
    [(True, True, WORLD), (True, False, None), (False, True, WORLD), (False, False, None)],
)
def test_volume_one_of_one_series_does_not_excuse_being_ahead_in_another(small_order, big_order, refused_by) -> None:
    """The next volume of the small series, and far on in the big one: an OR, not an AND."""
    book = uuid4()
    rows = [
        _row(BRASS, "1", work=book, main_books=8, order_matters=small_order),
        _row(WORLD, "8", work=book, main_books=41, order_matters=big_order),
    ]
    found = places(rows, [book])[book]
    assert [p.series_id for p in found] == [BRASS, WORLD]  # smallest first
    refusal = refusing(found)
    assert (refusal.series_id if refusal else None) == refused_by


def test_ahead_in_the_small_series_only_is_refused_by_it() -> None:
    book = uuid4()
    rows = [
        _row(BRASS, "2", work=book, main_books=8),
        _row(WORLD, "15", work=book, main_books=41, order_matters=False),
    ]
    assert refusing(places(rows, [book])[book]).series_id == BRASS


def test_with_two_refusing_series_the_smallest_one_is_named() -> None:
    book, opener_small, opener_big = uuid4(), uuid4(), uuid4()
    rows = [
        _row(WORLD, "15", work=book, main_books=41),
        _row(WORLD, "1", work=opener_big, main_books=41),
        _row(BRASS, "2", work=book, main_books=8),
        _row(BRASS, "1", work=opener_small, main_books=8),
    ]
    refusal = refusing(places(rows, [book])[book])
    assert (refusal.series_id, refusal.next.work_id, refusal.next.held_back) == (BRASS, opener_small, False)


def test_the_size_is_the_volumes_the_catalog_links_when_hardcover_gave_none() -> None:
    book = uuid4()
    rows = [
        _row(BRASS, "1", work=book),
        _row(BRASS, "2"),
        _row(BRASS, "2"),  # a duplicate work is not another volume
        _row(BRASS, "2.5"),
        _row(WORLD, "3", work=book, order_matters=False),
        *(_row(WORLD, str(n), order_matters=False) for n in (1, 2)),
    ]
    assert [(p.series_id, p.books) for p in places(rows, [book])[book]] == [(BRASS, 2), (WORLD, 3)]
    # a count of 0 is no count (`series/order.py` reads it so too), not the smallest series of all
    zero = [row._replace(main_books=0) if row.series_id == WORLD else row for row in rows]
    assert [(p.series_id, p.books) for p in places(zero, [book])[book]] == [(BRASS, 2), (WORLD, 3)]


# --- the reader's next volume ------------------------------------------------------------------------------


def test_the_next_volume_carries_its_work_and_title_when_the_catalog_holds_it() -> None:
    second = _row(BRASS, "2", title="The Brass Tide")
    found = _one([_read(BRASS, "1"), second], _row(BRASS, "4"))
    assert found.next == NextVolume(2, second.work_id, "The Brass Tide", held_back=False)


def test_a_next_volume_the_catalog_lacks_has_a_number_only() -> None:
    found = _one([_read(BRASS, "1")], _row(BRASS, "4"))
    assert found.next == NextVolume(2, None, None, held_back=False)


def test_the_next_volume_is_the_single_book_before_an_omnibus_that_begins_there() -> None:
    omnibus = _row(BRASS, "1", end="3", title="A Brass Omnibus")
    unranged = _row(BRASS, "1", is_compilation=True, title="A Brass Collection")
    single = _row(BRASS, "1", title="Brass One")
    assert _one([omnibus, unranged, single], _row(BRASS, "4")).next.work_id == single.work_id
    assert _one([omnibus], _row(BRASS, "4")).next.work_id == omnibus.work_id
    # one that began earlier is not offered as the next volume
    assert _one([_read(BRASS, "1"), omnibus], _row(BRASS, "4")).next == NextVolume(2, None, None, False)


@pytest.mark.parametrize("free_first", [True, False])
def test_of_two_works_at_the_next_place_the_one_that_can_be_offered_is_named(free_first) -> None:
    """A split edition or a wrong link: two works at one place, one of them far on in another series."""
    titles = ("A Brass Start", "Brass Rising") if free_first else ("Brass Rising", "A Brass Start")
    free, held = _row(BRASS, "1", title=titles[0]), _row(BRASS, "1", title=titles[1])
    found = _one([free, held, _row(WORLD, "9", work=held.work_id)], _row(BRASS, "3"))
    assert found.next == NextVolume(1, free.work_id, titles[0], held_back=False)


def test_the_next_volume_does_not_depend_on_the_order_of_the_rows() -> None:
    twins = [_row(BRASS, "1", title="Brass One"), _row(BRASS, "1", title="Brass One")]
    book = _row(BRASS, "3")
    assert _one(twins, book).next == _one(twins[::-1], book).next


# --- no way round in a circle --------------------------------------------------------------------------------


def test_a_next_volume_that_another_series_holds_back_is_marked() -> None:
    """Two numberings of the same books, both in force: each refuses the other's opener."""
    lamp, nephew, third = uuid4(), uuid4(), uuid4()
    rows = [
        _row(BRASS, "1", work=lamp),
        _row(BRASS, "3", work=third),
        _row(BRASS, "6", work=nephew),
        _row(COAST, "1", work=nephew),
        _row(COAST, "2", work=lamp),
        _row(COAST, "5", work=third),
    ]
    found = places(rows, [third])[third]
    assert {p.series_id: (p.next.work_id, p.next.held_back) for p in found} == {
        BRASS: (lamp, True),
        COAST: (nephew, True),
    }
    assert refusing(found) is not None  # still refused, by one of them


def test_the_refusal_prefers_the_series_whose_next_volume_can_be_offered() -> None:
    """An umbrella whose parts are read in order: naming the small series would send the model to its
    opener, which the umbrella refuses in turn."""
    book, small_opener, first_of_all = uuid4(), uuid4(), uuid4()
    rows = [
        _row(BRASS, "2", work=book, main_books=3),
        _row(BRASS, "1", work=small_opener, main_books=3),
        _row(WORLD, "15", work=book, main_books=16),
        _row(WORLD, "14", work=small_opener, main_books=16),
        _row(WORLD, "1", work=first_of_all, main_books=16),
    ]
    refusal = refusing(places(rows, [book])[book])
    assert (refusal.series_id, refusal.next.work_id) == (WORLD, first_of_all)


# --- many books at once ---------------------------------------------------------------------------------------


def test_many_books_are_placed_from_one_set_of_rows() -> None:
    first, third, prequel, alone = _row(BRASS, "1"), _row(BRASS, "3"), _row(COAST, "0"), uuid4()
    found = places([first, third, prequel], [first.work_id, third.work_id, prequel.work_id, alone])
    assert set(found) == {first.work_id, third.work_id, prequel.work_id}  # a book in no series is absent
    assert [found[w][0].ahead for w in (first.work_id, third.work_id, prequel.work_id)] == [False, True, False]


def test_only_the_books_asked_for_are_answered() -> None:
    asked, other = _row(BRASS, "1"), _row(BRASS, "2")
    assert set(places([asked, other], [asked.work_id])) == {asked.work_id}


def test_no_place_refuses_nothing() -> None:
    assert refusing(()) is None


# --- a volume the reader has finished under another work (GH #413) -----------------------------------------------------
# The regression pair is the real one from GH #413: "Rivers of London" was offered to readers who had finished it as
# "Midnight Riot", its US title. Both are volume 1 of the same series, read in order, and the web look-up stored the
# second as a new work. Every other series and book here is invented.


def test_the_us_title_of_a_finished_first_volume_is_read_at_its_place() -> None:
    riot = _read(RIVERS, "1", title="Midnight Riot")
    rivers = _row(RIVERS, "1", title="Rivers of London")
    soho = _row(RIVERS, "2", title="Moon Over Soho")

    found = places([riot, rivers, soho], [rivers.work_id, soho.work_id])

    (place_of_rivers,) = found[rivers.work_id]
    assert place_of_rivers.finished_here == (SameVolume(riot.work_id, "Midnight Riot"),)
    assert same_volume_read(found[rivers.work_id]) is place_of_rivers
    # nothing else about its place changes: it is behind the reader, neither next nor ahead
    assert (place_of_rivers.highest_read, place_of_rivers.is_next, place_of_rivers.ahead) == (1, False, False)
    # the next volume is not read anywhere
    assert found[soho.work_id][0].finished_here == () and same_volume_read(found[soho.work_id]) is None


@pytest.mark.parametrize(
    ("book", "finished"),
    [
        (("2.5", None, False), ("2.5", None, False)),  # a novella is no volume
        (("0", None, False), ("0", None, False)),  # nor a prequel
        ((None, None, False), (None, None, False)),  # nor a book whose place nobody knows
        (("1", "3", True), ("1", "3", True)),  # a set holds several volumes: not one book's place
        (("1", None, True), ("1", None, False)),  # a compilation without its range may hold more than volume 1
        (("1", "1.5", False), ("1", None, False)),  # a volume with a novella bound in holds more than the volume
        (("1", None, False), ("2", None, False)),  # another volume
        (("2", None, False), ("1.5", None, False)),  # a novella beside it
    ],
    ids=["novella", "prequel", "no_place", "omnibus", "unranged_compilation", "volume_and_novella", "other", "half"],
)
def test_only_one_whole_volume_held_by_both_is_the_same_place(book, finished) -> None:
    position, end, compilation = book
    read_position, read_end, read_compilation = finished
    asked = _row(BRASS, position, end=end, is_compilation=compilation)
    read = _read(BRASS, read_position, end=read_end, is_compilation=read_compilation)

    (found,) = places([read, asked], [asked.work_id])[asked.work_id]

    assert found.finished_here == () and same_volume_read((found,)) is None


@pytest.mark.parametrize(
    ("finished", "holds"),
    [(("1", "3"), True), (("2", "5"), True), (("0.5", "2.5"), True), (("3", "5"), False), (("2.1", "2.9"), False)],
)
def test_a_finished_omnibus_counts_for_each_whole_volume_in_its_range_as_it_does_for_the_readers_place(
    finished, holds
) -> None:
    """The rule reads "finished" as the series rule does (`volumes_held`): a set the reader finished holds every whole
    volume in its range, and the single volume 2 is then one they have read."""
    omnibus = _read(BRASS, finished[0], end=finished[1], title="The Brass Omnibus")
    second = _row(BRASS, "2")

    (found,) = places([omnibus, second], [second.work_id])[second.work_id]

    assert found.finished_here == ((SameVolume(omnibus.work_id, "The Brass Omnibus"),) if holds else ())


def test_a_series_whose_order_does_not_matter_has_no_same_place() -> None:
    read = _read(WORLD, "1", order_matters=False)
    asked = _row(WORLD, "1", order_matters=False)

    (found,) = places([read, asked], [asked.work_id])[asked.work_id]

    assert found.finished_here == () and same_volume_read((found,)) is None


def test_a_work_at_the_same_place_that_is_not_finished_does_not_count() -> None:
    """Started, abandoned or on the To Read list: none is a finish, and only a finish is in the rows (the read's
    `finished` is a row of the reader's history, `test_the_reads_sql`)."""
    other = _row(BRASS, "1", title="Brass Rising")
    asked = _row(BRASS, "1", title="Brass Rising Again")

    (found,) = places([other, asked], [asked.work_id])[asked.work_id]

    assert found.finished_here == () and found.highest_read is None and found.is_next


def test_a_finished_volume_of_another_series_at_the_same_number_does_not_count() -> None:
    (found,) = places([_read(COAST, "1"), asked := _row(BRASS, "1")], [asked.work_id])[asked.work_id]
    assert found.finished_here == ()


def test_the_book_itself_finished_is_not_its_own_same_place() -> None:
    """That is the plain "already read", which every caller judges by the book's own record."""
    asked = _read(BRASS, "1")
    (found,) = places([asked], [asked.work_id])[asked.work_id]
    assert found.finished_here == ()


def test_every_finished_work_at_the_place_is_named_in_one_order_whatever_the_rows() -> None:
    first, second = _read(BRASS, "1", title="Brass Rising"), _read(BRASS, "1", title="A Brass Start")
    asked = _row(BRASS, "1", title="Brass Rising (US)")

    one = places([first, second, asked], [asked.work_id])[asked.work_id][0].finished_here
    other = places([asked, second, first], [asked.work_id])[asked.work_id][0].finished_here

    assert one == other == (SameVolume(second.work_id, "A Brass Start"), SameVolume(first.work_id, "Brass Rising"))


def test_one_series_that_shows_the_same_place_is_enough_and_is_the_one_named() -> None:
    """A book in a universe list, whose order does not matter, and in its own series, whose order does."""
    book = uuid4()
    rows = [
        _row(WORLD, "8", work=book, main_books=41, order_matters=False),
        _read(WORLD, "8", main_books=41, order_matters=False),
        _row(BRASS, "1", work=book, main_books=8),
        _read(BRASS, "1", main_books=8, title="Brass Rising"),
    ]

    found = places(rows, [book])[book]

    assert same_volume_read(found).series_id == BRASS
    assert same_volume_read(found).finished_here[0].title == "Brass Rising"
    assert same_volume_read(()) is None


def test_a_large_omnibus_is_never_walked_number_by_number() -> None:
    huge = _read(BRASS, "1", end="99999.99")
    asked = _row(BRASS, "99999")
    (found,) = places([huge, asked], [asked.work_id])[asked.work_id]
    assert [read.work_id for read in found.finished_here] == [huge.work_id]


# --- the read ---------------------------------------------------------------------------------------------------


def test_the_read_is_one_statement_for_any_number_of_books() -> None:
    rows = [_row(BRASS, "1"), _row(BRASS, "3")]
    session = MagicMock()
    session.execute.return_value.all.return_value = [tuple(row) for row in rows]
    found = place.read_places(session, user_id=uuid4(), work_ids=[row.work_id for row in rows] * 20)
    session.execute.assert_called_once()
    assert [found[row.work_id][0].ahead for row in rows] == [False, True]


def test_no_book_asked_for_reads_nothing() -> None:
    session = MagicMock()
    assert place.read_places(session, user_id=uuid4(), work_ids=[]) == {}
    session.execute.assert_not_called()


def test_the_reads_sql() -> None:
    reader, book = uuid4(), uuid4()
    compiled = place.series_rows_select(reader, [book]).compile(dialect=postgresql.dialect())
    sql = " ".join(str(compiled).split()).replace("::UUID", "")
    # every column named: no entity is loaded, and nothing of the reader's but whether they finished it
    assert sql.startswith(
        "SELECT work_series.series_id, series.name, series.main_books_count, series.order_matters,"
        " work_series.work_id, works.title, work_series.position, work_series.position_end,"
        " work_series.is_compilation, work_series.work_id IN (SELECT editions.work_id FROM editions"
        " JOIN reading_history ON reading_history.edition_id = editions.id"
        " WHERE reading_history.user_id = %(user_id_1)s) AS finished FROM work_series"
    )
    # every book of the asked books' series, and every other series those are in: a next volume's own
    # series are then all here, whichever books were asked about
    assert (
        "work_series.series_id IN (SELECT work_series_1.series_id FROM work_series AS work_series_1"
        " WHERE work_series_1.work_id IN (SELECT work_series_2.work_id FROM work_series AS work_series_2"
        " WHERE work_series_2.series_id IN (SELECT work_series_3.series_id FROM work_series AS work_series_3"
        " WHERE work_series_3.work_id IN (__[POSTCOMPILE_work_id_1]))))" in sql
    )
    assert "series.not_a_series_at IS NULL" in sql
    assert compiled.params["user_id_1"] == reader and compiled.params["work_id_1"] == [book]
    assert [column.name for column in place.series_rows_select(reader, [book]).selected_columns] == [
        "series_id", "name", "main_books_count", "order_matters", "work_id", "title", "position", "position_end",
        "is_compilation", "finished",
    ]  # fmt: skip


# --- finished books that have no place ---------------------------------------------------------------------------------


def test_unplaced_reads_are_given_per_book_as_the_statement_orders_them() -> None:
    first, second = uuid4(), uuid4()
    session = MagicMock()
    session.execute.return_value.all.return_value = [(first, "Brass Late"), (second, "Tide"), (first, "Brass Early")]
    found = place.unplaced_reads(session, user_id=uuid4(), work_ids=[first, second, uuid4()])
    assert found == {first: ("Brass Late", "Brass Early"), second: ("Tide",)}
    session.execute.assert_called_once()


def test_unplaced_reads_of_no_book_read_nothing() -> None:
    session = MagicMock()
    assert place.unplaced_reads(session, user_id=uuid4(), work_ids=[]) == {}
    session.execute.assert_not_called()


def test_the_unplaced_reads_sql() -> None:
    reader, book = uuid4(), uuid4()
    compiled = place.unplaced_reads_select(reader, [book]).compile(dialect=postgresql.dialect())
    sql = " ".join(str(compiled).split()).replace("::UUID", "")
    assert sql.startswith(
        "SELECT work_contributors_1.work_id, works.title FROM work_contributors AS work_contributors_1"
    )
    assert "work_contributors_2.author_id = work_contributors_1.author_id" in sql
    assert "reading_history.user_id = %(user_id_1)s" in sql
    # linked to no series at all: a book of the author's other series is no candidate
    assert "NOT (EXISTS (SELECT work_series.work_id FROM work_series WHERE work_series.work_id = works.id))" in sql
    assert "works.id != work_contributors_1.work_id" in sql
    assert "max(reading_history.date_completed) DESC" in sql  # the last one read is the likeliest
    assert compiled.params["user_id_1"] == reader and compiled.params["work_id_1"] == [book]
    assert [value for name, value in compiled.params.items() if name.startswith("role")] == ["Author", "Author"]


# --- a book that is not in the catalog yet (GH #347) -----------------------------------------------------------------


def _link(series: UUID | str, position: str | None, *, hardcover_id: int | None = None) -> SeriesLink:
    name = NAMES.get(series, series)
    return SeriesLink(
        name=name,
        key=series_key(name),
        position=_d(position),
        position_end=None,
        position_text=position or "",
        is_compilation=False,
        source="hardcover" if hardcover_id else "title_label",
        hardcover_series_id=hardcover_id,
    )


def _stored(series: UUID, author: str = "Ada Vane", **more) -> service.SeriesRow:
    values = {"hardcover_series_id": None, "author_keys": service.author_keys([author]), "alias_keys": ()}
    return service.SeriesRow(id=series, name=NAMES[series], match_key=series_key(NAMES[series]), **{**values, **more})


@pytest.fixture
def new_book(monkeypatch):
    """``new_book(links, stored, rows)``: its places, where the catalog holds these series and these books of them."""

    def run(links, stored=(), rows=(), author: str = "Ada Vane") -> tuple[place.SeriesPlace, ...]:
        monkeypatch.setattr(service, "load_catalog", lambda *_args: service.Catalog(frozenset(), tuple(stored)))
        session = MagicMock()
        session.scalars.return_value.all.return_value = [row.work_id for row in rows]
        session.execute.return_value.all.return_value = list(rows)
        return places_of_new_book(session, user_id=uuid4(), links=links, author=author)

    return run


def test_a_first_volume_of_a_series_nobody_knows_may_come_in_and_a_later_one_is_ahead(new_book) -> None:
    (first,) = new_book([_link("Quiet Tides", "1")])
    (second,) = new_book([_link("Quiet Tides", "2")])

    assert (first.series, first.is_next, first.ahead) == ("Quiet Tides", True, False)
    assert second.ahead and second.next == NextVolume(1, None, None, held_back=False)
    assert refusing((first,)) is None and refusing((second,)) is second


def test_a_new_volume_is_placed_by_what_the_reader_has_read_of_the_series(new_book) -> None:
    rows = [_read(BRASS, "1"), _read(BRASS, "2"), _row(BRASS, "4")]

    (third,) = new_book([_link(BRASS, "3")], [_stored(BRASS)], rows)
    (fifth,) = new_book([_link(BRASS, "5")], [_stored(BRASS)], rows)

    assert (third.is_next, third.ahead) == (True, False) and (fifth.is_next, fifth.ahead) == (False, True)


def test_a_new_volume_is_never_ahead_where_the_order_does_not_matter(new_book) -> None:
    rows = [_row(BRASS, "1", order_matters=False)]

    (seventh,) = new_book([_link(BRASS, "7")], [_stored(BRASS)], rows)

    assert not seventh.ahead and seventh.order_matters is False and refusing((seventh,)) is None


def test_a_series_the_owner_ruled_out_places_nothing(new_book) -> None:
    dismissed = _stored(BRASS, hardcover_series_id=7, not_a_series=True)

    assert new_book([_link(BRASS, "9", hardcover_id=7)], [dismissed]) == ()


def test_a_series_of_the_same_name_by_somebody_else_is_another_one(new_book) -> None:
    rows = [_read(BRASS, "1"), _read(BRASS, "2")]

    (third,) = new_book([_link(BRASS, "3")], [_stored(BRASS)], rows, author="Bo Reed")

    assert third.ahead and third.highest_read is None


def test_one_series_in_which_it_is_ahead_is_enough_and_an_unknown_place_is_none(new_book) -> None:
    both = new_book([_link(BRASS, "1"), _link(WORLD, "30")])
    unknown = new_book([_link(BRASS, None)])

    assert refusing(both).series == NAMES[WORLD]
    assert len(unknown) == 1 and refusing(unknown) is None


def test_a_book_without_links_costs_no_statement() -> None:
    session = MagicMock()

    assert places_of_new_book(session, user_id=uuid4(), links=[], author="Ada Vane") == ()
    assert session.mock_calls == []
