"""GH #300: the only writer of `series` and `work_series`, without a database.

The decisions (which series row a link belongs to, what is created, adopted, added or left
alone) are a pure plan, tested here case by case. The statements are compiled for Postgres
and their SQL asserted (CLAUDE.md rule 4); CI executes them in test_series_service_db.py."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from itertools import count
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from agentic_librarian.series import service
from agentic_librarian.series.names import HARDCOVER, OPEN_LIBRARY, OPERATOR, TITLE_LABEL, SeriesLink, series_key
from agentic_librarian.series.service import (
    AddLink,
    AdoptSeries,
    Catalog,
    CreateSeries,
    SeriesRow,
    StoredLink,
    UpgradeLink,
)

WORK = UUID(int=1)
WIGHT = frozenset({"willwight"})
OTHER_AUTHOR = frozenset({"someoneelse"})
EARLY, LATE = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 6, 1, tzinfo=UTC)


def _ids():
    counter = count(100)
    return lambda: UUID(int=next(counter))


def hc(name: str, position, series_id: int, **more) -> SeriesLink:
    place = None if position is None else Decimal(str(position))
    more.setdefault("position_text", None if place is None else str(position))
    return SeriesLink(
        name=name, key=series_key(name), position=place, source=HARDCOVER, hardcover_series_id=series_id, **more
    )


def label(name: str, position, **more) -> SeriesLink:
    return SeriesLink(
        name=name,
        key=series_key(name),
        position=Decimal(str(position)),
        position_text=str(position),
        source=TITLE_LABEL,
        **more,
    )


def row(number: int, name: str, *, hardcover_id: int | None = None, authors=WIGHT, aliases=(), created=EARLY):
    return SeriesRow(
        id=UUID(int=number),
        name=name,
        match_key=series_key(name),
        alias_keys=tuple(aliases),
        hardcover_series_id=hardcover_id,
        author_keys=frozenset(authors),
        created_at=created,
    )


def stored(series: SeriesRow, position, *, source=HARDCOVER, agreed_with=None, end=None) -> StoredLink:
    return StoredLink(
        series_id=series.id,
        position=None if position is None else Decimal(str(position)),
        position_end=end,
        source=source,
        agreed_with=agreed_with,
    )


def catalog(*rows: SeriesRow, links=(), authors=WIGHT) -> Catalog:
    return Catalog(work_author_keys=frozenset(authors), series=tuple(rows), links=tuple(links))


# --- new series (R1, R5) --------------------------------------------------------------------------


def test_a_new_book_in_two_hardcover_series_creates_both_rows_and_both_links():
    discworld = hc("Discworld", 8, 1018, main_books_count=41)
    watch = hc("Discworld - Ankh-Morpork City Watch", 1, 11094, main_books_count=8)

    ops = service.plan_writes(catalog(), [discworld, watch], new_id=_ids())

    assert ops == [
        CreateSeries(UUID(int=100), "Discworld", "discworld", 1018, 41),
        AddLink(UUID(int=100), discworld),
        CreateSeries(UUID(int=101), "Discworld - Ankh-Morpork City Watch", "discworld ankh morpork city watch", 11094, 8),
        AddLink(UUID(int=101), watch),
    ]  # fmt: skip


def test_a_series_hardcover_already_gave_is_found_by_its_id_whatever_the_names():
    """R1: the id is the identity. The stored name is display text and is not changed, and no
    author has to be shared (a series written by several authors has one id)."""
    existing = row(7, "Discworld", hardcover_id=1018, authors=OTHER_AUTHOR)
    renamed = hc("The Discworld Novels", 9, 1018)

    assert service.plan_writes(catalog(existing), [renamed], new_id=_ids()) == [AddLink(existing.id, renamed)]


def test_a_label_series_nobody_has_seen_gets_a_row_with_no_hardcover_id():
    link = label("Cradle", 1)

    assert service.plan_writes(catalog(), [link], new_id=_ids()) == [
        CreateSeries(UUID(int=100), "Cradle", "cradle", None, None),
        AddLink(UUID(int=100), link),
    ]


def test_links_with_no_key_are_left_out():
    nameless = SeriesLink(name="!!!", key="", position=Decimal("1"), source=TITLE_LABEL)

    assert service.plan_writes(catalog(), [nameless], new_id=_ids()) == []


# --- a name within one author's books (R2, R6) ----------------------------------------------------


def test_a_label_series_matches_a_row_that_holds_a_book_by_the_same_author():
    existing = row(7, "Cradle Series")  # same key, "cradle"
    link = label("Cradle", 2)

    assert service.plan_writes(catalog(existing), [link], new_id=_ids()) == [AddLink(existing.id, link)]


def test_a_label_series_matches_a_hardcover_row_of_the_same_author_too():
    """A book Hardcover does not know, by an author whose series Hardcover does know."""
    existing = row(7, "The Empyrean", hardcover_id=3001, authors={"rebeccayarros"})
    link = label("Empyrean", 2.5)

    ops = service.plan_writes(catalog(existing, authors={"rebeccayarros"}), [link], new_id=_ids())

    assert ops == [AddLink(existing.id, link)]


def test_names_never_match_across_authors():
    """R6: two authors' series both called "Legacy" are two rows."""
    theirs = row(7, "Legacy", authors=OTHER_AUTHOR)
    link = label("Legacy", 1)

    assert service.plan_writes(catalog(theirs), [link], new_id=_ids()) == [
        CreateSeries(UUID(int=100), "Legacy", "legacy", None, None),
        AddLink(UUID(int=100), link),
    ]


def test_a_work_with_no_credited_author_matches_no_row_by_name():
    existing = row(7, "Cradle")
    link = label("Cradle", 2)

    ops = service.plan_writes(catalog(existing, authors=()), [link], new_id=_ids())

    assert ops == [CreateSeries(UUID(int=100), "Cradle", "cradle", None, None), AddLink(UUID(int=100), link)]


def test_an_alias_key_resolves_to_the_row_that_holds_it():
    """A merged or adopted series keeps its old name as an alias (R4, R7)."""
    existing = row(7, "Rivers of London", hardcover_id=5126, aliases=("peter grant",), authors={"benaaronovitch"})
    link = label("Peter Grant", 3)

    ops = service.plan_writes(catalog(existing, authors={"benaaronovitch"}), [link], new_id=_ids())

    assert ops == [AddLink(existing.id, link)]


def test_between_two_rows_with_one_key_the_hardcover_one_wins_then_the_oldest():
    idless_old, idless_new = row(5, "Cradle", created=EARLY), row(6, "Cradle", created=LATE)
    identified = row(7, "Cradle", hardcover_id=2001, created=LATE)
    link = label("Cradle", 2)

    assert service.plan_writes(catalog(idless_new, idless_old, identified), [link], new_id=_ids()) == [
        AddLink(identified.id, link)
    ]
    assert service.plan_writes(catalog(idless_new, idless_old), [link], new_id=_ids()) == [AddLink(idless_old.id, link)]


