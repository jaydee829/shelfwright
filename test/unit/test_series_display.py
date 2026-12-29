"""What a screen shows of a book's series and title (GH #300, ADR-125).

Pure: `book_on_screen` over links as the one read returns them, that read compiled for Postgres, and
the read over a mocked session. The statements run in test/integration/test_series_display_db.py."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.series import display
from agentic_librarian.series.display import LinkRow, book_on_screen
from agentic_librarian.series.names import series_key


def _link(name: str, position: str | None = None, end: str | None = None, *, books: int | None = 5, **more) -> LinkRow:
    values = {
        "work_id": UUID(int=1),
        "series_id": uuid4(),
        "name": name,
        "match_key": series_key(name),
        "alias_keys": [],
        "main_books": books,
        "position": None if position is None else Decimal(position),
        "position_end": None if end is None else Decimal(end),
        "is_compilation": end is not None,
    }
    return LinkRow(**{**values, **more})


def _line(*links: LinkRow) -> list[tuple[str, str | None]]:
    return [(s["name"], s["number"]) for s in book_on_screen("Any Title", links).series]


# --- the number -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("position", "end", "number"),
    [
        ("1.00", None, "1"),
        ("10.00", None, "10"),  # not "1E+1", which is what a normalized Decimal prints as
        ("100.00", None, "100"),
        ("2.50", None, "2.5"),
        ("0.10", None, "0.1"),
        ("0.00", None, "0"),
        ("1.00", "3.00", "1-3"),
        ("0.50", "10.00", "0.5-10"),
        (None, None, None),
    ],
)
def test_a_number_reads_as_a_person_writes_it(position, end, number):
    assert _line(_link("The Empyrean", position, end)) == [("The Empyrean", number)]


def test_a_set_whose_last_volume_is_not_known_has_no_number():
    """Hardcover gives a boxed set the place of its first book. "#1" would say it is that book."""
    assert _line(_link("The Camel Club", "1", is_compilation=True)) == [("The Camel Club", None)]


def test_a_book_in_no_series_has_no_line_and_its_own_title():
    assert book_on_screen("Project Hail Mary", []) == ("Project Hail Mary", [])


# --- which series, and in what order ----------------------------------------------------------------


def test_the_smallest_series_first_then_the_largest_and_no_third():
    era, saga, cosmere = (
        _link("Mistborn Era 1", "1", books=3),
        _link("The Mistborn Saga", "1", books=7),
        _link("The Cosmere", "3", books=30),
    )
    expected = [("Mistborn Era 1", "1"), ("The Cosmere", "3")]
    for links in ([era, saga, cosmere], [cosmere, saga, era], [saga, cosmere, era]):
        assert _line(*links) == expected


def test_series_of_one_size_are_ordered_by_name_whatever_order_they_are_read_in():
    links = [_link(name, "1", books=9) for name in ("the b cycle", "A Cycle", "C Cycle")]
    assert _line(*links) == _line(*reversed(links)) == [("A Cycle", "1"), ("the b cycle", "1")]


def test_two_series_of_one_name_and_size_keep_one_order():
    """The id settles what the name cannot."""
    first, second = (_link("Twin", str(n), books=2, series_id=UUID(int=n)) for n in (1, 2))
    assert _line(first, second) == _line(second, first) == [("Twin", "1"), ("Twin", "2")]


@pytest.mark.parametrize("unknown", [None, 0])
def test_a_series_whose_size_is_not_known_never_takes_the_place_of_one_whose_size_is(unknown):
    small, large = _link("City Watch", "1", books=8), _link("Discworld", "8", books=41)
    puzzle = _link("A Shelf Nobody Counted", "4", books=unknown)
    assert _line(puzzle, large, small) == [("City Watch", "1"), ("Discworld", "8")]
    assert _line(puzzle, large) == [("Discworld", "8"), ("A Shelf Nobody Counted", "4")]


def test_series_that_nobody_counted_are_ordered_by_name():
    links = [_link(name, "1", books=None) for name in ("Gamma", "alpha", "Beta")]
    assert _line(*links) == _line(*reversed(links)) == [("alpha", "1"), ("Beta", "1")]


# --- the title ----------------------------------------------------------------------------------------


def _title(title: str, *links: LinkRow) -> str:
    return book_on_screen(title, links).title


EMPYREAN = "Fourth Wing (The Empyrean, #1)"


def test_a_title_loses_the_series_the_book_is_linked_to_at_that_number():
    assert _title(EMPYREAN, _link("The Empyrean", "1")) == "Fourth Wing"


@pytest.mark.parametrize(
    "links",
    [
        pytest.param([], id="in no series"),
        pytest.param([("Another Series", "1")], id="in another series"),
        pytest.param([("The Empyrean", "2")], id="at another number"),
        pytest.param([("The Empyrean", None)], id="with no number, which the screen would lose"),
        pytest.param([("The Empyrean", "1", "3")], id="as a set that begins there"),
    ],
)
def test_a_title_keeps_the_series_the_book_is_not_linked_to_at_that_number(links):
    assert _title(EMPYREAN, *(_link(*link) for link in links)) == EMPYREAN


def test_a_set_of_unknown_length_is_not_its_first_volume():
    assert _title(EMPYREAN, _link("The Empyrean", "1", is_compilation=True)) == EMPYREAN


@pytest.mark.parametrize(
    ("title", "links", "shown"),
    [
        ("The Slow Regard of Silent Things (The Kingkiller Chronicle, #2.5)", [("The Kingkiller Chronicle", "2.50")],
         "The Slow Regard of Silent Things"),
        ("The Camel Club Box Set (The Camel Club, #1-3)", [("The Camel Club", "1", "3")], "The Camel Club Box Set"),
        ("The Camel Club Box Set (The Camel Club, #1-3)", [("The Camel Club", "1", "2")],
         "The Camel Club Box Set (The Camel Club, #1-3)"),
        # Both series of a label, or none of it: half a label would say the book is in one series.
        ("Guards! Guards! (Discworld, #8; City Watch, #1)", [("Discworld", "8"), ("City Watch", "1")],
         "Guards! Guards!"),
        ("Guards! Guards! (Discworld, #8; City Watch, #1)", [("Discworld", "8")],
         "Guards! Guards! (Discworld, #8; City Watch, #1)"),
        ("Guards! Guards! (Discworld, #8; The Discworld, #1)", [("Discworld", "8")],
         "Guards! Guards! (Discworld, #8; The Discworld, #1)"),
    ],
)  # fmt: skip
def test_the_whole_label_goes_or_none_of_it(title, links, shown):
    assert _title(title, *(_link(*link) for link in links)) == shown


def test_the_series_that_was_named_need_not_be_one_of_the_two_on_the_line():
    """ "Mistborn, #4" is The Mistborn Saga, the middle one of three."""
    era, saga, cosmere = (
        _link("Mistborn Era 2", "1", books=4),
        _link("The Mistborn Saga", "4", books=7),
        _link("The Cosmere", "8", books=30),
    )
    shown = book_on_screen("The Alloy of Law (Mistborn, #4)", [era, saga, cosmere])
    assert shown.title == "The Alloy of Law"
    assert [s["name"] for s in shown.series] == ["Mistborn Era 2", "The Cosmere"]


@pytest.mark.parametrize(
    ("title", "links"),
    [
        ("Guards! Guards! (Discworld; City Watch, #1)", [("City Watch", "1")]),
        ("Guards! Guards! (Discworld, #8, City Watch, #1)", [("Discworld", "8")]),
        ("Guards! Guards! (Discworld, #8, City Watch, #1)", [("Discworld", "8"), ("City Watch", "1")]),
        ("X Omnibus (X Files, #1, #2, #3)", [("X Files", "1")]),
        ("X Omnibus (X Files, #1 & #2)", [("X Files", "1")]),
        ("Outbound (Star Wars, #1 / Thrawn, #3)", [("Star Wars", "1")]),
        ("Steel and Snow (A Song of Ice and Fire, #3 Part #1)", [("A Song of Ice and Fire", "3")]),
        ("A Box (Foo Bar, #3-1)", [("Foo Bar", "3")]),
    ],
)
def test_a_label_that_says_more_than_was_understood_stays(title, links):
    """The line would show only the part that was: the rest would be lost."""
    assert _title(title, *(_link(*link) for link in links)) == title


@pytest.mark.parametrize(
    ("title", "link"),
    [
        ("Mistborn (Mistborn Trilogy, #2)", ("Mistborn", "2")),
        ("Mistborn (Mistborn Saga, #1-3)", ("The Mistborn Saga", "1", "3")),
        ("Red Rising (The Red Rising Saga, #2)", ("Red Rising Saga", "2")),
        ("Gossip Girl (Gossip Girl Series, #3)", ("Gossip Girl", "3")),
        ("Naruto (Naruto Books, #5)", ("Naruto", "5")),
        ("Sinners (Sinners Duet, #2)", ("Sinners", "2")),
    ],
)
def test_a_later_volume_titled_as_its_series_keeps_its_label_also_with_a_kind_word(title, link):
    """ "Mistborn" alone is the first book, in an undo text as in the delete question."""
    assert _title(title, _link(*link)) == title


def test_the_first_volume_may_be_titled_as_its_series():
    assert _title("Red Rising (Red Rising Saga, #1)", _link("Red Rising Saga", "1")) == "Red Rising"


def test_a_renamed_series_is_known_by_its_old_names():
    """The owner's name for a row keeps the old one as an alias."""
    renamed = _link("Mistborn Era 1", "1", alias_keys=["mistborn saga original", "mistborn"])
    assert _title("The Final Empire (Mistborn, #1)", renamed) == "The Final Empire"


