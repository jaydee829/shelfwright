"""Queue the fill for every empty edition a reader chose (GH #304).

Before PR #307 an edition made for a reader's format (at Start reading, or when a read was
logged) was created with no details and nothing fetched them. #307 queues the fill for new
ones; this tool finds the ones already there, and any whose fill was lost since
(`enrichment/edition_fill.py` lists how that happens), and queues the same task for each:
POST /internal/complete-edition/<work_id>?format=<format> on the enrichment queue.

WHAT THE FILL CAN REPLACE, and so what is planned. The fill is `two_phase.complete_edition`,
which writes through `persist.merge_edition_and_narrators`. On an edition that exists it
sets `isbn_13`, `page_count` and `audio_minutes` to the scouted value whenever the scouts
return one (`edition.isbn_13 = isbn_13 or edition.isbn_13`): a stored ISBN, page count or
length IS replaced. A stored publication date is never replaced, and narrators are only
added. So the plan holds only editions where all three replaceable columns are NULL; an
edition with any of them is never queued by this tool, whatever a report says.

Classes (the report states them too). "Reader-chosen": the edition has a `reading_history`
row, or a `to_read` row in state 'reading' names its work and format.

- `empty` (PLANNED): reader-chosen, `isbn_13`, `page_count` and `audio_minutes` all NULL,
  the edition has a format and its work has an Author credit.
- `audiobook_without_narrator` (report only): a reader-chosen audiobook with no narrator
  that has an ISBN, page count or length. A fill could add the narrator and could also
  replace what it has.
- `empty_unfillable` (report only): empty and reader-chosen, but the pass would answer
  "missing" (no format, or a work with no Author credit) and the queue would only redeliver it.
- `reading_format_without_edition` (report only): a work and format some reader is reading
  now, with no edition in that format. The fill needs the edition to exist, and this tool
  never writes to the database. The edition is created, and its fill queued, when that
  reader logs the read (`two_phase.add_read_event`), or puts the book back and starts it again.

Workflow: a dry run writes a JSON report (never overwritten) and prints its SHA-256. The
owner reviews it. `--apply --report <it> --expect-report-sha256 <sha>` reads the database
again and queues a fill for an edition only when it is in the report AND is `empty` at that
moment on the same work and format. A reported edition that no longer is (filled, moved,
gone) is dropped and listed as stale; an edition that is empty now and is not in the report
is listed and NOT queued (a reader may have made it a second ago, and its own fill is on
its way; it was not reviewed). The apply does less than the report on drift, never more.
`--limit N` on the dry run plans only the first N `empty` editions, in the read's order,
and lists the rest: a small first apply, with the gate unchanged.

PACING (the sweep of 2026-12-25; the arithmetic is at "pacing" below). The apply does not
queue its fills to run together: it gives each a start time, one every `--interval-seconds`
(default 30), and Cloud Tasks holds each task until then. The apply itself still ends in
seconds; it prints the schedule, with the time of the last fill, before it queues. The
report, its SHA-256 pin and the still-empty check are what they were: the interval is a
flag of the run, not part of the report, and the dry run prints how long its plan takes.

THE TIME BETWEEN THE CHECK AND THE RUN. The still-empty check is made once, when the apply
runs; a scheduled fill runs up to (fills - 1) x interval later (17 minutes for 35 at the
default; it was seconds). In that time:
- another fill can land on the edition (a reader's history format edit onto it queues the
  same pass), or an operator can repair it by hand. The scheduled task then runs the pass
  again and replaces that ISBN, page count or length with what its own sources return. The
  same pass gets the same answer; a hand-made value can be replaced. To keep one, delete
  the task (the runbook has the command);
- the edition or its work can be deleted or merged away: the pass reads both again when it
  runs, answers "missing" and writes nothing;
- the title or an Author credit can be corrected: the pass scouts under what is stored then;
- Hardcover can stop answering: the pass stores nothing and is delivered again (below).
It is still safe because the gate decides WHICH editions get a fill, and that is unchanged:
only reviewed editions that were empty when the apply ran. What a task does when it runs
was never fixed by the check: it is the app's own fill, which reads the database again and
does what it does for every caller. The longer wait adds no new kind of outcome; it makes
the first case above and a doubled task (an apply repeated before the schedule has run
out) more likely than they were at a window of seconds.

The database is only read, in both modes, in a REPEATABLE READ, READ ONLY transaction.
Every statement names its columns through `table()` constructs; no ORM model is loaded.

The enqueue is the app's own (`tasks.enqueue_edition_completion`), reached through the
attribute on `enrichment.edition_fill` that the eval harness replaces for a run
(`evals.suite.recording_enrichment`) and that test/conftest.py leaves without a queue. The
apply refuses when that attribute has been replaced, and when any of CLOUD_TASKS_QUEUE,
ENRICH_TARGET_BASE_URL, ENRICH_INVOKER_SA or ENRICH_OIDC_AUDIENCE is unset: the app's
enqueue would default the audience to the task's own URL, which the receiver refuses.
Tasks carry no reader: the report holds counts of readers and nothing that names one.

WHAT A QUEUED FILL SETS OFF. This tool writes nothing; its tasks do.
- Any format: the catalog sources are asked and the edition gets what they return.
- An audiobook: also one grounded model call for narrators and length (two when the
  schema is refused and the prompt form is tried), and narrator rows and links.
- An audiobook whose fill answered "done": `two_phase.complete_edition` then requests the
  evidence style scout for the work (`STYLE_SCOUT_MODE=tags`, the default), a second task
  with no reader. It scouts every subject of the work that has no scout record (the work,
  its audiobook edition, each author, each narrator, the ones just added included), up to
  eight model calls a subject (`enrichment/style_scout.py`), and writes style tags and
  scout records. With one author and one narrator that is at most 4 subjects: 32 calls,
  34 with the fill's own. That is wanted (a narrator with no style is where #304 began),
  and it is the sweep's real cost: the dry run prints the planned audiobooks on a line of
  their own so it can be multiplied out.
- With no reader in context no usage row is written (`usage.record_llm_call` drops it):
  the receiver checks only the global daily budget before each task, and none of these
  calls counts toward it or is metered.

Residuals:
- Between the apply's read and a task's run (up to the length of the schedule; a day more
  when the task arrives over the global budget and is deferred) another writer can fill the
  edition; the task then replaces that ISBN, page count or length with its own scouts'
  values. That is the fill's behaviour for every caller, not something this tool adds.
- An apply run twice before the first run's tasks have executed queues each edition twice,
  and with scheduled fills that is any time before the last fill's printed start time (plus
  6 to 15 minutes for one that is delivered again; the queue listing no complete-edition
  task is the sure sign). The second task repeats the first:
  the same scouts, merged onto the same edition.
- An edition whose fill answered "empty" (no source knows it, or Hardcover has no such book
  and every other source failed at that moment) is still empty: every re-apply of the same
  report queues it again, and the next dry run plans it again. For an audiobook each repeat
  is its model call again. So is an edition whose fill was given up because Hardcover did
  not answer (`gave_up` with reason `hardcover_unavailable` in the completion line), but
  that fill made no model call.
- An enqueue that fails after its request was accepted (the 5 s deadline, a lost answer)
  leaves a task the apply cannot see; it reports that row as "may or may not have been
  queued" and stops.
- A fill that gets an ISBN from a lower-priority source takes the edition out of `empty`
  for good; this tool never plans it again. Since the sweep of 2026-12-25 that no longer
  happens while Hardcover is not answering (rate-limited, down, its key refused: the fill
  stores nothing, `two_phase.EDITION_FILL_MUST_ANSWER`). It still happens when Hardcover
  answers that it has no such book, or refuses the query, and another source has one.
- "Empty" is NULL: an `isbn_13` of '' or a count of 0 reads as detailed and is never planned.
- Nothing ties DATABASE_URL to the service behind ENRICH_TARGET_BASE_URL; the apply prints
  both, and all four queue settings, before it queues. Any of them can come from a .env
  file in the working directory (`db/session.py` loads it) when the shell does not set it;
  an empty value is refused, an absent one is filled from that file.
- Only edition, work and format are compared between dry run and apply: a title or author
  corrected in between is not drift, and the task scouts under the new one.
- A task for a work that is deleted or merged away before it runs answers 404 and is
  redelivered five times, each one short read; the endpoint gives up the sixth redelivery.
- The enqueue was never run against Cloud Tasks from an operator's shell before this tool:
  the credentials it needs are in docs/runbooks/edition-fill-sweep-304.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from sqlalchemy import Date, Integer, String, column, func, literal_column, or_, select, table
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.sql import Select

from agentic_librarian.core.formats import CANONICAL_FORMATS
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import edition_fill, tasks
from agentic_librarian.etl import report_store
from agentic_librarian.etl.merge_repair import (
    READ_ONLY_SNAPSHOT,
    TRANSACTION_READ_ONLY,
    RepairRefusedError,
    ReportError,
    check_report_pin,
    location,
)

TOOL_NAME = "edition-fill-sweep-304"
FORMAT_VERSION = 1

EMPTY = "empty"
AUDIOBOOK_WITHOUT_NARRATOR = "audiobook_without_narrator"
EMPTY_UNFILLABLE = "empty_unfillable"
READING_FORMAT_WITHOUT_EDITION = "reading_format_without_edition"

CLASSES = {
    "reader_chosen": (
        "An edition with at least one reading_history row, or whose work and format a to_read row in state "
        "'reading' names. Only reader-chosen editions are looked at."
    ),
    EMPTY: (
        "PLANNED. Reader-chosen; isbn_13, page_count and audio_minutes are all NULL; the edition has a format and "
        "its work has an Author credit. The fill can replace only those three columns, so on these it replaces "
        "nothing. A publication date (never replaced) or narrators (only added to) do not keep an edition out."
    ),
    AUDIOBOOK_WITHOUT_NARRATOR: (
        "REPORT ONLY. A reader-chosen audiobook with no narrator that has an ISBN, page count or length. A fill "
        "could add the narrator and could also replace the values it has, so it is not queued."
    ),
    EMPTY_UNFILLABLE: (
        "REPORT ONLY. Reader-chosen and empty, but the fill would answer 'missing': the edition has no format, or "
        "its work has no Author credit."
    ),
    READING_FORMAT_WITHOUT_EDITION: (
        "REPORT ONLY. A work and format that a to_read row in state 'reading' names, where the work has no "
        "edition in that format. The fill needs the edition, and this tool does not write to the database. The "
        "edition is created and its fill queued when the reader logs the read, or puts the book back and starts "
        "it again."
    ),
}

# The four settings the app's enqueue reads (enrichment/tasks.py). The audience is required
# here although the enqueue has a default for it: that default is the task's own URL, and
# the receiver only accepts its one configured audience (api/internal.py).
QUEUE_ENV = ("CLOUD_TASKS_QUEUE", "ENRICH_TARGET_BASE_URL", "ENRICH_INVOKER_SA", "ENRICH_OIDC_AUDIENCE")

# Only the columns this tool reads.
_ID = PG_UUID(as_uuid=True)
EDITIONS = table(
    "editions",
    column("id", _ID),
    column("work_id", _ID),
    column("format", String),
    column("isbn_13", String),
    column("page_count", Integer),
    column("audio_minutes", Integer),
    column("publication_date", Date),
)
WORKS = table("works", column("id", _ID), column("title", String))
READING_HISTORY = table("reading_history", column("edition_id", _ID), column("user_id", _ID))
TO_READ = table(
    "to_read", column("work_id", _ID), column("user_id", _ID), column("state", String), column("format", String)
)
EDITION_NARRATORS = table("edition_narrators", column("edition_id", _ID))
WORK_CONTRIBUTORS = table("work_contributors", column("work_id", _ID), column("role", String))

_ONE = literal_column("1")


@dataclass(frozen=True)
class EditionState:
    """One reader-chosen edition as a read of the database saw it. Readers are counts."""

    edition_id: str
    work_id: str
    title: str | None
    format: str | None
    isbn_13: str | None
    page_count: int | None
    audio_minutes: int | None
    publication_date: date | None
    narrators: int
    work_has_author: bool
    readers_with_history: int
    readers_reading_now: int


@dataclass(frozen=True)
class ReadingGap:
    """A work and format being read now with no edition in that format."""

    work_id: str
    title: str | None
    format: str
    readers: int


@dataclass(frozen=True)
class Snapshot:
    """What one read-only transaction saw.

    Attributes:
        editions: Every reader-chosen edition.
        reading_gaps: Formats being read now that have no edition.
        read_at: The database's own clock when the transaction began (`now()`); None when
            it gave no time with a zone. The apply counts its schedule from it (see "pacing").
    """

    editions: tuple[EditionState, ...]
    reading_gaps: tuple[ReadingGap, ...]
    read_at: datetime | None = None


@dataclass(frozen=True)
class PlannedRow:
    """One planned fill: what the apply compares with the database and sends to the queue."""

    edition_id: str
    work_id: str
    format: str


@dataclass(frozen=True)
class Report:
    """The part of a reviewed report the apply consumes."""

    generated_at: str
    database: str
    planned: tuple[PlannedRow, ...]


@dataclass(frozen=True)
class Comparison:
    """A reviewed plan against the database now.

    Attributes:
        queue: Reported rows that are still `empty` on the same work and format.
        stale: (reported row, why it is no longer planned).
        new: Editions that are `empty` now and are not in the report.
    """

    queue: tuple[PlannedRow, ...]
    stale: tuple[tuple[PlannedRow, str], ...]
    new: tuple[EditionState, ...]


# --- the classes ----------------------------------------------------------------------------------


def classify(edition: EditionState) -> str | None:
    """The class of a reader-chosen edition, or None when it has details and is left alone."""
    if edition.isbn_13 is None and edition.page_count is None and edition.audio_minutes is None:
        if edition.format is None or not edition.work_has_author:
            return EMPTY_UNFILLABLE
        return EMPTY
    if edition.format == "audiobook" and edition.narrators == 0:
        return AUDIOBOOK_WITHOUT_NARRATOR
    return None


def missing(edition: EditionState) -> list[str]:
    """What the edition lacks for its format: of isbn, pages (length for an audiobook), date, narrators."""
    audiobook = edition.format == "audiobook"
    lacks = [
        ("isbn", edition.isbn_13 is None),
        ("length", audiobook and edition.audio_minutes is None),
        ("pages", not audiobook and edition.page_count is None),
        ("date", edition.publication_date is None),
        ("narrators", audiobook and edition.narrators == 0),
    ]
    return [name for name, lacking in lacks if lacking]


def replaceable(edition: EditionState) -> list[str]:
    """The stored values a fill could replace: of isbn, pages, length."""
    holds = [
        ("isbn", edition.isbn_13 is not None),
        ("pages", edition.page_count is not None),
        ("length", edition.audio_minutes is not None),
    ]
    return [name for name, held in holds if held]


def _unfillable_reason(edition: EditionState) -> str:
    return "the edition has no format" if edition.format is None else "the work has no Author credit"


# --- the SQL --------------------------------------------------------------------------------------


def _reading_now_in_this_format():
    return (
        TO_READ.c.work_id == EDITIONS.c.work_id,
        TO_READ.c.format == EDITIONS.c.format,
        TO_READ.c.state == "reading",
    )


def chosen_editions_statement() -> Select:
    """Every reader-chosen edition, with what classifies it and the work title for the reviewer."""
    has_history = (
        select(_ONE)
        .select_from(READING_HISTORY)
        .where(READING_HISTORY.c.edition_id == EDITIONS.c.id)
        .correlate(EDITIONS)
        .exists()
    )
    being_read = select(_ONE).select_from(TO_READ).where(*_reading_now_in_this_format()).correlate(EDITIONS).exists()
    narrators = (
        select(func.count())
        .select_from(EDITION_NARRATORS)
        .where(EDITION_NARRATORS.c.edition_id == EDITIONS.c.id)
        .correlate(EDITIONS)
        .scalar_subquery()
    )
    work_has_author = (
        select(_ONE)
        .select_from(WORK_CONTRIBUTORS)
        .where(WORK_CONTRIBUTORS.c.work_id == EDITIONS.c.work_id, WORK_CONTRIBUTORS.c.role == "Author")
        .correlate(EDITIONS)
        .exists()
    )
    readers_with_history = (
        select(func.count(READING_HISTORY.c.user_id.distinct()))
        .where(READING_HISTORY.c.edition_id == EDITIONS.c.id)
        .correlate(EDITIONS)
        .scalar_subquery()
    )
    readers_reading_now = (
        select(func.count(TO_READ.c.user_id.distinct()))
        .where(*_reading_now_in_this_format())
        .correlate(EDITIONS)
        .scalar_subquery()
    )
    return (
        select(
            EDITIONS.c.id,
            EDITIONS.c.work_id,
            WORKS.c.title,
            EDITIONS.c.format,
            EDITIONS.c.isbn_13,
            EDITIONS.c.page_count,
            EDITIONS.c.audio_minutes,
            EDITIONS.c.publication_date,
            narrators.label("narrators"),
            work_has_author.label("work_has_author"),
            readers_with_history.label("readers_with_history"),
            readers_reading_now.label("readers_reading_now"),
        )
        .select_from(EDITIONS.outerjoin(WORKS, WORKS.c.id == EDITIONS.c.work_id))
        .where(or_(has_history, being_read))
        .order_by(WORKS.c.title, EDITIONS.c.work_id, EDITIONS.c.format, EDITIONS.c.id)
    )


def reading_gaps_statement() -> Select:
    """Each (work, format) being read now for which the work has no edition in that format."""
    has_edition = (
        select(_ONE)
        .select_from(EDITIONS)
        .where(EDITIONS.c.work_id == TO_READ.c.work_id, EDITIONS.c.format == TO_READ.c.format)
        .correlate(TO_READ)
        .exists()
    )
    return (
        select(
            TO_READ.c.work_id,
            WORKS.c.title,
            TO_READ.c.format,
            func.count(TO_READ.c.user_id.distinct()).label("readers"),
        )
        .select_from(TO_READ.outerjoin(WORKS, WORKS.c.id == TO_READ.c.work_id))
        .where(TO_READ.c.state == "reading", TO_READ.c.format.is_not(None), ~has_edition)
        .group_by(TO_READ.c.work_id, WORKS.c.title, TO_READ.c.format)
        .order_by(WORKS.c.title, TO_READ.c.work_id, TO_READ.c.format)
    )


def clock_statement() -> Select:
    """The database's clock: `now()`, the time the transaction began. No table is read."""
    return select(func.now())


