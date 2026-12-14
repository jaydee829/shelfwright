"""Read-only audit for what the concurrent-create races of GH #137 left behind.

What can and cannot be found after the fact:

- Trope races never committed partial data. The loser's IntegrityError aborted its whole
  transaction, the request failed, and Cloud Tasks retried it — so there is no "work with
  a missing trope link" row state to search for. What survives is the error text the import
  worker records on its row (`import_rows.error_detail`, never cleared on a later success),
  which shows how often the race hit and whether any row is still stuck because of it.
  Deep-pass failures leave no such trace; works they never completed are already covered by
  `clean_catalog.py --requeue-unenriched --dry-run`.
- Style races left duplicate rows in the legacy `styles` table. That table is retired and
  archived (ADR-086) with no reader and no writer, so the audit no longer looks at it.

Invariant: every statement here is column-explicit raw SQL inside a READ ONLY transaction.
Nothing entity-loads an ORM model, so the audit runs unchanged against a schema that is
older or newer than this branch's models. It plans nothing and repairs nothing.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

READ_ONLY = text("SET TRANSACTION READ ONLY")

# The loser's recorded error is either the constraint violation itself or, when
# _safe_standardize had swallowed it, the PendingRollbackError that quotes it.
RACE_IMPORT_ROWS = text(
    """
    SELECT r.id::text AS row_id, r.import_job_id::text AS job_id, r.status, r.outcome,
           r.raw_title, r.raw_author, r.updated_at
    FROM import_rows r
    WHERE r.error_detail LIKE '%tropes_name_key%'
    ORDER BY r.updated_at, r.id
    """
)

# error_detail is never cleared, so the signature alone does not say the row is still
# failing because of the race — only that it hit it at least once and is not 'done'.
_ROW_LABEL = {"done": "recovered", "failed": "gave-up", "skipped": "gave-up"}
_NOT_FINISHED = "NOT-FINISHED"


def collect(connection: Connection) -> dict:
    """Run the audit queries.

    Args:
        connection: A connection with no transaction begun yet. This function makes that
            one transaction READ ONLY; a transaction the caller begins on the connection
            after ending it is read-write again.

    Returns:
        ``race_import_rows``: one dict per import row whose recorded error is the
        trope-creation race.
    """
    connection.execute(READ_ONLY)
    return {
        "race_import_rows": [dict(r._mapping) for r in connection.execute(RACE_IMPORT_ROWS)],
    }


def format_report(findings: dict) -> str:
    """Render the full findings — every id, not a sample — as the text an operator reads."""
    rows = findings["race_import_rows"]
    labels = [_ROW_LABEL.get(r["status"], _NOT_FINISHED) for r in rows]

    lines = [
        "GH #137 concurrent-create audit (read-only; nothing was changed)",
        "",
        f"Import rows that hit the trope-creation race: {len(rows)} "
        f"({labels.count(_NOT_FINISHED)} not finished, {labels.count('gave-up')} gave up)",
    ]
    for r, label in zip(rows, labels, strict=True):
        lines.append(
            f"  {label} | {r['row_id']} | job {r['job_id']} | {r['status']}/{r['outcome']} | "
            f"{r['raw_title']!r} by {r['raw_author']!r} | {r['updated_at']}"
        )
    return "\n".join(lines)
