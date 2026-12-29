"""Every write of the `series` and `work_series` tables (GH #300, ADR-104).

INVARIANT: this module is the only writer of both tables (after the migration that creates
them), except the five `order_*` columns of `series`, whose only writer is `series/order.py`. A book's links reach the database through `write_work_links`; the works-merge tool
moves and drops a losing work's links through `move_link` and `delete_link`
(etl/series_link_merge.py); the links backfill executes the plan it reviewed through
`apply_planned_writes` (kind by kind, the inserts in bulk), and an operator's correction of
one link through `correct_link`, `add_link` and `delete_link` (etl/series_backfill.py,
ADR-105). Nothing here calls a model, the network
or an embedder, and no function commits: the caller owns the transaction.

WHICH ROW A LINK BELONGS TO (the design's rules R1 to R8):

- R1. A Hardcover series id is the identity. A link that carries one belongs to the row with
  that id, whatever the names; the stored name is display text and is not changed.
- R2. A link with no id (from a title label) belongs to a row whose `match_key` or one of whose
  `alias_keys` is the link's key (`names.series_key`) AND that already holds a work sharing an
  Author-credited author with the work being linked (authors compared by the catalog lookup's
  name fold, `two_phase._author_key`). Between several such rows: one Hardcover knows, then
  the oldest.
- R4. A Hardcover series with no row yet ADOPTS the author's id-less row of the same key: the
  row takes the id and Hardcover's name, and its old key becomes an alias. So a series first
  seen in a label and later met in Hardcover stays one row.
- R5, R6. Otherwise a new row. No edit distance, no embeddings; a name never matches across
  authors.
- R8. Before it reads anything, `write_work_links` takes a transaction-scoped advisory lock
  on each link's key, in sorted order, so two creators of one series wait for each other and
  the second sees the first's row. The UNIQUE constraint on `hardcover_series_id` is the
  backstop: the insert does nothing on a conflict and the winner's row is read again.

THE OWNER'S RULINGS (ADR-110; written only by the links backfill's reviewed apply, read by
every write):
- A Hardcover id a series merge folded into a row (`alias_hardcover_ids`) is that row's for
  R1, so a book filed under the merged row's id joins the survivor.
- A link is HELD BACK, and nothing is created, adopted or linked for it, exactly as
  `ruled_out_row` says: by Hardcover id when the row holding the id is dismissed; a
  dismissed row that has a Hardcover id blocks nothing by name; a dismissed row with none
  blocks a link of its exact name (`same_plain_name`), for any author, unless the link
  would be written to a live row of the work's author answering to its key (a label link:
  any such row; a Hardcover link: one with no Hardcover id, which it adopts). Asked of the
  rows as loaded, never of rows planned in the same call (ADR-110 names the one order
  dependence left: two Hardcover links of one key that could both adopt one id-less row).
- A label (id-less) link of a work that holds the owner's link to the same series (the same
  key, or the same but for a trailing kind word) writes nothing (`stood_in_by_operator`).
- An adoption (R4) keeps a name the owner chose (`owner_named_at`) and its key, and records
  Hardcover's key as an alias.
- Once its writes hold the tables (`LOCK_FOR_WRITES`, bounded), the writer asks again which
  target rows are dismissed and drops their links: a dismissal applied while it waited.

WHAT A LATER WRITE CHANGES. It adds links the work does not have. It upgrades the work's own
label link to a Hardcover one when the two give the same place (the same position and end,
both a single volume or both a compilation), or the label link has no position.
It never changes the position of an existing link, and never touches a link that a second
source settled (`agreed_with`) or that an operator wrote. It never removes a link: a pass
that saw no series says nothing about the ones stored.

SCHEMA (CLAUDE.md rule 11). Code that reaches this module can run against a database that
does not have the tables yet: the works-merge tool by design, and the write path during a
deploy that is ahead of its migration. So:
- every statement here names its columns, on the Core tables (`SERIES`, `WORK_SERIES`); the
  ORM models are never loaded as entities;
- `write_work_links` asks `tables_exist` first and writes nothing, with a warning, when they
  do not; the merge helpers are called only after `series_link_merge.has_series_tables`.
test/integration/test_series_pre_migration_db.py drops both tables and runs the paths.

Residuals, named so nobody assumes otherwise:
- A series row's `name` and `main_books_count` are as of its first write (or its adoption).
  Nothing refreshes them when Hardcover changes.
- Two imports that create one id-less series at the same moment under names that fold to
  DIFFERENT keys make two rows (the lock is on the key). The author's later books then match
  one of them; a later report must list same-author rows worth merging.
- Adoption changes a row another transaction may be reading by its old key. Within one
  transaction the key lock covers both keys only when they are equal; an adoption that also
  changes the key (through an alias) is not serialized against a creator using the old key.
- The key lock serializes two writers of one Hardcover series only while they see it under
  one key. If they do not (Hardcover renamed the series between their two requests), one can
  create the row while the other adopts an id-less row for the same id: the adoption's UPDATE
  then violates the unique id. `apply_writes` contains that in a savepoint of its own, reads
  the row that holds the id and links to it; the id-less row stays as it was (a second row
  for the series, for a later merge). An adoption that changes no row and finds no holder of
  the id raises `SeriesWriteConflict`, which costs that book its series (persist's savepoint).
- A link whose stored position differs from what a source says now is left as it is, and
  nothing records the difference here. The backfill's dry run is what will report it.
- The `order_*` columns are not written here: `series/order.py` is their only writer
  (ADR-111). A row this module creates has no decision, which counts as "order matters".
- `write_work_links` runs its writes under a lock timeout of `SERIES_LOCK_WAIT`. That bounds
  the wait behind the links backfill's table lock, and also the (rare) wait behind another
  writer's uncommitted row of the same series: such a book is stored without its links.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import delete, func, insert, or_, select, text, update
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agentic_librarian.db.get_or_create import advisory_xact_lock
from agentic_librarian.db.models import Author, Base, WorkContributor
from agentic_librarian.series import names
from agentic_librarian.series.names import HARDCOVER, OPERATOR, TITLE_LABEL, SeriesLink

logger = logging.getLogger(__name__)

# Core tables, not the ORM models: nothing here can entity-load a table that may not exist.
SERIES = Base.metadata.tables["series"]
WORK_SERIES = Base.metadata.tables["work_series"]
MIGRATION = "e1f2a3b4c5d6"
# The columns the owner's rulings write (ADR-110), and the migration that adds them.
RULINGS_MIGRATION = "f2a3b4c5d6e7"
RULING_COLUMNS = ("alias_hardcover_ids", "owner_named_at", "not_a_series_at", "merged_series_ids")

# pg_advisory_xact_lock(namespace, hashtext(key)); see db/get_or_create.py for the other classes.
SERIES_LOCK_NAMESPACE = 300
AUTHOR_ROLE = "Author"

TABLES_MISSING = "tables_missing"
COLUMNS_MISSING = "ruling_columns_missing"

# How long a book's series WRITES wait for a lock on the two tables. The links backfill's
# apply (etl/series_backfill.py) locks both against writers while it runs; a book added in
# that time must not wait for it as long as it takes. On a timeout the statement fails with
# SQLSTATE 55P03, the caller's savepoint is rolled back and the book is stored without its
# links (etl/persist.py); the next links backfill links it.
SERIES_LOCK_WAIT = "3s"
# What every INSERT and UPDATE of the writes takes anyway, taken first so the dismissal
# re-check runs after a backfill apply (SHARE ROW EXCLUSIVE on both) has committed.
LOCK_FOR_WRITES = text("LOCK TABLE series, work_series IN ROW EXCLUSIVE MODE")
LOCK_NOT_AVAILABLE = "55P03"
_CURRENT_LOCK_TIMEOUT = text("SELECT current_setting('lock_timeout')")
_SET_LOCK_TIMEOUT = text("SELECT set_config('lock_timeout', :value, true)")
# Rows per statement of `apply_planned_writes`.
BULK_ROWS = 500

# WHOSE WORD COUNTS FOR MORE, when two links to one series meet. The one order, used by the
# writer (`_upgradable`: only an unsettled label link gives way to Hardcover's) and by the
# works merge (etl/series_link_merge.py: which of two links is kept):
#   the operator's  >  one a second source settled (`agreed_with`)  >  Hardcover's  >  a label's.
# From SETTLED_RANK up a link is protected: no scout changes it, and no merge deletes it in
# favour of a weaker one.
LABEL_RANK, HARDCOVER_RANK, SETTLED_RANK, OPERATOR_RANK = 0, 1, 2, 3


def link_rank(source: str | None, agreed_with: str | None) -> int:
    """How much a stored link's word counts (the order above)."""
    if source == OPERATOR:
        return OPERATOR_RANK
    if agreed_with is not None:
        return SETTLED_RANK
    return HARDCOVER_RANK if source == HARDCOVER else LABEL_RANK