def read_snapshot(connection: Connection) -> Snapshot:
    """Run the two reads on `connection`, and read its clock (the caller owns its transaction)."""
    editions = tuple(
        EditionState(
            edition_id=str(row.id),
            work_id=str(row.work_id),
            title=row.title,
            format=row.format,
            isbn_13=row.isbn_13,
            page_count=row.page_count,
            audio_minutes=row.audio_minutes,
            publication_date=row.publication_date,
            narrators=row.narrators,
            work_has_author=bool(row.work_has_author),
            readers_with_history=row.readers_with_history,
            readers_reading_now=row.readers_reading_now,
        )
        for row in connection.execute(chosen_editions_statement())
    )
    gaps = tuple(
        ReadingGap(work_id=str(row.work_id), title=row.title, format=row.format, readers=row.readers)
        for row in connection.execute(reading_gaps_statement())
    )
    read_at = connection.execute(clock_statement()).scalar()
    if not (isinstance(read_at, datetime) and read_at.tzinfo is not None):
        read_at = None
    return Snapshot(editions=editions, reading_gaps=gaps, read_at=read_at)


def load_snapshot(engine: Engine) -> Snapshot:
    """Read the database once, in a transaction Postgres itself refuses to write in. The
    tool's only access to the database, in both modes.

    Raises:
        RepairRefusedError: The transaction did not become READ ONLY; nothing was read.
    """
    with engine.connect() as connection:
        try:
            connection.execute(READ_ONLY_SNAPSHOT)
            if connection.execute(TRANSACTION_READ_ONLY).scalar() != "on":
                raise RepairRefusedError("the transaction is not READ ONLY; nothing was read")
            return read_snapshot(connection)
        finally:
            connection.rollback()


