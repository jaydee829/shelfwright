"""GH #300: the series writer against Postgres (CI; the unit tests compile its SQL).

Each test asserts every table the persist touches, not only the two new ones (CLAUDE.md rule
1): a book added with its series must still be one work, one author, one credit, one edition,
and nothing else. The series, ids and positions are those Hardcover returned on 2026-12-24."""

from __future__ import annotations

import threading
from dataclasses import replace
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, event, insert, text
from sqlalchemy.exc import IntegrityError

from agentic_librarian.db.models import Author, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.etl.persist import persist_enriched_work
from agentic_librarian.scouts.trope_manager import TropeManager
from agentic_librarian.series import names, service
from agentic_librarian.series.names import HARDCOVER, OPEN_LIBRARY, TITLE_LABEL, SeriesLink
from agentic_librarian.series.service import AddLink, AdoptSeries, CreateSeries

pytestmark = pytest.mark.db_integration

DISCWORLD = {"series_id": 1018, "name": "Discworld", "position": 8, "details": "8", "compilation": False,
             "primary_books_count": 41}  # fmt: skip
CITY_WATCH = {"series_id": 11094, "name": "Discworld - Ankh-Morpork City Watch", "position": 1, "details": "1",
              "compilation": False, "primary_books_count": 8}  # fmt: skip