class SeriesWriteConflict(RuntimeError):  # noqa: N818 - a conflict, named as one
    """A planned write no longer fits the rows as they are, and nothing says what to do
    instead. Nothing was written for the operation; the caller's savepoint is rolled back."""


@dataclass(frozen=True)
class SeriesRow:
    """A stored series as the plan reads it.

    Attributes:
        author_keys: The folded names of every Author-credited author of the works it holds.
        created_at: None for a row planned in this call and not stored yet.
        alias_hardcover_ids: Hardcover ids of rows a series merge folded into this one, the
            one it took as its own (when it had none) included.
        owner_named: The owner chose the name; an adoption keeps it.
        not_a_series: The owner ruled it is not a series; no link is written to it.
        merged_ids: The ids of rows a series merge folded into this one (so a ruling line that
            names one by its row id still finds this row).
    """

    id: UUID
    name: str
    match_key: str
    alias_keys: tuple[str, ...]
    hardcover_series_id: int | None
    author_keys: frozenset[str]
    created_at: datetime | None = None
    alias_hardcover_ids: tuple[int, ...] = ()
    owner_named: bool = False
    not_a_series: bool = False
    merged_ids: tuple[UUID, ...] = ()

    def answers_to(self, key: str) -> bool:
        return key == self.match_key or key in self.alias_keys

    def holds(self, hardcover_series_id: int) -> bool:
        """Whether a Hardcover series id is this row's: its own, or one a merge folded in."""
        return hardcover_series_id == self.hardcover_series_id or hardcover_series_id in self.alias_hardcover_ids


@dataclass(frozen=True)
class StoredLink:
    """A link the work already has."""

    series_id: UUID
    position: Decimal | None
    position_end: Decimal | None
    source: str
    agreed_with: str | None
    is_compilation: bool = False


@dataclass(frozen=True)
class Catalog:
    """What `plan_writes` reads of the database: the work's Author-credited authors (folded),
    the series rows its links could belong to, and the links it already has."""

    work_author_keys: frozenset[str]
    series: tuple[SeriesRow, ...] = ()
    links: tuple[StoredLink, ...] = ()


@dataclass(frozen=True)
class CreateSeries:
    series_id: UUID
    name: str
    match_key: str
    hardcover_series_id: int | None
    main_books_count: int | None


@dataclass(frozen=True)
class AdoptSeries:
    """An id-less row takes a Hardcover id, Hardcover's name and key; `alias_keys` is the
    row's whole new alias list (its old ones and its old key, less the new key)."""

    series_id: UUID
    hardcover_series_id: int
    name: str
    match_key: str
    alias_keys: tuple[str, ...]
    main_books_count: int | None


@dataclass(frozen=True)
class AddLink:
    series_id: UUID
    link: SeriesLink


@dataclass(frozen=True)
class UpgradeLink:
    """The work's unsettled label link to this series becomes Hardcover's."""

    series_id: UUID
    link: SeriesLink


Operation = CreateSeries | AdoptSeries | AddLink | UpgradeLink


@dataclass(frozen=True)
class WriteResult:
    """What one `write_work_links` did. `skipped` is `TABLES_MISSING` when nothing was written
    because the tables do not exist; `links_lost_to_a_race` counts links whose insert met a
    row a concurrent writer had just stored (that row is kept)."""

    series_created: int = 0
    series_adopted: int = 0
    links_added: int = 0
    links_upgraded: int = 0
    links_lost_to_a_race: int = 0
    skipped: str | None = None


# --- the plan (pure) ----------------------------------------------------------------------------


