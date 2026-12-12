"""Collapse stored book formats to the four canonical values (GH #81, ADR-074).

The catalog has four formats (`core/formats.py`). Rows written before every writer used that
module hold variants: "e-book", "trade paperback", "mass market paperback", "audio drama".
This tool rewrites them, and nothing else.

What it plans, from the database alone:

- **Edition rename.** A work's only edition in a canonical format is spelled as a variant:
  set `editions.format` to the canonical value.
- **Edition merge.** Two or more editions of one work collapse to the same canonical format
  ("ebook" and "e-book"). `uq_editions_work_format` allows one, so the others are merged
  into a survivor and deleted:
    - Survivor: the edition whose format is already exactly canonical; if none is, the one
      with the lowest id. The unique index means at most one can be exactly canonical.
    - Fields (`isbn_13`, `page_count`, `audio_minutes`, `publication_date`): the survivor
      keeps every value it has, and takes a loser's only where its own is NULL (losers in id
      order, first non-NULL wins). NULL means SQL NULL; an empty string is a value.
    - `edition_narrators`: the survivor ends with the union of all the editions' narrators.
    - `reading_history`: every loser row is repointed to the survivor. Where that would break
      `uq_reading_history_user_edition_date` (one reader, the same completion date, on two of
      the merged editions) the rows are the same read recorded twice: one is kept (the
      survivor's, else the first loser's in id order), the others are deleted, and the kept
      row takes `date_started`, `user_rating` and `user_notes` from them only where its own
      is NULL. A deleted row's value that differs from what the kept row ends with is listed
      in the report under `discarded`, in full, for the reviewer to accept or not.
- **Format rename outside editions.** `to_read.format` and `import_rows.raw_format` store a
  format string directly; a variant there is set to its canonical value.

A stored format the vocabulary cannot map ("Unknown", "graphic novel") is not guessed at.
The dry run lists every such row by table and id (`summary.unmappable_rows`) and says the
apply is blocked; `--apply` refuses, changing nothing, while one exists. Whoever runs the
tool decides what each is (correct the row, or teach `core/formats.py` the spelling) and
starts again from a dry run. Nothing outside the four may be left behind, because the
writers no longer store anything else and a CHECK constraint follows this cleanup.

A NULL format is counted and left alone: `to_read.format` is NULL until the reader picks
one, and a NULL is not a fifth value.

Structural distinguisher: a row is selected by what `canonical_format` makes of its own
stored format string, and by nothing else.

Workflow: a dry run writes a JSON report listing every planned operation by id. The operator
reads it. `--apply --report <file>` locks the tables, plans again, and refuses — changing
nothing — unless the new plan equals the reported one exactly. Any difference is drift: an
edition added, removed, renamed or enriched; a reader logging or editing a read on a merged
edition; a narrator link; a report edited by hand. Then it executes the plan, checks every
statement touched the rows it should, plans a third time to prove nothing is left, and
commits. One transaction.

Tables that reference `editions.id`: `reading_history.edition_id` and
`edition_narrators.edition_id`. Nothing references `reading_history.id`. The tool reads the
foreign keys from the database on every run and refuses if that list has changed, so a table
added later cannot be orphaned by a merge. The style-tag tables (migration a7b8c9d0e1f2) are
tolerated but not carried: see `UNCARRIED_REFERENCES`.

Invariant: every statement names its columns. Tables are reached through `table()` constructs
listing only the columns used here; no ORM model is loaded and nothing selects `*`, so the
tool does not depend on the models matching the database it runs against (CLAUDE.md rule 11).
It needs `to_read` to exist (migration e5f6a7b8c9d0).

What the gate does not cover: `works.title` is in the report for the reviewer only and is
not compared. The dry run's snapshot and the apply are separate transactions by design; the
equality check is what ties them together. During the apply the five tables are locked
against everything but plain reads, for the length of one short transaction. Taking five
table locks can deadlock with a request that holds one of them and wants another; Postgres
then aborts one of the two, which is either this tool (it refuses, nothing changed) or that
one request (it fails once). Run the apply at a quiet time.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Date,
    Integer,
    String,
    Text,
    bindparam,
    column,
    delete,
    func,
    insert,
    select,
    table,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.sql import Select, TableClause

from agentic_librarian.core.formats import CANONICAL_FORMATS, canonical_format
from agentic_librarian.db.session import DatabaseManager

TOOL_NAME = "format-cleanup-81"
FORMAT_VERSION = 1

# Only the columns this tool reads or writes — see the module invariant.
_UUID = PG_UUID(as_uuid=True)
EDITIONS = table(
    "editions",
    column("id", _UUID),
    column("work_id", _UUID),
    column("isbn_13", String),
    column("format", String),
    column("page_count", Integer),
    column("audio_minutes", Integer),
    column("publication_date", Date),
)
READING_HISTORY = table(
    "reading_history",
    column("id", _UUID),
    column("edition_id", _UUID),
    column("user_id", _UUID),
    column("date_started", Date),
    column("date_completed", Date),
    column("user_rating", Integer),
    column("user_notes", Text),
)
EDITION_NARRATORS = table("edition_narrators", column("edition_id", _UUID), column("narrator_id", _UUID))
WORKS = table("works", column("id", _UUID), column("title", String))
TO_READ = table("to_read", column("id", _UUID), column("format", String))
IMPORT_ROWS = table("import_rows", column("id", _UUID), column("raw_format", String))

# Tables that store a format string directly rather than through an edition.
FORMAT_COLUMNS: tuple[tuple[TableClause, str], ...] = ((TO_READ, "format"), (IMPORT_ROWS, "raw_format"))

EDITION_FIELDS = ("isbn_13", "page_count", "audio_minutes", "publication_date")
HISTORY_FIELDS = ("date_started", "user_rating", "user_notes")

# Every foreign key to these tables' ids that this tool knows how to carry through a merge.
EXPECTED_REFERENCES: dict[str, frozenset[tuple[str, str]]] = {
    "editions": frozenset({("reading_history", "edition_id"), ("edition_narrators", "edition_id")}),
    "reading_history": frozenset(),
}

# Foreign keys this tool tolerates but does NOT carry through a merge: the style-tag tables
# of migration a7b8c9d0e1f2 (GH #72). That migration sits on top of the format CHECK
# constraints (f6a7b8c9d0e1), so in any database that has these tables no edition can hold a
# variant spelling and no edition merge can be planned. The tool therefore still runs there
# (it plans nothing). Should a merge be planned anyway, it is refused when an edition it
# would delete has rows in one of these tables: moving style tags is not something this
# tool does.
UNCARRIED_REFERENCES: dict[str, frozenset[tuple[str, str]]] = {
    "editions": frozenset({("edition_style_tags", "edition_id"), ("style_scout_records", "edition_id")}),
    "reading_history": frozenset(),
}

READ_ONLY_SNAPSHOT = text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
TRANSACTION_READ_ONLY = text("SHOW transaction_read_only")
# A lock held by a stuck session should fail the apply, not hang it.
LOCK_TIMEOUT = text("SET LOCAL lock_timeout = '10s'")
# Until the transaction ends, lets plain reads through and nothing else: no writer, and no
# session taking row locks (SELECT ... FOR UPDATE, a foreign-key check). The plan is compared
# and executed under it, so nothing can change between the check and the writes. EXCLUSIVE
# rather than SHARE ROW EXCLUSIVE because the app locks a To Read row and then updates it: a
# mode that admitted the row lock but not the update would deadlock against this tool's own
# update of that row.
LOCK_TABLES = text("LOCK TABLE editions, reading_history, edition_narrators, to_read, import_rows IN EXCLUSIVE MODE")
# SQLSTATEs lock_not_available (what lock_timeout raises) and deadlock_detected (this
# statement takes five table locks in turn; a session holding one and wanting another can
# cross it).
LOCK_FAILURES = frozenset({"55P03", "40P01"})
REFERENCES_SQL = text(
    """
    SELECT referencing.relname AS table_name, attribute.attname AS column_name
    FROM pg_constraint AS con
    JOIN pg_class AS referencing ON referencing.oid = con.conrelid
    JOIN pg_class AS referenced ON referenced.oid = con.confrelid
    JOIN pg_namespace AS namespace ON namespace.oid = referenced.relnamespace
    JOIN pg_attribute AS attribute
      ON attribute.attrelid = con.conrelid AND attribute.attnum = ANY (con.conkey)
    WHERE con.contype = 'f'
      AND referenced.relname = :referenced
      AND namespace.nspname = current_schema()
    """
)


class CleanupRefusedError(Exception):
    """The tool stopped without changing anything; the message says why."""


class ReportError(CleanupRefusedError):
    """The report file is not a report this tool wrote, or was edited after it was written."""


class DriftError(CleanupRefusedError):
    """The database no longer matches the reviewed report."""

    def __init__(self, differences: Sequence[str]):
        self.differences = tuple(differences)
        super().__init__(
            "the database has drifted from the report; nothing was changed.\n"
            + "\n".join(f"  {line}" for line in self.differences)
            + "\nRun a new dry run and review that report before applying."
        )


# --- rows as loaded -------------------------------------------------------------------------


@dataclass(frozen=True)
class EditionRow:
    """One edition, with the columns a merge combines."""

    id: UUID
    work_id: UUID
    format: str | None
    isbn_13: str | None
    page_count: int | None
    audio_minutes: int | None
    publication_date: date | None


@dataclass(frozen=True)
class HistoryRow:
    """One read event on an edition that is being merged."""

    id: UUID
    edition_id: UUID
    user_id: UUID
    date_started: date | None
    date_completed: date
    user_rating: int | None
    user_notes: str | None


@dataclass(frozen=True)
class FormatCell:
    """A format string stored outside `editions`."""

    table: str
    column: str
    id: UUID
    value: str


@dataclass(frozen=True)
class Plan:
    """Everything a run would write (`operations`) plus what it would leave (`context`)."""

    operations: dict[str, list[dict[str, Any]]]
    context: dict[str, Any]

    @property
    def unmappable(self) -> list[dict[str, Any]]:
        """Rows whose stored format the vocabulary cannot map. Any of these blocks the apply."""
        return self.context["unmappable_rows"]


class UnmappableFormatsError(CleanupRefusedError):
    """A stored format cannot be mapped to one of the four; the apply will not run past it."""

    def __init__(self, rows: Sequence[dict[str, Any]]):
        self.rows = tuple(rows)
        super().__init__(
            f"{len(self.rows)} stored format(s) cannot be mapped to {', '.join(CANONICAL_FORMATS)}; "
            "nothing was changed.\n"
            + "\n".join(f"  {row['table']}.{row['column']} = {row['value']!r} on row {row['id']}" for row in self.rows)
            + "\nCorrect each row, or add the spelling to core/formats.py, then run a new dry run."
        )


# --- pure planning --------------------------------------------------------------------------


def _json(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    return value


def _edition_state(edition: EditionRow, narrator_ids: Iterable[UUID]) -> dict[str, Any]:
    return {
        "edition_id": str(edition.id),
        "format": edition.format,
        **{name: _json(getattr(edition, name)) for name in EDITION_FIELDS},
        "narrator_ids": sorted(str(narrator_id) for narrator_id in narrator_ids),
    }


def group_editions(editions: Iterable[EditionRow]) -> dict[tuple[UUID, str], list[EditionRow]]:
    """Editions with a recognised format, by (work, canonical format).

    Args:
        editions: Every edition in the catalog.

    Returns:
        Each group ordered survivor first: the edition whose format is already exactly
        canonical, then the others by id. Editions whose format is NULL or not recognised
        are in no group.
    """
    groups: dict[tuple[UUID, str], list[EditionRow]] = defaultdict(list)
    for edition in editions:
        canonical = canonical_format(edition.format)
        if canonical is not None:
            groups[(edition.work_id, canonical)].append(edition)
    for (_work_id, canonical), members in groups.items():
        members.sort(key=lambda edition: (edition.format != canonical, str(edition.id)))
    return dict(groups)


def _plan_history(
    survivor: EditionRow, losers: Sequence[EditionRow], history: Iterable[HistoryRow]
) -> list[dict[str, Any]]:
    """One entry per read event the merge touches, in a fixed order.

    Every row on a loser edition is listed. A row on the survivor is listed only when a loser
    row collides with it (same reader, same completion date).
    """
    edition_order = {survivor.id: 0, **{loser.id: index for index, loser in enumerate(losers, start=1)}}
    by_read: dict[tuple[UUID, date], list[HistoryRow]] = defaultdict(list)
    for row in sorted(history, key=lambda r: (edition_order[r.edition_id], str(r.id))):
        by_read[(row.user_id, row.date_completed)].append(row)

    entries: list[dict[str, Any]] = []
    for rows in by_read.values():
        kept, duplicates = rows[0], rows[1:]
        if kept.edition_id == survivor.id and not duplicates:
            continue
        final = {
            name: next((getattr(row, name) for row in rows if getattr(row, name) is not None), None)
            for name in HISTORY_FIELDS
        }
        entry: dict[str, Any] = {
            "history_id": str(kept.id),
            "action": "keep" if kept.edition_id == survivor.id else "repoint",
            "edition_id": str(kept.edition_id),
            "user_id": str(kept.user_id),
            "date_completed": kept.date_completed.isoformat(),
        }
        if duplicates:
            entry["before"] = {name: _json(getattr(kept, name)) for name in HISTORY_FIELDS}
            entry["set"] = {name: _json(final[name]) for name in HISTORY_FIELDS if getattr(kept, name) != final[name]}
        entries.append(entry)
        for duplicate in duplicates:
            entries.append(
                {
                    "history_id": str(duplicate.id),
                    "action": "delete",
                    "edition_id": str(duplicate.edition_id),
                    "user_id": str(duplicate.user_id),
                    "date_completed": duplicate.date_completed.isoformat(),
                    "kept_history_id": str(kept.id),
                    "before": {name: _json(getattr(duplicate, name)) for name in HISTORY_FIELDS},
                    "discarded": {
                        name: _json(getattr(duplicate, name))
                        for name in HISTORY_FIELDS
                        if getattr(duplicate, name) is not None and getattr(duplicate, name) != final[name]
                    },
                }
            )
    return sorted(entries, key=lambda e: (e["user_id"], e["date_completed"], e["action"] == "delete", e["history_id"]))


def build_plan(
    editions: Iterable[EditionRow],
    *,
    narrators: dict[UUID, Sequence[UUID]],
    history: Iterable[HistoryRow],
    titles: dict[UUID, str | None],
    format_cells: Iterable[FormatCell],
) -> Plan:
    """Decide every operation from rows already loaded. No database access.

    Args:
        editions: Every edition in the catalog.
        narrators: Narrator ids by edition id, for at least the editions in a merge.
        history: Read events on at least the editions in a merge; others are ignored.
        titles: Work titles by work id, for the report's reader.
        format_cells: Non-canonical, non-NULL format strings stored outside `editions`.

    Returns:
        The plan. `operations` is JSON-ready and deterministic: the same rows always give the
        same value, which is what lets apply compare it with a reviewed report.
    """
    editions = list(editions)
    history_by_edition: dict[UUID, list[HistoryRow]] = defaultdict(list)
    for row in history:
        history_by_edition[row.edition_id].append(row)

    renames: list[dict[str, Any]] = []
    merges: list[dict[str, Any]] = []
    for (work_id, canonical), members in group_editions(editions).items():
        survivor, losers = members[0], members[1:]
        if not losers:
            if survivor.format != canonical:
                renames.append(
                    {
                        "edition_id": str(survivor.id),
                        "work_id": str(work_id),
                        "work_title": titles.get(work_id),
                        "from": survivor.format,
                        "to": canonical,
                    }
                )
            continue
        after: dict[str, Any] = {"format": canonical}
        for name in EDITION_FIELDS:
            after[name] = _json(next((getattr(e, name) for e in members if getattr(e, name) is not None), None))
        after["narrator_ids"] = sorted({str(n) for e in members for n in narrators.get(e.id, ())})
        merges.append(
            {
                "work_id": str(work_id),
                "work_title": titles.get(work_id),
                "canonical_format": canonical,
                "survivor": _edition_state(survivor, narrators.get(survivor.id, ())),
                "losers": [_edition_state(loser, narrators.get(loser.id, ())) for loser in losers],
                "survivor_after": after,
                "history": _plan_history(
                    survivor, losers, [row for e in members for row in history_by_edition.get(e.id, ())]
                ),
            }
        )

    cell_renames: list[dict[str, Any]] = []
    unrecognised: Counter[tuple[str, str, str]] = Counter()
    unmappable: list[dict[str, Any]] = []
    for cell in format_cells:
        canonical = canonical_format(cell.value)
        if canonical is None:
            unrecognised[(cell.table, cell.column, cell.value)] += 1
            unmappable.append({"table": cell.table, "column": cell.column, "id": str(cell.id), "value": cell.value})
        elif canonical != cell.value:
            cell_renames.append(
                {"table": cell.table, "column": cell.column, "id": str(cell.id), "from": cell.value, "to": canonical}
            )
    null_formats = 0
    for edition in editions:
        if edition.format is None:
            null_formats += 1
        elif canonical_format(edition.format) is None:
            unrecognised[("editions", "format", edition.format)] += 1
            unmappable.append({"table": "editions", "column": "format", "id": str(edition.id), "value": edition.format})

    operations = {
        "edition_renames": sorted(renames, key=lambda r: r["edition_id"]),
        "edition_merges": sorted(merges, key=lambda m: (m["work_id"], m["canonical_format"])),
        "format_renames": sorted(cell_renames, key=lambda r: (r["table"], r["id"])),
    }
    context = {
        "editions_total": len(editions),
        "editions_with_null_format": null_formats,
        "unrecognised_formats": [
            {"table": table_name, "column": column_name, "value": value, "rows": rows}
            for (table_name, column_name, value), rows in sorted(unrecognised.items())
        ],
        "unmappable_rows": sorted(unmappable, key=lambda row: (row["table"], row["id"])),
    }
    return Plan(operations=operations, context=context)


def plan_sha256(operations: dict[str, list[dict[str, Any]]]) -> str:
    """SHA-256 of the operations in a canonical JSON form."""
    canonical = json.dumps(operations, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def summarize(plan: Plan) -> dict[str, Any]:
    """Counts of everything the plan would do and leave. No titles, notes or user ids."""
    operations = plan.operations
    merges = operations["edition_merges"]
    history = [entry for merge in merges for entry in merge["history"]]
    edition_changes: Counter[str] = Counter(f"{r['from']} -> {r['to']}" for r in operations["edition_renames"])
    for merge in merges:
        for edition in (merge["survivor"], *merge["losers"]):
            if edition["format"] != merge["canonical_format"]:
                edition_changes[f"{edition['format']} -> {merge['canonical_format']}"] += 1
    return {
        "edition_renames": len(operations["edition_renames"]),
        "edition_merges": len(merges),
        "editions_deleted_by_merge": sum(len(merge["losers"]) for merge in merges),
        "editions_by_format_change": dict(sorted(edition_changes.items())),
        "history_rows_repointed": sum(entry["action"] == "repoint" for entry in history),
        "history_rows_deleted_as_duplicate_reads": sum(entry["action"] == "delete" for entry in history),
        "history_rows_deleted_with_discarded_values": sum(
            entry["action"] == "delete" and bool(entry["discarded"]) for entry in history
        ),
        "narrator_links_added_to_survivors": sum(
            len(set(merge["survivor_after"]["narrator_ids"]) - set(merge["survivor"]["narrator_ids"]))
            for merge in merges
        ),
        "format_renames": dict(sorted(Counter(r["table"] for r in operations["format_renames"]).items())),
        **plan.context,
    }


def serialize_report(plan: Plan, *, generated_at: str, database: str) -> str:
    """Render the plan as the JSON file an operator reviews and `--apply` reads back."""
    payload = {
        "tool": TOOL_NAME,
        "format_version": FORMAT_VERSION,
        "generated_at": generated_at,
        "database": database,
        "vocabulary": list(CANONICAL_FORMATS),
        "summary": summarize(plan),
        "plan_sha256": plan_sha256(plan.operations),
        "operations": plan.operations,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


@dataclass(frozen=True)
class Report:
    """A reviewed report read back from disk."""

    generated_at: str
    database: str
    operations: dict[str, list[dict[str, Any]]]


_OPERATION_KINDS = ("edition_renames", "edition_merges", "format_renames")


def parse_report(report_text: str) -> Report:
    """Read back a report written by `serialize_report`.

    Args:
        report_text: The report file's contents.

    Returns:
        The report's operations and where and when they were planned.

    Raises:
        ReportError: The text is not a report from this tool and this vocabulary, or its
            operations do not match the hash written with them.
    """
    try:
        payload = json.loads(report_text)
    except json.JSONDecodeError as error:
        raise ReportError(f"the report is not valid JSON ({error})") from error
    if not isinstance(payload, dict) or payload.get("tool") != TOOL_NAME:
        raise ReportError(f"the file is not a format-cleanup report (expected tool {TOOL_NAME!r})")
    if payload.get("format_version") != FORMAT_VERSION or isinstance(payload.get("format_version"), bool):
        raise ReportError(f"unsupported report format version {payload.get('format_version')!r}")
    if payload.get("vocabulary") != list(CANONICAL_FORMATS):
        raise ReportError(
            f"the report was written for the formats {payload.get('vocabulary')!r}; "
            f"the vocabulary is now {list(CANONICAL_FORMATS)!r}"
        )
    for name in ("generated_at", "database", "plan_sha256"):
        if not isinstance(payload.get(name), str):
            raise ReportError(f"the report has no valid '{name}'")
    operations = payload.get("operations")
    if (
        not isinstance(operations, dict)
        or set(operations) != set(_OPERATION_KINDS)
        or not all(isinstance(operations[kind], list) for kind in _OPERATION_KINDS)
    ):
        raise ReportError("the report has no valid 'operations'")
    if plan_sha256(operations) != payload["plan_sha256"]:
        raise ReportError(
            "plan_sha256 does not match the operations in the report (sha256 mismatch): "
            "the file was edited after the dry run"
        )
    return Report(generated_at=payload["generated_at"], database=payload["database"], operations=operations)


def _keyed(kind: str, entries: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    if kind == "edition_renames":
        return {f"edition {e.get('edition_id')}": e for e in entries}
    if kind == "edition_merges":
        return {f"work {e.get('work_id')} format {e.get('canonical_format')}": e for e in entries}
    return {f"{e.get('table')} row {e.get('id')}": e for e in entries}


_KIND_LABELS = {
    "edition_renames": "edition rename",
    "edition_merges": "edition merge",
    "format_renames": "format rename",
}
# Shown to the reviewer; not part of what apply compares.
_UNCOMPARED = ("work_title",)


def _comparable(entry: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in entry.items() if name not in _UNCOMPARED}


def describe_differences(
    reported: dict[str, list[dict[str, Any]]], current: dict[str, list[dict[str, Any]]]
) -> list[str]:
    """Name every operation that differs between a reviewed report and a fresh plan.

    Args:
        reported: The report's operations.
        current: The operations planned from the database now.

    Returns:
        One line per differing operation; empty when the two plans are the same.
    """
    lines: list[str] = []
    for kind in _OPERATION_KINDS:
        then, now = _keyed(kind, reported[kind]), _keyed(kind, current[kind])
        label = _KIND_LABELS[kind]
        for key in sorted(then.keys() | now.keys()):
            if key not in now:
                lines.append(f"{label}, {key}: in the report but not planned now")
            elif key not in then:
                lines.append(f"{label}, {key}: planned now but not in the report")
            elif _comparable(then[key]) != _comparable(now[key]):
                changed = sorted(
                    name
                    for name in _comparable(then[key]).keys() | _comparable(now[key]).keys()
                    if then[key].get(name) != now[key].get(name)
                )
                lines.append(f"{label}, {key}: differs from the report in {', '.join(changed)}")
    return lines


def format_summary(summary: dict[str, Any]) -> str:
    """The printed summary: counts and format strings only — no titles, notes or user ids."""
    lines = [
        f"Editions in the catalog: {summary['editions_total']}",
        f"Editions to rename in place: {summary['edition_renames']}",
        f"Edition merges (one survivor each): {summary['edition_merges']}",
        f"Editions deleted by those merges: {summary['editions_deleted_by_merge']}",
    ]
    if summary["editions_by_format_change"]:
        lines.append("Editions by format change (renamed or merged away):")
        lines.extend(f"  {change}: {count}" for change, count in summary["editions_by_format_change"].items())
    lines += [
        f"Reading-history rows repointed to a survivor: {summary['history_rows_repointed']}",
        f"Reading-history rows deleted as the same read recorded twice: "
        f"{summary['history_rows_deleted_as_duplicate_reads']}",
        f"  of which a rating, note or start date differs and is discarded: "
        f"{summary['history_rows_deleted_with_discarded_values']}",
        f"Narrator links added to survivors: {summary['narrator_links_added_to_survivors']}",
    ]
    for table_object, column_name in FORMAT_COLUMNS:
        renamed = summary["format_renames"].get(table_object.name, 0)
        lines.append(f"{table_object.name}.{column_name} values to rename: {renamed}")
    lines.append(f"Editions with no format (untouched): {summary['editions_with_null_format']}")
    if summary["unrecognised_formats"]:
        lines.append(
            f"BLOCKED: {len(summary['unmappable_rows'])} row(s) hold a format that cannot be mapped. "
            "--apply will refuse until each is corrected (ids are in the report under summary.unmappable_rows):"
        )
        lines.extend(
            f"  {item['table']}.{item['column']} = {item['value']!r}: {item['rows']} row(s)"
            for item in summary["unrecognised_formats"]
        )
    else:
        lines.append("Formats the vocabulary does not recognise: none")
    return "\n".join(lines)


# --- SQL ------------------------------------------------------------------------------------


def editions_statement() -> Select:
    """Every edition, with the columns a merge combines."""
    return select(
        EDITIONS.c.id,
        EDITIONS.c.work_id,
        EDITIONS.c.format,
        EDITIONS.c.isbn_13,
        EDITIONS.c.page_count,
        EDITIONS.c.audio_minutes,
        EDITIONS.c.publication_date,
    )


def history_statement(edition_ids: Sequence[UUID]) -> Select:
    """Read events on the given editions."""
    return select(
        READING_HISTORY.c.id,
        READING_HISTORY.c.edition_id,
        READING_HISTORY.c.user_id,
        READING_HISTORY.c.date_started,
        READING_HISTORY.c.date_completed,
        READING_HISTORY.c.user_rating,
        READING_HISTORY.c.user_notes,
    ).where(READING_HISTORY.c.edition_id.in_(edition_ids))


def narrators_statement(edition_ids: Sequence[UUID]) -> Select:
    """Narrator links of the given editions."""
    return select(EDITION_NARRATORS.c.edition_id, EDITION_NARRATORS.c.narrator_id).where(
        EDITION_NARRATORS.c.edition_id.in_(edition_ids)
    )


def titles_statement(work_ids: Sequence[UUID]) -> Select:
    """Titles of the given works, for the report's reader."""
    return select(WORKS.c.id, WORKS.c.title).where(WORKS.c.id.in_(work_ids))