@pytest.fixture
def manager(db_url, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    manager = DatabaseManager(db_url)
    yield manager
    manager.engine.dispose()


def _hardcover(name: str, position, series_id: int, **more) -> SeriesLink:
    (link,) = names.hardcover_links(
        [{"series_id": series_id, "name": name, "position": position, "details": str(position), **more}]
    )
    return link


def _row(title: str, author: str, links=None, **more) -> dict:
    row = {
        "Title": title,
        "Author_1": author,
        "format": "ebook",
        "skip_enrichment": False,
        "date_completed": None,
        "contributors": [{"name": author, "role": "Author"}],
        "genres": [],
        "moods": [],
        "write_fallback_tropes": False,
        **more,
    }
    if links is not None:
        row["work_series"] = links
    return row


def _persist(manager: DatabaseManager, row: dict) -> UUID:
    with manager.get_session() as session:
        work = persist_enriched_work(session, row, TropeManager(session=session))
        session.flush()
        return work.id


def _all(manager: DatabaseManager, sql: str) -> list[tuple]:
    with manager.engine.connect() as connection:
        return [tuple(row) for row in connection.execute(text(sql))]


def _series(manager: DatabaseManager) -> list[tuple]:
    return _all(
        manager,
        "SELECT name, match_key, alias_keys, hardcover_series_id, main_books_count, order_matters, "
        "order_decided_by, order_decided_at, order_reason, order_evidence FROM series ORDER BY name, id",
    )


def _links(manager: DatabaseManager) -> list[tuple]:
    return _all(
        manager,
        "SELECT w.title, s.name, ws.position, ws.position_end, ws.position_text, ws.is_compilation, ws.source, "
        "ws.agreed_with FROM work_series ws JOIN works w ON w.id = ws.work_id JOIN series s ON s.id = ws.series_id "
        "ORDER BY w.title, s.name",
    )


def _counts(manager: DatabaseManager) -> dict[str, int]:
    tables = (
        "works",
        "authors",
        "work_contributors",
        "editions",
        "work_tropes",
        "reading_history",
        "series",
        "work_series",
    )
    return {table: _all(manager, f"SELECT count(*) FROM {table}")[0][0] for table in tables}


def _undecided(name: str, key: str, hardcover_id: int | None, main_books: int | None, aliases=()) -> tuple:
    """A series row as the writer leaves it: no order decision, which counts as "order matters"."""
    return (name, key, list(aliases), hardcover_id, main_books, True, None, None, None, None)


# --- a new book -----------------------------------------------------------------------------------


def test_a_new_book_in_two_hardcover_series_gets_both_rows_and_both_links(manager):
    links = names.hardcover_links([DISCWORLD, CITY_WATCH])

    _persist(manager, _row("Guards! Guards!", "Terry Pratchett", links))

    assert _series(manager) == [
        _undecided("Discworld", "discworld", 1018, 41),
        _undecided("Discworld - Ankh-Morpork City Watch", "discworld ankh morpork city watch", 11094, 8),
    ]
    assert _links(manager) == [
        ("Guards! Guards!", "Discworld", Decimal("8.00"), None, "8", False, HARDCOVER, None),
        ("Guards! Guards!", "Discworld - Ankh-Morpork City Watch", Decimal("1.00"), None, "1", False, HARDCOVER, None),
    ]
    assert _counts(manager) == {
        "works": 1,
        "authors": 1,
        "work_contributors": 1,
        "editions": 1,
        "work_tropes": 0,
        "reading_history": 0,
        "series": 2,
        "work_series": 2,
    }


def test_a_book_known_only_by_its_label_gets_a_series_with_no_hardcover_id(manager):
    _persist(manager, _row("Unsouled (Cradle, #1)", "Will Wight", names.label_links("Unsouled (Cradle, #1)")))

    assert _series(manager) == [_undecided("Cradle", "cradle", None, None)]
    assert _links(manager) == [("Unsouled", "Cradle", Decimal("1.00"), None, "1", False, TITLE_LABEL, None)]
    assert _all(manager, "SELECT title FROM works") == [("Unsouled",)]  # the link says the rest (ADR-129)


def test_a_compilation_and_a_half_position_are_stored_exactly(manager):
    (omnibus,) = names.hardcover_links(
        [{"series_id": 12717, "name": "Dungeon Crawler Carl", "position": 1, "details": "1-3", "compilation": True}]
    )
    novella = _hardcover("Throne of Glass", 0.1, 5509)

    _persist(manager, _row("Dungeon Crawler Carl: 3 Books Collection Set", "Matt Dinniman", [omnibus]))
    _persist(manager, _row("The Assassin and the Pirate Lord", "Sarah J. Maas", [novella]))

    assert [link[1:6] for link in _links(manager)] == [
        ("Dungeon Crawler Carl", Decimal("1.00"), Decimal("3.00"), "1-3", True),
        ("Throne of Glass", Decimal("0.10"), None, "0.1", False),
    ]


def test_a_book_with_no_planned_links_stores_no_series(manager):
    _persist(manager, _row("Piranesi", "Susanna Clarke", []))
    _persist(manager, _row("Babel", "R. F. Kuang"))

    assert (_series(manager), _links(manager)) == ([], [])
    assert _counts(manager)["works"] == 2


# --- one series is one row ------------------------------------------------------------------------


def test_a_second_book_of_a_hardcover_series_reuses_the_row_and_keeps_its_first_name(manager):
    _persist(manager, _row("Guards! Guards!", "Terry Pratchett", [_hardcover("Discworld", 8, 1018)]))
    _persist(manager, _row("Men at Arms", "Terry Pratchett", [_hardcover("The Discworld Novels", 15, 1018)]))

    assert _series(manager) == [_undecided("Discworld", "discworld", 1018, None)]
    assert [(link[0], link[1], link[2]) for link in _links(manager)] == [
        ("Guards! Guards!", "Discworld", Decimal("8.00")),
        ("Men at Arms", "Discworld", Decimal("15.00")),
    ]


def test_an_idless_row_is_adopted_by_the_hardcover_series_of_the_same_author(manager):
    """R4: first seen in a label, later met in Hardcover; the series stays one row."""
    _persist(
        manager, _row("Unsouled (Cradle Books, #1)", "Will Wight", names.label_links("Unsouled (Cradle Books, #1)"))
    )
    assert _series(manager) == [_undecided("Cradle Books", "cradle", None, None)]

    _persist(manager, _row("Soulsmith", "Will Wight", [_hardcover("Cradle", 2, 2001, primary_books_count=12)]))

    assert _series(manager) == [_undecided("Cradle", "cradle", 2001, 12)]
    assert [(link[0], link[1], link[2], link[6]) for link in _links(manager)] == [
        ("Soulsmith", "Cradle", Decimal("2.00"), HARDCOVER),
        ("Unsouled", "Cradle", Decimal("1.00"), TITLE_LABEL),
    ]


def test_two_authors_with_one_series_name_get_two_rows(manager):
    """R6: names never match across authors."""
    _persist(manager, _row("Inheritance (Legacy, #1)", "Ada Venn", names.label_links("Inheritance (Legacy, #1)")))
    _persist(manager, _row("Bequest (Legacy, #1)", "Bram Okoro", names.label_links("Bequest (Legacy, #1)")))
    _persist(manager, _row("Heirloom (Legacy, #2)", "Ada Venn", names.label_links("Heirloom (Legacy, #2)")))

    assert _series(manager) == [_undecided("Legacy", "legacy", None, None), _undecided("Legacy", "legacy", None, None)]
    by_series = _all(
        manager,
        "SELECT ws.series_id, array_agg(w.title ORDER BY w.title) FROM work_series ws JOIN works w ON w.id = ws.work_id "
        "GROUP BY ws.series_id ORDER BY 2",
    )
    assert [titles for _series_id, titles in by_series] == [
        ["Bequest"],
        ["Heirloom", "Inheritance"],
    ]


# --- what a later pass does and does not change -----------------------------------------------------


def test_a_second_identical_persist_changes_nothing(manager):
    row = _row("Guards! Guards!", "Terry Pratchett", names.hardcover_links([DISCWORLD, CITY_WATCH]))
    _persist(manager, row)
    before = (_series(manager), _links(manager), _counts(manager))

    _persist(manager, dict(row))

    assert (_series(manager), _links(manager), _counts(manager)) == before


def test_a_pass_with_no_series_data_removes_nothing(manager):
    """The deep pass has no Hardcover scout: its row carries no links, and the stored ones stay."""
    _persist(manager, _row("Guards! Guards!", "Terry Pratchett", names.hardcover_links([DISCWORLD, CITY_WATCH])))
    before = (_series(manager), _links(manager))

    _persist(manager, _row("Guards! Guards!", "Terry Pratchett", description="A deep pass found a description."))
    _persist(manager, _row("Guards! Guards!", "Terry Pratchett", []))

    assert (_series(manager), _links(manager)) == before
    assert _all(manager, "SELECT description FROM works") == [("A deep pass found a description.",)]


def test_a_later_hardcover_answer_adds_a_missing_series_and_leaves_stored_positions_alone(manager):
    _persist(manager, _row("Guards! Guards!", "Terry Pratchett", names.hardcover_links([DISCWORLD])))

    renumbered = [{**DISCWORLD, "position": 9, "details": "9"}, CITY_WATCH]
    _persist(manager, _row("Guards! Guards!", "Terry Pratchett", names.hardcover_links(renumbered)))

    assert [(link[1], link[2], link[4]) for link in _links(manager)] == [
        ("Discworld", Decimal("8.00"), "8"),  # not 9: drift is for a report and a person
        ("Discworld - Ankh-Morpork City Watch", Decimal("1.00"), "1"),
    ]


def test_a_settled_link_is_not_changed_by_a_later_hardcover_answer(manager):
    """A link a second source settled (`agreed_with`) is the outcome of a vote."""
    settled = replace(_hardcover("Cradle", 3, 2001), source=TITLE_LABEL, agreed_with=OPEN_LIBRARY)
    _persist(manager, _row("Blackflame (Cradle, #3)", "Will Wight", [settled]))

    _persist(manager, _row("Blackflame (Cradle, #3)", "Will Wight", [_hardcover("Cradle", 4, 2001)]))
    _persist(manager, _row("Blackflame (Cradle, #3)", "Will Wight", [_hardcover("Cradle", 3, 2001)]))

    assert _links(manager) == [("Blackflame", "Cradle", Decimal("3.00"), None, "3", False, TITLE_LABEL, OPEN_LIBRARY)]
    assert _counts(manager)["works"] == 1  # the title as it was asked for finds the bare one


def test_an_unsettled_label_link_is_upgraded_by_hardcover_at_the_same_place_only(manager):
    title, other = "Soulsmith (Cradle, #2)", "Blackflame (Cradle, #3)"
    _persist(manager, _row(title, "Will Wight", names.label_links(title)))
    _persist(manager, _row(other, "Will Wight", names.label_links(other)))

    _persist(manager, _row(title, "Will Wight", [_hardcover("Cradle", 2, 2001)]))  # the same place
    _persist(manager, _row(other, "Will Wight", [_hardcover("Cradle", 4, 2001)]))  # another: left alone

    assert _series(manager) == [_undecided("Cradle", "cradle", 2001, None)]
    assert [(link[0], link[2], link[6]) for link in _links(manager)] == [
        ("Blackflame", Decimal("3.00"), TITLE_LABEL),
        ("Soulsmith", Decimal("2.00"), HARDCOVER),
    ]
    assert _counts(manager)["works"] == 2


# --- concurrency (R8) -------------------------------------------------------------------------------


def _work_by(manager: DatabaseManager, title: str, author_id: UUID) -> UUID:
    with manager.get_session() as session:
        work = Work(title=title)
        session.add(work)
        session.flush()
        session.add(WorkContributor(work_id=work.id, author_id=author_id, role="Author"))
        return work.id


def test_two_creators_of_one_series_make_one_row(manager):
    """The second creator waits on the first one's key lock, then finds its row. Without the
    lock it would not see the uncommitted row and would create a second one."""
    with manager.get_session() as session:
        author = Author(name="Will Wight")
        session.add(author)
        session.flush()
        author_id = author.id
    first, second = _work_by(manager, "Unsouled", author_id), _work_by(manager, "Soulsmith", author_id)
    (link_one,) = names.label_links("Unsouled (Cradle, #1)")
    (link_two,) = names.label_links("Soulsmith (Cradle, #2)")
    finished, failures = threading.Event(), []

    def create_second():
        try:
            with manager.get_session() as other:
                service.write_work_links(other, second, [link_two])
        except Exception as error:  # noqa: BLE001 - reported to the test thread
            failures.append(error)
        finally:
            finished.set()

    with manager.get_session() as session:
        assert service.write_work_links(session, first, [link_one]).series_created == 1
        thread = threading.Thread(target=create_second)
        thread.start()
        # Still waiting on the lock this transaction holds (or not yet there): never done.
        assert not finished.wait(timeout=1.0)
    thread.join(timeout=30)

    assert not thread.is_alive() and failures == []
    assert _series(manager) == [_undecided("Cradle", "cradle", None, None)]
    assert [(link[0], link[2]) for link in _links(manager)] == [
        ("Soulsmith", Decimal("2.00")),
        ("Unsouled", Decimal("1.00")),
    ]


def test_a_series_another_transaction_created_first_is_read_again_and_used(manager):
    """The backstop under the lock: the unique Hardcover id. The insert does nothing, and the
    link goes to the row that is there."""
    work_id = _persist(manager, _row("Guards! Guards!", "Terry Pratchett", [_hardcover("Discworld", 8, 1018)]))
    other_id = _persist(manager, _row("Men at Arms", "Terry Pratchett"))
    (stored_id,) = _all(manager, "SELECT id FROM series")[0]
    planned_id, link = uuid4(), _hardcover("Discworld", 15, 1018)

    with manager.get_session() as session:
        result = service.apply_writes(
            session, other_id, [CreateSeries(planned_id, "Discworld", "discworld", 1018, 41), AddLink(planned_id, link)]
        )

    assert (result.series_created, result.links_added, result.links_lost_to_a_race) == (0, 1, 0)
    assert _all(manager, "SELECT id FROM series") == [(stored_id,)]
    assert sorted(_all(manager, "SELECT work_id, series_id FROM work_series")) == sorted(
        [(work_id, stored_id), (other_id, stored_id)]
    )


def test_a_link_another_transaction_stored_first_is_kept(manager):
    work_id = _persist(manager, _row("Guards! Guards!", "Terry Pratchett", [_hardcover("Discworld", 8, 1018)]))
    (series_id,) = _all(manager, "SELECT id FROM series")[0]

    with manager.get_session() as session:
        result = service.apply_writes(session, work_id, [AddLink(series_id, _hardcover("Discworld", 9, 1018))])

    assert (result.links_added, result.links_lost_to_a_race) == (0, 1)
    assert [link[2] for link in _links(manager)] == [Decimal("8.00")]


def test_an_adoption_that_meets_the_hardcover_id_on_another_row_links_to_that_row(manager):
    """Two writers saw one Hardcover series under two names: one created its row, the other
    planned to adopt the author's id-less row. The adoption's UPDATE violates the unique id;
    it is contained in a savepoint, the transaction goes on, and the book is linked to the
    row that holds the id. The id-less row stays as it was."""
    _persist(manager, _row("Unsouled (Cradle, #1)", "Will Wight", names.label_links("Unsouled (Cradle, #1)")))
    _persist(manager, _row("Elsewhere", "Another Author", [_hardcover("The Cradle Sequence", 1, 2001)]))
    other_id = _persist(manager, _row("Soulsmith", "Will Wight"))
    rows = dict(_all(manager, "SELECT match_key, id FROM series"))
    idless, holder = rows["cradle"], rows["cradle sequence"]
    link = _hardcover("Cradle", 2, 2001)

    with manager.get_session() as session:
        result = service.apply_writes(
            session, other_id, [AdoptSeries(idless, 2001, "Cradle", "cradle", (), None), AddLink(idless, link)]
        )

    assert (result.series_adopted, result.links_added, result.links_lost_to_a_race) == (0, 1, 0)
    assert _series(manager) == [
        _undecided("Cradle", "cradle", None, None),
        _undecided("The Cradle Sequence", "cradle sequence", 2001, None),
    ]
    assert _all(manager, f"SELECT series_id, position FROM work_series WHERE work_id = '{other_id}'") == [
        (holder, Decimal("2.00"))
    ]
    assert _counts(manager)["work_series"] == 3


# --- no failed add ------------------------------------------------------------------------------------


def test_a_series_write_the_database_refuses_costs_the_series_and_keeps_the_book(manager, caplog):
    """A CHECK refuses the link (a source no code writes). The savepoint is rolled back, the
    series row created inside it goes with it, and the transaction commits the book."""
    bad = replace(_hardcover("Discworld", 8, 1018), source="goodreads")

    work_id = _persist(manager, _row("Guards! Guards!", "Terry Pratchett", [bad], description="Kept."))

    assert _all(manager, "SELECT id, title, description FROM works") == [(work_id, "Guards! Guards!", "Kept.")]
    assert _counts(manager) == {
        "works": 1,
        "authors": 1,
        "work_contributors": 1,
        "editions": 1,
        "work_tropes": 0,
        "reading_history": 0,
        "series": 0,
        "work_series": 0,
    }
    assert f"series links not stored for work {work_id}" in caplog.text


# --- the constraints ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"source": "goodreads"}, "ck_work_series_source"),
        ({"agreed_with": "a friend"}, "ck_work_series_agreed_with"),
        ({"position": Decimal("-1")}, "ck_work_series_position"),
        ({"position": Decimal("3"), "position_end": Decimal("3")}, "ck_work_series_position_end"),
        ({"position": None, "position_end": Decimal("3")}, "ck_work_series_position_end"),
    ],
)
def test_the_database_refuses_a_link_no_rule_allows(manager, values, constraint):
    work_id = _persist(manager, _row("Guards! Guards!", "Terry Pratchett", [_hardcover("Discworld", 8, 1018)]))
    other_id = _persist(manager, _row("Men at Arms", "Terry Pratchett"))
    (series_id,) = _all(manager, "SELECT id FROM series")[0]
    row = {"work_id": other_id, "series_id": series_id, "position": Decimal("15"), "source": HARDCOVER, **values}

    with pytest.raises(IntegrityError, match=constraint), manager.get_session() as session:
        session.execute(insert(service.WORK_SERIES).values(**row))
    assert _all(manager, "SELECT work_id FROM work_series") == [(work_id,)]