def _by_name(rows: Sequence[SeriesRow], key: str, authors: frozenset[str]) -> list[SeriesRow]:
    """The rows that answer to `key` and hold a book by one of `authors` (R2), best first: a
    row Hardcover knows, then the oldest; a row planned in this call last."""
    found = [row for row in rows if row.answers_to(key) and row.author_keys & authors]
    return sorted(
        found,
        key=lambda row: (
            row.hardcover_series_id is None,
            row.created_at is None,
            row.created_at.timestamp() if row.created_at else 0.0,
            str(row.id),
        ),
    )


def _upgradable(stored: StoredLink, link: SeriesLink) -> bool:
    # Only an unsettled label link (the lowest rank) gives way, and only to Hardcover's.
    if stored.source != TITLE_LABEL or link_rank(stored.source, stored.agreed_with) != LABEL_RANK:
        return False
    if link.source != HARDCOVER:
        return False
    if stored.position is None:
        return True
    # The same place: a single volume is never upgraded into a compilation at its number,
    # nor the other way round, whether or not the compilation's range can be read.
    return (stored.position, stored.position_end, stored.is_compilation) == (
        link.position,
        link.position_end,
        link.is_compilation,
    )


def plan_writes(
    catalog: Catalog, links: Iterable[SeriesLink], *, new_id: Callable[[], UUID] = uuid4
) -> list[Operation]:
    """What storing `links` for one work does, as operations in order. Pure.

    Args:
        catalog: The database as `load_catalog` read it for this work and these links.
        links: The links to store (`compare.plan_links`), in order; a link with no key is
            left out, and of two that resolve to one series row the first is the link.
        new_id: Makes the id of a new series row.
    """
    operations: list[Operation] = []
    rows = list(catalog.series)
    stored = {link.series_id: link for link in catalog.links}
    done: set[UUID] = set()
    for link in links:
        # Asked of the rows as loaded, never of rows planned earlier in this call: otherwise
        # whether a link is held back depends on the order of the links, and the backfill's
        # report (which asks before planning) would list as held back a link this writes.
        if not link.key or ruled_out_row(catalog.series, link, catalog.work_author_keys) is not None:
            continue
        if stood_in_by_operator(rows, catalog.links, link) is not None:
            continue
        named = _by_name(rows, link.key, catalog.work_author_keys)
        if link.hardcover_series_id is not None:
            row = next((r for r in rows if r.holds(link.hardcover_series_id)), None)
            if row is None:
                adoptable = [r for r in named if r.hardcover_series_id is None]
                if adoptable:
                    old = adoptable[0]
                    if old.owner_named:
                        name, key = old.name, old.match_key
                        aliases = tuple(dict.fromkeys(k for k in (*old.alias_keys, link.key) if k != key))
                    else:
                        name, key = link.name, link.key
                        aliases = tuple(dict.fromkeys(k for k in (*old.alias_keys, old.match_key) if k != key))
                    row = replace(
                        old, hardcover_series_id=link.hardcover_series_id, name=name, match_key=key, alias_keys=aliases
                    )
                    rows[rows.index(old)] = row
                    operations.append(
                        AdoptSeries(row.id, link.hardcover_series_id, name, key, aliases, link.main_books_count)
                    )
        else:
            row = next(iter(named), None)
        if row is None:
            row = SeriesRow(new_id(), link.name, link.key, (), link.hardcover_series_id, catalog.work_author_keys)
            rows.append(row)
            operations.append(
                CreateSeries(row.id, link.name, link.key, link.hardcover_series_id, link.main_books_count)
            )
        if row.id in done:
            continue
        done.add(row.id)
        held = stored.get(row.id)
        if held is None:
            operations.append(AddLink(row.id, link))
        elif _upgradable(held, link):
            operations.append(UpgradeLink(row.id, link))
    return operations


def same_plain_name(first: object, second: object) -> bool:
    """The one comparison a dismissal by name uses: the names as written, case and spacing
    ignored. Not the key: the key drops a leading article and a trailing kind word, and a
    dismissal of "The Condor Trilogy" must not reach "Condor" (the review of PR #329)."""
    if not isinstance(first, str) or not isinstance(second, str):
        return False
    return " ".join(first.casefold().split()) == " ".join(second.casefold().split())


def ruled_out_row(rows: Iterable[SeriesRow], link: SeriesLink, work_author_keys: frozenset[str]) -> SeriesRow | None:
    """The row the owner ruled is not a series that holds this link back, or None. Exactly:

    1. A link that carries a Hardcover id belongs to the row holding that id (R1, merged ids
       included): held back when that row is dismissed, never when a live row holds it.
    2. A dismissed row that has a Hardcover id (its own or merged) holds back links by those
       ids only, never by name.
    3. A dismissed row with NO Hardcover id holds back a link whose name is its name
       (`same_plain_name`), for any author, unless the link would be written to a live row of
       the work's author that answers to the link's key: for a label link any such row (R2);
       for a Hardcover link only one with no Hardcover id, which it adopts (R4). A live row
       that has a Hardcover id of its own is not where a link of another id goes (it would
       make a new row), so it lets nothing through: otherwise storing Hardcover's "The Foo"
       would let its "Foo" past a dismissed "Foo" on the next run. Its links are gone, so the
       dismissed row holds no author's book and R2 alone could never match it again.

    Callers pass the rows as loaded, not rows planned in the same call (`plan_writes`).
    """
    rows = tuple(rows)
    if link.hardcover_series_id is not None:
        holder = next((row for row in rows if row.holds(link.hardcover_series_id)), None)
        if holder is not None:
            return holder if holder.not_a_series else None
    by_name = sorted(
        (
            row
            for row in rows
            if row.not_a_series
            and row.hardcover_series_id is None
            and not row.alias_hardcover_ids
            and same_plain_name(row.name, link.name)
        ),
        key=lambda row: str(row.id),
    )
    if not by_name:
        return None
    taken_by = [
        row
        for row in _by_name(rows, link.key, work_author_keys)
        if not row.not_a_series and (link.hardcover_series_id is None or row.hardcover_series_id is None)
    ]
    if taken_by:
        return None
    return by_name[0]


