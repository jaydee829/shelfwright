"""Blank every ISBN that sits on more than one work (GH #145, ADR-074).

Before the writer guard in `scouts.metadata_scout` (`isbn_source_agrees`), a scout could hand
back a different book than the one asked for and that book's ISBN was stored on the work asked
for. An ISBN identifies one book, so an ISBN on N distinct works is wrong on at least N - 1 of
them. Nothing stored says which one, if any, is the true owner (the source record's title was
never kept), so the repair blanks all of them.

Selection, the only rows a run can write:

    isbn_13 IS NOT NULL
    AND isbn_13 IN (SELECT isbn_13 FROM editions WHERE isbn_13 IS NOT NULL
                    GROUP BY isbn_13 HAVING count(DISTINCT work_id) > 1)

The distinguisher is structural: the same stored string on editions of different works. An
ISBN shared only by editions of ONE work (its ebook and its audiobook) is not selected.
Comparison is exact string equality; no ISBN is normalised or validated.

Workflow: a dry run writes a JSON report that lists every selected edition under its ISBN, with
its work's title for the reviewer. The operator reads it. `--apply` takes that same file and
sets `isbn_13 = NULL` on exactly its editions in one transaction. It refuses, and changes
nothing, when the selection it computes at that moment is not exactly the reported one: a
reported edition that is gone, already blank, holds another ISBN, moved to another work or is
no longer shared, or an edition that is shared now and is not in the report. A report edited
by hand (a row removed to keep one owner) is refused the same way.

Invariant: every statement names its columns. `editions` and `works` are reached through
`table()` constructs that list only the columns used here; nothing loads an ORM model or
selects `*`, so the tool does not depend on which migrations the database has had (CLAUDE.md
rule 11) and its one UPDATE can only write `isbn_13`.

The apply takes `SHARE ROW EXCLUSIVE` on `editions` before it reads, so no edition can be
inserted, updated or deleted between the comparison and the commit; other writers wait (the
lock is held for milliseconds) and the apply gives up after `lock_timeout` rather than queue
behind a stuck session. What the gate does not cover: `works.title` is shown for the reviewer
and is not compared, and a merge of two works between the dry run and the apply is caught only
through its effect on `editions.work_id`.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import String, column, func, null, select, table, text, update
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.sql import ColumnElement, Select, Update

from agentic_librarian.db.session import DatabaseManager

TOOL_NAME = "isbn-repair-145"
FORMAT_VERSION = 1

# Only the columns this tool reads or writes — see the module invariant.
EDITIONS = table(
    "editions",
    column("id", PG_UUID(as_uuid=True)),
    column("work_id", PG_UUID(as_uuid=True)),
    column("isbn_13", String),
    column("format", String),
)
WORKS = table("works", column("id", PG_UUID(as_uuid=True)), column("title", String))

SELECTION_SQL = (
    "isbn_13 IS NOT NULL AND isbn_13 IN (SELECT isbn_13 FROM editions WHERE isbn_13 IS NOT NULL "
    "GROUP BY isbn_13 HAVING count(DISTINCT work_id) > 1)"
)

# One snapshot for the selection and the context counts, in a transaction Postgres itself
# refuses to write in.
READ_ONLY_SNAPSHOT = text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
TRANSACTION_READ_ONLY = text("SHOW transaction_read_only")
# A lock held by a stuck session should fail the apply, not hang it.
LOCK_TIMEOUT = text("SET LOCAL lock_timeout = '10s'")
# Blocks every writer of editions (and nothing that only reads) until the apply commits.
LOCK_EDITIONS = text("LOCK TABLE editions IN SHARE ROW EXCLUSIVE MODE")


class RepairRefusedError(Exception):
    """The tool stopped without changing anything; the message says why."""


class ReportError(RepairRefusedError):
    """The report file is not a report this tool wrote, or does not agree with itself."""


class DriftError(RepairRefusedError):
    """The database no longer matches the reviewed report."""

    def __init__(self, drift: Drift):
        self.drift = drift
        super().__init__(
            "the database has drifted from the report; nothing was changed.\n"
            f"{describe_drift(drift)}\n"
            "Run a new dry run and review that report before applying."
        )


@dataclass(frozen=True)
class ReportRow:
    """One selected edition as the dry run saw it."""

    edition_id: str
    work_id: str
    work_title: str | None
    format: str | None
    isbn_13: str


@dataclass(frozen=True)
class Report:
    """The reviewed artifact: everything `--apply` is allowed to touch."""

    generated_at: str
    database: str
    editions_with_isbn: int
    rows: tuple[ReportRow, ...]


@dataclass(frozen=True)
class CurrentRow:
    """What a reported edition holds at apply time."""

    work_id: UUID
    isbn_13: str | None


@dataclass(frozen=True)
class Drift:
    """Edition ids by the way they differ from the report. Empty (falsy) means no drift."""

    missing: tuple[str, ...] = ()
    already_null: tuple[str, ...] = ()
    isbn_changed: tuple[str, ...] = ()
    work_changed: tuple[str, ...] = ()
    no_longer_shared: tuple[str, ...] = ()
    unreported: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return any(getattr(self, f.name) for f in fields(self))


_DRIFT_LABELS = {
    "missing": "in the report but no longer in the database",
    "already_null": "in the report but the ISBN is already NULL",
    "isbn_changed": "in the report but now holding a different ISBN",
    "work_changed": "in the report but now belonging to a different work",
    "no_longer_shared": "in the report but the ISBN is no longer on more than one work",
    "unreported": "sharing an ISBN across works now but not in the report",
}


# --- SQL ------------------------------------------------------------------------------------


def _shared_isbns() -> Select:
    return (
        select(EDITIONS.c.isbn_13)
        .where(EDITIONS.c.isbn_13.is_not(None))
        .group_by(EDITIONS.c.isbn_13)
        .having(func.count(EDITIONS.c.work_id.distinct()) > 1)
    )


def _shared() -> tuple[ColumnElement[bool], ...]:
    return (EDITIONS.c.isbn_13.is_not(None), EDITIONS.c.isbn_13.in_(_shared_isbns()))


def selection_statement() -> Select:
    """Every edition whose ISBN is on more than one work, with the work title for the reviewer."""
    return (
        select(
            EDITIONS.c.id,
            EDITIONS.c.work_id,
            WORKS.c.title.label("work_title"),
            EDITIONS.c.format,
            EDITIONS.c.isbn_13,
        )
        .select_from(EDITIONS.outerjoin(WORKS, WORKS.c.id == EDITIONS.c.work_id))
        .where(*_shared())
        .order_by(EDITIONS.c.isbn_13, WORKS.c.title, EDITIONS.c.work_id, EDITIONS.c.id)
    )


def selected_ids_statement() -> Select:
    """Ids matching the selection right now."""
    return select(EDITIONS.c.id).where(*_shared())


def editions_with_isbn_statement() -> Select:
    """How many editions hold any ISBN — context for the reviewer, never written."""
    return select(func.count()).select_from(EDITIONS).where(EDITIONS.c.isbn_13.is_not(None))


def current_state_statement(edition_ids: Sequence[UUID]) -> Select:
    """Work and ISBN of the reported editions."""
    return select(EDITIONS.c.id, EDITIONS.c.work_id, EDITIONS.c.isbn_13).where(EDITIONS.c.id.in_(edition_ids))


def null_isbn_statement(edition_ids: Sequence[UUID]) -> Update:
    """The one write: NULL the ISBN of the given editions, if they still match the selection."""
    return update(EDITIONS).where(EDITIONS.c.id.in_(edition_ids), *_shared()).values(isbn_13=null())


# --- pure helpers ---------------------------------------------------------------------------


def _groups(rows: Iterable[ReportRow]) -> dict[str, list[ReportRow]]:
    grouped: dict[str, list[ReportRow]] = defaultdict(list)
    for row in rows:
        grouped[row.isbn_13].append(row)
    return dict(grouped)


def _summary(report: Report) -> dict:
    grouped = _groups(report.rows)
    works_per_isbn = Counter(len({row.work_id for row in members}) for members in grouped.values())
    return {
        "editions_selected": len(report.rows),
        "shared_isbns": len(grouped),
        "works_involved": len({row.work_id for row in report.rows}),
        # {"2": 19, "3": 2}: 19 ISBNs sit on two works each, 2 on three.
        "isbns_by_number_of_works": {str(size): count for size, count in sorted(works_per_isbn.items())},
        "editions_with_isbn": report.editions_with_isbn,
        "editions_with_isbn_untouched": report.editions_with_isbn - len(report.rows),
    }


def serialize_report(report: Report) -> str:
    """Render the report as the JSON file an operator reviews and `--apply` reads back."""
    payload = {
        "tool": TOOL_NAME,
        "format_version": FORMAT_VERSION,
        "generated_at": report.generated_at,
        "database": report.database,
        "selection": SELECTION_SQL,
        "action": "set editions.isbn_13 = NULL on every edition listed",
        "summary": _summary(report),
        "groups": [
            {
                "isbn_13": isbn,
                "works": len({row.work_id for row in members}),
                "editions": [
                    {
                        "edition_id": row.edition_id,
                        "work_id": row.work_id,
                        "work_title": row.work_title,
                        "format": row.format,
                    }
                    for row in members
                ],
            }
            for isbn, members in _groups(report.rows).items()
        ],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _canonical_uuid(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise ReportError(f"{what} is not a string")
    try:
        canonical = str(UUID(value))
    except ValueError as error:
        raise ReportError(f"{what} is not a UUID: {value!r}") from error
    if canonical != value:
        raise ReportError(f"{what} is not a canonical UUID: {value!r}")
    return value


def _parse_group(index: int, raw: object) -> list[ReportRow]:
    if not isinstance(raw, dict):
        raise ReportError(f"group {index} is not an object")
    isbn = raw.get("isbn_13")
    if not isinstance(isbn, str) or not isbn:
        raise ReportError(f"group {index} has no valid 'isbn_13'")
    editions = raw.get("editions")
    if not isinstance(editions, list) or not editions:
        raise ReportError(f"group {index} ({isbn}) lists no editions")
    rows = []
    for position, edition in enumerate(editions):
        where = f"group {index} ({isbn}) edition {position}"
        if not isinstance(edition, dict):
            raise ReportError(f"{where} is not an object")
        for name in ("work_title", "format"):
            if name not in edition or not isinstance(edition[name], str | type(None)):
                raise ReportError(f"{where} has no valid '{name}'")
        rows.append(
            ReportRow(
                edition_id=_canonical_uuid(edition.get("edition_id"), f"{where} edition_id"),
                work_id=_canonical_uuid(edition.get("work_id"), f"{where} work_id"),
                work_title=edition["work_title"],
                format=edition["format"],
                isbn_13=isbn,
            )
        )
    works = len({row.work_id for row in rows})
    if works < 2:
        raise ReportError(f"group {index} ({isbn}) lists editions of only one work; that ISBN is not shared")
    if raw.get("works") != works:
        raise ReportError(f"group {index} ({isbn}) says works={raw.get('works')!r} but lists {works}")
    return rows


def parse_report(report_text: str) -> Report:
    """Read back a report written by `serialize_report`.

    Args:
        report_text: The report file's contents.

    Returns:
        The report, identical to the one that was serialized.

    Raises:
        ReportError: The text is not a report from this tool, or its groups do not agree with
            its own counts.
    """
    try:
        payload = json.loads(report_text)
    except json.JSONDecodeError as error:
        raise ReportError(f"the report is not valid JSON ({error})") from error
    if not isinstance(payload, dict) or payload.get("tool") != TOOL_NAME:
        raise ReportError(f"the file is not an ISBN-repair report (expected tool {TOOL_NAME!r})")
    version = payload.get("format_version")
    if version != FORMAT_VERSION or isinstance(version, bool):
        raise ReportError(f"unsupported report format version {version!r}")
    for name, allowed in (("generated_at", str), ("database", str), ("groups", list), ("summary", dict)):
        if not isinstance(payload.get(name), allowed):
            raise ReportError(f"the report has no valid '{name}'")
    summary = payload["summary"]
    with_isbn = summary.get("editions_with_isbn")
    if not isinstance(with_isbn, int) or isinstance(with_isbn, bool):
        raise ReportError("the report summary has no valid 'editions_with_isbn'")

    rows = tuple(row for index, raw in enumerate(payload["groups"]) for row in _parse_group(index, raw))
    repeated = sorted(eid for eid, count in Counter(row.edition_id for row in rows).items() if count > 1)
    if repeated:
        raise ReportError(f"edition ids listed more than once: {', '.join(repeated)}")
    isbns = [raw["isbn_13"] for raw in payload["groups"]]
    if len(set(isbns)) != len(isbns):
        raise ReportError("an ISBN is listed in more than one group")
    if summary.get("editions_selected") != len(rows):
        raise ReportError(
            f"summary.editions_selected is {summary.get('editions_selected')!r} but the report lists {len(rows)}"
        )
    return Report(
        generated_at=payload["generated_at"],
        database=payload["database"],
        editions_with_isbn=with_isbn,
        rows=rows,
    )


def format_summary(report: Report) -> str:
    """The dry run's printed summary: counts only."""
    summary = _summary(report)
    lines = [
        "GH #145 ISBN repair - dry run (nothing was changed)",
        f"Database: {report.database}",
        f"Generated at: {report.generated_at}",
        "Selection: editions whose ISBN is on more than one work",
        f"ISBNs on more than one work: {summary['shared_isbns']}",
    ]
    lines.extend(f"  on {size} works: {count} ISBN(s)" for size, count in summary["isbns_by_number_of_works"].items())
    lines.extend(
        [
            f"Works involved: {summary['works_involved']}",
            f"Editions selected (isbn_13 would become NULL): {summary['editions_selected']}",
            f"Editions with an ISBN: {summary['editions_with_isbn']}",
            f"Editions with an ISBN left untouched: {summary['editions_with_isbn_untouched']}",
        ]
    )
    return "\n".join(lines)