def test_a_hardcover_series_id_is_unique_and_a_series_needs_a_name_and_a_key(manager):
    _persist(manager, _row("Guards! Guards!", "Terry Pratchett", [_hardcover("Discworld", 8, 1018)]))

    for values, constraint in (
        ({"name": "Again", "match_key": "again", "hardcover_series_id": 1018}, "uq_series_hardcover_series_id"),
        ({"name": "", "match_key": "x"}, "ck_series_name"),
        ({"name": "X", "match_key": ""}, "ck_series_match_key"),
        ({"name": "X", "match_key": "x", "order_decided_by": "a model"}, "ck_series_order_decided_by"),
    ):
        with pytest.raises(IntegrityError, match=constraint), manager.get_session() as session:
            session.execute(insert(service.SERIES).values(id=uuid4(), **values))
    # Any number of series may have no Hardcover id.
    with manager.get_session() as session:
        session.execute(insert(service.SERIES).values(id=uuid4(), name="One", match_key="one"))
        session.execute(insert(service.SERIES).values(id=uuid4(), name="Two", match_key="two"))
    assert _counts(manager)["series"] == 3


# --- deleting a work ----------------------------------------------------------------------------------


def test_deleting_a_work_through_the_orm_names_neither_series_table_and_never_drops_a_link(manager):
    """CLAUDE.md rule 11: the works-merge tool deletes works through the ORM and can run on a
    database without these tables, so the delete must not name them. And with no ON DELETE
    action, a link that nobody moved or dropped fails the delete instead of vanishing."""
    with manager.get_session() as session:
        author = Author(name="Terry Pratchett")
        session.add(author)
        session.flush()
        author_id = author.id
    plain, linked = _work_by(manager, "Eric", author_id), _work_by(manager, "Guards! Guards!", author_id)
    with manager.get_session() as session:
        service.write_work_links(session, linked, [_hardcover("Discworld", 8, 1018)])
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(manager.engine, "before_cursor_execute", record)
    try:
        with manager.get_session() as session:
            session.delete(session.get(Work, plain))
        assert statements and not [statement for statement in statements if "series" in statement.lower()]

        with pytest.raises(IntegrityError, match="fk_work_series_work_id"), manager.get_session() as session:
            session.delete(session.get(Work, linked))
    finally:
        event.remove(manager.engine, "before_cursor_execute", record)
    assert _all(manager, "SELECT title FROM works ORDER BY title") == [("Guards! Guards!",)]
    assert _counts(manager)["work_series"] == 1