# --- adoption (R4) --------------------------------------------------------------------------------


def test_a_hardcover_series_adopts_the_authors_idless_row_of_the_same_name():
    """The row first seen in a label takes the id and Hardcover's name; its old key becomes
    an alias, so the series stays one row."""
    from_label = row(7, "Cradle Books")  # key "cradle"
    link = hc("Cradle", 2, 2001, main_books_count=12)

    ops = service.plan_writes(catalog(from_label), [link], new_id=_ids())

    assert ops == [
        AdoptSeries(from_label.id, 2001, "Cradle", "cradle", (), 12),
        AddLink(from_label.id, link),
    ]


def test_adoption_keeps_the_old_key_as_an_alias_when_the_key_changes():
    from_label = row(7, "Peter Grant", aliases=("rivers of london",), authors={"benaaronovitch"})
    link = hc("Rivers of London", 1, 5126)

    ops = service.plan_writes(catalog(from_label, authors={"benaaronovitch"}), [link], new_id=_ids())

    assert ops == [
        AdoptSeries(from_label.id, 5126, "Rivers of London", "rivers of london", ("peter grant",), None),
        AddLink(from_label.id, link),
    ]


def test_adoption_never_crosses_authors_and_never_takes_a_row_that_has_an_id():
    theirs = row(7, "Legacy", authors=OTHER_AUTHOR)
    identified = row(8, "Legacy", hardcover_id=44)
    link = hc("Legacy", 1, 45)

    assert service.plan_writes(catalog(theirs, identified), [link], new_id=_ids()) == [
        CreateSeries(UUID(int=100), "Legacy", "legacy", 45, None),
        AddLink(UUID(int=100), link),
    ]


def test_adoption_upgrades_the_works_own_label_link_when_the_place_is_the_same():
    """A later Hardcover answer upgrades a label link to a Hardcover one."""
    from_label = row(7, "Cradle")
    link = hc("Cradle", 2, 2001)
    existing = stored(from_label, 2, source=TITLE_LABEL)

    ops = service.plan_writes(catalog(from_label, links=[existing]), [link], new_id=_ids())

    assert ops == [AdoptSeries(from_label.id, 2001, "Cradle", "cradle", (), None), UpgradeLink(from_label.id, link)]


def test_a_label_link_with_no_position_is_upgraded_and_takes_hardcovers():
    series = row(7, "Cradle", hardcover_id=2001)
    link = hc("Cradle", 2, 2001)

    ops = service.plan_writes(catalog(series, links=[stored(series, None, source=TITLE_LABEL)]), [link], new_id=_ids())

    assert ops == [UpgradeLink(series.id, link)]


def test_a_single_volume_label_link_is_not_upgraded_into_a_compilation():
    """The same number is not the same place when one side is a compilation (with or without
    a readable range): the upgrade would turn book 1 into the boxed set that starts at book 1
    (PR #317 review)."""
    series = row(7, "Dune", hardcover_id=4001)
    held = stored(series, 1, source=TITLE_LABEL)
    unranged = hc("Dune", 1, 4001, is_compilation=True)
    ranged = hc("Dune", 1, 4001, position_end=Decimal("3"), is_compilation=True)

    for later in (unranged, ranged):
        assert service.plan_writes(catalog(series, links=[held]), [later], new_id=_ids()) == []
    # And a stored compilation is not upgraded into a single volume.
    omnibus_held = StoredLink(series.id, Decimal("1"), None, TITLE_LABEL, None, is_compilation=True)
    assert service.plan_writes(catalog(series, links=[omnibus_held]), [hc("Dune", 1, 4001)], new_id=_ids()) == []
    assert service.plan_writes(catalog(series, links=[omnibus_held]), [unranged], new_id=_ids()) == [
        UpgradeLink(series.id, unranged)
    ]


# --- what a later pass never changes ------------------------------------------------------------------


def test_a_second_identical_write_changes_nothing():
    series = row(7, "Discworld", hardcover_id=1018)
    link = hc("Discworld", 8, 1018)

    assert service.plan_writes(catalog(series, links=[stored(series, 8)]), [link], new_id=_ids()) == []


@pytest.mark.parametrize(
    "existing",
    [
        {"position": 8, "source": HARDCOVER},  # a Hardcover link at another position: drift, reported, not written
        {"position": 3, "source": TITLE_LABEL},  # a label link at another position: a dispute nobody voted on
        {"position": 9, "source": TITLE_LABEL, "agreed_with": OPEN_LIBRARY},  # settled by a second source
        {"position": 9, "source": OPERATOR},  # the owner's
        {"position": 9, "source": HARDCOVER, "agreed_with": OPEN_LIBRARY},
    ],
)
def test_an_existing_link_is_not_changed_by_a_later_answer(existing):
    series = row(7, "Discworld", hardcover_id=1018)
    link = hc("Discworld", 9, 1018)
    held = stored(series, existing["position"], source=existing["source"], agreed_with=existing.get("agreed_with"))

    assert service.plan_writes(catalog(series, links=[held]), [link], new_id=_ids()) == []


def test_a_label_link_is_never_what_replaces_a_stored_link():
    series = row(7, "Discworld", hardcover_id=1018)
    held = stored(series, 8, source=HARDCOVER)

    assert service.plan_writes(catalog(series, links=[held]), [label("Discworld", 8)], new_id=_ids()) == []


def test_a_link_the_work_already_has_does_not_stop_its_other_series_being_added():
    discworld, watch = row(7, "Discworld", hardcover_id=1018), hc("Discworld - Ankh-Morpork City Watch", 1, 11094)

    ops = service.plan_writes(
        catalog(discworld, links=[stored(discworld, 8)]), [hc("Discworld", 8, 1018), watch], new_id=_ids()
    )

    assert ops == [
        CreateSeries(UUID(int=100), watch.name, watch.key, 11094, None),
        AddLink(UUID(int=100), watch),
    ]


def test_two_links_that_resolve_to_one_row_make_one_link_the_first():
    first, again = hc("Star Wars Disney Canon Novel", None, 6706), hc("Star Wars Canon Books", 4, 6706)

    assert service.plan_writes(catalog(), [first, again], new_id=_ids()) == [
        CreateSeries(UUID(int=100), first.name, first.key, 6706, None),
        AddLink(UUID(int=100), first),
    ]


def test_a_position_the_label_won_is_stored_on_hardcovers_series_with_the_label_as_its_source():
    """`compare`'s "Hardcover outvoted" link: Hardcover's id says which series, the label gave
    the position and Open Library agreed."""
    voted = replace(hc("Cradle", 3, 2001), source=TITLE_LABEL, agreed_with=OPEN_LIBRARY)

    ops = service.plan_writes(catalog(), [voted], new_id=_ids())

    assert ops == [CreateSeries(UUID(int=100), "Cradle", "cradle", 2001, None), AddLink(UUID(int=100), voted)]
    assert (ops[1].link.source, ops[1].link.agreed_with) == (TITLE_LABEL, OPEN_LIBRARY)