def stood_in_by_operator(rows: Iterable[SeriesRow], stored: Iterable[StoredLink], link: SeriesLink) -> SeriesRow | None:
    """The row of the work's OPERATOR link that stands in for this id-less (label) link of the
    same series, or None. The same series: the row answers to the link's key, or the two keys
    differ only by a trailing kind word (`names.without_kind_word`). A `link` ruling is the
    owner's word on that book's series; its label must not make a second row beside it. Read
    from the stored links, so a run without the corrections file behaves the same."""
    if link.hardcover_series_id is not None or not link.key:
        return None
    by_id = {row.id: row for row in rows}
    wanted = names.without_kind_word(link.key)
    for held in sorted(stored, key=lambda held: str(held.series_id)):
        row = by_id.get(held.series_id)
        if held.source != OPERATOR or row is None:
            continue
        if row.answers_to(link.key) or any(
            names.without_kind_word(key) == wanted for key in (row.match_key, *row.alias_keys)
        ):
            return row
    return None


def row_of(rows: Sequence[SeriesRow], link: SeriesLink, work_author_keys: frozenset[str]) -> SeriesRow | None:
    """The row a link belongs to among `rows` AS THEY ARE: by Hardcover id (R1), else by key
    inside the author's books (R2), best first. No adoption and no creation: asked of the rows
    left by `plan_writes`' operations it names the row each link was written to (or already
    had), which the backfill's report prints beside every link."""
    if link.hardcover_series_id is not None:
        return next((row for row in rows if row.holds(link.hardcover_series_id)), None)
    return next(iter(_by_name(rows, link.key, work_author_keys)), None)


# --- the statements -----------------------------------------------------------------------------


def candidate_series_statement(*, hardcover_ids: Sequence[int], keys: Sequence[str], series_ids: Sequence[UUID] = ()):
    """The series rows a set of links could belong to: by Hardcover id (its own, or one a merge
    folded in), by key, or by alias; and the rows named in `series_ids` (the rows of the
    work's operator links, which `stood_in_by_operator` needs even when their key differs from
    the label's by a kind word the key keeps, such as "Duet")."""
    found_by = [
        SERIES.c.hardcover_series_id.in_(list(hardcover_ids)),
        SERIES.c.alias_hardcover_ids.overlap(list(hardcover_ids)),
        SERIES.c.match_key.in_(list(keys)),
        SERIES.c.alias_keys.overlap(list(keys)),
    ]
    if series_ids:
        found_by.append(SERIES.c.id.in_(list(series_ids)))
    return select(
        SERIES.c.id,
        SERIES.c.name,
        SERIES.c.match_key,
        SERIES.c.alias_keys,
        SERIES.c.hardcover_series_id,
        SERIES.c.alias_hardcover_ids,
        SERIES.c.owner_named_at,
        SERIES.c.not_a_series_at,
        SERIES.c.created_at,
    ).where(or_(*found_by))


def series_authors_statement(series_ids: Sequence[UUID]):
    """(series id, author name) for every Author credit of every work linked to the series."""
    return (
        select(WORK_SERIES.c.series_id, Author.name)
        .select_from(WORK_SERIES)
        .join(WorkContributor, WorkContributor.work_id == WORK_SERIES.c.work_id)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WORK_SERIES.c.series_id.in_(list(series_ids)), WorkContributor.role == AUTHOR_ROLE)
    )


def work_authors_statement(work_id: UUID):
    """The names of the work's Author-credited authors."""
    return (
        select(Author.name)
        .select_from(WorkContributor)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WorkContributor.work_id == work_id, WorkContributor.role == AUTHOR_ROLE)
    )


def work_links_statement(work_ids: Sequence[UUID]):
    """Every link of the works, with explicit columns, in a stable order."""
    return (
        select(
            WORK_SERIES.c.work_id,
            WORK_SERIES.c.series_id,
            WORK_SERIES.c.position,
            WORK_SERIES.c.position_end,
            WORK_SERIES.c.is_compilation,
            WORK_SERIES.c.source,
            WORK_SERIES.c.agreed_with,
        )
        .where(WORK_SERIES.c.work_id.in_(list(work_ids)))
        .order_by(WORK_SERIES.c.work_id, WORK_SERIES.c.series_id)
    )


def create_series_statement(operation: CreateSeries):
    return (
        pg_insert(SERIES)
        .values(
            id=operation.series_id,
            name=operation.name,
            match_key=operation.match_key,
            alias_keys=[],
            hardcover_series_id=operation.hardcover_series_id,
            main_books_count=operation.main_books_count,
        )
        .on_conflict_do_nothing(index_elements=[SERIES.c.hardcover_series_id])
        .returning(SERIES.c.id)
    )


def adopt_series_statement(operation: AdoptSeries):
    return (
        update(SERIES)
        .where(SERIES.c.id == operation.series_id, SERIES.c.hardcover_series_id.is_(None))
        .values(
            name=operation.name,
            match_key=operation.match_key,
            alias_keys=list(operation.alias_keys),
            hardcover_series_id=operation.hardcover_series_id,
            main_books_count=operation.main_books_count,
        )
    )


def add_link_statement(work_id: UUID, series_id: UUID, link: SeriesLink):
    return (
        pg_insert(WORK_SERIES)
        .values(
            work_id=work_id,
            series_id=series_id,
            position=link.position,
            position_end=link.position_end,
            position_text=link.position_text,
            is_compilation=link.is_compilation,
            source=link.source,
            agreed_with=link.agreed_with,
        )
        .on_conflict_do_nothing(index_elements=[WORK_SERIES.c.work_id, WORK_SERIES.c.series_id])
    )


def upgrade_link_statement(work_id: UUID, series_id: UUID, link: SeriesLink):
    return (
        update(WORK_SERIES)
        .where(
            WORK_SERIES.c.work_id == work_id,
            WORK_SERIES.c.series_id == series_id,
            WORK_SERIES.c.source == TITLE_LABEL,
            WORK_SERIES.c.agreed_with.is_(None),
        )
        .values(
            position=link.position,
            position_end=link.position_end,
            position_text=link.position_text,
            is_compilation=link.is_compilation,
            source=link.source,
        )
    )


def correct_link_statement(work_id: UUID, series_id: UUID, link: SeriesLink):
    """One link rewritten as the operator's: its whole place, and `source` 'operator' with no
    `agreed_with`, whatever it was. From then on no scout and no merge changes it for a weaker
    one (`link_rank`).

    Raises:
        ValueError: `link` is not an operator's. Only a reviewed correction may overwrite a
            stored place (etl/series_backfill.py).
    """
    if link.source != OPERATOR or link.agreed_with is not None:
        raise ValueError("only an operator's link may overwrite a stored one")
    return (
        update(WORK_SERIES)
        .where(WORK_SERIES.c.work_id == work_id, WORK_SERIES.c.series_id == series_id)
        .values(
            position=link.position,
            position_end=link.position_end,
            position_text=link.position_text,
            is_compilation=link.is_compilation,
            source=link.source,
            agreed_with=None,
        )
    )