# --- the fast pass, end to end -----------------------------------------------------------------------


class _FakeManager:
    """Stands in for the scout tier: one fixed merged record."""

    def __init__(self, result: dict):
        self._result = result

    def enrich(self, title, author, format="Paperback", **kwargs):
        return dict(self._result)


def test_a_lookup_stores_the_new_books_series_and_a_second_lookup_stores_nothing_more(manager, monkeypatch):
    """Scouts (replaced) -> the label against Hardcover -> persist -> the writer, as an import
    row runs it. The label names the universe list; Hardcover adds the sub-series."""
    monkeypatch.setattr(two_phase, "db_manager", manager)
    scouted = {
        "title": "Guards! Guards!",
        "contributors": [{"name": "Terry Pratchett", "role": "Author"}],
        "genres": [],
        "moods": [],
        "source_priority": ["HardcoverScout"],
        "series_links": [DISCWORLD, CITY_WATCH],
    }
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _FakeManager(scouted))
    title = "Guards! Guards! (Discworld, #8)"

    work_id, created = two_phase.enrich_fast(title, "Terry Pratchett", "ebook")

    assert created is True
    assert _all(manager, "SELECT id, title FROM works") == [(work_id, "Guards! Guards!")]
    assert [(link[1], link[2], link[6]) for link in _links(manager)] == [
        ("Discworld", Decimal("8.00"), HARDCOVER),
        ("Discworld - Ankh-Morpork City Watch", Decimal("1.00"), HARDCOVER),
    ]
    before = (_series(manager), _links(manager), _counts(manager))

    # Either title finds the work (the lookup's rule): nothing is scouted or written.
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: pytest.fail("scouted an existing work"))
    assert two_phase.enrich_fast("Guards! Guards!", "Terry Pratchett", "ebook") == (work_id, False)
    assert two_phase.enrich_fast(title, "Terry Pratchett", "ebook") == (work_id, False)
    assert (_series(manager), _links(manager), _counts(manager)) == before