# --- the statements (compiled for Postgres; executed in CI) -----------------------------------------


def _sql(statement) -> str:
    return " ".join(str(statement.compile(dialect=postgresql.dialect())).split())


def test_creating_a_series_survives_a_concurrent_creator_of_the_same_hardcover_id():
    """R8's backstop: the unique index on the Hardcover id. The insert does nothing on a
    conflict and returns no row; the writer then reads the winner's row again."""
    sql = _sql(service.create_series_statement(CreateSeries(UUID(int=100), "Cradle", "cradle", 2001, 12)))

    assert sql == (
        "INSERT INTO series (id, name, match_key, alias_keys, hardcover_series_id, main_books_count) "
        "VALUES (%(id)s::UUID, %(name)s, %(match_key)s, %(alias_keys)s::TEXT[], %(hardcover_series_id)s, "
        "%(main_books_count)s) ON CONFLICT (hardcover_series_id) DO NOTHING RETURNING series.id"
    )


def test_adding_a_link_never_overwrites_one_that_is_there():
    link = hc("Cradle", 3, 2001, position_end=Decimal("5"), is_compilation=True)
    statement = service.add_link_statement(WORK, UUID(int=100), link)
    sql = _sql(statement)

    assert sql == (
        "INSERT INTO work_series (work_id, series_id, position, position_end, position_text, is_compilation, "
        "source, agreed_with) VALUES (%(work_id)s::UUID, %(series_id)s::UUID, %(position)s, %(position_end)s, "
        "%(position_text)s, %(is_compilation)s, %(source)s, %(agreed_with)s) "
        "ON CONFLICT (work_id, series_id) DO NOTHING"
    )
    assert statement.compile(dialect=postgresql.dialect()).params == {
        "work_id": WORK,
        "series_id": UUID(int=100),
        "position": Decimal("3"),
        "position_end": Decimal("5"),
        "position_text": "3",
        "is_compilation": True,
        "source": HARDCOVER,
        "agreed_with": None,
    }


def test_adoption_only_touches_a_row_that_still_has_no_hardcover_id():
    op = AdoptSeries(UUID(int=7), 5126, "Rivers of London", "rivers of london", ("peter grant",), 11)
    sql = _sql(service.adopt_series_statement(op))

    assert sql == (
        "UPDATE series SET name=%(name)s, match_key=%(match_key)s, alias_keys=%(alias_keys)s::TEXT[], "
        "hardcover_series_id=%(hardcover_series_id)s, main_books_count=%(main_books_count)s "
        "WHERE series.id = %(id_1)s::UUID AND series.hardcover_series_id IS NULL"
    )


def test_an_upgrade_only_touches_an_unsettled_label_link():
    sql = _sql(service.upgrade_link_statement(WORK, UUID(int=7), hc("Cradle", 2, 2001)))

    assert sql == (
        "UPDATE work_series SET position=%(position)s, position_end=%(position_end)s, "
        "position_text=%(position_text)s, is_compilation=%(is_compilation)s, source=%(source)s "
        "WHERE work_series.work_id = %(work_id_1)s::UUID AND work_series.series_id = %(series_id_1)s::UUID "
        "AND work_series.source = %(source_1)s AND work_series.agreed_with IS NULL"
    )


def test_the_candidate_series_are_read_by_id_key_or_alias_with_explicit_columns():
    sql = _sql(service.candidate_series_statement(hardcover_ids=[1018], keys=["discworld"]))

    # A Hardcover id a series merge kept as an alias finds its row too (ADR-110).
    assert sql == (
        "SELECT series.id, series.name, series.match_key, series.alias_keys, series.hardcover_series_id, "
        "series.alias_hardcover_ids, series.owner_named_at, series.not_a_series_at, series.created_at "
        "FROM series WHERE series.hardcover_series_id IN (__[POSTCOMPILE_hardcover_series_id_1]) "
        "OR series.alias_hardcover_ids && %(alias_hardcover_ids_1)s::INTEGER[] "
        "OR series.match_key IN (__[POSTCOMPILE_match_key_1]) OR series.alias_keys && %(alias_keys_1)s::TEXT[]"
    )


def test_the_authors_of_a_series_are_the_author_credits_of_the_works_linked_to_it():
    sql = _sql(service.series_authors_statement([UUID(int=7)]))

    assert sql == (
        "SELECT work_series.series_id, authors.name FROM work_series "
        "JOIN work_contributors ON work_contributors.work_id = work_series.work_id "
        "JOIN authors ON authors.id = work_contributors.author_id "
        "WHERE work_series.series_id IN (__[POSTCOMPILE_series_id_1]) AND work_contributors.role = %(role_1)s"
    )


def test_moving_and_dropping_a_link_name_the_row_by_both_ids():
    """The works-merge tool's two statements: each touches exactly the one row it names."""
    assert _sql(service.move_link_statement(series_id=UUID(int=7), from_work=UUID(int=2), to_work=WORK)) == (
        "UPDATE work_series SET work_id=%(work_id)s::UUID "
        "WHERE work_series.work_id = %(work_id_1)s::UUID AND work_series.series_id = %(series_id_1)s::UUID"
    )
    assert _sql(service.delete_link_statement(work_id=WORK, series_id=UUID(int=7))) == (
        "DELETE FROM work_series "
        "WHERE work_series.work_id = %(work_id_1)s::UUID AND work_series.series_id = %(series_id_1)s::UUID"
    )


# --- the write, in order --------------------------------------------------------------------------


class _Session:
    """Records what the writer does, in order. `dialect` is the bind's dialect name."""

    def __init__(self, dialect: str = "postgresql"):
        self.calls: list = []
        self._dialect = dialect

    def get_bind(self):
        bind = MagicMock()
        bind.dialect.name = self._dialect
        return bind

    def execute(self, statement, params=None):
        self.calls.append((str(statement), params))
        return MagicMock()


def test_the_writer_locks_every_series_key_in_one_order_before_it_reads_anything(monkeypatch):
    """R8. Two creators of one series wait for each other and the second sees the first's
    row; sorted keys keep two books that share two series from deadlocking."""
    session = _Session()
    order: list[str] = []
    monkeypatch.setattr(service, "tables_exist", lambda s: True)
    monkeypatch.setattr(service, "ruling_columns_exist", lambda s: True)
    monkeypatch.setattr(service, "load_catalog", lambda s, work_id, links: order.append("load") or catalog())
    monkeypatch.setattr(service, "apply_writes", lambda s, work_id, ops: order.append("apply") or service.WriteResult())
    links = [hc("Discworld - Ankh-Morpork City Watch", 1, 11094), hc("Discworld", 8, 1018)]

    service.write_work_links(session, WORK, links)

    assert session.calls[:2] == [
        ("SELECT pg_advisory_xact_lock(:namespace, hashtext(:key))", {"namespace": 300, "key": "discworld"}),
        (
            "SELECT pg_advisory_xact_lock(:namespace, hashtext(:key))",
            {"namespace": 300, "key": "discworld ankh morpork city watch"},
        ),
    ]
    assert order == ["load", "apply"]