def format_cells_statement(table_object: TableClause, column_name: str) -> Select:
    """Rows of a table whose stored format is neither NULL nor already canonical."""
    stored = table_object.c[column_name]
    return select(table_object.c.id, stored.label("value")).where(stored.is_not(None), stored.not_in(CANONICAL_FORMATS))


# --- database -------------------------------------------------------------------------------


def _require_postgres(dialect_name: str) -> None:
    if dialect_name != "postgresql":
        raise CleanupRefusedError(
            f"this tool only runs against PostgreSQL (LOCK TABLE, READ ONLY transactions); got {dialect_name!r}"
        )


def database_label(engine: Engine) -> str:
    """Host, port and database name — no user name or password."""
    url = engine.url
    return f"{url.host}:{url.port}/{url.database}"


def check_references(connection: Connection) -> frozenset[tuple[str, str]]:
    """Refuse unless the foreign keys to `editions` and `reading_history` are the known ones.

    Returns:
        The tolerated-but-uncarried references (`UNCARRIED_REFERENCES`) that are present, as
        (table, column). Pass them to `refuse_uncarried_merges` once the plan is known.

    Raises:
        CleanupRefusedError: A table references one of them that this tool does not repoint,
            or an expected reference is gone.
    """
    uncarried: set[tuple[str, str]] = set()
    for referenced, expected in EXPECTED_REFERENCES.items():
        found = {
            (row.table_name, row.column_name) for row in connection.execute(REFERENCES_SQL, {"referenced": referenced})
        }
        uncarried |= found & UNCARRIED_REFERENCES[referenced]
        found -= UNCARRIED_REFERENCES[referenced]
        if found != expected:
            unknown = ", ".join(f"{t}.{c}" for t, c in sorted(found - expected)) or "none"
            missing = ", ".join(f"{t}.{c}" for t, c in sorted(expected - found)) or "none"
            raise CleanupRefusedError(
                f"the foreign keys referencing {referenced} are not the ones this tool handles "
                f"(not handled: {unknown}; expected but absent: {missing}). Merging or deleting rows "
                "could orphan or block on them; the tool needs updating first."
            )
    return frozenset(uncarried)