def test_a_lookup_whose_label_disagrees_and_is_not_settled_stores_the_book_without_series(manager, monkeypatch):
    monkeypatch.setattr(two_phase, "db_manager", manager)
    scouted = {
        "title": "Rivers of London",
        "contributors": [{"name": "Ben Aaronovitch", "role": "Author"}],
        "genres": [],
        "moods": [],
        "source_priority": ["HardcoverScout"],
        "series_links": [{"series_id": 2002, "name": "Peter Grant", "position": 1, "details": "1"}],
    }
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _FakeManager(scouted))

    work_id, created = two_phase.enrich_fast("Rivers of London (Rivers of London, #1)", "Ben Aaronovitch", "ebook")

    assert created is True
    # No link says what the label does, so the title keeps it.
    assert _all(manager, "SELECT id, title FROM works") == [(work_id, "Rivers of London (Rivers of London, #1)")]
    assert (_series(manager), _links(manager)) == ([], [])


def test_the_engine_under_test_is_postgres(db_url):
    """These tests mean nothing on another dialect (ON CONFLICT, advisory locks, arrays)."""
    engine = create_engine(db_url)
    try:
        assert engine.dialect.name == "postgresql"
    finally:
        engine.dispose()


# --- the series writes wait a bounded time for a lock (PR #319 review) -------------------------------