def test_with_no_series_tables_nothing_is_locked_read_or_written(monkeypatch, caplog):
    """The database of a deploy that is ahead of its migration (CLAUDE.md rule 11): the add of
    the book must go through, without its series."""
    session = _Session()
    monkeypatch.setattr(service, "tables_exist", lambda s: False)
    monkeypatch.setattr(service, "load_catalog", lambda *a: pytest.fail("read the catalog"))
    monkeypatch.setattr(service, "apply_writes", lambda *a: pytest.fail("wrote"))
    caplog.set_level("WARNING", logger=service.__name__)

    result = service.write_work_links(session, WORK, [hc("Discworld", 8, 1018)])

    assert result == service.WriteResult(skipped=service.TABLES_MISSING)
    assert session.calls == []
    assert "e1f2a3b4c5d6" in caplog.text


def test_with_no_links_the_database_is_not_touched(monkeypatch):
    session = _Session()
    monkeypatch.setattr(service, "tables_exist", lambda s: pytest.fail("asked the database"))

    assert service.write_work_links(session, WORK, []) == service.WriteResult()
    assert session.calls == []


# --- an adoption that loses a race ------------------------------------------------------------------


class _AdoptionSession:
    """Answers the statements of one adoption whose UPDATE meets a row that already has the
    Hardcover id (another transaction stored it under another key)."""

    def __init__(self, holder: UUID | None, *, adopt_fails: bool = True):
        self.holder = holder
        self.adopt_fails = adopt_fails
        self.savepoints: list[str] = []
        self.linked_to: list[UUID] = []

    def begin_nested(self):
        session = self

        class _Savepoint:
            def __enter__(self):
                session.savepoints.append("opened")

            def __exit__(self, exc_type, exc, tb):
                session.savepoints.append("rolled back" if exc_type else "released")
                return False

        return _Savepoint()

    def execute(self, statement):
        sql = _sql(statement)
        result = MagicMock()
        if sql.startswith("UPDATE series"):
            if self.adopt_fails:
                raise IntegrityError(sql, {}, Exception("uq_series_hardcover_series_id"))
            result.rowcount = 0
        elif sql.startswith("SELECT series.id"):
            result.scalar.return_value = self.holder
        elif sql.startswith("INSERT INTO work_series"):
            self.linked_to.append(statement.compile(dialect=postgresql.dialect()).params["series_id"])
            result.rowcount = 1
        return result


@pytest.mark.parametrize("adopt_fails", [True, False])
def test_an_adoption_that_meets_a_row_holding_the_hardcover_id_links_to_that_row(adopt_fails):
    """The UPDATE violates the unique Hardcover id (or changes no row: the row was adopted a
    moment ago). The failure is contained in a savepoint of its own, the row that holds the
    id is read, and the book's link goes there instead of being lost (PR #317 review)."""
    idless, holder = UUID(int=7), UUID(int=8)
    link = hc("Cradle", 2, 2001)
    session = _AdoptionSession(holder, adopt_fails=adopt_fails)

    result = service.apply_writes(
        session, WORK, [AdoptSeries(idless, 2001, "Cradle", "cradle", (), None), AddLink(idless, link)]
    )

    assert session.savepoints == ["opened", "rolled back" if adopt_fails else "released"]
    assert session.linked_to == [holder]
    assert (result.series_adopted, result.links_added) == (0, 1)


def test_an_adoption_that_fails_with_no_row_holding_the_id_is_a_real_failure():
    """Nothing explains the refused UPDATE: it is raised, not guessed around."""
    session = _AdoptionSession(None)

    with pytest.raises(IntegrityError):
        service.apply_writes(session, WORK, [AdoptSeries(UUID(int=7), 2001, "Cradle", "cradle", (), None)])


# --- what the backfill tool needs of the writer (GH #300, ADR-105) ------------------------------------


def test_row_of_names_the_row_a_link_belongs_to_once_the_plan_has_run():
    by_id = SeriesRow(UUID(int=7), "Cradle", "cradle", (), 2001, OTHER_AUTHOR)
    by_name = SeriesRow(UUID(int=8), "Tide Tales", "tide tales", ("tides",), None, WIGHT, EARLY)
    rows = [by_id, by_name]
    # A Hardcover id is the identity, whoever wrote the books the row holds.
    assert service.row_of(rows, hc("Cradle Series", 1, 2001), WIGHT) == by_id
    assert service.row_of(rows, hc("Unknown", 1, 9999), WIGHT) is None
    # Without one: the key (or an alias) inside the author's books, and never across authors.
    assert service.row_of(rows, label("Tide Tales", 2), WIGHT) == by_name
    assert service.row_of(rows, label("Tides", 2), WIGHT) == by_name
    assert service.row_of(rows, label("Tide Tales", 2), OTHER_AUTHOR) is None


def test_author_keys_fold_names_as_the_catalog_lookup_does():
    assert service.author_keys(["Will Wight", "will  wight", "", "R.F. Kuang"]) == frozenset({"willwight", "rfkuang"})


def test_the_correction_statement_rewrites_one_link_as_the_operators():
    link = SeriesLink(
        name="Cradle",
        key="cradle",
        position=Decimal("2"),
        position_end=Decimal("4"),
        position_text="2-4",
        is_compilation=True,
        source=OPERATOR,
    )
    statement = service.correct_link_statement(WORK, UUID(int=7), link)
    assert _sql(statement) == (
        "UPDATE work_series SET position=%(position)s, position_end=%(position_end)s, "
        "position_text=%(position_text)s, is_compilation=%(is_compilation)s, source=%(source)s, "
        "agreed_with=%(agreed_with)s WHERE work_series.work_id = %(work_id_1)s::UUID "
        "AND work_series.series_id = %(series_id_1)s::UUID"
    )
    assert statement.compile(dialect=postgresql.dialect()).params == {
        "position": Decimal("2"),
        "position_end": Decimal("4"),
        "position_text": "2-4",
        "is_compilation": True,
        "source": OPERATOR,
        "agreed_with": None,
        "work_id_1": WORK,
        "series_id_1": UUID(int=7),
    }


def test_a_correction_refuses_any_source_but_the_operators():
    with pytest.raises(ValueError, match="operator"):
        service.correct_link_statement(WORK, UUID(int=7), hc("Cradle", 2, 2001))