def refuse_uncarried_merges(connection: Connection, plan: Plan, uncarried: frozenset[tuple[str, str]]) -> None:
    """Refuse a merge that would delete an edition holding rows this tool does not carry.

    Args:
        connection: An open connection; this function only reads.
        plan: The plan about to be reported or applied.
        uncarried: What `check_references` returned.

    Raises:
        CleanupRefusedError: An edition the plan deletes has rows in one of the `uncarried`
            tables (style tags or a style scout record).
    """
    loser_ids = [UUID(loser["edition_id"]) for merge in plan.operations["edition_merges"] for loser in merge["losers"]]
    if not loser_ids:
        return
    held: list[str] = []
    for table_name, column_name in sorted(uncarried):
        reference = table(table_name, column(column_name, _UUID))
        rows = connection.execute(
            select(func.count()).select_from(reference).where(reference.c[column_name].in_(loser_ids))
        ).scalar_one()
        if rows:
            held.append(f"{rows} row(s) in {table_name}")
    if held:
        raise CleanupRefusedError(
            "an edition this plan would delete in a merge has style tags ("
            + ", ".join(held)
            + "): this tool does not move style tags to the surviving edition, so it will not merge. "
            "Nothing was changed."
        )


def load_plan(connection: Connection) -> Plan:
    """Read the rows the plan depends on and build it.

    Args:
        connection: An open connection; this function only reads.

    Returns:
        The plan for the database as this transaction sees it.
    """
    editions = [
        EditionRow(
            id=row.id,
            work_id=row.work_id,
            format=row.format,
            isbn_13=row.isbn_13,
            page_count=row.page_count,
            audio_minutes=row.audio_minutes,
            publication_date=row.publication_date,
        )
        for row in connection.execute(editions_statement())
    ]
    groups = group_editions(editions)
    merging = [edition.id for members in groups.values() if len(members) > 1 for edition in members]
    touched_works = sorted(
        {
            work_id
            for (work_id, canonical), members in groups.items()
            if len(members) > 1 or members[0].format != canonical
        },
        key=str,
    )

    narrators: dict[UUID, list[UUID]] = defaultdict(list)
    history: list[HistoryRow] = []
    if merging:
        for row in connection.execute(narrators_statement(merging)):
            narrators[row.edition_id].append(row.narrator_id)
        history = [
            HistoryRow(
                id=row.id,
                edition_id=row.edition_id,
                user_id=row.user_id,
                date_started=row.date_started,
                date_completed=row.date_completed,
                user_rating=row.user_rating,
                user_notes=row.user_notes,
            )
            for row in connection.execute(history_statement(merging))
        ]
    titles: dict[UUID, str | None] = {}
    if touched_works:
        titles = {row.id: row.title for row in connection.execute(titles_statement(touched_works))}
    cells = [
        FormatCell(table=table_object.name, column=column_name, id=row.id, value=row.value)
        for table_object, column_name in FORMAT_COLUMNS
        for row in connection.execute(format_cells_statement(table_object, column_name))
    ]
    return build_plan(editions, narrators=narrators, history=history, titles=titles, format_cells=cells)


