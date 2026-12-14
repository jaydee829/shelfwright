"""GH #137: the read-only audit finds race-marked import rows, lists every id, and cannot
write. The legacy `styles` duplicate section is gone with the retired tables (ADR-087)."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import InternalError

from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import ImportJob, ImportRow
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl.concurrent_create_audit import collect, format_report

pytestmark = pytest.mark.db_integration

_RACE_ERROR = (
    'IntegrityError: (psycopg2.errors.UniqueViolation) duplicate key value violates unique constraint "tropes_name_key"'
)


@pytest.fixture
def engine(db_url):
    eng = create_engine(db_url)
    yield eng
    eng.dispose()


def _seed(db_url) -> dict:
    manager = DatabaseManager(db_url)
    ids: dict = {}
    with manager.get_session() as s:
        job = ImportJob(user_id=DEFAULT_USER_ID, source="goodreads", total_rows=3)
        s.add(job)
        s.flush()

        def _row(status, error):
            row = ImportRow(
                import_job_id=job.id,
                user_id=DEFAULT_USER_ID,
                raw_title=f"{status} book",
                raw_author="A. Author",
                destination="history",
                status=status,
                error_detail=error,
            )
            s.add(row)
            s.flush()
            return str(row.id)

        ids["recovered"] = _row("done", _RACE_ERROR)
        ids["stuck"] = _row("processing", f"PendingRollbackError: ... Original exception was: {_RACE_ERROR}")
        ids["gave_up"] = _row("failed", _RACE_ERROR)
        _row("processing", "TimeoutError: scout timed out")  # unrelated failure: not reported
        _row("done", None)
    manager.engine.dispose()
    return ids


def test_audit_reports_race_rows(db_url, engine):
    ids = _seed(db_url)

    with engine.connect() as connection:
        findings = collect(connection)

    assert set(findings) == {"race_import_rows"}
    by_row = {r["row_id"]: r["status"] for r in findings["race_import_rows"]}
    assert by_row == {ids["recovered"]: "done", ids["stuck"]: "processing", ids["gave_up"]: "failed"}

    report = format_report(findings)
    assert "3 (1 not finished, 1 gave up)" in report
    assert "style" not in report.lower()
    # The report is the artifact a human reads: every id must be in it, not a sample.
    for key in ("recovered", "stuck", "gave_up"):
        assert ids[key] in report
    assert f"NOT-FINISHED | {ids['stuck']}" in report
    assert f"gave-up | {ids['gave_up']}" in report
    assert f"recovered | {ids['recovered']}" in report


def test_audit_on_a_clean_catalog_reports_nothing(engine):
    with engine.connect() as connection:
        findings = collect(connection)
    assert findings == {"race_import_rows": []}
    assert "trope-creation race: 0 (0 not finished, 0 gave up)" in format_report(findings)


def test_audit_transaction_cannot_write(engine):
    """'Read-only' is enforced by Postgres, not by convention."""
    with engine.connect() as connection:
        collect(connection)
        with pytest.raises(InternalError, match="read-only transaction"):
            connection.execute(
                text("UPDATE import_rows SET status = 'done' WHERE false"),
            )