# --- the wait for a lock on the series tables is bounded (PR #319 review) ------------------------------


def test_the_writes_wait_a_bounded_time_for_a_lock_and_the_callers_setting_is_put_back(monkeypatch):
    """The links backfill's apply locks both tables against writers. A book being added must
    not wait for it as long as it takes: the writes (not the reads, and not the key locks
    two creators of one series serialize on) run under a short lock timeout, and the setting
    the transaction had is restored afterwards."""
    session = _Session()
    session.execute = lambda statement, params=None, _inner=session.execute: (
        _inner(statement, params),
        type("Result", (), {"scalar": lambda self: "7s"})(),
    )[1]
    order: list[str] = []
    monkeypatch.setattr(service, "tables_exist", lambda s: True)
    monkeypatch.setattr(service, "ruling_columns_exist", lambda s: True)
    monkeypatch.setattr(service, "load_catalog", lambda s, work_id, links: order.append("load") or catalog())
    monkeypatch.setattr(
        service,
        "apply_writes",
        lambda s, work_id, ops: order.append(f"apply after {len(s.calls)}") or service.WriteResult(),
    )

    service.write_work_links(session, WORK, [hc("Discworld", 8, 1018)])

    assert session.calls == [
        ("SELECT pg_advisory_xact_lock(:namespace, hashtext(:key))", {"namespace": 300, "key": "discworld"}),
        ("SELECT current_setting('lock_timeout')", None),
        ("SELECT set_config('lock_timeout', :value, true)", {"value": service.SERIES_LOCK_WAIT}),
        (str(service.LOCK_FOR_WRITES), None),
        ("SELECT set_config('lock_timeout', :value, true)", {"value": "7s"}),
    ]
    # The catalog is read before the wait is bounded, and the writes run inside it.
    assert order == ["load", "apply after 4"]
    assert service.SERIES_LOCK_WAIT == "3s"


def test_a_failed_write_leaves_the_setting_to_the_callers_savepoint(monkeypatch):
    """After a failed statement the transaction (or the caller's savepoint) is aborted and no
    statement may follow; rolling the savepoint back undoes the setting with the writes."""
    session = _Session()
    monkeypatch.setattr(service, "tables_exist", lambda s: True)
    monkeypatch.setattr(service, "ruling_columns_exist", lambda s: True)
    monkeypatch.setattr(service, "load_catalog", lambda s, work_id, links: catalog())

    def refused(s, work_id, ops):
        raise RuntimeError("canceling statement due to lock timeout")

    monkeypatch.setattr(service, "apply_writes", refused)

    with pytest.raises(RuntimeError, match="lock timeout"):
        service.write_work_links(session, WORK, [hc("Discworld", 8, 1018)])

    assert [call[0] for call in session.calls][-3:] == [
        "SELECT current_setting('lock_timeout')",
        "SELECT set_config('lock_timeout', :value, true)",
        str(service.LOCK_FOR_WRITES),
    ]


def test_outside_postgres_no_setting_is_touched(monkeypatch):
    session = _Session(dialect="sqlite")
    with service.bounded_lock_wait(session):
        pass
    assert session.calls == []


# --- many works' reviewed writes in a few statements (the links backfill's apply) -------------------------


def test_the_bulk_statements_insert_many_rows_and_say_which_went_in():
    creations = [
        CreateSeries(UUID(int=100), "Cradle", "cradle", 2001, 12),
        CreateSeries(UUID(int=101), "Tide Tales", "tide tales", None, None),
    ]
    sql = _sql(service.create_series_bulk_statement(creations))
    assert sql.startswith(
        "INSERT INTO series (id, name, match_key, alias_keys, hardcover_series_id, main_books_count) VALUES ("
    )
    assert sql.count("%(id_m") == 2
    assert sql.endswith("ON CONFLICT (hardcover_series_id) DO NOTHING RETURNING series.id")

    links = [(WORK, UUID(int=100), hc("Cradle", 1, 2001)), (UUID(int=2), UUID(int=101), label("Tide Tales", 2))]
    statement = service.add_links_bulk_statement(links)
    sql = _sql(statement)
    assert sql.startswith(
        "INSERT INTO work_series (work_id, series_id, position, position_end, position_text, is_compilation, "
        "source, agreed_with) VALUES ("
    )
    assert sql.endswith(
        "ON CONFLICT (work_id, series_id) DO NOTHING RETURNING work_series.work_id, work_series.series_id"
    )
    params = statement.compile(dialect=postgresql.dialect()).params
    assert (params["work_id_m0"], params["series_id_m0"], params["position_m0"], params["source_m0"]) == (
        WORK,
        UUID(int=100),
        Decimal("1"),
        HARDCOVER,
    )
    assert (params["position_m1"], params["position_text_m1"], params["source_m1"]) == (Decimal("2"), "2", TITLE_LABEL)


class _BulkSession:
    """Answers the bulk statements: every row goes in, except `lost` link rows."""

    def __init__(self, lost: int = 0):
        self.statements: list[str] = []
        self.lost = lost

    def begin_nested(self):
        return MagicMock()

    def execute(self, statement, params=None):
        sql = _sql(statement)
        self.statements.append(sql.split(" (")[0] if sql.startswith("INSERT") else sql.split(" SET")[0])
        rows = sql.count("%(id_m") if "INTO series" in sql else sql.count("%(work_id_m") - self.lost
        result = MagicMock()
        result.all.return_value = [object()] * rows
        result.rowcount = 1
        return result


def test_planned_writes_run_kind_by_kind_in_chunks_and_report_what_was_done(monkeypatch):
    monkeypatch.setattr(service, "BULK_ROWS", 2)
    writes = [
        (
            WORK,
            [CreateSeries(UUID(int=100), "Cradle", "cradle", 2001, 12), AddLink(UUID(int=100), hc("Cradle", 1, 2001))],
        ),
        (UUID(int=2), [AddLink(UUID(int=100), hc("Cradle", 2, 2001))]),
        (
            UUID(int=3),
            [
                AdoptSeries(UUID(int=7), 3001, "Peter Grant", "peter grant", (), 9),
                UpgradeLink(UUID(int=7), hc("Peter Grant", 1, 3001)),
                AddLink(UUID(int=100), hc("Cradle", 3, 2001)),
            ],
        ),
    ]
    session = _BulkSession()

    result = service.apply_planned_writes(session, writes)

    assert result == service.WriteResult(series_created=1, series_adopted=1, links_added=3, links_upgraded=1)
    # Rows other rows hang on go first: series rows, then adoptions, then the links.
    assert session.statements == [
        "INSERT INTO series",
        "UPDATE series",
        "UPDATE work_series",
        "INSERT INTO work_series",  # two rows
        "INSERT INTO work_series",  # the third
    ]


