"""#106: GET /api/import/active — the server-side "you have an import in progress" signal
the frontend resumes from after a reload. Executed against a real Postgres (db_integration,
CI-only). It shares commit's in-flight predicate, so "commit would 409" and "there is a job
to resume" can never disagree; the tests below pin that plus user isolation."""

import io
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentic_librarian.api import imports as imports_mod
from agentic_librarian.api.auth import AuthenticatedUser, get_current_user
from agentic_librarian.api.imports import router
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID
from agentic_librarian.db.models import ImportJob, ImportRow, User
from agentic_librarian.db.session import DatabaseManager

pytestmark = pytest.mark.db_integration

OTHER_USER = UUID("00000000-0000-4000-8000-0000000000ff")


@pytest.fixture()
def client(db_url, monkeypatch):
    manager = DatabaseManager(db_url)
    monkeypatch.setattr(imports_mod, "db_manager", manager)
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(id=DEFAULT_USER_ID, email=DEFAULT_USER_EMAIL)
    return TestClient(app), manager


def _seed_job(manager, statuses, *, user_id=DEFAULT_USER_ID, created_at=None):
    """Seed one job with a row per status. Returns the id as a str, captured before the
    session closes (db-integration-tests-ci-only lesson: no detached-instance reads)."""
    with manager.get_session() as s:
        if user_id != DEFAULT_USER_ID and s.get(User, user_id) is None:
            s.add(User(id=user_id, email="other@example.com"))
            s.flush()  # the user row must exist before the FK-referencing job insert
        kwargs = {"created_at": created_at} if created_at is not None else {}
        job = ImportJob(user_id=user_id, source="goodreads", total_rows=len(statuses), **kwargs)
        s.add(job)
        s.flush()
        for st in statuses:
            s.add(ImportRow(import_job_id=job.id, user_id=user_id, destination="history", status=st))
        s.flush()
        return str(job.id)


def test_active_is_null_with_no_jobs(client):
    c, _manager = client
    r = c.get("/api/import/active")
    assert r.status_code == 200
    assert r.json() == {"import_job_id": None}


@pytest.mark.parametrize("status", ["pending", "processing"])
def test_active_returns_a_job_with_unfinished_rows(client, status):
    c, manager = client
    job_id = _seed_job(manager, ["done", status])
    assert c.get("/api/import/active").json() == {"import_job_id": job_id}


def test_active_is_null_once_every_row_is_terminal(client):
    c, manager = client
    _seed_job(manager, ["done", "failed", "skipped"])
    assert c.get("/api/import/active").json() == {"import_job_id": None}


def test_active_never_returns_another_users_job(client):
    """User isolation: another user's in-flight job must be invisible — not returned, and
    not masking the caller's own."""
    c, manager = client
    theirs = _seed_job(manager, ["pending"], user_id=OTHER_USER)
    assert c.get("/api/import/active").json() == {"import_job_id": None}

    mine = _seed_job(manager, ["pending"])
    assert mine != theirs
    assert c.get("/api/import/active").json() == {"import_job_id": mine}


def test_active_ignores_a_job_older_than_the_in_flight_window(client):
    """Same window as commit's 409 gate: a wedged job past IN_FLIGHT_WINDOW no longer
    blocks a new commit, so it must not be offered as 'in progress' either. created_at is
    seeded explicitly (#147 lesson: no wall-clock proximity to a boundary)."""
    c, manager = client
    _seed_job(manager, ["pending"], created_at=datetime.now(UTC) - timedelta(hours=25))
    assert c.get("/api/import/active").json() == {"import_job_id": None}


def test_active_prefers_the_newest_in_flight_job(client):
    """Two in-flight jobs can coexist (commit's accepted query-then-insert race) — resume
    the newest. created_at is seeded well apart so the ordering is not a same-timestamp
    coin flip (#147 CI-flake lesson)."""
    c, manager = client
    now = datetime.now(UTC)
    _seed_job(manager, ["pending"], created_at=now - timedelta(hours=2))
    newest = _seed_job(manager, ["processing"], created_at=now - timedelta(minutes=1))
    assert c.get("/api/import/active").json() == {"import_job_id": newest}


def test_active_agrees_with_the_commit_gate(client, monkeypatch):
    """The invariant the frontend relies on: the job a commit creates is exactly the one
    /active reports while its rows are unfinished, and a second commit is refused."""
    monkeypatch.setattr(imports_mod, "enqueue_import_row", lambda row_id: True)
    c, _manager = client

    def commit():
        return c.post(
            "/api/import/commit",
            files={
                "file": (
                    "export.csv",
                    io.BytesIO(b"Title,Author,Date Read\nDune,Frank Herbert,2024/03/05\n"),
                    "text/csv",
                )
            },
            data={"mapping": json.dumps({"title": "Title", "author": "Author", "date_completed": "Date Read"})},
        )

    first = commit()
    assert first.status_code == 200
    assert c.get("/api/import/active").json() == {"import_job_id": first.json()["import_job_id"]}
    assert commit().status_code == 409