def create_series_bulk_statement(operations: Sequence[CreateSeries]):
    """Many new series rows in one statement; RETURNING says which went in."""
    return (
        pg_insert(SERIES)
        .values(
            [
                {
                    "id": operation.series_id,
                    "name": operation.name,
                    "match_key": operation.match_key,
                    "alias_keys": [],
                    "hardcover_series_id": operation.hardcover_series_id,
                    "main_books_count": operation.main_books_count,
                }
                for operation in operations
            ]
        )
        .on_conflict_do_nothing(index_elements=[SERIES.c.hardcover_series_id])
        .returning(SERIES.c.id)
    )


def add_links_bulk_statement(links: Sequence[tuple[UUID, UUID, SeriesLink]]):
    """Many links, (work id, series id, link) each, in one statement; RETURNING says which
    went in (a link the work already has to that series is left as it is)."""
    return (
        pg_insert(WORK_SERIES)
        .values(
            [
                {
                    "work_id": work_id,
                    "series_id": series_id,
                    "position": link.position,
                    "position_end": link.position_end,
                    "position_text": link.position_text,
                    "is_compilation": link.is_compilation,
                    "source": link.source,
                    "agreed_with": link.agreed_with,
                }
                for work_id, series_id, link in links
            ]
        )
        .on_conflict_do_nothing(index_elements=[WORK_SERIES.c.work_id, WORK_SERIES.c.series_id])
        .returning(WORK_SERIES.c.work_id, WORK_SERIES.c.series_id)
    )


def move_link_statement(*, series_id: UUID, from_work: UUID, to_work: UUID):
    return (
        update(WORK_SERIES)
        .where(WORK_SERIES.c.work_id == from_work, WORK_SERIES.c.series_id == series_id)
        .values(work_id=to_work)
    )


def delete_link_statement(*, work_id: UUID, series_id: UUID):
    return delete(WORK_SERIES).where(WORK_SERIES.c.work_id == work_id, WORK_SERIES.c.series_id == series_id)


# The statements of the owner's rulings (ADR-110), executed one row each by the links
# backfill's reviewed apply under its lock of both tables. Each WHERE holds the row as the
# plan saw it, so a row that changed since is not touched (and the apply refuses on the count).


def create_ruled_series_statement(series_id: UUID, name: str, match_key: str, hardcover_series_id: int | None):
    """A series row a ruling creates, under the owner's name. No ON CONFLICT: under the apply's
    lock a row holding the Hardcover id can only be one the plan saw, so a conflict is drift
    and the database's refusal rolls the whole apply back."""
    return insert(SERIES).values(
        id=series_id,
        name=name,
        match_key=match_key,
        alias_keys=[],
        hardcover_series_id=hardcover_series_id,
        owner_named_at=func.now(),
    )


def rename_series_statement(
    series_id: UUID, *, was: tuple[str, str], name: str, match_key: str, alias_keys: Sequence[str]
):
    """The owner's name for a row: name, key and aliases (the old key among them), marked as
    the owner's. `was` is the (name, key) the plan saw."""
    return (
        update(SERIES)
        .where(SERIES.c.id == series_id, SERIES.c.name == was[0], SERIES.c.match_key == was[1])
        .values(name=name, match_key=match_key, alias_keys=list(alias_keys), owner_named_at=func.now())
    )


def repoint_link_statement(*, work_id: UUID, from_series: UUID, to_series: UUID):
    """One link moved from a series row that is merged away to the row that stays."""
    return (
        update(WORK_SERIES)
        .where(WORK_SERIES.c.work_id == work_id, WORK_SERIES.c.series_id == from_series)
        .values(series_id=to_series)
    )


def delete_series_statement(series_id: UUID):
    """A merged-away row. Its links must be gone first: the foreign key refuses otherwise."""
    return delete(SERIES).where(SERIES.c.id == series_id)


def absorb_series_statement(
    series_id: UUID,
    *,
    was_hardcover_series_id: int | None,
    hardcover_series_id: int | None,
    alias_keys: Sequence[str],
    alias_hardcover_ids: Sequence[int],
    merged_series_ids: Sequence[UUID] = (),
):
    """The surviving row of a merge takes the merged row's names and Hardcover ids as aliases
    (and its Hardcover id as its own when it had none). Name and order decision stay its own."""
    held = (
        SERIES.c.hardcover_series_id.is_(None)
        if was_hardcover_series_id is None
        else SERIES.c.hardcover_series_id == was_hardcover_series_id
    )
    return (
        update(SERIES)
        .where(SERIES.c.id == series_id, held)
        .values(
            alias_keys=list(alias_keys),
            hardcover_series_id=hardcover_series_id,
            alias_hardcover_ids=list(alias_hardcover_ids),
            merged_series_ids=list(merged_series_ids),
        )
    )


def not_a_series_statement(series_id: UUID):
    return (
        update(SERIES)
        .where(SERIES.c.id == series_id, SERIES.c.not_a_series_at.is_(None))
        .values(not_a_series_at=func.now())
    )


def restore_series_statement(series_id: UUID):
    """The undo of `not_a_series_statement`."""
    return (
        update(SERIES)
        .where(SERIES.c.id == series_id, SERIES.c.not_a_series_at.is_not(None))
        .values(not_a_series_at=None)
    )


# --- reading and writing ------------------------------------------------------------------------


def tables_exist(session: Session) -> bool:
    """Whether both series tables exist in the database this session talks to (they do not
    before migration e1f2a3b4c5d6). Asked of the session's own connection, so the answer
    belongs to the transaction the write runs in."""
    inspector = sa_inspect(session.connection())
    return inspector.has_table(SERIES.name) and inspector.has_table(WORK_SERIES.name)


def dismissed_rows_statement(series_ids: Sequence[UUID]):
    return select(SERIES.c.id).where(SERIES.c.id.in_(list(series_ids)), SERIES.c.not_a_series_at.is_not(None))