def classify_drift(
    report_rows: Iterable[ReportRow],
    current: Mapping[UUID, CurrentRow],
    selected_now: Iterable[UUID],
) -> Drift:
    """Compare the reviewed rows with the database.

    Args:
        report_rows: The rows of the reviewed report.
        current: Work and ISBN of each reported edition that still exists.
        selected_now: Edition ids matching the selection at apply time.

    Returns:
        Every id that differs, grouped by how. A reported edition lands in the first group
        that fits, in the order: missing, already NULL, ISBN changed, work changed, no longer
        shared.
    """
    selected = set(selected_now)
    groups: dict[str, list[str]] = {name: [] for name in _DRIFT_LABELS}
    reported: set[UUID] = set()
    for row in report_rows:
        edition_id = UUID(row.edition_id)
        reported.add(edition_id)
        now = current.get(edition_id)
        if now is None:
            groups["missing"].append(row.edition_id)
        elif now.isbn_13 is None:
            groups["already_null"].append(row.edition_id)
        elif now.isbn_13 != row.isbn_13:
            groups["isbn_changed"].append(row.edition_id)
        elif str(now.work_id) != row.work_id:
            groups["work_changed"].append(row.edition_id)
        elif edition_id not in selected:
            groups["no_longer_shared"].append(row.edition_id)
    groups["unreported"] = sorted(str(edition_id) for edition_id in selected - reported)
    return Drift(**{name: tuple(ids) for name, ids in groups.items()})