def build_report_plan(connection: Connection) -> Plan:
    """Plan in a read-only snapshot.

    Args:
        connection: A connection with no transaction begun yet. This function makes that one
            transaction REPEATABLE READ and READ ONLY; the caller ends it.

    Returns:
        The plan.

    Raises:
        CleanupRefusedError: The database is not PostgreSQL, or its foreign keys are not the
            ones this tool handles.
        RuntimeError: The transaction did not become read-only.
    """
    _require_postgres(connection.dialect.name)
    connection.execute(READ_ONLY_SNAPSHOT)
    if connection.execute(TRANSACTION_READ_ONLY).scalar() != "on":
        raise RuntimeError("the dry-run transaction is not READ ONLY; refusing to continue")
    uncarried = check_references(connection)
    plan = load_plan(connection)
    refuse_uncarried_merges(connection, plan, uncarried)
    return plan


def _expect(what: str, result_rowcount: int, expected: int) -> None:
    if result_rowcount != expected:
        raise CleanupRefusedError(
            f"{what}: the statement touched {result_rowcount} row(s) where the plan needs {expected}; "
            "rolled back, nothing was changed"
        )


def _as_date(value: str | None) -> date | None:
    return None if value is None else date.fromisoformat(value)


def _typed(values: dict[str, Any], date_fields: Sequence[str]) -> dict[str, Any]:
    return {name: _as_date(value) if name in date_fields else value for name, value in values.items()}