def dismissed_rows(session: Session, series_ids: Sequence[UUID]) -> set[UUID]:
    """READ. Which of these rows are ruled not a series, as committed now."""
    return set(session.execute(dismissed_rows_statement(series_ids)).scalars())


def ruling_columns_exist(session: Session) -> bool:
    """Whether `series` has the columns the owner's rulings write (migration f2a3b4c5d6e7).
    Asked only once `tables_exist` said yes."""
    columns = {column["name"] for column in sa_inspect(session.connection()).get_columns(SERIES.name)}
    return set(RULING_COLUMNS) <= columns


def links_can_be_read(session: Session) -> bool:
    """Whether the series tables are there with the owner's rulings on them, as every reader of a book's links needs
    them (`display.links_select`). An eval template and an operator tool can meet a database from before either.

    Asked of the database once a session (six statements): a lookup asks it twice and a new book's title once more,
    and a migration does not run beside a session."""
    info = getattr(session, "info", None)
    if isinstance(info, dict) and _LINKS_READABLE in info:
        return info[_LINKS_READABLE]
    readable = tables_exist(session) and ruling_columns_exist(session)
    if isinstance(info, dict):
        info[_LINKS_READABLE] = readable
    return readable


_LINKS_READABLE = "series_links_can_be_read"


def _author_keys(names: Iterable[str]) -> frozenset[str]:
    # Imported here: two_phase imports etl.persist, which imports this module.
    from agentic_librarian.enrichment.two_phase import _author_key

    return frozenset(_author_key(name) for name in names if isinstance(name, str) and name.strip())


def author_keys(names: Iterable[str]) -> frozenset[str]:
    """Author names as `load_catalog` compares them (the catalog lookup's name fold): what a
    caller that plans without `load_catalog` puts in `Catalog.work_author_keys` and
    `SeriesRow.author_keys`."""
    return _author_keys(names)


def load_catalog(session: Session, work_id: UUID, links: Sequence[SeriesLink]) -> Catalog:
    """READ ONLY. What `plan_writes` needs to know to store `links` for `work_id`."""
    hardcover_ids = sorted({link.hardcover_series_id for link in links if link.hardcover_series_id is not None})
    keys = sorted({link.key for link in links if link.key})
    stored = session.execute(work_links_statement([work_id])).all()
    operator_rows = sorted({row.series_id for row in stored if row.source == OPERATOR}, key=str)
    found = session.execute(
        candidate_series_statement(hardcover_ids=hardcover_ids, keys=keys, series_ids=operator_rows)
    ).all()
    authors: dict[UUID, set[str]] = {row.id: set() for row in found}
    if found:
        for series_id, name in session.execute(series_authors_statement([row.id for row in found])).all():
            authors[series_id].add(name)
    return Catalog(
        work_author_keys=_author_keys(session.execute(work_authors_statement(work_id)).scalars()),
        series=tuple(
            SeriesRow(
                id=row.id,
                name=row.name,
                match_key=row.match_key,
                alias_keys=tuple(row.alias_keys or ()),
                hardcover_series_id=row.hardcover_series_id,
                author_keys=_author_keys(authors[row.id]),
                created_at=row.created_at,
                alias_hardcover_ids=tuple(row.alias_hardcover_ids or ()),
                owner_named=row.owner_named_at is not None,
                not_a_series=row.not_a_series_at is not None,
            )
            for row in found
        ),
        links=tuple(
            StoredLink(
                row.series_id, row.position, row.position_end, row.source, row.agreed_with, bool(row.is_compilation)
            )
            for row in stored
        ),
    )


def _holder(session: Session, hardcover_series_id: int | None) -> UUID | None:
    """The id of the series row that holds a Hardcover id, or None."""
    if hardcover_series_id is None:
        return None
    return session.execute(select(SERIES.c.id).where(SERIES.c.hardcover_series_id == hardcover_series_id)).scalar()


def apply_writes(session: Session, work_id: UUID, operations: Sequence[Operation]) -> WriteResult:
    """Execute a plan. A series another transaction created or adopted first (same Hardcover
    id) is read again and used; a link another transaction stored first is kept as it is.

    Raises:
        SeriesWriteConflict: A series could neither be created or adopted nor found.
        IntegrityError: The database refused a row for a reason no rule here explains.
    """
    created = adopted = added = upgraded = lost = 0
    actual: dict[UUID, UUID] = {}
    for operation in operations:
        if isinstance(operation, CreateSeries):
            stored_id = session.execute(create_series_statement(operation)).scalar()
            if stored_id is None:
                holder = _holder(session, operation.hardcover_series_id)
                if holder is None:
                    raise SeriesWriteConflict(f"series {operation.match_key!r} was not created and no row holds its id")
                actual[operation.series_id] = holder
            else:
                created += 1
        elif isinstance(operation, AdoptSeries):
            # In a savepoint of its own: a unique violation here (another transaction stored
            # the Hardcover id under another key; see the residuals) must not cost the link.
            try:
                with session.begin_nested():
                    taken = session.execute(adopt_series_statement(operation)).rowcount == 1
            except IntegrityError:
                holder = _holder(session, operation.hardcover_series_id)
                if holder is None:
                    raise
                actual[operation.series_id] = holder
                continue
            if taken:
                adopted += 1
                continue
            # No row changed: the id-less row was adopted a moment ago.
            holder = _holder(session, operation.hardcover_series_id)
            if holder is None:
                raise SeriesWriteConflict(
                    f"series row {operation.series_id} could not take Hardcover id {operation.hardcover_series_id} "
                    "and no row holds it"
                )
            actual[operation.series_id] = holder
        elif isinstance(operation, AddLink):
            series_id = actual.get(operation.series_id, operation.series_id)
            stored = session.execute(add_link_statement(work_id, series_id, operation.link)).rowcount
            added += stored
            lost += 1 - stored
        else:
            series_id = actual.get(operation.series_id, operation.series_id)
            upgraded += session.execute(upgrade_link_statement(work_id, series_id, operation.link)).rowcount
    return WriteResult(created, adopted, added, upgraded, lost)