def describe_drift(drift: Drift) -> str:
    """List every drifted edition id under the reason it drifted."""
    lines: list[str] = []
    for name, label in _DRIFT_LABELS.items():
        ids = getattr(drift, name)
        if ids:
            lines.append(f"{len(ids)} edition(s) {label}:")
            lines.extend(f"  {edition_id}" for edition_id in ids)
    return "\n".join(lines)


# --- database -------------------------------------------------------------------------------


def _require_postgres(dialect_name: str) -> None:
    if dialect_name != "postgresql":
        raise RepairRefusedError(
            f"this tool only runs against PostgreSQL (LOCK TABLE, READ ONLY transactions); got {dialect_name!r}"
        )


def database_label(engine: Engine) -> str:
    """Host, port and database name — no user name or password."""
    url = engine.url
    return f"{url.host}:{url.port}/{url.database}"


def build_report(connection: Connection, *, generated_at: str, database: str) -> Report:
    """Run the selection in a read-only snapshot.

    Args:
        connection: A connection with no transaction begun yet. This function makes that one
            transaction REPEATABLE READ and READ ONLY; the caller ends it.
        generated_at: Timestamp recorded in the report.
        database: Label of the database, recorded in the report.

    Returns:
        The report of every selected edition.

    Raises:
        RepairRefusedError: The database is not PostgreSQL.
        RuntimeError: The transaction did not become read-only.
    """
    _require_postgres(connection.dialect.name)
    connection.execute(READ_ONLY_SNAPSHOT)
    if connection.execute(TRANSACTION_READ_ONLY).scalar() != "on":
        raise RuntimeError("the dry-run transaction is not READ ONLY; refusing to continue")
    rows = tuple(
        ReportRow(
            edition_id=str(row.id),
            work_id=str(row.work_id),
            work_title=row.work_title,
            format=row.format,
            isbn_13=row.isbn_13,
        )
        for row in connection.execute(selection_statement())
    )
    with_isbn = connection.execute(editions_with_isbn_statement()).scalar_one()
    return Report(generated_at=generated_at, database=database, editions_with_isbn=with_isbn, rows=rows)