def _execute_merge(connection: Connection, merge: dict[str, Any]) -> None:
    survivor_id = UUID(merge["survivor"]["edition_id"])
    loser_ids = [UUID(loser["edition_id"]) for loser in merge["losers"]]
    label = f"work {merge['work_id']} format {merge['canonical_format']}"

    # Duplicates go first: a repoint onto the survivor must never meet the row it duplicates.
    doomed = [UUID(e["history_id"]) for e in merge["history"] if e["action"] == "delete"]
    if doomed:
        deleted = connection.execute(
            delete(READING_HISTORY).where(
                READING_HISTORY.c.id.in_(doomed), READING_HISTORY.c.edition_id.in_([survivor_id, *loser_ids])
            )
        )
        _expect(f"{label}, duplicate reads", deleted.rowcount, len(doomed))
    for entry in merge["history"]:
        if entry["action"] == "delete":
            continue
        values = {"edition_id": survivor_id, **_typed(entry.get("set", {}), ("date_started",))}
        updated = connection.execute(
            update(READING_HISTORY)
            .where(
                READING_HISTORY.c.id == UUID(entry["history_id"]),
                READING_HISTORY.c.edition_id == UUID(entry["edition_id"]),
            )
            .values(**values)
        )
        _expect(f"{label}, read {entry['history_id']}", updated.rowcount, 1)

    missing_links = sorted(set(merge["survivor_after"]["narrator_ids"]) - set(merge["survivor"]["narrator_ids"]))
    if missing_links:
        connection.execute(
            insert(EDITION_NARRATORS),
            [{"edition_id": survivor_id, "narrator_id": UUID(narrator_id)} for narrator_id in missing_links],
        )
    loser_links = sum(len(loser["narrator_ids"]) for loser in merge["losers"])
    unlinked = connection.execute(delete(EDITION_NARRATORS).where(EDITION_NARRATORS.c.edition_id.in_(loser_ids)))
    _expect(f"{label}, losers' narrator links", unlinked.rowcount, loser_links)

    removed = connection.execute(delete(EDITIONS).where(EDITIONS.c.id.in_(loser_ids)))
    _expect(f"{label}, loser editions", removed.rowcount, len(loser_ids))

    after = merge["survivor_after"]
    values = {
        "format": after["format"],
        **_typed({name: after[name] for name in EDITION_FIELDS}, ("publication_date",)),
    }
    survived = connection.execute(update(EDITIONS).where(EDITIONS.c.id == survivor_id).values(**values))
    _expect(f"{label}, survivor", survived.rowcount, 1)