# --- the report -----------------------------------------------------------------------------------


def plan_sha256(rows: Iterable[PlannedRow]) -> str:
    """SHA-256 over the planned fills: what an apply consumes."""
    tokens = sorted([EMPTY, row.edition_id, row.work_id, row.format] for row in rows)
    return hashlib.sha256(json.dumps(tokens, separators=(",", ":")).encode("utf-8")).hexdigest()


def _readers(edition: EditionState) -> dict[str, int]:
    return {
        "readers_with_history": edition.readers_with_history,
        "readers_reading_now": edition.readers_reading_now,
    }


def _identity(edition: EditionState) -> dict[str, str | None]:
    return {
        "edition_id": edition.edition_id,
        "work_id": edition.work_id,
        "title": edition.title,
        "format": edition.format,
    }


def _reviewed(edition: EditionState) -> dict:
    """What a reviewer needs to see of an `empty` edition. `narrators` and `has_date` show what
    it already holds: a fill adds to the narrators and keeps the date. None of this is in the
    plan hash, which covers what the apply consumes (class, edition, work, format); the pin on
    the file's bytes covers it all."""
    return {
        **_identity(edition),
        "missing": missing(edition),
        "narrators": edition.narrators,
        "has_date": edition.publication_date is not None,
        **_readers(edition),
    }