def test_a_label_and_a_series_that_differ_by_a_trailing_duet_are_one():
    """The owner's rule for a book's own label (2026-12-25, series/compare.py), at an equal place only."""
    assert _title("Sinner (Sinners Duet, #1)", _link("Sinners", "1")) == "Sinner"
    assert _title("Sinner (Sinners Duet, #1)", _link("Sinners", "2")) == "Sinner (Sinners Duet, #1)"


@pytest.mark.parametrize(
    "title",
    [
        "Saga (Saga, #2)",  # "Saga" alone is another book, and an undo text would name that one
        "Saga, Volume Two (Book #2)",  # numbers the title and names no series
        "Dungeon Crawler Carl (Unabridged)",
        "It",
    ],
)
def test_what_is_part_of_the_title_stays(title):
    assert _title(title, _link("Saga", "2")) == title


def test_the_rest_of_the_title_keeps_its_own_characters():
    """The label is read from a compatibility form of the title, in which "™" is "TM"."""
    assert _title("The Brand™… Rises  (Brands, #1)", _link("Brands", "1")) == "The Brand™… Rises"


# --- the read -------------------------------------------------------------------------------------------


def _session(rows: list[LinkRow]) -> MagicMock:
    session = MagicMock()
    session.execute.return_value.all.return_value = [tuple(row) for row in rows]
    return session