@contextmanager
def bounded_lock_wait(session: Session) -> Iterator[None]:
    """Run the statements inside under a short lock timeout (`SERIES_LOCK_WAIT`), for this
    transaction only, and put back the setting the transaction had.

    On an exception nothing is put back by this function: after a failed statement the
    transaction (or the caller's savepoint) is aborted and takes no statement. Rolling that
    savepoint back undoes the setting with everything else done inside it, so the caller
    MUST hold a savepoint (etl/persist.py does) or give up the transaction. Postgres only.
    """
    if session.get_bind().dialect.name != "postgresql":
        yield
        return
    previous = session.execute(_CURRENT_LOCK_TIMEOUT).scalar()
    session.execute(_SET_LOCK_TIMEOUT, {"value": SERIES_LOCK_WAIT})
    yield
    session.execute(_SET_LOCK_TIMEOUT, {"value": previous})


def apply_planned_writes(session: Session, writes: Sequence[tuple[UUID, Sequence[Operation]]]) -> WriteResult:
    """Execute the operations of a reviewed plan for MANY works in a few statements: every
    new series row, then every adoption, then every upgrade, then every link, the inserts
    `BULK_ROWS` rows at a time. For the links backfill's apply, which holds both tables
    locked while it writes: one statement a row would hold that lock for a minute or two.

    The order is safe for any plan `plan_writes` makes: a link needs its series row (new or
    adopted), an upgrade touches a link stored before the plan, and nothing needs a link.

    Unlike `apply_writes` it resolves no race: under the caller's table lock there is none,
    and the caller compares the result with what it planned and refuses on a difference.

    Returns:
        What was written; `links_lost_to_a_race` counts planned links that did not go in.
    """
    creations = [op for _work, operations in writes for op in operations if isinstance(op, CreateSeries)]
    adoptions = [op for _work, operations in writes for op in operations if isinstance(op, AdoptSeries)]
    upgrades = [(work, op) for work, operations in writes for op in operations if isinstance(op, UpgradeLink)]
    links = [
        (work, op.series_id, op.link) for work, operations in writes for op in operations if isinstance(op, AddLink)
    ]
    created = adopted = upgraded = added = 0
    for start in range(0, len(creations), BULK_ROWS):
        created += len(session.execute(create_series_bulk_statement(creations[start : start + BULK_ROWS])).all())
    for operation in adoptions:
        adopted += session.execute(adopt_series_statement(operation)).rowcount
    for work_id, operation in upgrades:
        upgraded += session.execute(upgrade_link_statement(work_id, operation.series_id, operation.link)).rowcount
    for start in range(0, len(links), BULK_ROWS):
        added += len(session.execute(add_links_bulk_statement(links[start : start + BULK_ROWS])).all())
    return WriteResult(created, adopted, added, upgraded, len(links) - added)


def write_work_links(session: Session, work_id: UUID, links: Sequence[SeriesLink]) -> WriteResult:
    """Store a work's series links (the rules in the module docstring). Does not commit.

    Args:
        session: An open session; the caller owns the transaction.
        work_id: The work, already stored (flushed) with its contributors.
        links: The links to store (`compare.plan_links(...).links`). Empty writes nothing.

    Returns:
        What was written. `skipped == TABLES_MISSING` when the database has no series tables
        yet: nothing is locked, read or written, and a warning names the migration.

    Raises:
        OperationalError: A write waited longer than `SERIES_LOCK_WAIT` for a lock on the
            tables (SQLSTATE 55P03; the links backfill's apply holds them). Nothing of this
            call's writes stands once the caller's savepoint is rolled back.
    """
    links = [link for link in links if link.key]
    if not links:
        return WriteResult()
    if not tables_exist(session):
        logger.warning(
            "series links not stored for work %s: the series tables do not exist (migration %s is not applied)",
            work_id,
            MIGRATION,
        )
        return WriteResult(skipped=TABLES_MISSING)
    if not ruling_columns_exist(session):
        # Without them a merged Hardcover id or a "not a series" ruling cannot be seen, and a
        # write could undo it.
        logger.warning(
            "series links not stored for work %s: the series rulings columns do not exist (migration %s is not "
            "applied)",
            work_id,
            RULINGS_MIGRATION,
        )
        return WriteResult(skipped=COLUMNS_MISSING)
    for key in sorted({link.key for link in links}):
        advisory_xact_lock(session, SERIES_LOCK_NAMESPACE, key)
    planned = plan_writes(load_catalog(session, work_id, links), links)
    if not planned:
        # Nothing to write: no reason to wait behind a backfill apply's table lock.
        return WriteResult()
    # Only the writes: the reads above take no lock a writer of the tables conflicts with,
    # and the key locks are how two creators of one series wait for each other (R8).
    with bounded_lock_wait(session):
        if session.get_bind().dialect.name == "postgresql":
            # Waits (bounded) for a links backfill apply that holds the tables; once it is
            # held, an apply that dismissed a row while this waited has committed.
            session.execute(LOCK_FOR_WRITES)
        created = {op.series_id for op in planned if isinstance(op, CreateSeries)}
        targets = {op.series_id for op in planned if not isinstance(op, CreateSeries)} - created
        dismissed = dismissed_rows(session, sorted(targets, key=str)) if targets else set()
        if dismissed:
            logger.warning(
                "series links not stored for work %s to series %s: ruled not a series while it was written",
                work_id,
                ", ".join(sorted(str(series_id) for series_id in dismissed)),
            )
            planned = [op for op in planned if getattr(op, "series_id", None) not in dismissed]
        return apply_writes(session, work_id, planned)


# --- for the works-merge tool ---------------------------------------------------------------------