def test_an_add_does_not_wait_for_a_lock_on_the_series_tables_and_the_book_is_kept(manager, monkeypatch, caplog):
    """The links backfill's apply holds both tables in SHARE ROW EXCLUSIVE while it writes.
    A book added meanwhile is stored at once, without its links, and one warning names it;
    the lock timeout the writer set is gone again, and the transaction is usable."""
    import time

    monkeypatch.setattr(service, "SERIES_LOCK_WAIT", "300ms")
    row = _row("Guards! Guards!", "Terry Pratchett", [_hardcover("Discworld", 8, 1018)])
    with manager.engine.connect() as holder:
        held = holder.begin()
        holder.execute(text("LOCK TABLE series, work_series IN SHARE ROW EXCLUSIVE MODE"))
        try:
            started = time.monotonic()
            with caplog.at_level("WARNING"), manager.get_session() as session:
                session.execute(text("SET LOCAL lock_timeout = '7s'"))  # the caller's own setting
                work = persist_enriched_work(session, row, TropeManager(session=session))
                session.flush()
                work_id = work.id
                setting_after = session.execute(text("SELECT current_setting('lock_timeout')")).scalar()
                seen_in_transaction = session.execute(text("SELECT title FROM works")).scalars().all()
            waited = time.monotonic() - started
        finally:
            held.rollback()

    assert waited < 5, "the add waited for the table lock"
    assert setting_after == "7s"
    assert seen_in_transaction == ["Guards! Guards!"]
    # The book is there, whole, and nothing of its series is.
    assert _all(manager, "SELECT id, title FROM works") == [(work_id, "Guards! Guards!")]
    assert _all(manager, "SELECT count(*) FROM work_contributors") == [(1,)]
    assert _all(manager, "SELECT count(*) FROM editions") == [(1,)]
    assert _all(manager, "SELECT count(*) FROM series") == [(0,)]
    assert _all(manager, "SELECT count(*) FROM work_series") == [(0,)]
    warnings = [record for record in caplog.records if "series links not stored" in record.getMessage()]
    assert [record.levelname for record in warnings] == ["WARNING"]
    assert warnings[0].getMessage() == (
        f"series links not stored for work {work_id}: the series tables were locked for more than 300ms (probably "
        "a links backfill apply); the book is kept and the next links backfill links it"
    )