def execute_operations(connection: Connection, operations: dict[str, list[dict[str, Any]]]) -> None:
    """Write every planned operation.

    Args:
        connection: A connection inside the transaction that holds the table locks.
        operations: The plan to write.

    Raises:
        CleanupRefusedError: A statement did not touch exactly the rows the plan names.
    """
    for merge in operations["edition_merges"]:
        _execute_merge(connection, merge)

    rename_edition = (
        update(EDITIONS)
        .where(EDITIONS.c.id == bindparam("target_id"), EDITIONS.c.format == bindparam("old_format"))
        .values(format=bindparam("new_format"))
    )
    for rename in operations["edition_renames"]:
        renamed = connection.execute(
            rename_edition,
            {"target_id": UUID(rename["edition_id"]), "old_format": rename["from"], "new_format": rename["to"]},
        )
        _expect(f"edition {rename['edition_id']}", renamed.rowcount, 1)

    tables = {table_object.name: (table_object, column_name) for table_object, column_name in FORMAT_COLUMNS}
    for rename in operations["format_renames"]:
        table_object, column_name = tables[rename["table"]]
        renamed = connection.execute(
            update(table_object)
            .where(table_object.c.id == UUID(rename["id"]), table_object.c[column_name] == rename["from"])
            .values({column_name: rename["to"]})
        )
        _expect(f"{rename['table']} row {rename['id']}", renamed.rowcount, 1)