def test_a_planned_row_that_did_not_go_in_shows_in_the_result(monkeypatch):
    """Under the apply's table lock every planned row goes in. If one does not, the plan was
    not what the database holds, and the caller compares and refuses."""
    writes = [(WORK, [AddLink(UUID(int=100), hc("Cradle", 1, 2001)), AddLink(UUID(int=101), hc("Discworld", 8, 1018))])]
    result = service.apply_planned_writes(_BulkSession(lost=1), writes)
    assert result == service.WriteResult(links_added=1, links_lost_to_a_race=1)


# --- the owner's rulings: what the writer must never undo (GH #300, ADR-110) -----------------------------


def ruled(number: int, name: str, **more) -> SeriesRow:
    """A row as the rulings leave it: `alias_hardcover_ids` (a merge), `owner_named`, `not_a_series`."""
    flags = {key: more.pop(key) for key in ("alias_hardcover_ids", "owner_named", "not_a_series") if key in more}
    return replace(row(number, name, **more), **flags)


def test_a_hardcover_id_a_merge_kept_as_an_alias_finds_the_surviving_row():
    """Two rows Hardcover keeps for one series ("The Condor Trilogy" twice) were merged; the
    next book Hardcover files under the merged row's id must join the survivor, not bring
    the merged row back."""
    survivor = ruled(7, "The Condor Trilogy", hardcover_id=4100, alias_hardcover_ids=(4199,))
    link = hc("The Condor Trilogy", 2, 4199)

    assert service.plan_writes(catalog(survivor), [link], new_id=_ids()) == [AddLink(survivor.id, link)]


def test_row_of_finds_the_survivor_by_a_merged_hardcover_id_too():
    survivor = ruled(7, "Red Rising Saga", hardcover_id=5001, alias_hardcover_ids=(5002, 5003))
    assert service.row_of([survivor], hc("Iron Gold", 1, 5003), WIGHT) == survivor


@pytest.mark.parametrize(
    "link",
    [
        hc("BookShots", 12, 6100),  # by its own Hardcover id
        hc("BookShots Thrillers", 3, 6199),  # by a Hardcover id a merge folded into it
    ],
    ids=["its_hardcover_id", "a_merged_hardcover_id"],
)
def test_a_dismissed_hardcover_row_holds_back_links_by_its_hardcover_ids(link):
    bookshots = ruled(7, "BookShots", hardcover_id=6100, alias_hardcover_ids=(6199,), not_a_series=True)
    cradle = hc("Cradle", 1, 2001)

    ops = service.plan_writes(catalog(bookshots), [link, cradle], new_id=_ids())

    # No link to it, no second row for it; the book's other series is stored as always.
    assert ops == [CreateSeries(UUID(int=100), "Cradle", "cradle", 2001, None), AddLink(UUID(int=100), cradle)]


GRADY = frozenset({"jamesgrady"})


def test_a_dismissed_hardcover_row_never_holds_back_by_name():
    """The review's probes after dismissing Hardcover's "The Condor Trilogy" (id 100), whose
    key folds to "condor": a label "(Condor, #3)" joins the author's live "Condor" row;
    another author's new Hardcover series "Condor Series" is created; neither is held back."""
    dismissed = ruled(1, "The Condor Trilogy", hardcover_id=100, not_a_series=True, authors=())
    plain = ruled(2, "Condor", authors=GRADY)
    third = label("Condor", 3)

    assert service.ruled_out_row([dismissed, plain], third, GRADY) is None
    assert service.plan_writes(catalog(dismissed, plain, authors=GRADY), [third], new_id=_ids()) == [
        AddLink(plain.id, third)
    ]
    elsewhere = hc("Condor Series", 1, 555)
    assert service.plan_writes(catalog(dismissed, authors=OTHER_AUTHOR), [elsewhere], new_id=_ids()) == [
        CreateSeries(UUID(int=100), "Condor Series", "condor", 555, None),
        AddLink(UUID(int=100), elsewhere),
    ]
    # Even with no live row at all, a name is never what a dismissed Hardcover row blocks.
    lone = label("The Condor Trilogy", 1)
    assert service.ruled_out_row([dismissed], lone, GRADY) is None


def test_a_hardcover_series_of_the_name_of_an_id_less_row_ruled_not_a_series_is_not_adopted_or_created():
    """The owner ruled an id-less "In a Nutshell" row out. Hardcover later lists a series of
    that name for the same author: adopting it would bring the row back, creating one would
    make a second; neither happens."""
    nutshell = ruled(7, "In a Nutshell", not_a_series=True)

    assert service.plan_writes(catalog(nutshell), [hc("In a Nutshell", 3, 7300)], new_id=_ids()) == []


@pytest.mark.parametrize(
    ("link", "held_back"),
    [
        (label("BookShots", 4), True),  # its name exactly
        (label("bookshots", 4), True),  # case and spacing ignored
        (hc("BookShots", 9, 6150), True),  # Hardcover under an id no row holds, of its name
        (label("The BookShots", 4), False),  # one key, another name: not what was dismissed
        (label("BookShots Series", 4), False),  # nor a kind word more
    ],
)
def test_a_dismissed_row_without_a_hardcover_id_holds_back_links_of_its_exact_name(link, held_back):
    """Its links are gone, so it holds no author's book; it is matched by its name, for any
    author, but only by the name as written (case and spacing aside), not by the folded key."""
    dismissed = ruled(7, "BookShots", not_a_series=True, authors=())

    assert (service.ruled_out_row([dismissed], link, OTHER_AUTHOR) == dismissed) is held_back
    assert (service.plan_writes(catalog(dismissed, authors=OTHER_AUTHOR), [link], new_id=_ids()) == []) is held_back


def test_a_live_row_of_the_authors_answering_to_the_name_wins_over_a_dismissed_one():
    """A dismissed id-less "Condor" and the author's live id-less "Condor": the label joins
    the live row, and Hardcover's "Condor" adopts the live row; the dismissal stops neither."""
    dismissed = ruled(1, "Condor", not_a_series=True, authors=())
    live = ruled(2, "Condor", authors=GRADY)
    third = label("Condor", 3)

    assert service.plan_writes(catalog(dismissed, live, authors=GRADY), [third], new_id=_ids()) == [
        AddLink(live.id, third)
    ]
    found = hc("Condor", 4, 300)
    (adopt, add) = service.plan_writes(catalog(dismissed, live, authors=GRADY), [found], new_id=_ids())
    assert (adopt.series_id, adopt.hardcover_series_id, add) == (live.id, 300, AddLink(live.id, found))


