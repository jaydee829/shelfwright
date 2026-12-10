"""Firebase Auth verification + signup policy for the FastAPI layer (Lift 1, ADR-048).

Trust boundary: identity comes ONLY from a verified Firebase ID token. The decoded
token's uid/email drive user resolution; SIGNUP_MODE decides what happens to verified
strangers (invite → 403, open → auto-create). On success the user context is set —
the same channel the MCP tools read (core/user_context.py).

401 = missing/invalid/expired token. 403 = valid identity, not invited."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
from typing import NamedTuple
from uuid import UUID

import firebase_admin
from fastapi import Header, HTTPException
from firebase_admin import auth as firebase_auth
from sqlalchemy.exc import IntegrityError

from agentic_librarian.access.names import InvalidEmailError, clean_email
from agentic_librarian.core.user_context import current_user_id
from agentic_librarian.db.models import User
from agentic_librarian.db.session import DatabaseManager

logger = logging.getLogger(__name__)

db_manager = DatabaseManager()
_firebase_init_lock = threading.Lock()


def set_db_manager(new_manager: DatabaseManager):
    """Override the global db_manager (primarily for testing) — mcp/server.py pattern."""
    global db_manager
    db_manager = new_manager


class AuthenticatedUser(NamedTuple):
    """Detached identity snapshot — endpoints never touch the ORM row."""

    id: UUID
    email: str


class VerifiedIdentity(NamedTuple):
    """A verified sign-in that is NOT (yet) a member: uid + lowercased verified email."""

    uid: str
    email: str


def _bearer_token(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token.")
    token = authorization[7:].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Missing bearer token.")
    return token


def _ensure_firebase_app() -> None:
    """Lazy one-time init with Application Default Credentials (the Cloud Run runtime
    SA in prod; gcloud ADC in dev). Lazy so tests that fake _verify_token never need
    Firebase at all.

    Serialized (GH #93 follow-up): auth now runs in real threads, so two cold-start
    requests could both attempt initialize_app — the loser's ValueError would surface
    as a spurious 401 for a valid token."""
    with _firebase_init_lock:
        try:
            firebase_admin.get_app()
        except ValueError:
            # another thread won the init race between our check and call
            with contextlib.suppress(ValueError):
                firebase_admin.initialize_app()


def _verify_token(token: str) -> dict:
    """Seam for tests: monkeypatch THIS to fake Firebase. Verification is offline —
    JWT signature against Google's published certs; no per-request Google API call."""
    _ensure_firebase_app()
    return firebase_auth.verify_id_token(token)


def _signup_mode() -> str:
    """'invite' unless explicitly 'open' — any other value fails toward closed."""
    return "open" if os.environ.get("SIGNUP_MODE", "invite").strip().lower() == "open" else "invite"


def _verified_claims(token: str) -> dict:
    """Verify the Firebase ID token and map every failure to its HTTP status — the one
    place that mapping lives, shared by the member gate (_resolve_user) and the
    pre-membership access-request routes (get_verified_identity, GH #165)."""
    try:
        return _verify_token(token)
    except (ValueError, firebase_auth.InvalidIdTokenError) as e:
        # ExpiredIdTokenError/RevokedIdTokenError subclass InvalidIdTokenError;
        # ValueError covers malformed token strings. Log the cause — FastAPI does
        # not surface HTTPException.__cause__ anywhere.
        logger.info("token verification rejected: %s: %s", type(e).__name__, e)
        raise HTTPException(status_code=401, detail="Invalid or expired credentials.") from e
    except firebase_auth.CertificateFetchError as e:
        # Google's public-cert fetch failed — an OUR-SIDE outage, not the user's
        # credentials. 503 keeps the 2am pager signal honest (T5 review).
        logger.warning("certificate fetch failed during token verification: %s", e)
        raise HTTPException(status_code=503, detail="Authentication service unavailable.") from e
    except Exception as e:
        # Unknown failure (ADC misconfig, SDK surprise): fail CLOSED but loudly.
        logger.exception("unexpected token verification failure")
        raise HTTPException(status_code=401, detail="Invalid or expired credentials.") from e


def _resolve_user(token: str) -> AuthenticatedUser:
    """Sync body of the auth dependency: verify the Firebase token and resolve (or
    provision) the user row. Runs via asyncio.to_thread (GH #93) — verify_id_token's
    JWT check and the DB query/insert otherwise block the event loop on EVERY request.
    HTTPExceptions raised here propagate through to_thread unchanged."""
    decoded = _verified_claims(token)

    uid = decoded["uid"]
    email = (decoded.get("email") or "").strip().lower()
    email_verified = bool(decoded.get("email_verified"))

    with db_manager.get_session() as session:
        user = session.query(User).filter(User.firebase_uid == uid).first()
        if user is None and email and email_verified:
            # Claim-by-email: an invited row (firebase_uid NULL) is linked on first
            # sign-in. email_verified is REQUIRED — no claiming invites via spoofed,
            # unverified emails (ADR-048).
            user = session.query(User).filter(User.email == email, User.firebase_uid.is_(None)).first()
            if user is not None:
                user.firebase_uid = uid
                if not user.display_name:
                    user.display_name = decoded.get("name")
                session.flush()
        if user is None:
            if _signup_mode() != "open":
                raise HTTPException(status_code=403, detail="This account has not been invited.")
            if not email or not email_verified:
                raise HTTPException(status_code=403, detail="A verified email address is required to sign up.")
            # Known accepted race (friends-scale): two concurrent first requests can
            # both reach this insert. Now genuinely parallel in-process (auth runs in
            # real threads, GH #93) rather than just cross-request — handled by catch
            # + re-query instead of 500ing.
            try:
                user = User(email=email, firebase_uid=uid, display_name=decoded.get("name"))
                session.add(user)
                session.flush()
            except IntegrityError:
                session.rollback()
                user = session.query(User).filter(User.firebase_uid == uid).first()
                if user is None:
                    raise HTTPException(status_code=401, detail="Invalid or expired credentials.") from None
        result = AuthenticatedUser(id=user.id, email=user.email)
    return result


async def get_current_user(authorization: str | None = Header(None)) -> AuthenticatedUser:
    """FastAPI dependency: verify the Firebase ID token, resolve (or provision) the
    user row, set the user context, return the identity (ADR-048).

    MUST stay `async def`: a sync dependency runs in a threadpool, and a ContextVar
    set there is invisible to the endpoint. As a coroutine it shares the request
    task's context, which Starlette propagates into sync endpoints. The blocking
    verify+DB body runs via to_thread (GH #93); ONLY the ContextVar set lives here."""
    token = _bearer_token(authorization)
    result = await asyncio.to_thread(_resolve_user, token)
    current_user_id.set(result.id)
    return result


def _identity_from_token(token: str) -> VerifiedIdentity:
    decoded = _verified_claims(token)
    uid = decoded.get("uid")
    try:
        # Stricter than the member gate on purpose: this address is written to a table,
        # an email, and an HTML page before any operator has vouched for the person.
        email = clean_email(decoded.get("email"))
    except InvalidEmailError:
        email = ""
    if not isinstance(uid, str) or not uid or not email or decoded.get("email_verified") is not True:
        raise HTTPException(status_code=403, detail="A verified email address is required.")
    return VerifiedIdentity(uid=uid, email=email)


async def get_verified_identity(authorization: str | None = Header(None)) -> VerifiedIdentity:
    """FastAPI dependency for the request-access routes (GH #165): a verified Firebase
    sign-in with a verified email, and NOTHING more.

    Unlike get_current_user this never reads or writes the users table, never auto-creates
    anyone, and never sets the user context — the caller is by definition not a member
    yet, so no member-scoped tool or query may run on their behalf.

    Raises:
        HTTPException: 401 missing/invalid token, 403 no verified email, 503 cert outage.
    """
    return await asyncio.to_thread(_identity_from_token, _bearer_token(authorization))