def _payload(snapshot: Snapshot, *, generated_at: str, database: str, limit: int | None = None) -> dict:
    by_class: dict[str | None, list[EditionState]] = {}
    for edition in snapshot.editions:
        by_class.setdefault(classify(edition), []).append(edition)
    # In the read's order (title, work, format, edition id), so a limited run is the same
    # first N for as long as the catalog does not change.
    every_empty = by_class.get(EMPTY, [])
    planned = every_empty if limit is None else every_empty[:limit]
    not_planned = every_empty[len(planned) :]
    narratorless = by_class.get(AUDIOBOOK_WITHOUT_NARRATOR, [])
    unfillable = by_class.get(EMPTY_UNFILLABLE, [])
    return {
        "tool": TOOL_NAME,
        "format_version": FORMAT_VERSION,
        "generated_at": generated_at,
        "database": database,
        "action": (
            "--apply queues POST /internal/complete-edition/<work_id>?format=<format> for each edition under "
            "'planned' that is still empty then. Nothing under 'report_only' or 'not_planned_this_run' is queued. "
            "This tool does not write to the database; the queued fills do, and an audiobook's fill also starts "
            "the style scout of its work."
        ),
        # --limit N: only the first N `empty` editions are planned; the rest are listed under
        # 'not_planned_this_run' and a later dry run plans them. null: no limit.
        "limit": limit,
        "classes": CLASSES,
        "summary": {
            "reader_chosen_editions": len(snapshot.editions),
            "planned": len(planned),
            "planned_by_format": dict(sorted(Counter(edition.format for edition in planned).items())),
            "planned_audiobooks": sum(1 for edition in planned if edition.format == "audiobook"),
            "not_planned_this_run": len(not_planned),
            AUDIOBOOK_WITHOUT_NARRATOR: len(narratorless),
            EMPTY_UNFILLABLE: len(unfillable),
            READING_FORMAT_WITHOUT_EDITION: len(snapshot.reading_gaps),
            # Left alone like every detailed edition; counted so the reviewer knows they exist.
            "detailed_with_gaps_not_planned": sum(1 for edition in by_class.get(None, []) if missing(edition)),
        },
        "plan_sha256": plan_sha256(PlannedRow(e.edition_id, e.work_id, e.format) for e in planned),
        "planned": [{"class": EMPTY, **_reviewed(edition)} for edition in planned],
        "not_planned_this_run": [_reviewed(edition) for edition in not_planned],
        "report_only": {
            AUDIOBOOK_WITHOUT_NARRATOR: [
                {
                    **_identity(edition),
                    "missing": missing(edition),
                    "a_fill_could_replace": replaceable(edition),
                    **_readers(edition),
                }
                for edition in narratorless
            ],
            EMPTY_UNFILLABLE: [
                {**_identity(edition), "reason": _unfillable_reason(edition), **_readers(edition)}
                for edition in unfillable
            ],
            READING_FORMAT_WITHOUT_EDITION: [
                {"work_id": gap.work_id, "title": gap.title, "format": gap.format, "readers": gap.readers}
                for gap in snapshot.reading_gaps
            ],
        },
    }