def apply_report(connection: Connection, report: Report) -> dict[str, Any]:
    """Apply exactly the reviewed operations, or refuse.

    Args:
        connection: A connection whose transaction the caller commits on return and rolls
            back on any exception.
        report: The reviewed report.

    Returns:
        The summary of what was written.

    Raises:
        UnmappableFormatsError: A stored format cannot be mapped to one of the four. Nothing
            was written.
        DriftError: The plan for the database now differs from the report. Nothing was written.
        CleanupRefusedError: The database is not PostgreSQL, the tables could not be locked
            in time, its foreign keys are not the ones this tool handles, a statement did not
            touch exactly its planned rows, or something was still left to do afterwards.
    """
    _require_postgres(connection.dialect.name)
    connection.execute(LOCK_TIMEOUT)
    try:
        connection.execute(LOCK_TABLES)
    except OperationalError as error:
        if getattr(error.orig, "pgcode", None) not in LOCK_FAILURES:
            raise
        raise CleanupRefusedError(
            "could not lock the tables: another session held a conflicting lock for longer than the lock "
            "timeout, or the two deadlocked. Nothing was changed; run the apply again."
        ) from error
    uncarried = check_references(connection)

    plan = load_plan(connection)
    refuse_uncarried_merges(connection, plan, uncarried)
    if plan.unmappable:
        raise UnmappableFormatsError(plan.unmappable)
    differences = describe_differences(report.operations, plan.operations)
    if differences:
        raise DriftError(differences)
    # Equal to the report in everything but the titles shown to the reviewer.
    execute_operations(connection, plan.operations)

    remaining = load_plan(connection).operations
    if any(remaining[kind] for kind in _OPERATION_KINDS):
        raise CleanupRefusedError(
            "after applying, the plan was not empty: "
            + ", ".join(f"{len(remaining[kind])} {_KIND_LABELS[kind]}(s)" for kind in _OPERATION_KINDS)
            + "; rolled back, nothing was changed"
        )
    return summarize(plan)