def apply_report(connection: Connection, report: Report) -> list[str]:
    """NULL the ISBN of exactly the reported editions, or refuse.

    Args:
        connection: A connection whose transaction the caller commits on return and rolls
            back on any exception.
        report: The reviewed report.

    Returns:
        The edition ids that were updated.

    Raises:
        DriftError: The database differs from the report in any way. Nothing was written.
        RepairRefusedError: The database is not PostgreSQL, or the UPDATE did not touch exactly
            the reported editions.
    """
    _require_postgres(connection.dialect.name)
    edition_ids = [UUID(row.edition_id) for row in report.rows]
    connection.execute(LOCK_TIMEOUT)
    try:
        connection.execute(LOCK_EDITIONS)
    except OperationalError as error:
        raise RepairRefusedError(
            f"could not lock the editions table (another session is writing to it); nothing was changed: {error.orig}"
        ) from error
    current: dict[UUID, CurrentRow] = {}
    if edition_ids:
        for row in connection.execute(current_state_statement(edition_ids)):
            current[row.id] = CurrentRow(work_id=row.work_id, isbn_13=row.isbn_13)
    selected_now = set(connection.execute(selected_ids_statement()).scalars())

    drift = classify_drift(report.rows, current, selected_now)
    if drift:
        raise DriftError(drift)
    if not edition_ids:
        return []

    updated = connection.execute(null_isbn_statement(edition_ids)).rowcount
    if updated != len(edition_ids):
        raise RepairRefusedError(
            f"the UPDATE matched {updated} editions but the report lists {len(edition_ids)}; rolled back, "
            "nothing was changed"
        )
    return [row.edition_id for row in report.rows]


