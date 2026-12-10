"""Compile-inspect the Postgres statements behind access requests (GH #165; CLAUDE.md
rule 4: pg-dialect SQL is asserted locally, executed under db_integration in
test/integration/test_access_request_flow.py). Each assertion pins the clause that makes
a guarantee true, so deleting the clause fails a test that runs without a database."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import ProgrammingError

from agentic_librarian.access import service

NOW = datetime(2026, 12, 1, tzinfo=UTC)
ADA = service.Identity(uid="uid-ada", email="ada@example.com")


def _sql(stmt) -> str:
    return " ".join(str(stmt.compile(dialect=postgresql.dialect())).split())


def test_request_insert_is_one_row_per_email_and_never_overwrites():
    sql = _sql(service._insert_request_stmt(ADA, "Ada", "Lovelace", NOW))
    assert sql.startswith("INSERT INTO access_requests")
    assert "ON CONFLICT (email) DO NOTHING" in sql
    assert "DO UPDATE" not in sql
    assert sql.endswith("RETURNING access_requests.id")


def test_resubmit_only_rewrites_a_still_pending_row():
    sql = _sql(service._refresh_pending_stmt(ADA, "Ada", "Lovelace", NOW))
    assert sql.startswith("UPDATE access_requests SET")
    assert "access_requests.email = %(email_1)s" in sql
    assert "access_requests.status = %(status_1)s" in sql
    params = service._refresh_pending_stmt(ADA, "Ada", "Lovelace", NOW).compile(dialect=postgresql.dialect()).params
    assert params["status_1"] == "pending"
    set_clause = sql.split(" WHERE ")[0]
    assert "email=" not in set_clause and "status=" not in set_clause  # the key and the state never change here


def test_notice_claim_is_atomic_pending_only_and_cooldown_bound():
    stmt = service._claim_notice_stmt("ada@example.com", NOW)
    sql = _sql(stmt)
    assert sql.startswith("UPDATE access_requests SET last_notified_at=")
    assert "access_requests.status = %(status_1)s" in sql
    assert "access_requests.last_notified_at IS NULL OR access_requests.last_notified_at < " in sql
    assert "RETURNING access_requests.id" in sql
    params = stmt.compile(dialect=postgresql.dialect()).params
    assert params["status_1"] == "pending"
    assert NOW - service.NOTIFY_COOLDOWN in params.values()


def test_status_poll_claim_never_renotifies_an_already_notified_request():
    """The submit path may re-notify after the cooldown; merely LOOKING must not."""
    stmt = service._claim_notice_stmt("ada@example.com", NOW, only_unnotified=True)
    sql = _sql(stmt)
    assert "access_requests.last_notified_at IS NULL" in sql
    assert "last_notified_at <" not in sql
    assert stmt.compile(dialect=postgresql.dialect()).params["status_1"] == "pending"


def test_release_is_compare_and_clear_of_exactly_the_failed_claim():
    rid = uuid4()
    stmt = service._release_notice_stmt(rid, NOW)
    sql = _sql(stmt)
    assert sql.startswith("UPDATE access_requests SET last_notified_at=")
    assert "access_requests.id = %(id_1)s::UUID" in sql
    assert "access_requests.status = %(status_1)s" in sql
    assert "access_requests.last_notified_at = %(last_notified_at_1)s" in sql
    params = stmt.compile(dialect=postgresql.dialect()).params
    assert params["last_notified_at"] is None and params["last_notified_at_1"] == NOW
    assert params["status_1"] == "pending"


@pytest.mark.parametrize(("action", "status"), [("approve", "approved"), ("decline", "declined")])
def test_decision_is_a_single_conditional_update_from_pending(action, status):
    """The whole non-flipping / replay-safe / race-safe guarantee is this WHERE clause."""
    rid = uuid4()
    stmt = service._decide_stmt(rid, service._STATUS_FOR_ACTION[action], "link", NOW)
    sql = _sql(stmt)
    assert sql.startswith("UPDATE access_requests SET")
    assert "WHERE access_requests.id = %(id_1)s::UUID AND access_requests.status = %(status_1)s" in sql
    assert "RETURNING access_requests.email, access_requests.firebase_uid" in sql
    params = stmt.compile(dialect=postgresql.dialect()).params
    assert params["id_1"] == rid
    assert params["status_1"] == "pending"
    assert params["status"] == status and params["decided_via"] == "link" and params["decided_at"] == NOW


def test_user_insert_absorbs_either_unique_conflict_instead_of_raising():
    sql = _sql(
        service._insert_user_stmt(email="ada@example.com", firebase_uid="uid-ada", display_name="Ada L", now=NOW)
    )
    assert sql.startswith("INSERT INTO users (id, email, firebase_uid, display_name, created_at)")
    # No conflict target: covers users.email AND users.firebase_uid.
    assert "ON CONFLICT DO NOTHING" in sql
    assert "DO UPDATE" not in sql  # an existing account is never rewritten by an approval
    assert sql.endswith("RETURNING users.id")


def test_member_check_mirrors_the_sign_in_gate():
    sql = _sql(service._member_stmt(ADA))
    assert "users.firebase_uid = %(firebase_uid_1)s" in sql
    assert "users.email = %(email_1)s AND users.firebase_uid IS NULL" in sql


def test_statements_are_column_explicit_for_users():
    """Pre-migration discipline (rule 11): a later column added to `users` by another
    branch must not break these queries on a not-yet-migrated database."""
    assert _sql(service._member_stmt(ADA)).startswith("SELECT users.id FROM users")


class _DriverError(Exception):
    def __init__(self, pgcode):
        self.pgcode = pgcode


class _Boom:
    def __init__(self, pgcode):
        self._pgcode = pgcode

    def get_session(self):
        raise ProgrammingError("SELECT 1", {}, _DriverError(self._pgcode))


@pytest.mark.parametrize(
    "call",
    [
        lambda db: service.get_status(db, ADA),
        lambda db: service.submit(db, ADA, "Ada", "L", notify=True),
        lambda db: service.claim_unnotified(db, ADA),
        lambda db: service.release_notice(db, service.NoticeJob(uuid4(), "a@example.com", "A", "B", 0, NOW)),
        lambda db: service.get_request(db, uuid4()),
        lambda db: service.find_by_email(db, "ada@example.com"),
        lambda db: service.list_pending(db),
        lambda db: service.decide(db, uuid4(), "approve", via="cli"),
    ],
)
def test_every_public_function_translates_undefined_table_and_only_that(call):
    with pytest.raises(service.AccessRequestsUnavailableError):
        call(_Boom("42P01"))
    # Any OTHER programming error (e.g. undefined column) is a real bug and must stay loud.
    with pytest.raises(ProgrammingError):
        call(_Boom("42703"))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, 20), ("", 20), ("5", 5), ("0", 0), ("-3", 20), ("lots", 20), (" 7 ", 7)],
)
def test_daily_cap_env_never_parses_to_unlimited(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("ACCESS_REQUEST_DAILY_EMAIL_CAP", raising=False)
    else:
        monkeypatch.setenv("ACCESS_REQUEST_DAILY_EMAIL_CAP", raw)
    assert service.daily_notice_cap() == expected


def test_decide_rejects_unknown_action_before_touching_the_database():
    class _NoDb:
        def get_session(self):
            raise AssertionError("must not open a session")

    with pytest.raises(ValueError):
        service.decide(_NoDb(), uuid4(), "delete", via="cli")