@pytest.mark.parametrize("hardcover_first", [True, False], ids=["the_foo_first", "foo_first"])
def test_a_dismissed_id_less_name_is_held_back_whatever_order_hardcover_lists_the_series(hardcover_first):
    """The second review of PR #329 (A): a dismissed id-less "Foo", and Hardcover files the
    book under "The Foo" (556) and "Foo" (555), both of key "foo". The row created for 556 in
    this very call must not let 555 through: it is not a row 555 would be written to (it has
    a Hardcover id of its own), and asking the rows planned a moment earlier made the answer
    depend on the order of the links. Held back either way, and still once 556 is stored."""
    dismissed = ruled(1, "Foo", not_a_series=True, authors=())
    the_foo, foo = hc("The Foo", 1, 556), hc("Foo", 2, 555)
    links = [the_foo, foo] if hardcover_first else [foo, the_foo]

    ops = service.plan_writes(catalog(dismissed, authors=WIGHT), links, new_id=_ids())

    assert ops == [CreateSeries(UUID(int=100), "The Foo", "foo", 556, None), AddLink(UUID(int=100), the_foo)]
    stored_556 = ruled(100, "The Foo", hardcover_id=556, authors=WIGHT)
    assert service.ruled_out_row([dismissed, stored_556], foo, WIGHT) == dismissed
    assert (
        service.plan_writes(
            catalog(dismissed, stored_556, links=[stored(stored_556, 1)], authors=WIGHT), links, new_id=_ids()
        )
        == []
    )


def test_the_name_comparison_ignores_case_and_spacing_only():
    assert service.same_plain_name("  Book  Shots ", "book shots")
    assert not service.same_plain_name("The BookShots", "BookShots")
    assert not service.same_plain_name("BookShots Series", "BookShots")


def test_an_operators_link_to_a_series_stands_in_for_the_works_label_of_that_series():
    """The work holds the owner's link to "Ember Vow Duet". A later write of its label "Ember
    Vow" (the same series but for a kind word) writes nothing; its label of ANOTHER series
    ("Ashfall") is written as always."""
    duet = ruled(7, "Ember Vow Duet")
    held = stored(duet, 1, source=OPERATOR)
    vow, ashfall = label("Ember Vow", 1), label("Ashfall", 2)

    ops = service.plan_writes(catalog(duet, links=[held]), [vow, ashfall], new_id=_ids())

    assert ops == [CreateSeries(UUID(int=100), "Ashfall", "ashfall", None, None), AddLink(UUID(int=100), ashfall)]
    assert service.stood_in_by_operator([duet], [held], vow) == duet
    assert service.stood_in_by_operator([duet], [replace(held, source=HARDCOVER)], vow) is None


def test_adoption_keeps_a_name_the_owner_gave_and_adds_hardcovers_as_an_alias():
    """An id-less row the owner named ("The Edge of Glass") is met by Hardcover's series of
    the same key: the row takes the Hardcover id, keeps the owner's name and key, and
    Hardcover's other spelling becomes an alias."""
    mine = ruled(7, "The Edge of Glass", aliases=("dance of lies",), owner_named=True)
    link = hc("Edge of Glass Series", 1, 8800, main_books_count=3)

    ops = service.plan_writes(catalog(mine), [link], new_id=_ids())

    assert ops == [
        AdoptSeries(mine.id, 8800, "The Edge of Glass", "edge of glass", ("dance of lies",), 3),
        AddLink(mine.id, link),
    ]


def test_adoption_of_an_owner_named_row_through_an_alias_records_hardcovers_key():
    mine = ruled(7, "The Edge of Glass", aliases=("dance of lies",), owner_named=True)
    link = hc("A Dance of Lies", 1, 8800)

    (adopt, _add) = service.plan_writes(catalog(mine), [link], new_id=_ids())

    assert (adopt.name, adopt.match_key, adopt.alias_keys) == ("The Edge of Glass", "edge of glass", ("dance of lies",))


def test_with_series_tables_but_not_the_rulings_columns_nothing_is_locked_read_or_written(monkeypatch, caplog):
    """A deploy ahead of migration f2a3b4c5d6e7 (CLAUDE.md rule 11): the book is added, without
    its series, and the warning names the migration."""
    session = _Session()
    monkeypatch.setattr(service, "tables_exist", lambda s: True)
    monkeypatch.setattr(service, "ruling_columns_exist", lambda s: False)
    monkeypatch.setattr(service, "load_catalog", lambda *a: pytest.fail("read the catalog"))
    caplog.set_level("WARNING", logger=service.__name__)

    result = service.write_work_links(session, WORK, [hc("Discworld", 8, 1018)])

    assert result == service.WriteResult(skipped=service.COLUMNS_MISSING)
    assert session.calls == []
    assert "f2a3b4c5d6e7" in caplog.text


def test_the_rulings_statements_touch_only_the_row_they_name_as_it_was_reviewed():
    """Each is executed under the backfill's table lock and must change exactly one row; the
    WHERE holds the row as the plan saw it, so a row changed since changes nothing."""
    rename = service.rename_series_statement(
        UUID(int=7),
        was=("A Dance of Lies", "dance of lies"),
        name="The Edge of Glass",
        match_key="edge of glass",
        alias_keys=("dance of lies",),
    )
    assert _sql(rename) == (
        "UPDATE series SET name=%(name)s, match_key=%(match_key)s, alias_keys=%(alias_keys)s::TEXT[], "
        "owner_named_at=now() WHERE series.id = %(id_1)s::UUID AND series.name = %(name_1)s "
        "AND series.match_key = %(match_key_1)s"
    )
    created = service.create_ruled_series_statement(UUID(int=8), "Deadly Divine Duet", "deadly divine duet", 4521)
    assert _sql(created) == (
        "INSERT INTO series (id, name, match_key, alias_keys, hardcover_series_id, owner_named_at) "
        "VALUES (%(id)s::UUID, %(name)s, %(match_key)s, %(alias_keys)s::TEXT[], %(hardcover_series_id)s, now())"
    )
    assert _sql(service.repoint_link_statement(work_id=WORK, from_series=UUID(int=8), to_series=UUID(int=7))) == (
        "UPDATE work_series SET series_id=%(series_id)s::UUID "
        "WHERE work_series.work_id = %(work_id_1)s::UUID AND work_series.series_id = %(series_id_1)s::UUID"
    )
    assert _sql(service.delete_series_statement(UUID(int=8))) == ("DELETE FROM series WHERE series.id = %(id_1)s::UUID")
    merged = service.absorb_series_statement(
        UUID(int=7),
        was_hardcover_series_id=None,
        hardcover_series_id=4199,
        alias_keys=("condor",),
        alias_hardcover_ids=(),
    )
    assert _sql(merged) == (
        "UPDATE series SET alias_keys=%(alias_keys)s::TEXT[], hardcover_series_id=%(hardcover_series_id)s, "
        "alias_hardcover_ids=%(alias_hardcover_ids)s::INTEGER[], merged_series_ids=%(merged_series_ids)s::UUID[] "
        "WHERE series.id = %(id_1)s::UUID "
        "AND series.hardcover_series_id IS NULL"
    )
    kept = service.absorb_series_statement(
        UUID(int=7), was_hardcover_series_id=4100, hardcover_series_id=4100, alias_keys=(), alias_hardcover_ids=(4199,)
    )
    assert _sql(kept).endswith(
        "WHERE series.id = %(id_1)s::UUID AND series.hardcover_series_id = %(hardcover_series_id_1)s"
    )
    assert _sql(service.not_a_series_statement(UUID(int=7))) == (
        "UPDATE series SET not_a_series_at=now() WHERE series.id = %(id_1)s::UUID AND series.not_a_series_at IS NULL"
    )
    assert _sql(service.restore_series_statement(UUID(int=7))) == (
        "UPDATE series SET not_a_series_at=%(not_a_series_at)s WHERE series.id = %(id_1)s::UUID "
        "AND series.not_a_series_at IS NOT NULL"
    )