def test_the_writers_lock_timeout_does_not_outlive_its_writes(manager):
    """When the links ARE written, the setting is put back by the writer itself: what
    follows in the same transaction waits for locks as it did before."""
    row = _row("Guards! Guards!", "Terry Pratchett", [_hardcover("Discworld", 8, 1018)])
    with manager.get_session() as session:
        default = session.execute(text("SELECT current_setting('lock_timeout')")).scalar()
        persist_enriched_work(session, row, TropeManager(session=session))
        session.flush()
        assert session.execute(text("SELECT current_setting('lock_timeout')")).scalar() == default
    with manager.get_session() as session:
        session.execute(text("SET LOCAL lock_timeout = '7s'"))
        other = _row("Mort", "Terry Pratchett", [_hardcover("Discworld", 4, 1018)])
        persist_enriched_work(session, other, TropeManager(session=session))
        session.flush()
        assert session.execute(text("SELECT current_setting('lock_timeout')")).scalar() == "7s"

    assert _all(manager, "SELECT count(*) FROM work_series") == [(2,)]
    assert _all(manager, "SELECT count(*) FROM series") == [(1,)]


# --- the third review of PR #329: the live read of an operator's row, and an empty plan --------------


def _statements_during(manager: DatabaseManager, action) -> list[str]:
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(manager.engine, "before_cursor_execute", record)
    try:
        action()
    finally:
        event.remove(manager.engine, "before_cursor_execute", record)
    return statements


