"""Undo style scouts stored in a time window (GH #72; ADR-078). The re-scout's rollback.

Deletes, for every work, author, narrator and audiobook edition whose scout record was
written inside ``[since, until)``, its tag links and its scout record, then recomputes the
blended profile of every author those entities touch. A work with no `tagged` record has no
style from then on (ADR-087 retired the legacy read path) until it is scouted again, so this
is how a bad batch is taken back.

Destructive, so it follows plan -> report -> apply (CLAUDE.md rules 6 and 7):

* The dry run lists every entity it would clear, by kind and id, in a JSON report with a
  hash. It writes nothing.
* ``--apply --report <file>`` locks every listed entity, then re-plans the same window inside
  the same transaction and refuses, changing nothing, unless the result is exactly the
  reviewed list: an entity scouted into
  the window since the report, or one re-scouted out of it, is drift. It also refuses
  while a re-scout apply holds its lock.
* Structural distinguisher: ``style_scout_records.scouted_at``, NOT NULL on every record.
  A record whose stored scout is older but whose latest attempt failed inside the window
  (``last_failed_at``) is not selected: that attempt stored nothing.

Every delete goes through `service.delete_style_tags`, the service being the only writer of
these tables. Vocabulary rows proposed during the window are left: they are invisible to
readers (`proposed`), and another entity may link them.

Run it after switching ``STYLE_SCOUT_MODE`` to ``off`` (docs/runbooks/style-rescout.md),
so live enrichment does not scout into the window while it runs. It takes every entity's
lock in one transaction; a concurrent store can make Postgres abort one of the two, which
for this tool means a refusal with nothing changed.

SCHEMA: runs against the schema after migration `a7b8c9d0e1f2`, with or without
`b8c9d0e1f2a3` (prompt versions): every statement names its columns and none names
`prompt_versions` (test_style_prompt_versions_db.py runs it at `a7b8c9d0e1f2`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from agentic_librarian.db.models import Author, StyleScoutRecord, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl.style_rescout import APPLY_LOCK_NAMESPACE, KINDS, database_label
from agentic_librarian.style_vocab import service

TOOL_NAME = "style-tags-rollback-72"
FORMAT_VERSION = 1
AUTHOR_ROLE = "Author"

_OWNER_COLUMNS = {
    "works": StyleScoutRecord.work_id,
    "authors": StyleScoutRecord.author_id,
    "editions": StyleScoutRecord.edition_id,
    "narrators": StyleScoutRecord.narrator_id,
}
# The re-scout apply's session lock, taken here for the length of the transaction.
_NO_RESCOUT_RUNNING = text("SELECT pg_try_advisory_xact_lock(:namespace, hashtext('style-rescout-apply'))")


class RollbackRefusedError(Exception):
    """Nothing was deleted; the message says why."""


@dataclass(frozen=True)
class RollbackReport:
    """The reviewed artifact: the window and every entity it clears."""

    generated_at: str
    database: str
    since: datetime
    until: datetime
    entities: tuple[tuple[str, str], ...]


def _sha(entities: Sequence[tuple[str, str]]) -> str:
    return hashlib.sha256(json.dumps([list(e) for e in entities], separators=(",", ":")).encode()).hexdigest()


def plan_rollback(session: Session, since: datetime, until: datetime) -> tuple[tuple[str, str], ...]:
    """READ ONLY. Every entity whose scout record was written in ``[since, until)``, sorted."""
    out = []
    for kind, column in _OWNER_COLUMNS.items():
        rows = session.execute(
            select(column).where(
                column.is_not(None), StyleScoutRecord.scouted_at >= since, StyleScoutRecord.scouted_at < until
            )
        ).scalars()
        out.extend((kind, str(owner)) for owner in rows)
    return tuple(sorted(out))


def serialize(report: RollbackReport) -> str:
    """The JSON file the operator reviews and ``--apply`` reads back."""
    by_kind = {kind: sum(1 for k, _ in report.entities if k == kind) for kind in KINDS}
    payload = {
        "tool": TOOL_NAME,
        "format_version": FORMAT_VERSION,
        "generated_at": report.generated_at,
        "database": report.database,
        "since": report.since.isoformat(),
        "until": report.until.isoformat(),
        "summary": {"entities": len(report.entities), "by_kind": by_kind},
        "entities_sha256": _sha(report.entities),
        "entities": [{"kind": kind, "id": entity_id} for kind, entity_id in report.entities],
    }
    return json.dumps(payload, indent=2) + "\n"


def _aware(value: object, name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError as error:
        raise RollbackRefusedError(f"{name} is not a timestamp: {value!r}") from error
    if parsed.tzinfo is None:
        raise RollbackRefusedError(f"{name} carries no time zone: {value!r} (write it with +00:00)")
    return parsed


def parse(report_text: str) -> RollbackReport:
    """Read back a report written by `serialize`; refuse anything else or an edited one."""
    try:
        payload = json.loads(report_text)
    except json.JSONDecodeError as error:
        raise RollbackRefusedError(f"the report is not valid JSON ({error})") from error
    if not isinstance(payload, dict) or payload.get("tool") != TOOL_NAME:
        raise RollbackRefusedError(f"the file is not a style rollback report (expected tool {TOOL_NAME!r})")
    if payload.get("format_version") != FORMAT_VERSION:
        raise RollbackRefusedError(f"unsupported report format version {payload.get('format_version')!r}")
    raw = payload.get("entities")
    if not isinstance(raw, list) or not all(isinstance(e, dict) for e in raw):
        raise RollbackRefusedError("the report has no valid 'entities'")
    entities = tuple((str(e.get("kind")), str(e.get("id"))) for e in raw)
    if any(kind not in KINDS for kind, _ in entities) or payload.get("entities_sha256") != _sha(entities):
        raise RollbackRefusedError(
            "the entity list does not match the report's own hash: it was edited. Run a new dry run."
        )
    return RollbackReport(
        generated_at=str(payload.get("generated_at")),
        database=str(payload.get("database")),
        since=_aware(payload.get("since"), "since"),
        until=_aware(payload.get("until"), "until"),
        entities=entities,
    )


def _affected_authors(session: Session, entities: Sequence[tuple[str, str]]) -> set[UUID]:
    authors = {UUID(entity_id) for kind, entity_id in entities if kind == "authors"}
    work_ids = [UUID(entity_id) for kind, entity_id in entities if kind == "works"]
    if work_ids:
        authors |= set(
            session.execute(
                select(WorkContributor.author_id).where(
                    WorkContributor.work_id.in_(work_ids), WorkContributor.role == AUTHOR_ROLE
                )
            ).scalars()
        )
    return authors


def apply_rollback(session: Session, report: RollbackReport) -> dict[str, int]:
    """Clear exactly the reviewed entities. The caller commits; nothing is written on refusal.

    Raises:
        RollbackRefusedError: A re-scout apply is running, or the window's entities differ
            from the report.
    """
    if not session.execute(_NO_RESCOUT_RUNNING, {"namespace": APPLY_LOCK_NAMESPACE}).scalar():
        raise RollbackRefusedError("a style re-scout apply is running against this database; nothing was deleted")
    # Lock, then check, then delete. Under READ COMMITTED a store that commits while this
    # waits for an entity's lock is visible to the delete: checking first would delete a
    # newer scout that lies outside the window. The report's order is sorted, so every
    # rollback takes the locks in one order.
    for kind, entity_id in report.entities:
        service.lock_entity(session, KINDS[kind], UUID(entity_id))
    now = plan_rollback(session, report.since, report.until)
    if now != report.entities:
        added = sorted(set(now) - set(report.entities))
        gone = sorted(set(report.entities) - set(now))
        raise RollbackRefusedError(
            "the window's scouts changed since the report; nothing was deleted.\n"
            + "".join(f"  now in the window, not in the report: {k}:{i}\n" for k, i in added)
            + "".join(f"  in the report, no longer in the window: {k}:{i}\n" for k, i in gone)
            + "Run a new dry run and review that report."
        )
    authors = _affected_authors(session, report.entities)
    counts = {"entities": 0, "links_deleted": 0, "records_deleted": 0, "authors_recomputed": 0}
    for kind, entity_id in report.entities:
        result = service.delete_style_tags(session, KINDS[kind], UUID(entity_id))
        counts["entities"] += 1
        counts["links_deleted"] += result.links_deleted
        counts["records_deleted"] += result.records_deleted
    for author_id in sorted(authors, key=str):
        if session.execute(select(Author.id).where(Author.id == author_id)).first() is not None:
            service.recompute_author_profile(session, author_id)
            counts["authors_recomputed"] += 1
    return counts


def main(argv: list[str] | None = None) -> int:
    """Operator entry point: dry run by default; ``--apply --report <file>`` to delete.

    Returns:
        0 on success, 1 when it refused.
    """
    parser = argparse.ArgumentParser(description="Undo the style scouts stored in a time window. Dry run by default.")
    parser.add_argument("--apply", action="store_true", help="Delete exactly the entities in --report.")
    parser.add_argument(
        "--report", required=True, type=Path, help="Dry run: report to create. Apply: the reviewed one."
    )
    parser.add_argument("--since", help="Dry run: window start, ISO 8601 with a time zone (inclusive).")
    parser.add_argument("--until", help="Dry run: window end, ISO 8601 with a time zone (exclusive).")
    args = parser.parse_args(argv)

    db_manager = DatabaseManager()
    try:
        if db_manager.engine.dialect.name != "postgresql":
            raise RollbackRefusedError("this tool only runs against PostgreSQL")
        if args.apply:
            try:
                report = parse(args.report.read_text(encoding="utf-8"))
            except OSError as error:
                raise RollbackRefusedError(f"cannot read the report at {args.report}: {error}") from error
            target = database_label(db_manager.engine)
            if report.database != target:
                # A destructive apply must run where its plan was reviewed, not only where
                # the same ids happen to exist.
                raise RollbackRefusedError(
                    f"the report was made against {report.database}, not {target}; nothing was deleted"
                )
            with db_manager.get_session() as session:
                counts = apply_rollback(session, report)
            print(
                f"Rolled back {counts['entities']} entities: {counts['links_deleted']} tag links and "
                f"{counts['records_deleted']} scout records deleted; {counts['authors_recomputed']} author "
                "profiles recomputed."
            )
            return 0
        if not (args.since and args.until):
            raise RollbackRefusedError("a dry run needs --since and --until")
        since, until = _aware(args.since, "--since"), _aware(args.until, "--until")
        if since >= until:
            raise RollbackRefusedError("--since must be before --until")
        if args.report.exists():
            raise RollbackRefusedError(f"{args.report} already exists; choose a new --report path")
        with db_manager.get_session() as session:
            session.execute(text("SET TRANSACTION READ ONLY"))
            entities = plan_rollback(session, since, until)
        report = RollbackReport(
            datetime.now(UTC).isoformat(), database_label(db_manager.engine), since, until, entities
        )
        args.report.parent.mkdir(parents=True, exist_ok=True)
        with args.report.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(serialize(report))
        print(f"Style rollback - dry run (nothing was deleted). Database: {report.database}")
        print(f"Window: [{since.isoformat()}, {until.isoformat()})  Entities: {len(entities)}")
        for kind in KINDS:
            print(f"  {kind}: {sum(1 for k, _ in entities if k == kind)}")
        print(f"Report written to: {args.report}. Review it, then: --apply --report {args.report}")
        return 0
    except RollbackRefusedError as refusal:
        print(f"REFUSED: {refusal}")
        return 1
    finally:
        db_manager.engine.dispose()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