def serialize_report(snapshot: Snapshot, *, generated_at: str, database: str, limit: int | None = None) -> str:
    """The JSON file the owner reviews and `--apply` reads back. `limit` plans only the first
    `limit` empty editions."""
    payload = _payload(snapshot, generated_at=generated_at, database=database, limit=limit)
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _canonical_uuid(value: object, what: str) -> str:
    try:
        canonical = str(UUID(value)) if isinstance(value, str) else None
    except ValueError:
        canonical = None
    if canonical is None or canonical != value:
        raise ReportError(f"{what} is not a UUID in canonical form: {value!r}")
    return canonical


def _parse_row(index: int, raw: object) -> PlannedRow:
    where = f"planned row {index}"
    if not isinstance(raw, dict):
        raise ReportError(f"{where} is not an object")
    if raw.get("class") != EMPTY:
        raise ReportError(f"{where} has class {raw.get('class')!r}; only 'empty' editions are ever queued")
    fmt = raw.get("format")
    if fmt not in CANONICAL_FORMATS:
        raise ReportError(f"{where} format {fmt!r} is not a format the catalog stores")
    return PlannedRow(
        edition_id=_canonical_uuid(raw.get("edition_id"), f"{where} edition_id"),
        work_id=_canonical_uuid(raw.get("work_id"), f"{where} work_id"),
        format=fmt,
    )


def parse_report(report_text: str) -> Report:
    """Read back a report written by `serialize_report`.

    Raises:
        ReportError: The text is not a report from this tool, or its planned rows are not
            the ones it was written with.
    """
    try:
        payload = json.loads(report_text)
    except json.JSONDecodeError as error:
        raise ReportError(f"the report is not valid JSON ({error})") from error
    if not isinstance(payload, dict) or payload.get("tool") != TOOL_NAME:
        raise ReportError(f"the file is not an edition-fill sweep report (expected tool {TOOL_NAME!r})")
    version = payload.get("format_version")
    if version != FORMAT_VERSION or isinstance(version, bool):
        raise ReportError(f"unsupported report format version {version!r}")
    for name, kind in (
        ("generated_at", str),
        ("database", str),
        ("planned", list),
        ("summary", dict),
        ("plan_sha256", str),
    ):
        if not isinstance(payload.get(name), kind):
            raise ReportError(f"the report has no valid '{name}'")

    planned = tuple(_parse_row(index, raw) for index, raw in enumerate(payload["planned"]))
    repeated = sorted(eid for eid, count in Counter(row.edition_id for row in planned).items() if count > 1)
    if repeated:
        raise ReportError(f"edition ids listed more than once: {', '.join(repeated)}")
    counted = payload["summary"].get("planned")
    if counted != len(planned):
        raise ReportError(f"summary.planned is {counted!r} but the report lists {len(planned)}")
    if payload["plan_sha256"] != plan_sha256(planned):
        raise ReportError("the planned rows are not the ones the report was written with: it was edited")
    return Report(generated_at=payload["generated_at"], database=payload["database"], planned=planned)


# --- report against database ----------------------------------------------------------------------

_HAS_DETAILS = "has details now"
_MOVED = "is on another work or in another format now"
_UNFILLABLE = "cannot be filled now (its work has no Author credit, or it has no format)"
_GONE = "is no longer an edition a reader has chosen (deleted, merged away, or its history is gone)"


def compare(planned: Sequence[PlannedRow], snapshot: Snapshot) -> Comparison:
    """Decide what an apply may queue: a reported row whose edition is `empty` now, on the
    same work and format. Everything else reported is stale, with the reason."""
    now = {edition.edition_id: edition for edition in snapshot.editions}
    queue: list[PlannedRow] = []
    stale: list[tuple[PlannedRow, str]] = []
    for row in planned:
        edition = now.get(row.edition_id)
        if edition is None:
            stale.append((row, _GONE))
        elif (edition.work_id, edition.format) != (row.work_id, row.format):
            stale.append((row, _MOVED))
        elif classify(edition) == EMPTY:
            queue.append(row)
        elif classify(edition) == EMPTY_UNFILLABLE:
            stale.append((row, _UNFILLABLE))
        else:
            stale.append((row, _HAS_DETAILS))
    reported = {row.edition_id for row in planned}
    new = tuple(e for e in snapshot.editions if classify(e) == EMPTY and e.edition_id not in reported)
    return Comparison(queue=tuple(queue), stale=tuple(stale), new=new)


