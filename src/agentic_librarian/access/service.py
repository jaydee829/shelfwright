"""Access-request persistence and the one decision code path (GH #165, ADR-065).

Invariants this module owns:

* **One writer for status.** ``decide`` flips ``pending → approved|declined`` with a single
  conditional UPDATE; a decided request never flips, whoever asks and however often.
* **Approval can only create the account that asked.** The users row is built from the
  request row's own ``email`` + ``firebase_uid`` (both written from a verified identity
  token), never from anything in the approving request.
* **No session spans an external call** (ADR-059): every function returns plain values;
  callers send mail after the session has closed.
* **The table may not exist yet.** Every public function translates Postgres
  "undefined table" into ``AccessRequestsUnavailableError`` so callers can answer 503
  instead of 500. Queries are column-explicit throughout.
"""

from __future__ import annotations

import functools
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import NamedTuple, ParamSpec, TypeVar
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from agentic_librarian.db.models import AccessRequest, User
from agentic_librarian.db.session import DatabaseManager

logger = logging.getLogger(__name__)

PENDING = "pending"
APPROVED = "approved"
DECLINED = "declined"
_STATUS_FOR_ACTION = {"approve": APPROVED, "decline": DECLINED}

# A re-submit inside this window updates names but does not email the operator again.
# Kept at 24h on purpose: with one last_notified_at per row, "rows notified in the last
# 24h" is then exactly "notices sent in the last 24h", so the same column is the daily cap.
NOTIFY_COOLDOWN = timedelta(hours=24)
DEFAULT_DAILY_NOTICE_CAP = 20
_UNDEFINED_TABLE = "42P01"
_NOTIFY_LOCK_KEY = "shelfwright:access-request-notify"

P = ParamSpec("P")
R = TypeVar("R")


class AccessRequestsUnavailableError(RuntimeError):
    """The access_requests table is not there yet (migration not run)."""


class Identity(NamedTuple):
    """A VERIFIED sign-in: uid and lowercased, email_verified address from the ID token."""

    uid: str
    email: str


class StatusView(NamedTuple):
    """What a requester may learn about their OWN request. ``status`` is one of
    ``none`` / ``pending`` / ``approved``; declined is reported as ``pending`` by design.
    Deliberately carries nothing else requester-visible (no names, no timestamps): any
    stored field that a re-submit can change on a pending row but not on a declined one
    would tell the two apart.

    ``unnotified`` is for the server only: a genuinely pending request the operator has
    never been emailed about (mail was off, capped, or failed)."""

    status: str
    unnotified: bool = False


class NoticeJob(NamedTuple):
    """Everything needed to email the operator, captured before the session closed."""

    request_id: UUID
    email: str
    first_name: str
    last_name: str
    other_pending: int
    claimed_at: datetime


class SubmitResult(NamedTuple):
    """Outcome of a submission: the requester-visible status and an optional notice to send."""

    status: str
    notice: NoticeJob | None


class RequestView(NamedTuple):
    """A request as the operator sees it (decision page, CLI)."""

    id: UUID
    email: str
    first_name: str
    last_name: str
    status: str
    created_at: datetime | None
    decided_at: datetime | None
    last_notified_at: datetime | None


class DecisionResult(NamedTuple):
    """Result of ``decide``.

    ``outcome`` is ``approved`` / ``declined`` (this call made the decision),
    ``already_approved`` / ``already_declined`` (someone already had — nothing changed),
    ``not_found``, or ``conflict`` (approval impossible: the email or uid already belongs
    to a different account; the request is left pending)."""

    outcome: str
    request: RequestView | None = None

    @property
    def changed(self) -> bool:
        """True only when THIS call moved the request out of pending."""
        return self.outcome in (APPROVED, DECLINED)


class _ApprovalConflictError(Exception):
    """Raised inside the decide transaction to roll the status flip back."""


def _translate_missing_table(fn: Callable[P, R]) -> Callable[P, R]:
    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return fn(*args, **kwargs)
        except ProgrammingError as exc:
            if getattr(exc.orig, "pgcode", None) == _UNDEFINED_TABLE:
                raise AccessRequestsUnavailableError("access_requests table is missing") from exc
            raise

    return wrapper


def daily_notice_cap() -> int:
    """Global cap on operator notices per rolling 24h (``ACCESS_REQUEST_DAILY_EMAIL_CAP``).
    Unparseable or negative values fall back to the default rather than to "unlimited"."""
    raw = os.environ.get("ACCESS_REQUEST_DAILY_EMAIL_CAP", "").strip()
    try:
        value = int(raw) if raw else DEFAULT_DAILY_NOTICE_CAP
    except ValueError:
        return DEFAULT_DAILY_NOTICE_CAP
    return value if value >= 0 else DEFAULT_DAILY_NOTICE_CAP