def test_every_book_asked_about_is_answered_by_one_statement():
    guards, hail, wing = uuid4(), uuid4(), uuid4()
    session = _session(
        [
            _link("Discworld", "8", books=41, work_id=guards),
            _link("The Empyrean", "1", work_id=wing),
            _link("City Watch", "1", books=8, work_id=guards),
        ]
    )

    found = display.read_books_on_screen(
        session, {guards: "Guards! Guards!", hail: "Project Hail Mary", wing: EMPYREAN}
    )

    assert found == {
        guards: ("Guards! Guards!", [{"name": "City Watch", "number": "1"}, {"name": "Discworld", "number": "8"}]),
        hail: ("Project Hail Mary", []),
        wing: ("Fourth Wing", [{"name": "The Empyrean", "number": "1"}]),
    }
    assert session.execute.call_count == 1


def test_a_fault_with_one_book_costs_that_book_its_line_and_not_the_page(monkeypatch, caplog):
    wing, odd = uuid4(), uuid4()
    session = _session([_link("The Empyrean", "1", work_id=wing), _link("Odd", "1", work_id=odd)])
    decide = display.book_on_screen

    def faulty(title, links):
        if title == "Someone's Secret Reading (Odd, #1)":
            raise ValueError(title)
        return decide(title, links)

    monkeypatch.setattr(display, "book_on_screen", faulty)
    found = display.read_books_on_screen(session, {wing: EMPYREAN, odd: "Someone's Secret Reading (Odd, #1)"})

    assert found[wing] == ("Fourth Wing", [{"name": "The Empyrean", "number": "1"}])
    assert found[odd] == ("Someone's Secret Reading (Odd, #1)", [])
    # What a reader has read stays out of the log; the book can be found by its id.
    assert str(odd) in caplog.text and "ValueError" in caplog.text
    assert "Secret" not in caplog.text


def test_a_number_no_column_holds_does_not_break_the_page():
    title = f"Foo (Bar, #{'9' * 27})"
    work = uuid4()
    assert display.read_books_on_screen(_session([]), {work: title}) == {work: (title, [])}


def test_no_books_cost_no_statement():
    session = _session([])
    assert display.read_books_on_screen(session, {}) == {}
    assert session.execute.call_count == 0


def test_the_statement_leaves_out_what_is_not_a_series_and_knows_no_reader():
    work = uuid4()
    compiled = display.links_select([work]).compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "series.not_a_series_at IS NULL" in sql
    assert "user" not in sql
    assert compiled.params == {"work_id_1": [work]}
    # The columns are read by position (`LinkRow(*row)`).
    names = [c.name for c in display.links_select([work]).selected_columns]
    assert names == [
        "work_id", "id", "name", "match_key", "alias_keys", "main_books_count", "position", "position_end",
        "is_compilation",
    ]  # fmt: skip