# --- the queue ------------------------------------------------------------------------------------


def require_queue() -> dict[str, str]:
    """The queue settings, all four, from the environment.

    Raises:
        RepairRefusedError: A setting is missing, or the fill enqueue has been replaced in
            this process (an eval run's recorder): an apply must reach the real queue or
            say that it did not.
    """
    settings = {name: os.environ.get(name, "") for name in QUEUE_ENV}
    unset = [name for name, value in settings.items() if not value]
    if unset:
        raise RepairRefusedError(
            f"the queue is not configured: {', '.join(unset)} not set. An apply needs all of "
            f"{', '.join(QUEUE_ENV)}; nothing was queued"
        )
    if edition_fill.enqueue_edition_completion is not tasks.enqueue_edition_completion:
        raise RepairRefusedError(
            "the edition-fill enqueue is replaced in this process (an eval run or a test double); nothing was queued"
        )
    return settings


def _enqueue(row: PlannedRow, schedule_time: datetime | None) -> None:
    """Queue one fill through the app's enqueue, with no reader attached.

    Looked up on `edition_fill` at call time: that attribute is the one the eval harness
    and the test suite replace.

    Args:
        row: The planned fill.
        schedule_time: When Cloud Tasks may first run it. None: at once, and the task is
            then exactly the one the app queues (no `schedule_time` in it).
    """
    if not edition_fill.enqueue_edition_completion(row.work_id, row.format, user_id=None, schedule_time=schedule_time):
        raise RuntimeError("the enqueue reported that no queue is configured")


# --- pacing ---------------------------------------------------------------------------------------
#
# GH #304, the sweep of 2026-12-25. The apply queued 35 fills in one go. The queue runs four
# tasks at a time (infra/08-cloud-tasks.sh: --max-concurrent-dispatches=4, up to 5 dispatches
# a second), a fill takes a few seconds and asks Hardcover two or three times: well over 100
# requests a minute, against the 60 Hardcover allows on a key the live app shares. Nine
# requests were answered 429 and about ten fills were completed without Hardcover.
#
# So each task gets its own start time (`schedule_time`, which the enqueue already had for
# the over-budget deferral): fill N is due N x interval after the apply's ONE reading of the
# clock, and Cloud Tasks holds it till then. Chosen over sleeping between enqueues: the
# apply still ends in seconds, so the operator's shell, the Cloud SQL proxy and the
# container need not stay up for the length of the sweep, and a shell that dies cannot
# leave a plan half queued. The first fill carries no schedule: it is the task the app
# queues, byte for byte, so the first enqueue of every apply is the proven one.
#
# The default interval, by arithmetic from the code (requests as the scout sends them,
# scouts/metadata_scout.py after PR #318; not measured):
# - a fill as usual: 2 Hardcover requests (the search, the book); 3 when the first search
#   page does not hold the book by its own title and the author (GH #230, the second search);
# - a fill at the worst: under each of up to 3 Author credits
#   (two_phase.MAX_AUTHOR_CREDITS_ASKED), 2 searches and up to 5 book requests (a book query
#   Hardcover refuses is asked again with fewer parts; five for an audiobook: every part,
#   without the unlabelled editions, without series, without audio, plain; three for another
#   format). 3 x 7 = 21. The fill asks for no book by another source's ISBN (`collect(...,
#   bounce=False)`): a Hardcover record another source contradicts is left out;
# - at 30 s two fills start a minute: 4 requests a minute as usual and 42 at the worst, of
#   the 60. Even in a minute when every fill is the worst case the app keeps 18 (a reader
#   adding a book costs 2 or 3). At 10 s, the hand-run of 2026-12-25 that went through, it is
#   12 as usual and 126 at the worst.
# The queue's concurrency no longer sets the rate: with one fill due every 30 s, four run
# together only when fills take longer than a minute and a half each.
#
# NOT in those numbers:
# - the HTTP client sends a request that Hardcover answers 429 or 5xx up to 3 more times
#   within 6 s (`_API_RETRY`), so once a limit is hit, each request counts up to four times.
#   A fill ends at its first request that gets no answer, stores nothing, and is delivered
#   again 10, 20, 40, 80 and 160 s later (api/internal.py): one request, sent up to four
#   times, on each delivery while the outage lasts.
# - a start time is "not before". A queue that was paused, or that Cloud Tasks slowed down
#   after errors, releases the tasks that came due meanwhile together, four at a time, as on
#   2026-12-25. Those are the fills the rule above is for: rate-limited, they store nothing
#   and are delivered again.
#   While Hardcover refuses everything, that is 6 deliveries x 4 sends = 24 sends a fill,
#   48 a minute at two fills a minute: more than the 42 above, still under the 60. Whether
#   Hardcover counts a refused request toward its limit is not known.
#
# The shortest interval the tool accepts is 10 s. The interval is not in the reviewed report,
# so nothing else checks it; 10 s is the shortest a sweep has gone through at (by hand, on
# 2026-12-25: 12 requests a minute as usual, 108 at the worst then and 126 since GH #230),
# and it is the longest one
# enqueue can take (a 5 s deadline and one more try), so a fill's start time is never
# already past because the enqueues before it were slow.
#
# WHOSE CLOCK. The start times are absolute, and Cloud Tasks reads them on Google's clock.
# The apply runs in a container under WSL, whose clock falls behind when the host has slept;
# counted from a clock five minutes slow, the first ten start times would already be past
# and Cloud Tasks would run those fills together. So the schedule is counted from the LATER
# of this machine's clock and the database's (`Snapshot.read_at`; Cloud SQL in prod), and
# the apply prints a note when the two differ by more than `CLOCK_NOTE_SECONDS`. A clock
# that is ahead only delays the schedule. Not covered: both clocks slow (a database on this
# machine), and a start time that is past all the same is, as far as is known, run at once.
HARDCOVER_REQUESTS_PER_MINUTE = 60
FILL_USUAL_HARDCOVER_REQUESTS = 2
FILL_WORST_HARDCOVER_REQUESTS = 21
DEFAULT_INTERVAL_SECONDS = 30
MIN_INTERVAL_SECONDS = 10
CLOCK_NOTE_SECONDS = 10


