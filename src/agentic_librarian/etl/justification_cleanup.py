"""Blank the pre-fix multi-book justifications on active picks (GH #128, ADR-069).

Before PR #181, `log_suggestion` could store the Librarian's whole multi-book chat reply as
one pick's justification. The per-book reason was never recorded, so it cannot be rebuilt;
the repair is to set those justifications to NULL (a pick with no justification shows none).

Two selection modes. Each defines the only rows that run can write.

Length mode (the default):

    status = 'Suggested' AND justification IS NOT NULL
    AND char_length(btrim(justification)) > MAX_JUSTIFICATION_CHARS

`MAX_JUSTIFICATION_CHARS` is the bound `log_suggestion` now enforces, imported rather than
repeated. The distinguisher is structural (the stored text's own length against that bound),
not a sometimes-populated label column.

Ids mode (`--ids-file`): exactly the suggestion ids in a file the operator wrote, each of
which must exist, be 'Suggested' and hold a justification. It exists because the length rule
selected nothing in production (2026-12-10): every active justification there is within the
bound, and the pre-fix damage is short group-style reasons ("Selected these three because",
one reason shared by three picks) that no rule on the row separates from good ones. A person
read the active justifications and chose the ids; the tool's job in this mode is to write
exactly that list and nothing else.

Workflow: a dry run writes a JSON report holding every selected row with its full text and a
SHA-256 of that text. The operator reads it. `--apply` takes that same file and sets
`justification = NULL` for exactly its ids in one transaction, refusing — and changing
nothing — when anything drifted since the report was written: a reported row that is gone, no
longer active, already NULL or holds different text, or (length mode only) a row that matches
the selection now but is not in the report. In ids mode the selection is the reviewed list
itself, so no other row can "match" it and that last check has nothing to compare.

Invariant: every statement names its columns. `suggestions` is reached through a lightweight
`table()` construct listing only the six columns used here, and `works` through one listing
two; nothing loads the `Suggestions` ORM model or selects `*`. Migration e5f6a7b8c9d0
(to_read) adds five columns to `suggestions`, and the ORM model already names them. This tool
has to run on a database on either side of that migration (CLAUDE.md rule 11): before it, an
entity load would select columns the database does not have; after it, the UPDATE must leave
those columns alone.

What the gate does not cover: the reported rows are locked (`FOR UPDATE`) before they are
compared, so they cannot change between the check and the UPDATE. Length mode's "matches
now but not in the report" check takes no table lock, so a row that starts matching after
that check and before the commit is not noticed by this run. Such a row is not written either
(the UPDATE is limited to the reported ids) and shows up in the next dry run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import DateTime, Integer, String, Text, column, func, null, select, table, text, update
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.sql import ColumnElement, Select, Update

from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.mcp.server import MAX_JUSTIFICATION_CHARS

TOOL_NAME = "justification-cleanup-128"
# 2 added `selection_mode`. A version 1 report has no such field and is a length-mode report.
FORMAT_VERSION = 2
MODE_LENGTH = "length"
MODE_IDS = "ids"
ACTIVE_STATUS = "Suggested"

# Only the columns this tool reads or writes — see the module invariant.
SUGGESTIONS = table(
    "suggestions",
    column("id", PG_UUID(as_uuid=True)),
    column("user_id", PG_UUID(as_uuid=True)),
    column("work_id", PG_UUID(as_uuid=True)),
    column("suggested_at", DateTime(timezone=True)),
    column("status", String),
    column("justification", Text),
)
WORKS = table("works", column("id", PG_UUID(as_uuid=True)), column("title", String))

# One snapshot for the selection and the context count, in a transaction Postgres itself
# refuses to write in.
READ_ONLY_SNAPSHOT = text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
TRANSACTION_READ_ONLY = text("SHOW transaction_read_only")
# A row lock held by a stuck session should fail the apply, not hang it.
LOCK_TIMEOUT = text("SET LOCAL lock_timeout = '10s'")


class CleanupRefusedError(Exception):
    """The tool stopped without changing anything; the message says why."""


class ReportError(CleanupRefusedError):
    """The report file is not a report this tool wrote, or was edited after it was written."""


class IdsFileError(CleanupRefusedError):
    """The ids file is unreadable, malformed, repeats an id or lists none."""


class DriftError(CleanupRefusedError):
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
    """One selected suggestion as the dry run saw it."""

    suggestion_id: str
    user_id: str
    work_id: str
    work_title: str | None
    suggested_at: str
    justification_length: int
    justification_sha256: str
    justification: str


@dataclass(frozen=True)
class Report:
    """The reviewed artifact: everything `--apply` is allowed to touch."""

    generated_at: str
    database: str
    max_justification_chars: int
    untouched_active_rows: int
    rows: tuple[ReportRow, ...]
    selection_mode: str = MODE_LENGTH


@dataclass(frozen=True)
class CurrentRow:
    """What a reported suggestion holds at apply time."""

    status: str
    justification: str | None


@dataclass(frozen=True)
class Drift:
    """Suggestion ids by the way they differ from the report. Empty (falsy) means no drift."""

    missing: tuple[str, ...] = ()
    not_active: tuple[str, ...] = ()
    already_null: tuple[str, ...] = ()
    justification_changed: tuple[str, ...] = ()
    unreported: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return any(getattr(self, f.name) for f in fields(self))


_DRIFT_LABELS = {
    "missing": "in the report but no longer in the database",
    "not_active": f"in the report but no longer '{ACTIVE_STATUS}'",
    "already_null": "in the report but the justification is already NULL",
    "justification_changed": "in the report but the stored justification differs (sha256 mismatch)",
    "unreported": "matches the selection now but is not in the report",
}


# --- SQL ------------------------------------------------------------------------------------


def _stored_length() -> ColumnElement[int]:
    return func.char_length(func.btrim(SUGGESTIONS.c.justification), type_=Integer)


def _active_with_justification() -> tuple[ColumnElement[bool], ...]:
    return (SUGGESTIONS.c.status == ACTIVE_STATUS, SUGGESTIONS.c.justification.is_not(None))


def _over_limit() -> tuple[ColumnElement[bool], ...]:
    return (*_active_with_justification(), _stored_length() > MAX_JUSTIFICATION_CHARS)


def _report_select(*where: ColumnElement[bool]) -> Select:
    return (
        select(
            SUGGESTIONS.c.id,
            SUGGESTIONS.c.user_id,
            SUGGESTIONS.c.work_id,
            WORKS.c.title.label("work_title"),
            SUGGESTIONS.c.suggested_at,
            _stored_length().label("justification_length"),
            SUGGESTIONS.c.justification,
        )
        .select_from(SUGGESTIONS.outerjoin(WORKS, WORKS.c.id == SUGGESTIONS.c.work_id))
        .where(*where)
        .order_by(SUGGESTIONS.c.user_id, SUGGESTIONS.c.suggested_at, SUGGESTIONS.c.id)
    )


def selection_statement() -> Select:
    """Length mode: every over-limit active justification, with the work title for the reviewer."""
    return _report_select(*_over_limit())


def selected_ids_statement() -> Select:
    """Ids matching the selection right now."""
    return select(SUGGESTIONS.c.id).where(*_over_limit())


def untouched_count_statement() -> Select:
    """Active justifications at or under the limit — context only, never written."""
    return (
        select(func.count())
        .select_from(SUGGESTIONS)
        .where(*_active_with_justification(), _stored_length() <= MAX_JUSTIFICATION_CHARS)
    )


def current_state_statement(suggestion_ids: Sequence[UUID]) -> Select:
    """Status and text of the reported rows, row-locked until the transaction ends."""
    return (
        select(SUGGESTIONS.c.id, SUGGESTIONS.c.status, SUGGESTIONS.c.justification)
        .where(SUGGESTIONS.c.id.in_(suggestion_ids))
        .with_for_update()
    )


def null_justification_statement(suggestion_ids: Sequence[UUID]) -> Update:
    """The one write: NULL the justification of the given ids, if they still match the selection."""
    return update(SUGGESTIONS).where(SUGGESTIONS.c.id.in_(suggestion_ids), *_over_limit()).values(justification=null())


def listed_state_statement(suggestion_ids: Sequence[UUID]) -> Select:
    """Ids mode, dry run: status and text of the listed ids, to say why one cannot be used."""
    return select(SUGGESTIONS.c.id, SUGGESTIONS.c.status, SUGGESTIONS.c.justification).where(
        SUGGESTIONS.c.id.in_(suggestion_ids)
    )


def listed_selection_statement(suggestion_ids: Sequence[UUID]) -> Select:
    """Ids mode: the listed rows that are active and hold a justification."""
    return _report_select(SUGGESTIONS.c.id.in_(suggestion_ids), *_active_with_justification())


def unlisted_count_statement(suggestion_ids: Sequence[UUID]) -> Select:
    """Ids mode: active justifications that are not listed — context only, never written."""
    return (
        select(func.count())
        .select_from(SUGGESTIONS)
        .where(*_active_with_justification(), SUGGESTIONS.c.id.not_in(suggestion_ids))
    )


def null_listed_justification_statement(suggestion_ids: Sequence[UUID]) -> Update:
    """Ids mode's one write: NULL the justification of the given ids while active and non-NULL."""
    return (
        update(SUGGESTIONS)
        .where(SUGGESTIONS.c.id.in_(suggestion_ids), *_active_with_justification())
        .values(justification=null())
    )