def test_a_row_dismissed_while_the_writer_waited_gets_no_link(monkeypatch, caplog):
    """The review's race: the writer plans, a `not_a_series` apply commits while the writer
    waits for the tables, and the stale plan would link to the dismissed row (it still
    exists, so no foreign key stops it). Once the writer holds its lock it asks again which
    target rows are dismissed, and drops their links."""
    live, other = row(7, "QuickReads", hardcover_id=6100), row(8, "Cradle", hardcover_id=2001)
    quick, cradle = hc("QuickReads", 2, 6100), hc("Cradle", 1, 2001)
    monkeypatch.setattr(service, "tables_exist", lambda s: True)
    monkeypatch.setattr(service, "ruling_columns_exist", lambda s: True)
    monkeypatch.setattr(service, "load_catalog", lambda s, work_id, links: catalog(live, other))
    asked: list = []
    monkeypatch.setattr(service, "dismissed_rows", lambda s, ids: asked.append(set(ids)) or {live.id})
    applied: list = []
    monkeypatch.setattr(service, "apply_writes", lambda s, work_id, ops: applied.extend(ops) or service.WriteResult())
    caplog.set_level("WARNING", logger=service.__name__)
    session = _Session()

    service.write_work_links(session, WORK, [quick, cradle])

    assert asked == [{live.id, other.id}]
    assert applied == [AddLink(other.id, cradle)]
    assert f"series links not stored for work {WORK}" in caplog.text and "ruled not a series" in caplog.text
    # The re-check runs after the writer holds the tables for writing (the apply's lock blocks it).
    assert str(service.LOCK_FOR_WRITES) in [call[0] for call in session.calls]


def test_a_write_that_plans_nothing_takes_no_table_lock(monkeypatch):
    """The second review of PR #329 (G): a book whose links are all stored already plans
    nothing, and must not wait behind a links backfill apply for a lock it will not use."""
    cradle = row(8, "Cradle", hardcover_id=2001)
    monkeypatch.setattr(service, "tables_exist", lambda s: True)
    monkeypatch.setattr(service, "ruling_columns_exist", lambda s: True)
    monkeypatch.setattr(service, "load_catalog", lambda s, work_id, links: catalog(cradle, links=[stored(cradle, 1)]))
    monkeypatch.setattr(service, "dismissed_rows", lambda *a: pytest.fail("asked again with nothing to write"))
    monkeypatch.setattr(service, "apply_writes", lambda *a: pytest.fail("applied an empty plan"))
    session = _Session()

    result = service.write_work_links(session, WORK, [hc("Cradle", 1, 2001)])

    assert result == service.WriteResult()
    # The key lock only: no lock timeout set, no table lock.
    assert [call[0] for call in session.calls] == ["SELECT pg_advisory_xact_lock(:namespace, hashtext(:key))"]


class _CatalogSession:
    """Answers `load_catalog`'s reads: the work's stored links, the candidate rows, their
    authors and the work's authors; records each statement's SQL."""

    def __init__(self, stored_links: list, rows: list):
        self.stored_links, self.rows, self.sql = stored_links, rows, []

    def execute(self, statement):
        sql = _sql(statement)
        self.sql.append((sql, statement.compile(dialect=postgresql.dialect()).params))
        result = MagicMock()
        if sql.startswith("SELECT work_series.work_id"):
            result.all.return_value = self.stored_links
        elif sql.startswith("SELECT series.id, series.name"):
            result.all.return_value = self.rows
        elif sql.startswith("SELECT work_series.series_id, authors.name"):
            result.all.return_value = [(r.id, "Will Wight") for r in self.rows]
        else:
            result.scalars.return_value = ["Will Wight"]
        return result


def test_the_live_read_loads_the_row_of_the_works_operator_link_so_its_stand_in_fires():
    """The second review of PR #329 (E): the owner's `link` made "Ember Vow Duet"; the book's
    label "Ember Vow" has another key (the key drops no trailing Duet), so the rows read by id
    or key never held the operator's row and the live writer made a second row beside it.
    The read now also loads the rows of the work's operator links, and only those."""
    duet_id, other_id = UUID(int=7), UUID(int=9)

    def link_row(series_id, source):
        return MagicMock(
            work_id=WORK,
            series_id=series_id,
            position=Decimal(1),
            position_end=None,
            is_compilation=False,
            source=source,
            agreed_with=None,
        )

    duet = MagicMock(
        id=duet_id,
        match_key="ember vow duet",
        alias_keys=[],
        hardcover_series_id=4521,
        alias_hardcover_ids=[],
        owner_named_at=EARLY,
        not_a_series_at=None,
        created_at=EARLY,
    )
    duet.name = "Ember Vow Duet"
    session = _CatalogSession([link_row(duet_id, OPERATOR), link_row(other_id, HARDCOVER)], [duet])
    vow = label("Ember Vow", 1)

    found = service.load_catalog(session, WORK, [vow])

    candidate_sql, params = next((sql, p) for sql, p in session.sql if sql.startswith("SELECT series.id, series.name"))
    assert candidate_sql.endswith("OR series.id IN (__[POSTCOMPILE_id_1])")
    assert params["id_1"] == [duet_id]
    assert [r.id for r in found.series] == [duet_id]
    assert service.plan_writes(found, [vow], new_id=_ids()) == []
    # With no operator link the statement is the one it always was.
    assert "series.id IN" not in _sql(service.candidate_series_statement(hardcover_ids=[1], keys=["a"]))


def test_the_lock_for_writes_and_the_recheck_are_these():
    assert str(service.LOCK_FOR_WRITES) == "LOCK TABLE series, work_series IN ROW EXCLUSIVE MODE"
    assert _sql(service.dismissed_rows_statement([UUID(int=7)])) == (
        "SELECT series.id FROM series WHERE series.id IN (__[POSTCOMPILE_id_1]) AND series.not_a_series_at IS NOT NULL"
    )