@dataclass(frozen=True)
class LinkPlace:
    """A stored link as the works merge reads it. Two links are EQUAL when they put their work
    at the same place (position, end, compilation): what two works must share to be the same
    volume. `source` and `agreed_with` say where the link came from; they are not part of the
    comparison, and they decide which of two links is kept (`link_rank`)."""

    position: Decimal | None
    position_end: Decimal | None
    is_compilation: bool
    source: str | None = field(default=None, compare=False)
    agreed_with: str | None = field(default=None, compare=False)

    @property
    def rank(self) -> int:
        return link_rank(self.source, self.agreed_with)

    def provenance(self) -> str:
        """Where the link came from, for a report: "hardcover", "title_label, agreed with
        open_library"."""
        source = self.source or "unknown source"
        return f"{source}, agreed with {self.agreed_with}" if self.agreed_with else source

    def signature(self) -> str:
        """The link exactly, for a plan token: position, end, single or compilation, source,
        who agreed ("2|-|single|hardcover|-"). Any change to the link changes it."""

        def number(value: Decimal | None) -> str:
            return "-" if value is None else f"{value.normalize():f}"

        kind = "compilation" if self.is_compilation else "single"
        return "|".join(
            (number(self.position), number(self.position_end), kind, self.source or "-", self.agreed_with or "-")
        )

    @property
    def placed(self) -> bool:
        return self.position is not None

    def contradicts(self, other: LinkPlace) -> bool:
        """Whether two links to one series say their works are two different volumes: both
        have a position and the places differ, or one is a compilation and the other a
        single volume ("no position" is not agreement about the kind of volume)."""
        if self.is_compilation != other.is_compilation:
            return True
        return self.placed and other.placed and self != other

    def differs_from(self, other: LinkPlace) -> str:
        """How two links that `contradicts` each other differ, for a report line: positions
        are named as the difference only when they are it."""
        if self.is_compilation != other.is_compilation:
            return "a compilation beside a single volume in"
        return "at different positions of"

    def describe(self) -> str:
        if self.position is None:
            return "no position (a compilation)" if self.is_compilation else "no position"
        text = f"#{self.position.normalize():f}"
        if self.position_end is not None:
            text += f"-{self.position_end.normalize():f}"
        return text + (" (a compilation)" if self.is_compilation and self.position_end is None else "")


def links_of_works(session: Session, work_ids: Sequence[UUID]) -> dict[UUID, dict[UUID, LinkPlace]]:
    """READ ONLY. Each work's links as {series id: place}; a work with none has an empty dict."""
    out: dict[UUID, dict[UUID, LinkPlace]] = {work_id: {} for work_id in work_ids}
    if not work_ids:
        return out
    for row in session.execute(work_links_statement(work_ids)).all():
        out[row.work_id][row.series_id] = LinkPlace(
            row.position, row.position_end, bool(row.is_compilation), row.source, row.agreed_with
        )
    return out


def all_links(session: Session) -> dict[UUID, dict[UUID, LinkPlace]]:
    """READ ONLY. Every link in the catalog as {work id: {series id: place}}."""
    out: dict[UUID, dict[UUID, LinkPlace]] = {}
    statement = select(
        WORK_SERIES.c.work_id,
        WORK_SERIES.c.series_id,
        WORK_SERIES.c.position,
        WORK_SERIES.c.position_end,
        WORK_SERIES.c.is_compilation,
        WORK_SERIES.c.source,
        WORK_SERIES.c.agreed_with,
    ).order_by(WORK_SERIES.c.work_id, WORK_SERIES.c.series_id)
    for row in session.execute(statement).all():
        out.setdefault(row.work_id, {})[row.series_id] = LinkPlace(
            row.position, row.position_end, bool(row.is_compilation), row.source, row.agreed_with
        )
    return out


def series_names(session: Session, series_ids: Iterable[UUID]) -> dict[UUID, str]:
    """READ ONLY. The display name of each series, for a report."""
    ids = sorted(set(series_ids), key=str)
    if not ids:
        return {}
    return dict(session.execute(select(SERIES.c.id, SERIES.c.name).where(SERIES.c.id.in_(ids))).all())


def move_link(session: Session, *, series_id: UUID, from_work: UUID, to_work: UUID) -> int:
    """Re-point one link from a work that is about to be deleted to the work that stays.

    Returns:
        1, or 0 when the link is gone.
    """
    return session.execute(move_link_statement(series_id=series_id, from_work=from_work, to_work=to_work)).rowcount


def delete_link(session: Session, *, work_id: UUID, series_id: UUID) -> int:
    """Delete one link.

    Returns:
        1, or 0 when the link is gone.
    """
    return session.execute(delete_link_statement(work_id=work_id, series_id=series_id)).rowcount


# --- for the links backfill tool (etl/series_backfill.py) -----------------------------------------


def add_link(session: Session, work_id: UUID, series_id: UUID, link: SeriesLink) -> int:
    """Store one link to an existing series row.

    Returns:
        1, or 0 when the work already has a link to that series (it is left as it is).
    """
    return session.execute(add_link_statement(work_id, series_id, link)).rowcount


def correct_link(session: Session, work_id: UUID, series_id: UUID, link: SeriesLink) -> int:
    """Rewrite one stored link as the operator's (`correct_link_statement`).

    Returns:
        1, or 0 when the link is gone.
    """
    return session.execute(correct_link_statement(work_id, series_id, link)).rowcount


# Each returns the number of rows it changed: 1, or 0 when the row is not as the plan saw it.


def create_ruled_series(
    session: Session, series_id: UUID, name: str, match_key: str, hardcover_series_id: int | None
) -> int:
    return session.execute(create_ruled_series_statement(series_id, name, match_key, hardcover_series_id)).rowcount


def rename_series(
    session: Session, series_id: UUID, *, was: tuple[str, str], name: str, match_key: str, alias_keys: Sequence[str]
) -> int:
    statement = rename_series_statement(series_id, was=was, name=name, match_key=match_key, alias_keys=alias_keys)
    return session.execute(statement).rowcount


def repoint_link(session: Session, *, work_id: UUID, from_series: UUID, to_series: UUID) -> int:
    return session.execute(
        repoint_link_statement(work_id=work_id, from_series=from_series, to_series=to_series)
    ).rowcount


def delete_series(session: Session, series_id: UUID) -> int:
    return session.execute(delete_series_statement(series_id)).rowcount


def absorb_series(
    session: Session,
    series_id: UUID,
    *,
    was_hardcover_series_id: int | None,
    hardcover_series_id: int | None,
    alias_keys: Sequence[str],
    alias_hardcover_ids: Sequence[int],
    merged_series_ids: Sequence[UUID] = (),
) -> int:
    statement = absorb_series_statement(
        series_id,
        was_hardcover_series_id=was_hardcover_series_id,
        hardcover_series_id=hardcover_series_id,
        alias_keys=alias_keys,
        alias_hardcover_ids=alias_hardcover_ids,
        merged_series_ids=merged_series_ids,
    )
    return session.execute(statement).rowcount


def mark_not_a_series(session: Session, series_id: UUID) -> int:
    return session.execute(not_a_series_statement(series_id)).rowcount


def restore_series(session: Session, series_id: UUID) -> int:
    return session.execute(restore_series_statement(series_id)).rowcount