def hardcover_requests_per_minute(interval_seconds: int) -> tuple[int, int]:
    """Hardcover requests a minute from fills started `interval_seconds` apart, rounded up.

    Returns:
        (as usual, at the worst): see the arithmetic above.
    """
    fills = 60 / interval_seconds
    return math.ceil(fills * FILL_USUAL_HARDCOVER_REQUESTS), math.ceil(fills * FILL_WORST_HARDCOVER_REQUESTS)


def run_times(start: datetime, count: int, interval_seconds: int) -> list[datetime]:
    """When each of `count` fills is due: the first at `start`, each next one an interval later."""
    return [start + timedelta(seconds=index * interval_seconds) for index in range(count)]


def span(seconds: int) -> str:
    """A length of time in hours, minutes and seconds: "17 min 0 s"."""
    hours, rest = divmod(seconds, 3600)
    minutes, left = divmod(rest, 60)
    if hours:
        return f"{hours} h {minutes} min {left} s"
    return f"{minutes} min {left} s" if minutes else f"{left} s"


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hardcover_line(interval_seconds: int) -> str:
    usual, worst = hardcover_requests_per_minute(interval_seconds)
    return (
        f"Hardcover requests a minute at this interval: about {usual}, at the worst {worst}; its limit is "
        f"{HARDCOVER_REQUESTS_PER_MINUTE}, shared with the app."
    )


# --- CLI ------------------------------------------------------------------------------------------


def _now() -> datetime:
    """The time, in UTC (a seam for tests)."""
    return datetime.now(UTC)


def database_label(engine: Engine) -> str:
    """Host, port and database name: no user name or password."""
    url = engine.url
    return f"{url.host}:{url.port}/{url.database}"


def _dry_run(engine: Engine, args: argparse.Namespace) -> None:
    where = location(args.report)
    if args.limit is not None and args.limit < 1:
        raise RepairRefusedError("--limit must be 1 or more")
    database = database_label(engine)
    snapshot = load_snapshot(engine)
    payload = _payload(snapshot, generated_at=_now().isoformat(), database=database, limit=args.limit)
    data = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        report_store.create(where, data)
    except report_store.ReportStoreError as error:
        raise RepairRefusedError(str(error)) from error

    summary = payload["summary"]
    print("GH #304 edition-fill sweep - dry run (nothing was queued, nothing was changed)")
    print(f"Database: {database}")
    print(f"Reader-chosen editions: {summary['reader_chosen_editions']}")
    if args.limit is not None:
        print(f"Limit: {args.limit} (empty editions not planned this run: {summary['not_planned_this_run']})")
    print(f"Planned (a fill is queued for each): {summary['planned']}")
    for fmt, count in summary["planned_by_format"].items():
        print(f"  {fmt}: {count}")
    print(f"Planned audiobooks (each can also start a style scout of its work): {summary['planned_audiobooks']}")
    interval, planned = args.interval_seconds, summary["planned"]
    if planned:
        print(
            f"Pacing: an apply starts one fill every {interval} s (--interval-seconds); the last of {planned} "
            f"starts {span((planned - 1) * interval)} after the first."
        )
        print(_hardcover_line(interval))
    print("Report only (never queued):")
    for name in (AUDIOBOOK_WITHOUT_NARRATOR, EMPTY_UNFILLABLE, READING_FORMAT_WITHOUT_EDITION):
        print(f"  {name}: {summary[name]}")
    print(f"Detailed editions with something missing (left alone): {summary['detailed_with_gaps_not_planned']}")
    print(f"Report written to: {where}")
    print(f"Report SHA-256: {report_store.sha256(data)}")
    print("Review it, then: --apply --report <that location> --expect-report-sha256 <that SHA-256>")