# --- statements (module-level builders so the pg SQL can be compile-inspected) ----------

_VIEW_COLUMNS = (
    AccessRequest.id,
    AccessRequest.email,
    AccessRequest.first_name,
    AccessRequest.last_name,
    AccessRequest.status,
    AccessRequest.created_at,
    AccessRequest.decided_at,
    AccessRequest.last_notified_at,
)


def _member_stmt(identity: Identity):
    """Would this identity pass the existing gate (auth._resolve_user)? Linked by uid, or
    an invited row (uid NULL) claimable by this verified email."""
    return (
        select(User.id)
        .where(
            or_(
                User.firebase_uid == identity.uid,
                and_(User.email == identity.email, User.firebase_uid.is_(None)),
            )
        )
        .limit(1)
    )


def _insert_request_stmt(identity: Identity, first_name: str, last_name: str, now: datetime):
    return (
        pg_insert(AccessRequest)
        .values(
            id=uuid4(),
            email=identity.email,
            firebase_uid=identity.uid,
            first_name=first_name,
            last_name=last_name,
            status=PENDING,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing(index_elements=[AccessRequest.email])
        .returning(AccessRequest.id)
    )


def _refresh_pending_stmt(identity: Identity, first_name: str, last_name: str, now: datetime):
    # status = 'pending' in the WHERE is what keeps a decided request frozen: a declined
    # or approved row is never rewritten by a re-submit.
    return (
        update(AccessRequest)
        .where(AccessRequest.email == identity.email, AccessRequest.status == PENDING)
        .values(first_name=first_name, last_name=last_name, firebase_uid=identity.uid, updated_at=now)
    )


def _claim_notice_stmt(email: str, now: datetime, *, only_unnotified: bool = False):
    # only_unnotified is the status-poll path: merely LOOKING at a pending request must
    # never re-notify one the operator already heard about, however old.
    due = AccessRequest.last_notified_at.is_(None)
    if not only_unnotified:
        due = or_(due, AccessRequest.last_notified_at < now - NOTIFY_COOLDOWN)
    return (
        update(AccessRequest)
        .where(AccessRequest.email == email, AccessRequest.status == PENDING, due)
        .values(last_notified_at=now)
        .returning(AccessRequest.id, AccessRequest.email, AccessRequest.first_name, AccessRequest.last_name)
    )


def _release_notice_stmt(request_id: UUID, claimed_at: datetime):
    # Compare-and-clear: only the exact claim being handed back, and only while pending.
    return (
        update(AccessRequest)
        .where(
            AccessRequest.id == request_id,
            AccessRequest.status == PENDING,
            AccessRequest.last_notified_at == claimed_at,
        )
        .values(last_notified_at=None)
    )


def _decide_stmt(request_id: UUID, new_status: str, via: str, now: datetime):
    return (
        update(AccessRequest)
        .where(AccessRequest.id == request_id, AccessRequest.status == PENDING)
        .values(status=new_status, decided_at=now, decided_via=via, updated_at=now)
        .returning(AccessRequest.email, AccessRequest.firebase_uid, AccessRequest.first_name, AccessRequest.last_name)
    )


def _insert_user_stmt(*, email: str, firebase_uid: str, display_name: str, now: datetime):
    # No conflict target: BOTH unique constraints (email, firebase_uid) must resolve to
    # "nothing inserted" rather than an IntegrityError — a CLI invite or a second approval
    # can land between our read and this write.
    return (
        pg_insert(User)
        .values(id=uuid4(), email=email, firebase_uid=firebase_uid, display_name=display_name, created_at=now)
        .on_conflict_do_nothing()
        .returning(User.id)
    )


# --- helpers ----------------------------------------------------------------------------


def _view(row) -> RequestView:
    return RequestView(
        id=row.id,
        email=row.email,
        first_name=row.first_name,
        last_name=row.last_name,
        status=row.status,
        created_at=row.created_at,
        decided_at=row.decided_at,
        last_notified_at=row.last_notified_at,
    )


def _is_member(session: Session, identity: Identity) -> bool:
    return session.execute(_member_stmt(identity)).first() is not None


def _claim_notice(session: Session, email: str, now: datetime, *, only_unnotified: bool = False) -> NoticeJob | None:
    """Atomically take this request's notification slot, honouring cooldown + daily cap."""
    if session.get_bind().dialect.name == "postgresql":
        # Serialise count-then-claim across requests so concurrent submits from different
        # addresses cannot each see "under the cap" and overshoot it. Transaction-scoped.
        session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": _NOTIFY_LOCK_KEY})
    cap = daily_notice_cap()
    sent = session.execute(
        select(func.count()).select_from(AccessRequest).where(AccessRequest.last_notified_at >= now - NOTIFY_COOLDOWN)
    ).scalar_one()
    if sent >= cap:
        logger.warning("access-request daily notice cap reached (%d); request stored without a notice", cap)
        return None
    claimed = session.execute(_claim_notice_stmt(email, now, only_unnotified=only_unnotified)).first()
    if claimed is None:
        return None
    other_pending = session.execute(
        select(func.count())
        .select_from(AccessRequest)
        .where(AccessRequest.status == PENDING, AccessRequest.id != claimed.id)
    ).scalar_one()
    return NoticeJob(
        request_id=claimed.id,
        email=claimed.email,
        first_name=claimed.first_name,
        last_name=claimed.last_name,
        other_pending=other_pending,
        claimed_at=now,
    )


# --- public API -------------------------------------------------------------------------


@_translate_missing_table
def get_status(db: DatabaseManager, identity: Identity) -> StatusView:
    """Report the caller's OWN request state.

    Args:
        db: Database manager.
        identity: The verified caller. Nothing else selects the row, so this cannot be
            used to probe anyone else's request.

    Returns:
        ``approved`` when the caller would now pass the sign-in gate; ``pending`` for a
        stored request in any other state (a declined one included — by design);
        ``none`` when there is no request.

    Raises:
        AccessRequestsUnavailableError: The table is missing.
    """
    with db.get_session() as session:
        if _is_member(session, identity):
            return StatusView(APPROVED)
        row = session.execute(
            select(AccessRequest.status, AccessRequest.last_notified_at).where(AccessRequest.email == identity.email)
        ).first()
        if row is None:
            return StatusView("none")
        return StatusView(PENDING, unnotified=row.status == PENDING and row.last_notified_at is None)


@_translate_missing_table
def claim_unnotified(db: DatabaseManager, identity: Identity, *, now: datetime | None = None) -> NoticeJob | None:
    """Take the notification slot for the caller's pending request IF the operator has
    never been emailed about it — the self-healing path behind the status poll.

    Without this a request stored while mail was off, capped, or failing would wait
    forever: the requester sees "request received" and has no form left to re-submit.

    Args:
        db: Database manager.
        identity: The verified caller.
        now: Clock override for tests.

    Returns:
        A ``NoticeJob`` to send, or None (already notified, decided, capped, or no request).

    Raises:
        AccessRequestsUnavailableError: The table is missing.
    """
    now = now or datetime.now(UTC)
    with db.get_session() as session:
        return _claim_notice(session, identity.email, now, only_unnotified=True)


@_translate_missing_table
def release_notice(db: DatabaseManager, notice: NoticeJob) -> None:
    """Hand back a notification slot whose email definitely did not go out, so a later
    visit can try again and the failed attempt stops counting toward the daily cap.

    Args:
        db: Database manager.
        notice: The job returned by ``submit`` / ``claim_unnotified``.

    Raises:
        AccessRequestsUnavailableError: The table is missing.
    """
    with db.get_session() as session:
        session.execute(_release_notice_stmt(notice.request_id, notice.claimed_at))


@_translate_missing_table
def submit(
    db: DatabaseManager,
    identity: Identity,
    first_name: str,
    last_name: str,
    *,
    notify: bool,
    now: datetime | None = None,
) -> SubmitResult:
    """Store (or refresh) the caller's request and decide whether to notify the operator.

    Args:
        db: Database manager.
        identity: The verified caller; their email is the request key.
        first_name: Cleaned first name.
        last_name: Cleaned last name.
        notify: Whether mail can be sent right now. When False no notification slot
            is claimed; the request is notified by ``claim_unnotified`` the next time
            its requester's page checks status after mail is working.
        now: Clock override for tests.

    Returns:
        The requester-visible status plus a ``NoticeJob`` when the operator should be
        emailed (first submit, or a re-submit after the cooldown, and under the cap).

    Raises:
        AccessRequestsUnavailableError: The table is missing.
    """
    now = now or datetime.now(UTC)
    with db.get_session() as session:
        if _is_member(session, identity):
            return SubmitResult(APPROVED, None)
        inserted = session.execute(_insert_request_stmt(identity, first_name, last_name, now)).scalar_one_or_none()
        if inserted is None:
            session.execute(_refresh_pending_stmt(identity, first_name, last_name, now))
        notice = _claim_notice(session, identity.email, now) if notify else None
    return SubmitResult(PENDING, notice)


@_translate_missing_table
def get_request(db: DatabaseManager, request_id: UUID) -> RequestView | None:
    """Fetch one request by id (read-only; used to render the confirm page)."""
    with db.get_session() as session:
        row = session.execute(select(*_VIEW_COLUMNS).where(AccessRequest.id == request_id)).first()
        return _view(row) if row is not None else None


@_translate_missing_table
def find_by_email(db: DatabaseManager, email: str) -> RequestView | None:
    """Fetch one request by (lowercased) email — the CLI's lookup key."""
    with db.get_session() as session:
        row = session.execute(select(*_VIEW_COLUMNS).where(AccessRequest.email == email)).first()
        return _view(row) if row is not None else None


@_translate_missing_table
def list_pending(db: DatabaseManager) -> list[RequestView]:
    """All pending requests, oldest first."""
    with db.get_session() as session:
        rows = session.execute(
            select(*_VIEW_COLUMNS)
            .where(AccessRequest.status == PENDING)
            .order_by(AccessRequest.created_at, AccessRequest.id)
        ).all()
        return [_view(r) for r in rows]


@_translate_missing_table
def decide(
    db: DatabaseManager, request_id: UUID, action: str, *, via: str, now: datetime | None = None
) -> DecisionResult:
    """Approve or decline a request — the single code path behind the email link AND the CLI.

    Idempotent and non-flipping: only a ``pending`` request changes. Approval inserts the
    users row for exactly the request's own email + uid in the same transaction; if that
    account cannot exist (the email or uid already belongs to a *different* account) the
    whole decision rolls back and the request stays pending.

    Args:
        db: Database manager.
        request_id: The request to decide (from a verified token, or a CLI lookup).
        action: ``"approve"`` or ``"decline"``.
        via: ``"link"`` or ``"cli"`` — audit only.
        now: Clock override for tests.

    Returns:
        A ``DecisionResult``; ``.changed`` is True only if this call made the decision.

    Raises:
        ValueError: Unknown action.
        AccessRequestsUnavailableError: The table is missing.
    """
    new_status = _STATUS_FOR_ACTION.get(action)
    if new_status is None:
        raise ValueError(f"unknown action {action!r}")
    now = now or datetime.now(UTC)
    try:
        with db.get_session() as session:
            # Concurrent decisions queue on this row lock; the loser re-evaluates
            # status = 'pending' after the winner commits, matches nothing, and reports
            # the winner's outcome below.
            claimed = session.execute(_decide_stmt(request_id, new_status, via, now)).first()
            current = session.execute(select(*_VIEW_COLUMNS).where(AccessRequest.id == request_id)).first()
            if current is None:
                return DecisionResult("not_found")
            view = _view(current)
            if claimed is None:
                if view.status == PENDING:
                    # Defensive only: under READ COMMITTED an UPDATE that waited on a
                    # decision which then rolled back re-checks and claims the row itself,
                    # so "matched nothing yet still pending" should not occur.
                    return DecisionResult("conflict", view)
                return DecisionResult(f"already_{view.status}", view)
            if new_status == DECLINED:
                return DecisionResult(DECLINED, view)
            created = session.execute(
                _insert_user_stmt(
                    email=claimed.email,
                    firebase_uid=claimed.firebase_uid,
                    display_name=f"{claimed.first_name} {claimed.last_name}",
                    now=now,
                )
            ).scalar_one_or_none()
            if created is None:
                # Something already holds this email or uid. Fine if it is this same
                # person (already linked, or a CLI invite that claim-by-email will link);
                # anything else must NOT be reported as an approval.
                same_person = session.execute(
                    select(User.id)
                    .where(
                        User.email == claimed.email,
                        or_(User.firebase_uid.is_(None), User.firebase_uid == claimed.firebase_uid),
                    )
                    .limit(1)
                ).first()
                if same_person is None:
                    raise _ApprovalConflictError
            return DecisionResult(APPROVED, view)
    except _ApprovalConflictError:
        logger.warning("access request %s could not be approved: email/uid belongs to another account", request_id)
        return DecisionResult("conflict", get_request(db, request_id))