def test_the_live_writer_reads_the_works_operator_row_so_its_label_writes_nothing(manager):
    """The owner's `link` stored "Ember Vow Duet" (4521) as the book's operator link. The
    book's label "Ember Vow" has another key (the key keeps "Duet"), so only the read of the
    work's operator rows (`candidate_series_statement`'s `series.id IN` branch) brings the row
    in; the stand-in then fires and nothing is created or linked."""
    assert names.series_key("Ember Vow Duet") != names.series_key("Ember Vow")
    with manager.get_session() as session:
        author = Author(name="Rhea Calloway")
        session.add(author)
        session.flush()
        author_id = author.id
    work_id = _work_by(manager, "Oath of Ash (Ember Vow, #1)", author_id)
    duet = uuid4()
    with manager.engine.begin() as connection:
        connection.execute(
            insert(service.SERIES).values(
                id=duet, name="Ember Vow Duet", match_key="ember vow duet", hardcover_series_id=4521
            )
        )
        connection.execute(
            insert(service.WORK_SERIES).values(
                work_id=work_id, series_id=duet, position=Decimal(1), position_text="1", is_compilation=False,
                source="operator",
            )
        )  # fmt: skip
    before = (_counts(manager), _series(manager), _links(manager))
    (label,) = names.label_links("Oath of Ash (Ember Vow, #1)")

    with manager.get_session() as session:
        found = service.load_catalog(session, work_id, [label])
        result = service.write_work_links(session, work_id, [label])

    assert [row.id for row in found.series] == [duet]
    assert result == service.WriteResult()
    assert (_counts(manager), _series(manager), _links(manager)) == before


def test_a_write_that_plans_nothing_takes_no_lock_and_changes_nothing(manager):
    """The book's link is stored already: the second write plans nothing, so it neither sets a
    lock timeout nor takes the table lock, and every table is as it was."""
    with manager.get_session() as session:
        author = Author(name="Terry Pratchett")
        session.add(author)
        session.flush()
        author_id = author.id
    work_id = _work_by(manager, "Guards! Guards!", author_id)
    link = _hardcover("Discworld", 8, 1018)
    with manager.get_session() as session:
        assert service.write_work_links(session, work_id, [link]).links_added == 1
    before = (_counts(manager), _series(manager), _links(manager))
    results: list = []

    def again() -> None:
        with manager.get_session() as session:
            results.append(service.write_work_links(session, work_id, [link]))

    statements = _statements_during(manager, again)

    assert results == [service.WriteResult()]
    assert not [s for s in statements if "LOCK TABLE" in s or "lock_timeout" in s]
    assert (_counts(manager), _series(manager), _links(manager)) == before