# --- CLI ------------------------------------------------------------------------------------


def _dry_run(engine: Engine, report_path: Path) -> None:
    if report_path.exists():
        raise CleanupRefusedError(
            f"{report_path} already exists; choose a new --report path (reports are never overwritten)"
        )
    with engine.connect() as connection:
        plan = build_report_plan(connection)
        connection.rollback()

    generated_at = datetime.now(UTC).isoformat()
    database = database_label(engine)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # "x": a file that appeared since the check above is still never overwritten.
        with report_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(serialize_report(plan, generated_at=generated_at, database=database))
    except FileExistsError as error:
        raise CleanupRefusedError(f"{report_path} already exists; choose a new --report path") from error

    print("GH #81 format cleanup - dry run (nothing was changed)")
    print(f"Database: {database}")
    print(f"Generated at: {generated_at}")
    print(format_summary(summarize(plan)))
    print(f"Report written to: {report_path}")
    print("Review it, then apply exactly this report with: --apply --report <that path>")


def _apply(engine: Engine, report_path: Path) -> None:
    try:
        report_text = report_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ReportError(f"cannot read the report at {report_path}: {error}") from error
    report = parse_report(report_text)

    print("GH #81 format cleanup - apply")
    target = database_label(engine)
    print(f"Database: {target}")
    print(f"Report: {report_path} generated at {report.generated_at} against {report.database}")
    if target != report.database:
        # Not a refusal: one database is reachable under several addresses (proxy port,
        # host alias) and two under the same one, so the address proves nothing either way.
        # The plan comparison is what ties the report to this database.
        print(
            f"NOTE: the report was generated against {report.database}, not {target}. "
            "The whole plan is still compared with this database."
        )
    with engine.connect() as connection:
        summary = apply_report(connection, report)
        connection.commit()

    if not any(report.operations[kind] for kind in _OPERATION_KINDS):
        print("The report lists no operations and none are planned now: nothing to do.")
        return
    print("APPLIED exactly the reported plan:")
    print(format_summary(summary))


def main(argv: list[str] | None = None) -> int:
    """Operator entry point.

    Args:
        argv: Command-line arguments; defaults to `sys.argv[1:]`.

    Returns:
        0 when the run did what was asked, 1 when it refused (nothing was changed).
    """
    parser = argparse.ArgumentParser(
        description=(
            "GH #81: collapse stored book formats to "
            f"{', '.join(CANONICAL_FORMATS)}, merging a work's editions that become the same format. "
            "Dry run by default."
        )
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Write the report and change nothing (the default when --apply is absent).",
    )
    mode.add_argument("--apply", action="store_true", help="Apply exactly the plan in --report; refuse on any drift.")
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
    except CleanupRefusedError as refusal:
        print(f"REFUSED: {refusal}")
        return 1
    finally:
        engine.dispose()
    return 0