# --- pure helpers ---------------------------------------------------------------------------


def justification_sha256(stored: str) -> str:
    """SHA-256 of the exact stored text (UTF-8), untrimmed."""
    return hashlib.sha256(stored.encode("utf-8")).hexdigest()


def _median(lengths: Sequence[int]) -> int | float | None:
    if not lengths:
        return None
    median = statistics.median(lengths)
    return int(median) if float(median).is_integer() else median


def _summary(report: Report) -> dict:
    lengths = [row.justification_length for row in report.rows]
    per_user = Counter(row.user_id for row in report.rows)
    return {
        "rows_selected": len(report.rows),
        "rows_per_user": dict(sorted(per_user.items())),
        "length_min": min(lengths, default=None),
        "length_median": _median(lengths),
        "length_max": max(lengths, default=None),
        "untouched_active_rows": report.untouched_active_rows,
    }


def _selection_sql(report: Report) -> str:
    active = f"status = '{ACTIVE_STATUS}' AND justification IS NOT NULL"
    if report.selection_mode == MODE_IDS:
        return f"id IN (the ids listed in the ids file) AND {active}"
    return f"{active} AND char_length(btrim(justification)) > {report.max_justification_chars}"


def serialize_report(report: Report) -> str:
    """Render the report as the JSON file an operator reviews and `--apply` reads back."""
    payload = {
        "tool": TOOL_NAME,
        "format_version": FORMAT_VERSION,
        "generated_at": report.generated_at,
        "database": report.database,
        "selection_mode": report.selection_mode,
        "selection": _selection_sql(report),
        "max_justification_chars": report.max_justification_chars,
        "summary": _summary(report),
        "rows": [asdict(row) for row in report.rows],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


_ROW_FIELD_TYPES: dict[str, tuple[type, ...]] = {
    "suggestion_id": (str,),
    "user_id": (str,),
    "work_id": (str,),
    "work_title": (str, type(None)),
    "suggested_at": (str,),
    "justification_length": (int,),
    "justification_sha256": (str,),
    "justification": (str,),
}


def _parse_row(index: int, raw: object) -> ReportRow:
    if not isinstance(raw, dict):
        raise ReportError(f"row {index} is not an object")
    for name, allowed in _ROW_FIELD_TYPES.items():
        if name not in raw:
            raise ReportError(f"row {index} is missing '{name}'")
        if not isinstance(raw[name], allowed) or isinstance(raw[name], bool):
            raise ReportError(f"row {index} has an invalid '{name}'")
    row = ReportRow(**{name: raw[name] for name in _ROW_FIELD_TYPES})
    try:
        canonical = str(UUID(row.suggestion_id))
    except ValueError as error:
        raise ReportError(f"row {index} has an invalid suggestion_id: {row.suggestion_id!r}") from error
    if canonical != row.suggestion_id:
        raise ReportError(f"row {index} has a non-canonical suggestion_id: {row.suggestion_id!r}")
    if justification_sha256(row.justification) != row.justification_sha256:
        raise ReportError(
            f"row {index} ({row.suggestion_id}): justification_sha256 does not match the justification "
            "text in the report (sha256 mismatch): the file was edited after the dry run"
        )
    return row


def parse_report(report_text: str) -> Report:
    """Read back a report written by `serialize_report`.

    Args:
        report_text: The report file's contents.

    Returns:
        The report, identical to the one that was serialized.

    Raises:
        ReportError: The text is not a report from this tool and this limit, or its rows do
            not agree with their own hashes or with its row count.
    """
    try:
        payload = json.loads(report_text)
    except json.JSONDecodeError as error:
        raise ReportError(f"the report is not valid JSON ({error})") from error
    if not isinstance(payload, dict) or payload.get("tool") != TOOL_NAME:
        raise ReportError(f"the file is not a justification-cleanup report (expected tool {TOOL_NAME!r})")
    version = payload.get("format_version")
    if version not in (1, FORMAT_VERSION) or isinstance(version, bool):
        raise ReportError(f"unsupported report format version {version!r}")
    if version == 1:
        # Version 1 predates ids mode and never carried the field.
        if "selection_mode" in payload:
            raise ReportError("a format version 1 report cannot carry a selection_mode")
        mode = MODE_LENGTH
    else:
        mode = payload.get("selection_mode")
        if mode not in (MODE_LENGTH, MODE_IDS):
            raise ReportError(f"the report has no valid selection_mode (got {mode!r})")
    limit = payload.get("max_justification_chars")
    if not isinstance(limit, int) or isinstance(limit, bool):
        raise ReportError("the report has no valid 'max_justification_chars' limit")
    # The limit is part of the selection only in length mode.
    if mode == MODE_LENGTH and limit != MAX_JUSTIFICATION_CHARS:
        raise ReportError(
            f"the report was written for a limit of {payload.get('max_justification_chars')!r} characters; "
            f"the limit is now {MAX_JUSTIFICATION_CHARS}"
        )
    for name, allowed in (("generated_at", str), ("database", str), ("rows", list), ("summary", dict)):
        if not isinstance(payload.get(name), allowed):
            raise ReportError(f"the report has no valid '{name}'")
    summary = payload["summary"]
    untouched = summary.get("untouched_active_rows")
    if not isinstance(untouched, int) or isinstance(untouched, bool):
        raise ReportError("the report summary has no valid 'untouched_active_rows'")

    rows = tuple(_parse_row(index, raw) for index, raw in enumerate(payload["rows"]))
    repeated = sorted(sid for sid, count in Counter(row.suggestion_id for row in rows).items() if count > 1)
    if repeated:
        raise ReportError(f"suggestion ids listed more than once: {', '.join(repeated)}")
    if summary.get("rows_selected") != len(rows):
        raise ReportError(
            f"summary.rows_selected is {summary.get('rows_selected')!r} but the report lists {len(rows)} rows"
        )
    return Report(
        generated_at=payload["generated_at"],
        database=payload["database"],
        max_justification_chars=payload["max_justification_chars"],
        untouched_active_rows=untouched,
        rows=rows,
        selection_mode=mode,
    )


def format_summary(report: Report) -> str:
    """The dry run's printed summary: counts and lengths only — no text, titles or emails."""
    summary = _summary(report)
    lines = [
        "GH #128 justification cleanup - dry run (nothing was changed)",
        f"Database: {report.database}",
        f"Generated at: {report.generated_at}",
        (
            "Selection: the ids listed in the ids file"
            if report.selection_mode == MODE_IDS
            else f"Selection: active justifications over {report.max_justification_chars} characters"
        ),
        f"Rows selected: {summary['rows_selected']}",
    ]
    if report.rows:
        lines.append("Rows per user (user id: rows):")
        lines.extend(f"  {user_id}: {count}" for user_id, count in summary["rows_per_user"].items())
        lines.append(
            "Justification length in characters: "
            f"min {summary['length_min']} / median {summary['length_median']} / max {summary['length_max']}"
        )
    if report.selection_mode == MODE_IDS:
        lines.append(
            f"Active rows with a justification that are not listed (untouched): {report.untouched_active_rows}"
        )
    else:
        lines.append(
            f"Active rows with a justification of {report.max_justification_chars} or fewer characters "
            f"(untouched): {report.untouched_active_rows}"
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
        current: Status and text of each reported id that still exists.
        selected_now: Ids matching the selection at apply time.

    Returns:
        Every id that differs, grouped by how. A reported row lands in the first group that
        fits, in the order: missing, not active, already NULL, text changed.
    """
    groups: dict[str, list[str]] = {name: [] for name in _DRIFT_LABELS}
    reported: set[UUID] = set()
    for row in report_rows:
        suggestion_id = UUID(row.suggestion_id)
        reported.add(suggestion_id)
        now = current.get(suggestion_id)
        if now is None:
            groups["missing"].append(row.suggestion_id)
        elif now.status != ACTIVE_STATUS:
            groups["not_active"].append(row.suggestion_id)
        elif now.justification is None:
            groups["already_null"].append(row.suggestion_id)
        elif justification_sha256(now.justification) != row.justification_sha256:
            groups["justification_changed"].append(row.suggestion_id)
    groups["unreported"] = sorted(str(suggestion_id) for suggestion_id in set(selected_now) - reported)
    return Drift(**{name: tuple(ids) for name, ids in groups.items()})


def describe_drift(drift: Drift) -> str:
    """List every drifted id under the reason it drifted."""
    lines: list[str] = []
    for name, label in _DRIFT_LABELS.items():
        ids = getattr(drift, name)
        if ids:
            lines.append(f"{len(ids)} row(s) {label}:")
            lines.extend(f"  {suggestion_id}" for suggestion_id in ids)
    return "\n".join(lines)


_COMMENT = "#"


def parse_ids_file(ids_text: str) -> list[UUID]:
    """Read a reviewed list of suggestion ids.

    One UUID per line in the hyphenated 8-4-4-4-12 form, either case. Blank lines are
    ignored, as is everything from a `#` to the end of its line.

    Args:
        ids_text: The ids file's contents.

    Returns:
        The ids in file order.

    Raises:
        IdsFileError: A line is not one such UUID, an id is listed twice, or no id is listed.
            Every offending line or id is named.
    """
    ids: list[UUID] = []
    malformed: list[str] = []
    for number, line in enumerate(ids_text.splitlines(), start=1):
        entry = line.split(_COMMENT, 1)[0].strip()
        if not entry:
            continue
        try:
            parsed = UUID(entry)
        except ValueError:
            parsed = None
        # UUID() also accepts braces, urn: prefixes and bare hex; a reviewed list should
        # hold ids exactly as the database prints them.
        if parsed is None or str(parsed) != entry.lower():
            malformed.append(f"line {number}: {entry!r}")
            continue
        ids.append(parsed)
    if malformed:
        raise IdsFileError("not a suggestion UUID (one per line):\n" + "\n".join(f"  {item}" for item in malformed))
    repeated = sorted(str(suggestion_id) for suggestion_id, count in Counter(ids).items() if count > 1)
    if repeated:
        raise IdsFileError("ids listed more than once:\n" + "\n".join(f"  {item}" for item in repeated))
    if not ids:
        raise IdsFileError("the ids file lists no suggestion ids")
    return ids


_LISTED_LABELS = {
    "missing": "in the ids file that do not exist in the database",
    "not_active": f"in the ids file that are not '{ACTIVE_STATUS}'",
    "already_null": "in the ids file whose justification is already NULL",
}


def classify_listed(suggestion_ids: Iterable[UUID], current: Mapping[UUID, CurrentRow]) -> Drift:
    """Find the listed ids a dry run cannot select.

    Args:
        suggestion_ids: The ids from the ids file.
        current: Status and text of each listed id that exists.

    Returns:
        The unusable ids, grouped as missing, not active or already NULL (first that fits).
    """
    groups: dict[str, list[str]] = {name: [] for name in _LISTED_LABELS}
    for suggestion_id in suggestion_ids:
        now = current.get(suggestion_id)
        if now is None:
            groups["missing"].append(str(suggestion_id))
        elif now.status != ACTIVE_STATUS:
            groups["not_active"].append(str(suggestion_id))
        elif now.justification is None:
            groups["already_null"].append(str(suggestion_id))
    return Drift(**{name: tuple(ids) for name, ids in groups.items()})


def describe_listed(problems: Drift) -> str:
    """List every unusable id from the ids file under the reason it cannot be used."""
    lines: list[str] = []
    for name, label in _LISTED_LABELS.items():
        ids = getattr(problems, name)
        if ids:
            lines.append(f"{len(ids)} id(s) {label}:")
            lines.extend(f"  {suggestion_id}" for suggestion_id in ids)
    return "\n".join(lines)


# --- database -------------------------------------------------------------------------------


def _require_postgres(dialect_name: str) -> None:
    if dialect_name != "postgresql":
        raise CleanupRefusedError(
            f"this tool only runs against PostgreSQL (btrim, FOR UPDATE, READ ONLY transactions); got {dialect_name!r}"
        )


def database_label(engine: Engine) -> str:
    """Host, port and database name — no user name or password."""
    url = engine.url
    return f"{url.host}:{url.port}/{url.database}"


def build_report(
    connection: Connection, *, generated_at: str, database: str, listed_ids: Sequence[UUID] | None = None
) -> Report:
    """Run the selection in a read-only snapshot.

    Args:
        connection: A connection with no transaction begun yet. This function makes that one
            transaction REPEATABLE READ and READ ONLY; the caller ends it.
        generated_at: Timestamp recorded in the report.
        database: Label of the database, recorded in the report.
        listed_ids: Ids mode: select exactly these ids. None selects by the length rule.

    Returns:
        The report of every selected row.

    Raises:
        CleanupRefusedError: The database is not PostgreSQL, or (ids mode) a listed id does
            not exist, is not active or has no justification.
        RuntimeError: The transaction did not become read-only.
    """
    _require_postgres(connection.dialect.name)
    connection.execute(READ_ONLY_SNAPSHOT)
    if connection.execute(TRANSACTION_READ_ONLY).scalar() != "on":
        raise RuntimeError("the dry-run transaction is not READ ONLY; refusing to continue")
    if listed_ids is None:
        mode, selection, untouched_count = MODE_LENGTH, selection_statement(), untouched_count_statement()
    else:
        listed_ids = list(listed_ids)
        current = {
            row.id: CurrentRow(status=row.status, justification=row.justification)
            for row in connection.execute(listed_state_statement(listed_ids))
        }
        problems = classify_listed(listed_ids, current)
        if problems:
            raise CleanupRefusedError(
                f"the ids file lists ids that cannot be selected; no report was written.\n{describe_listed(problems)}"
            )
        mode, selection = MODE_IDS, listed_selection_statement(listed_ids)
        untouched_count = unlisted_count_statement(listed_ids)
    rows = tuple(
        ReportRow(
            suggestion_id=str(row.id),
            user_id=str(row.user_id),
            work_id=str(row.work_id),
            work_title=row.work_title,
            suggested_at=row.suggested_at.isoformat(),
            justification_length=row.justification_length,
            justification_sha256=justification_sha256(row.justification),
            justification=row.justification,
        )
        for row in connection.execute(selection)
    )
    # Same snapshot as the check above, so this can only differ if the statements disagree.
    if listed_ids is not None and {row.suggestion_id for row in rows} != {str(i) for i in listed_ids}:
        raise RuntimeError("the ids-mode selection did not return exactly the listed ids; refusing to continue")
    untouched = connection.execute(untouched_count).scalar_one()
    return Report(
        generated_at=generated_at,
        database=database,
        max_justification_chars=MAX_JUSTIFICATION_CHARS,
        untouched_active_rows=untouched,
        rows=rows,
        selection_mode=mode,
    )


def apply_report(connection: Connection, report: Report) -> list[str]:
    """NULL the justification of exactly the reported rows, or refuse.

    Args:
        connection: A connection whose transaction the caller commits on return and rolls
            back on any exception.
        report: The reviewed report.

    Returns:
        The suggestion ids that were updated.

    Raises:
        DriftError: The database differs from the report in any way. Nothing was written.
        CleanupRefusedError: The database is not PostgreSQL, or the UPDATE did not touch exactly
            the reported rows.
    """
    _require_postgres(connection.dialect.name)
    suggestion_ids = [UUID(row.suggestion_id) for row in report.rows]
    connection.execute(LOCK_TIMEOUT)
    current: dict[UUID, CurrentRow] = {}
    if suggestion_ids:
        for row in connection.execute(current_state_statement(suggestion_ids)):
            current[row.id] = CurrentRow(status=row.status, justification=row.justification)
    ids_mode = report.selection_mode == MODE_IDS
    # Ids mode: the selection is the reviewed list, so there is no "matches now" set.
    selected_now: set[UUID] = set() if ids_mode else set(connection.execute(selected_ids_statement()).scalars())

    drift = classify_drift(report.rows, current, selected_now)
    if drift:
        raise DriftError(drift)
    if not suggestion_ids:
        return []

    statement = (
        null_listed_justification_statement(suggestion_ids)
        if ids_mode
        else null_justification_statement(suggestion_ids)
    )
    updated = connection.execute(statement).rowcount
    if updated != len(suggestion_ids):
        raise CleanupRefusedError(
            f"the UPDATE matched {updated} rows but the report lists {len(suggestion_ids)}; rolled back, "
            "nothing was changed"
        )
    return [row.suggestion_id for row in report.rows]


# --- CLI ------------------------------------------------------------------------------------


def _read_ids_file(ids_path: Path) -> list[UUID]:
    try:
        ids_text = ids_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise IdsFileError(f"cannot read the ids file at {ids_path}: {error}") from error
    try:
        return parse_ids_file(ids_text)
    except IdsFileError as error:
        raise IdsFileError(f"{ids_path}: {error}") from error


def _dry_run(engine: Engine, report_path: Path, ids_path: Path | None) -> None:
    if report_path.exists():
        raise CleanupRefusedError(
            f"{report_path} already exists; choose a new --report path (reports are never overwritten)"
        )
    listed_ids = None if ids_path is None else _read_ids_file(ids_path)
    with engine.connect() as connection:
        report = build_report(
            connection,
            generated_at=datetime.now(UTC).isoformat(),
            database=database_label(engine),
            listed_ids=listed_ids,
        )
        connection.rollback()

    report_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # "x": a file that appeared since the check above is still never overwritten.
        with report_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(serialize_report(report))
    except FileExistsError as error:
        raise CleanupRefusedError(f"{report_path} already exists; choose a new --report path") from error

    print(format_summary(report))
    print(f"Report written to: {report_path}")
    print("Review it, then apply exactly this report with: --apply --report <that path>")


def _apply(engine: Engine, report_path: Path) -> None:
    try:
        report_text = report_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ReportError(f"cannot read the report at {report_path}: {error}") from error
    report = parse_report(report_text)
    _require_postgres(engine.dialect.name)

    print(f"GH #128 justification cleanup - apply ({len(report.rows)} row(s) in the report)")
    target = database_label(engine)
    print(f"Database: {target}")
    print(f"Report: {report_path} generated at {report.generated_at} against {report.database}")
    if target != report.database:
        # Not a refusal: one database is reachable under several addresses (proxy port,
        # host alias) and two under the same one, so the address proves nothing either way.
        # The ids and text hashes are what tie the report to this database.
        print(
            f"NOTE: the report was generated against {report.database}, not {target}. "
            "Every reported id and text hash is still checked against this database."
        )
    if report.selection_mode == MODE_IDS:
        print(
            "Selection mode: ids. Only the reported rows are checked; the 'matches the selection now "
            "but is not in the report' check does not apply to a reviewed list."
        )
    else:
        print("Selection mode: length.")
    with engine.connect() as connection:
        updated = apply_report(connection, report)
        connection.commit()

    if not updated:
        print("The report lists no rows and none match the selection now: nothing to do.")
        return
    print(f"APPLIED: set justification = NULL on {len(updated)} suggestion row(s):")
    for suggestion_id in updated:
        print(f"  {suggestion_id}")


def main(argv: list[str] | None = None) -> int:
    """Operator entry point.

    Args:
        argv: Command-line arguments; defaults to `sys.argv[1:]`.

    Returns:
        0 when the run did what was asked, 1 when it refused (nothing was changed).
    """
    parser = argparse.ArgumentParser(
        description=(
            "GH #128: set justification = NULL on active picks whose justification is longer than "
            f"{MAX_JUSTIFICATION_CHARS} characters. Dry run by default."
        )
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Write the report and change nothing (the default when --apply is absent).",
    )
    mode.add_argument("--apply", action="store_true", help="Apply exactly the rows in --report; refuse on any drift.")
    parser.add_argument(
        "--report",
        required=True,
        type=Path,
        help="Dry run: path of the JSON report to create (must not exist). Apply: the reviewed report.",
    )
    parser.add_argument(
        "--ids-file",
        type=Path,
        help=(
            "Dry run only: select exactly the suggestion ids in this file (one UUID per line; blank lines "
            "and # comments ignored) instead of selecting by length."
        ),
    )
    args = parser.parse_args(argv)
    if args.apply and args.ids_file is not None:
        parser.error("--ids-file is a dry-run option; --apply takes only the reviewed --report")

    engine = DatabaseManager().engine
    try:
        _require_postgres(engine.dialect.name)
        if args.apply:
            _apply(engine, args.report)
        else:
            _dry_run(engine, args.report, args.ids_file)
    except CleanupRefusedError as refusal:
        print(f"REFUSED: {refusal}")
        return 1
    finally:
        engine.dispose()
    return 0
