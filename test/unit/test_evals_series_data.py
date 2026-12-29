"""`librarian-eval db series`: the catalog's series links held against the list made by hand (GH #300)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.evals import cli, cli_db, series_data
from agentic_librarian.evals.series_data import HeldBook, HeldLink, check_lines

LOCAL_ADMIN = "postgresql://u:p@localhost:5432/postgres"


def river(title: str, *links: tuple) -> HeldBook:
    """A book by the author of Rivers of London, with its links: (series, order matters, place, last place[, row id])."""
    return HeldBook(title, ("Ben Aaronovitch",), tuple(HeldLink(*link) for link in links))


RIGHT = [
    river("Midnight Riot", ("Rivers of London", True, 1.0, None)),
    river("Moon over Soho (Rivers of London, #2)", ("Folly", True, None, None), ("Rivers of London", True, 2.0, None)),
    river("Tales from the Folly", ("Rivers of London", True, 7.5, None)),  # no volume of the list: not judged
    HeldBook("Unsouled", ("Will Wight",), (HeldLink("Cradle", True, 1.0, None),)),
]


def test_volumes_linked_at_their_places_are_counted_and_nothing_is_reported() -> None:
    lines, ok = check_lines(RIGHT)
    assert ok is True
    assert lines == [
        "Volumes of 2 series listed by hand that the catalog holds: 3, of which 3 are linked at their place in one"
        " series that is read in order"
    ]


@pytest.mark.parametrize(
    ("book", "stored"),
    [
        (river("Foxglove Summer"), "in no series"),
        (river("Foxglove Summer", ("Rivers of London", True, 6.0, None)), "'Rivers of London' 6"),
        (river("Foxglove Summer", ("Rivers of London", True, None, None)), "'Rivers of London' no place"),
        (river("Foxglove Summer", ("Rivers of London", False, 5.0, None)), "5 (order does not matter)"),
        (river("Foxglove Summer", ("Rivers of London", True, 5.0, 6.0)), "'Rivers of London' 5-6"),
    ],
)
def test_a_volume_the_rule_would_misread_is_a_problem(book: HeldBook, stored: str) -> None:
    lines, ok = check_lines([*RIGHT, book])
    assert ok is False
    assert "that the catalog holds: 4, of which 3 are linked" in lines[0]
    (problem,) = lines[1:]
    assert problem.startswith("PROBLEM: 'Foxglove Summer' is volume 5 of 'Rivers of London'; the catalog: ")
    assert problem.endswith(stored)


@pytest.mark.parametrize("elsewhere", [("Somebody Else's Series", "x"), ("Rivers of London", "a second row")])
def test_a_volume_at_its_number_in_another_series_is_a_problem(elsewhere: tuple[str, str]) -> None:
    """Found by Codex on PR #362: finishing a volume linked to another row, though at the right number, does not
    move the reader forward in the series the others are in. Two rows can bear one name."""
    name, row = elsewhere
    stray = river("Foxglove Summer", (name, True, 5.0, None, row))
    lines, ok = check_lines([*RIGHT, stray])
    assert ok is False and "4, of which 3 are linked" in lines[0]
    (problem,) = lines[1:]
    assert "'Foxglove Summer' is volume 5" in problem
    assert problem.endswith(f"{ascii(name)} 5 (not the row the other volumes are in)")


def test_a_series_kept_under_two_names_is_right_where_one_of_them_holds_every_volume() -> None:
    """Red Rising: the first trilogy has a row of its own beside the whole saga's."""
    titles = ("Red Rising", "Golden Son", "Morning Star", "Iron Gold")
    books = [
        HeldBook(
            title,
            ("Pierce Brown",),
            (
                HeldLink("Red Rising Saga", True, float(number), None),
                *([HeldLink("Red Rising", True, float(number), None)] if number < 4 else []),
            ),
        )
        for number, title in enumerate(titles, start=1)
    ]
    assert check_lines(books)[1] is True


def test_a_catalog_without_any_of_them_is_a_problem_and_not_a_clean_result() -> None:
    lines, ok = check_lines([river("Tales from the Folly")])
    assert ok is False and lines[0].startswith("PROBLEM")


@pytest.fixture()
def template(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"counts": (900, 12), "books": RIGHT}
    monkeypatch.setenv("EVAL_ADMIN_URL", LOCAL_ADMIN)
    monkeypatch.setattr(cli_db, "assert_eval_database", lambda url, connect=True: None)

    @contextmanager
    def session(url: str) -> Iterator[str]:
        yield url

    monkeypatch.setattr(cli_db, "eval_session", session)
    monkeypatch.setattr(series_data, "template_counts", lambda session: state["counts"])
    monkeypatch.setattr(series_data, "read_held_books", lambda session: state["books"])
    return state


def test_db_series_prints_what_the_template_holds_and_exits_1_on_a_problem(
    template: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["db", "series", "--template", "eval_base_20261229"]
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    assert "eval_base_20261229: 900 books linked to a series, 12 series whose order was decided" in out
    assert "PROBLEM" not in out and "3 are linked" in out

    template["books"] = [*RIGHT, river("False Value")]
    assert cli.main(argv) == 1
    assert "PROBLEM: 'False Value' is volume 8" in capsys.readouterr().out


@pytest.mark.parametrize("counts", [(0, 0), (900, 0), (0, 12)])
def test_db_series_says_when_a_run_would_be_refused_and_reads_no_further(
    template: dict[str, Any],
    counts: tuple[int, int],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The second read needs the tables, which an older template lacks.
    monkeypatch.setattr(series_data, "read_held_books", lambda session: pytest.fail("read a table that may be missing"))
    template["counts"] = counts
    assert cli.main(["db", "series", "--template", "eval_base_20261215"]) == 1
    assert "PROBLEM: no run about the order of series can start on this template" in capsys.readouterr().out


class _Recorder:
    """A session that keeps each statement as Postgres would get it."""

    def __init__(self) -> None:
        self.sql: list[str] = []

    def execute(self, statement: Any) -> Any:
        self.sql.append(str(statement.compile(dialect=postgresql.dialect())))
        return type("Rows", (), {"scalar": lambda self: None, "__iter__": lambda self: iter(())})()


def test_an_older_template_is_asked_only_whether_it_has_the_tables() -> None:
    session = _Recorder()
    assert series_data.template_counts(session) == (0, 0)
    assert len(session.sql) == 1 and "to_regclass" in session.sql[0]


def test_no_readers_table_is_read() -> None:
    session = _Recorder()
    assert series_data.read_held_books(session) == []
    assert len(session.sql) == 2
    for table in ("users", "reading_history", "suggestions", "to_read"):
        assert all(table not in sql for sql in session.sql)