# --- CLI ------------------------------------------------------------------------------------


def _dry_run(engine: Engine, report_path: Path) -> None:
    if report_path.exists():
        raise RepairRefusedError(
            f"{report_path} already exists; choose a new --report path (reports are never overwritten)"
        )
    with engine.connect() as connection:
        report = build_report(connection, generated_at=datetime.now(UTC).isoformat(), database=database_label(engine))
        connection.rollback()

    report_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # "x": a file that appeared since the check above is still never overwritten.
        with report_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(serialize_report(report))
    except FileExistsError as error:
        raise RepairRefusedError(f"{report_path} already exists; choose a new --report path") from error

    print(format_summary(report))
    print(f"Report written to: {report_path}")
    print("Review it, then apply exactly this report with: --apply --report <that path>")


def _apply(engine: Engine, report_path: Path) -> None:
    try:
        report_text = report_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ReportError(f"cannot read the report at {report_path}: {error}") from error
    report = parse_report(report_text)

    print(f"GH #145 ISBN repair - apply ({len(report.rows)} edition(s) in the report)")
    target = database_label(engine)
    print(f"Database: {target}")
    print(f"Report: {report_path} generated at {report.generated_at} against {report.database}")
    if target != report.database:
        # Not a refusal: one database is reachable under several addresses (proxy port, host
        # alias) and two under the same one, so the address proves nothing either way. The
        # edition ids, work ids and ISBNs are what tie the report to this database.
        print(
            f"NOTE: the report was generated against {report.database}, not {target}. "
            "Every reported edition is still checked against this database."
        )
    with engine.connect() as connection:
        updated = apply_report(connection, report)
        connection.commit()

    if not updated:
        print("The report lists no editions and none share an ISBN across works now: nothing to do.")
        return
    print(f"APPLIED: set isbn_13 = NULL on {len(updated)} edition(s):")
    for edition_id in updated:
        print(f"  {edition_id}")


def main(argv: list[str] | None = None) -> int:
    """Operator entry point.

    Args:
        argv: Command-line arguments; defaults to `sys.argv[1:]`.

    Returns:
        0 when the run did what was asked, 1 when it refused (nothing was changed).
    """
    parser = argparse.ArgumentParser(
        description=(
            "GH #145: set isbn_13 = NULL on every edition whose ISBN is on more than one work. Dry run by default."
        )
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Write the report and change nothing (the default when --apply is absent).",
    )
    mode.add_argument(
        "--apply", action="store_true", help="Apply exactly the editions in --report; refuse on any drift."
    )
    parser.add_argument(
        "--report",
        required=True,
        type=Path,
        help="Dry run: path of the JSON report to create (must not exist). Apply: the reviewed report.",
    )
    args = parser.parse_args(argv)

    engine = DatabaseManager().engine
    try:
        _require_postgres(engine.dialect.name)
        if args.apply:
            _apply(engine, args.report)
        else:
            _dry_run(engine, args.report)
    except RepairRefusedError as refusal:
        print(f"REFUSED: {refusal}")
        return 1
    finally:
        engine.dispose()
    return 0
