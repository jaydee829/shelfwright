"""The statements of the search of ideas, compiled for Postgres and read (GH #347).

They use pgvector and `unnest`, so they run only in CI (`test/integration/test_ideas_search_db.py`).
`compiled` also fails on a FROM list that joins nothing.
"""

from __future__ import annotations

from agentic_librarian.ideas import search
from test.unit.search_harness import compiled, trope_id

TELLING = [trope_id(2), trope_id(1)]
MEASURED = [*TELLING, trope_id(3)]


def _flat(statement: object) -> str:
    return " ".join(compiled(statement).sql.split())


def _lists(statement: object) -> list[list[str]]:
    return [value for value in compiled(statement).params.values() if isinstance(value, list)]


def test_each_pair_of_elements_is_measured_once_and_only_approved_ones() -> None:
    statement = search.likeness_select(TELLING, MEASURED)
    sql = _flat(statement)

    with_part, select_part = sql.split(") SELECT ")
    assert "apart AS MATERIALIZED (SELECT wanted.id AS wanted_id, tropes.id AS trope_id, tropes.embedding <=> " in sql
    assert sql.count("<=>") == 1 and "<=>" in with_part
    assert "JOIN wanted ON true WHERE tropes.status = " in with_part
    assert "min(apart.distance) AS distance, bool_or(work_tropes.trope_id = apart.wanted_id) AS carries" in select_part
    assert sql.endswith("GROUP BY work_tropes.work_id, apart.wanted_id")


def test_a_book_is_reached_by_an_element_that_says_something_and_measured_against_all() -> None:
    """Reached by "Found Family" a third of the catalog would come back."""
    statement = search.likeness_select(TELLING, MEASURED)

    assert sorted(map(len, _lists(statement))) == [2, 3]
    assert sorted(str(t) for t in TELLING) in _lists(statement)
    assert sorted(str(t) for t in MEASURED) in _lists(statement)


def test_a_link_without_a_justification_is_never_read() -> None:
    """A genre or a mood that landed on a real story element: 64 of the 74 links of one of them (#70, #125)."""
    measured_and_reached = ("work_tropes.justification IS NOT NULL", "work_tropes_1.justification IS NOT NULL")

    for statement in (
        search.likeness_select(TELLING, MEASURED),
        search.asked_tropes_select(TELLING, [trope_id(9)]),
    ):
        assert [_flat(statement).count(condition) for condition in measured_and_reached] == [1, 1]
    assert _flat(search.facts_select(TELLING)).count("work_tropes_1.justification IS NOT NULL") == 1


def test_the_facts_name_their_columns() -> None:
    sql = _flat(search.facts_select(TELLING))

    assert sql.startswith(
        "SELECT works.id, works.title, (SELECT array_agg(authors.name) AS array_agg_1 FROM work_contri"
    )
    assert "WHERE work_contributors.work_id = works.id) AS anon_1, works.genres, works.moods, works.orig" in sql
    assert " FROM works WHERE works.id IN (" in sql


def test_the_readers_own_copies_are_theirs_alone_and_by_the_same_authors() -> None:
    reader, held = trope_id(7), [trope_id(8)]

    statement = search.readers_books_select(reader, [trope_id(1)], held)
    sql = _flat(statement)

    assert sql.count("reading_history.user_id = ") == 1 and str(reader) in compiled(statement).params.values()
    assert "max(reading_history.date_completed) AS last" in sql and "LEFT OUTER JOIN (SELECT editions.work_id" in sql
    assert ".author_id IN (SELECT work_contributors_2.author_id" in sql and "work_contributors_2.role = " in sql
    assert "IS NOT NULL OR works.id IN (" in sql
    assert sorted(map(len, _lists(statement))) == [1, 1]