def _apply(engine: Engine, args: argparse.Namespace) -> int:
    where = location(args.report)
    if args.limit is not None:
        raise RepairRefusedError("--limit is for a dry run only; an apply queues what the reviewed report plans")
    if not args.expect_report_sha256:
        raise RepairRefusedError(
            "an apply needs --expect-report-sha256 <the SHA-256 the dry run printed for the approved report>"
        )
    try:
        data = report_store.read(where)
    except report_store.ReportStoreError as error:
        raise ReportError(f"cannot read the report at {where}: {error}") from error
    sha = report_store.sha256(data)
    check_report_pin(sha, args.expect_report_sha256)
    try:
        report = parse_report(data.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise ReportError(f"the report is not UTF-8 text ({error})") from error
    settings = require_queue()

    target = database_label(engine)
    print(f"GH #304 edition-fill sweep - apply ({len(report.planned)} planned fill(s) in the report)")
    print(f"Report: {where}  SHA-256 {sha}")
    print(f"Report generated at {report.generated_at} against {report.database}")
    print(f"Database: {target}")
    # All four, with their names: any of them can come from a .env file in the working
    # directory (db/session.py loads it) instead of the operator's shell.
    for label, name in zip(("Queue", "Target", "Invoker", "Audience"), QUEUE_ENV, strict=True):
        print(f"{label} ({name}): {settings[name]}")
    if report.database != target:
        if args.accept_report_database != report.database:
            raise RepairRefusedError(
                f"the report was generated against {report.database}, not {target}; nothing was queued. If that "
                f"is this database through another address, pass --accept-report-database '{report.database}'"
            )
        print(f"NOTE: applying a report generated against {report.database} (--accept-report-database).")

    snapshot = load_snapshot(engine)
    result = compare(report.planned, snapshot)
    interval = args.interval_seconds
    # One reading of each clock: every start time is counted from the same moment, the later
    # of the two (see WHOSE CLOCK above).
    here, there = _now(), snapshot.read_at
    # In UTC: the database gives its time in the session's zone.
    start = (max(here, there) if there is not None else here).astimezone(UTC)
    if there is not None and abs((here - there).total_seconds()) > CLOCK_NOTE_SECONDS:
        print(
            f"NOTE: this machine's clock ({_stamp(here)}) and the database's ({_stamp(there)}) differ; the schedule "
            "is counted from the later one. The times below are on that clock."
        )
    times = run_times(start, len(result.queue), interval)
    if times:
        print(
            f"Schedule: one fill every {interval} s (--interval-seconds), the first at once ({_stamp(times[0])}), "
            f"the last of {len(times)} at {_stamp(times[-1])} ({span((len(times) - 1) * interval)} later)."
        )
        print(_hardcover_line(interval))
    else:
        print("Schedule: nothing to queue.")
    queued: list[tuple[PlannedRow, str]] = []
    failure: tuple[PlannedRow, Exception] | None = None
    for index, (row, when) in enumerate(zip(result.queue, times, strict=True)):
        try:
            _enqueue(row, when if index else None)
        except Exception as error:  # noqa: BLE001 - the operator needs the reason and what was queued before it
            failure = (row, error)
            break
        queued.append((row, f"at {_stamp(when)}" if index else "at once"))

    if failure is not None:
        row, error = failure
        print(f"STOPPED at edition {row.edition_id}: {type(error).__name__}: {error}")
    print(f"QUEUED {len(queued)} of {len(result.queue)} planned fill(s):")
    for row, when in queued:
        print(f"  {row.edition_id}  work {row.work_id}  {row.format}  runs {when}")
    if queued:
        print(
            "  A queued edition is still empty until its fill has run. Before another dry run or apply, wait "
            "until the queue lists no complete-edition task: that is the last time above, and 6 to 15 minutes "
            "more for a fill that is delivered again."
        )
    if failure is not None:
        # A request that timed out (the enqueue's deadline is 5 s) or whose answer was lost
        # may have been accepted, so this row is not reported as "not queued".
        row = failure[0]
        print(f"  MAY OR MAY NOT have been queued (the request failed): {row.edition_id}  work {row.work_id}")
        for row in result.queue[len(queued) + 1 :]:
            print(f"  NOT queued: {row.edition_id}  work {row.work_id}  {row.format}")
        print("  Check the queue before running the apply again.")
    print(f"Dropped as stale: {len(result.stale)}")
    for row, reason in result.stale:
        print(f"  {row.edition_id}  {reason}")
    print(f"Empty now but not in the report (not queued): {len(result.new)}")
    for edition in result.new:
        print(f"  {edition.edition_id}  work {edition.work_id}  {edition.format}")
    if result.new:
        print("  They were not reviewed. A new dry run lists them.")
    return 1 if failure is not None else 0


def build_parser() -> argparse.ArgumentParser:
    """The command line."""
    parser = argparse.ArgumentParser(
        description="GH #304: queue the fill for every empty edition a reader chose. Dry run by default."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Write the report; queue nothing (the default).")
    mode.add_argument("--apply", action="store_true", help="Queue the fills of the reviewed --report.")
    parser.add_argument(
        "--report",
        required=True,
        help="A local path or gs://bucket/object. Dry run: the report to create (never overwritten). Apply: the "
        "reviewed report.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        metavar="N",
        help="Dry run: plan only the first N empty editions (a small first run); the report lists the rest.",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=DEFAULT_INTERVAL_SECONDS,
        metavar="N",
        help=f"Apply: start one fill every N seconds (default {DEFAULT_INTERVAL_SECONDS}, at least "
        f"{MIN_INTERVAL_SECONDS}), to keep the sweep under Hardcover's 60 requests a minute. Dry run: the "
        "interval its printed estimate is for.",
    )
    parser.add_argument(
        "--expect-report-sha256",
        help="Apply, required: the SHA-256 of the approved report (the dry run prints it).",
    )
    parser.add_argument(
        "--accept-report-database",
        help="Apply: the report's 'database' value, when that is this database reached another way.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Operator entry point.

    Returns:
        0 when the run did what was asked; 1 when it refused (nothing was queued) or an
        apply stopped at a failed enqueue (the output says what was queued before it).
    """
    args = build_parser().parse_args(argv)
    engine = DatabaseManager().engine
    try:
        if engine.dialect.name != "postgresql":
            raise RepairRefusedError("this tool only runs against PostgreSQL")
        if args.interval_seconds < MIN_INTERVAL_SECONDS:
            raise RepairRefusedError(
                f"--interval-seconds must be {MIN_INTERVAL_SECONDS} or more: shorter than that, a sweep's usual "
                "Hardcover requests alone come near its limit of 60 a minute"
            )
        if args.apply:
            return _apply(engine, args)
        if args.expect_report_sha256 or args.accept_report_database:
            raise RepairRefusedError("--expect-report-sha256 and --accept-report-database are for --apply only")
        _dry_run(engine, args)
    except RepairRefusedError as refusal:
        print(f"REFUSED: {refusal}")
        return 1
    except DBAPIError as error:
        print(f"REFUSED: the database rejected the read; nothing was queued: {error.orig}")
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
