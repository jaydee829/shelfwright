"""A reader's own Claude key: status, save, settings, try again, remove (GH #192 slice 2, ADR-150).

Under `/api/me/claude-key`, always the signed-in reader's own row (the session's account id, never an id from the
request), vendor `anthropic` only: a `gemini` row is never read or written here.

| Route | Does |
|---|---|
| `GET` | the status; never reads `encrypted_key` (column-explicit) |
| `PUT` | refuses an Admin key, checks the key with Anthropic (one free request), seals it bound to the reader and vendor, and writes it in one statement (insert or overwrite: `ON CONFLICT`) |
| `PATCH` | the switch, the preset, the daily cap; never the key, its hint, its state or its saved date |
| `POST /check` | try again: opens the stored key, checks it, sets or clears the "not working" mark |
| `DELETE` | removes the row; idempotent |

**The feature gate.** With `CLAUDE_OWN_KEYS` anything but `enabled` (the owner's decision 3: off for every account, or
on for every account), `GET` answers `{"available": false}` and every other route 404 `not_available`; nothing reads
the table or loads the key store.

**The key.** It arrives only in `PUT`'s body. This router's routes catch their own request-validation errors and answer
with a fixed body, so FastAPI's default 422 (which quotes the offending input) never sees it, and malformed JSON is
refused the same way. The body model holds it as `SecretStr`; the handler turns it into a `ReaderKey` at once. No
response, log line, error or row holds it except as ciphertext. Responses carry fixed words; logs carry reasons, kinds
and error classes.

**Rate limit.** At most `CHECKS_PER_WINDOW` checks (save and try again together) per account per `CHECK_WINDOW_SECONDS`,
in this process (two instances at most, invite-only sign-up: plan section 4.2), so the endpoint cannot test keys in bulk.

**Failures.** The key store's refusals (`not_configured`, `logging_unsafe`, KMS down, integrity) and a database failure
are a plain 503 "cannot store a key right now" and a warning naming the reason. A check Anthropic could not answer is a
503 and changes nothing stored. The key store and the check are imported inside the handlers, so importing the API loads
neither (nor the Anthropic SDK).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, SecretStr, StrictBool, StrictInt, StrictStr
from starlette.exceptions import HTTPException as StarletteHTTPException

from agentic_librarian.api.auth import AuthenticatedUser, get_current_user
from agentic_librarian.db.session import DatabaseManager

logger = logging.getLogger(__name__)

VENDOR = "anthropic"
GATE_SETTING = "CLAUDE_OWN_KEYS"
# The owner's decisions of 31 Dec 2026: presets as the mock-up (Economy and Balanced offered, Best coming later),
# default Balanced; the reader's cap 1 to 200, default 30.
OFFERED_PRESETS: tuple[str, ...] = ("economy", "balanced")
DEFAULT_PRESET = "balanced"
DEFAULT_CAP = 30
MIN_CAP, MAX_CAP = 1, 200
CHECKS_PER_WINDOW = 5
CHECK_WINDOW_SECONDS = 600.0
# An Anthropic key is a single token of these characters; anything else is refused before it goes anywhere.
_KEY_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")

WORKING, NOT_WORKING = "working", "not_working"

REFUSALS = {
    "admin_key": "This is an Admin key. Create a normal API key.",
    "key_invalid": "Anthropic did not accept this key.",
    "key_no_permission": "Anthropic says this key may not use the Claude API.",
    "malformed": "This does not look like a Claude API key.",
}
_INVALID_REQUEST = {"code": "invalid_request", "message": "The request could not be read."}
_NOT_AVAILABLE = {"code": "not_available", "message": "Your own Claude key is not available."}
_STORE_DOWN = {"code": "store_unavailable", "message": "Shelfwright cannot store a key right now. Try again later."}
_CHECK_DOWN = {"code": "check_unavailable", "message": "Anthropic could not check the key just now. Try again later."}
_NO_KEY = {"code": "no_key", "message": "No Claude key is saved."}
_KEY_CHANGED = {"code": "key_changed", "message": "The key changed while it was being checked. Check it again."}
_TOO_MANY = {"code": "too_many_checks", "message": "Too many key checks. Try again in a few minutes."}


def _now() -> datetime:
    return datetime.now(UTC)


# FastAPI's words for a body it could not parse (fastapi/routing.py, `get_request_handler`, read in 0.166.0); pinned by a
# test against the installed source, so a FastAPI that rewords it fails that test.
FASTAPI_BODY_PARSE_DETAIL = "There was an error parsing the body"


def _is_body_parse_failure(error: StarletteHTTPException) -> bool:
    """Exactly FastAPI's body-parsing 400: its status, its detail, and chained from what it could not parse. Anything
    else chained, such as the sign-in's `HTTPException(401 | 503) from e`, is not this."""
    return error.status_code == 400 and error.detail == FASTAPI_BODY_PARSE_DETAIL and error.__cause__ is not None


class _NoEchoRoute(APIRoute):
    """A route whose request-validation errors (a wrong type, a missing or extra field, malformed JSON) and body-parsing
    failures are answered with a fixed body here, so nothing that holds the body reaches the app's handlers.

    FastAPI's default 422 quotes the offending input, and its `RequestValidationError` for malformed JSON carries the
    whole body (`body=`). A body that is not UTF-8 is FastAPI's fixed 400 "There was an error parsing the body", raised
    `from` the `UnicodeDecodeError`, whose `.object` is the whole body. Both are caught here and dropped; the response is
    built after the `except` block, so it is chained to nothing and no frame keeps the error. Only that exact failure
    is replaced (`_is_body_parse_failure`); every other `HTTPException`, the sign-in dependency's chained 401 and 503
    included, passes through with its own status and body."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            status = 0
            try:
                return await original(request)
            except RequestValidationError:
                status = 422
            except StarletteHTTPException as error:  # FastAPI raises Starlette's class for a body it cannot parse
                if not _is_body_parse_failure(error):
                    raise  # the routes' own answers, the sign-in's 401/403/503 (chained or not): untouched
                status = 400
            return JSONResponse(status_code=status, content={"detail": _INVALID_REQUEST})

        return handler


router = APIRouter(prefix="/me/claude-key", route_class=_NoEchoRoute)


def own_keys_on() -> bool:
    """The feature gate: `CLAUDE_OWN_KEYS=enabled`, nothing else."""
    return os.environ.get(GATE_SETTING, "").strip() == "enabled"


def _refuse(status: int, detail: dict) -> HTTPException:
    return HTTPException(status_code=status, detail=detail)


# --- The rows ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class KeyRow:
    """What the status shows of a row: never the ciphertext."""

    key_hint: str | None
    updated_at: datetime
    enabled: bool | None
    preset: str | None
    daily_cap: int | None
    status: str | None
    status_reason: str | None
    status_at: datetime | None


class Rows(Protocol):
    """The reads and writes of one reader's `anthropic` row; `PostgresRows` is the real one."""

    def read(self, user_id: UUID) -> KeyRow | None: ...
    def sealed(self, user_id: UUID) -> tuple[bytes, str] | None: ...
    def save(self, user_id: UUID, *, ciphertext: bytes, kms_key_name: str, hint: str, status: str,
             reason: str | None, at: datetime) -> KeyRow: ...  # fmt: skip
    def settings(self, user_id: UUID, values: dict[str, Any]) -> bool: ...
    def mark(self, user_id: UUID, *, ciphertext: bytes, status: str, reason: str | None, at: datetime) -> bool: ...
    def delete(self, user_id: UUID) -> bool: ...


def status_select(user_id: UUID) -> Any:
    """The status read: the settings columns and the saved date, by reader and vendor; never `encrypted_key`."""
    from sqlalchemy import select  # noqa: PLC0415

    from agentic_librarian.db.models import UserCredential as C  # noqa: N817, PLC0415

    return select(
        C.key_hint, C.updated_at, C.enabled, C.preset, C.daily_cap, C.status, C.status_reason, C.status_at
    ).where(C.user_id == user_id, C.vendor == VENDOR)


def sealed_select(user_id: UUID) -> Any:
    """The ciphertext and its KMS key's name, for try again."""
    from sqlalchemy import select  # noqa: PLC0415

    from agentic_librarian.db.models import UserCredential as C  # noqa: N817, PLC0415

    return select(C.encrypted_key, C.kms_key_name).where(C.user_id == user_id, C.vendor == VENDOR)


def save_statement(
    user_id: UUID, *, ciphertext: bytes, kms_key_name: str, hint: str, status: str, reason: str | None, at: datetime
) -> Any:
    """Insert or overwrite the reader's key in one statement. A first save switches the key on with the default preset
    and cap; a replace keeps the reader's switch, preset and cap. Both set the key, its hint, its state and the saved
    date. Two first saves at once cannot both insert: the second updates (`ON CONFLICT` on the primary key)."""
    from sqlalchemy.dialects.postgresql import insert  # noqa: PLC0415

    from agentic_librarian.db.models import UserCredential as C  # noqa: N817, PLC0415

    key_values = {
        "encrypted_key": ciphertext,
        "kms_key_name": kms_key_name,
        "key_hint": hint,
        "status": status,
        "status_reason": reason,
        "status_at": at,
        "updated_at": at,
    }
    statement = insert(C).values(
        user_id=user_id,
        vendor=VENDOR,
        created_at=at,
        enabled=True,
        preset=DEFAULT_PRESET,
        daily_cap=DEFAULT_CAP,
        **key_values,
    )
    return statement.on_conflict_do_update(
        index_elements=[C.user_id, C.vendor], set_={name: statement.excluded[name] for name in key_values}
    ).returning(C.key_hint, C.updated_at, C.enabled, C.preset, C.daily_cap, C.status, C.status_reason, C.status_at)


def settings_statement(user_id: UUID, values: dict[str, Any]) -> Any:
    """The settings the reader changed, and nothing else: not the key, its hint, its state or its saved date."""
    from sqlalchemy import update  # noqa: PLC0415

    from agentic_librarian.db.models import UserCredential as C  # noqa: N817, PLC0415

    unknown = set(values) - {"enabled", "preset", "daily_cap"}
    if unknown or not values:
        raise ValueError("settings may set enabled, preset and daily_cap only")
    # updated_at is the saved date of the key: it would otherwise move by the column's onupdate.
    return (
        update(C)
        .where(C.user_id == user_id, C.vendor == VENDOR)
        .values(**values, updated_at=C.updated_at)
        .execution_options(synchronize_session=False)
    )


def mark_statement(user_id: UUID, *, ciphertext: bytes, status: str, reason: str | None, at: datetime) -> Any:
    """The app's finding about the key that was checked, and only that key: a row whose ciphertext changed meanwhile (a
    replace, or a remove and a new save) is not matched, so an old key's result never lands on the new one. Not the
    switch (the reader's) and not the saved date."""
    from sqlalchemy import update  # noqa: PLC0415

    from agentic_librarian.db.models import UserCredential as C  # noqa: N817, PLC0415

    return (
        update(C)
        .where(C.user_id == user_id, C.vendor == VENDOR, C.encrypted_key == ciphertext)
        .values(status=status, status_reason=reason, status_at=at, updated_at=C.updated_at)
        .execution_options(synchronize_session=False)
    )


def delete_statement(user_id: UUID) -> Any:
    from sqlalchemy import delete  # noqa: PLC0415

    from agentic_librarian.db.models import UserCredential as C  # noqa: N817, PLC0415

    return delete(C).where(C.user_id == user_id, C.vendor == VENDOR).execution_options(synchronize_session=False)


class PostgresRows:
    """The real rows, each operation in a session of its own."""

    def __init__(self, manager: DatabaseManager | None = None) -> None:
        self._manager = manager

    @property
    def manager(self) -> DatabaseManager:
        if self._manager is None:
            self._manager = DatabaseManager()
        return self._manager

    def read(self, user_id: UUID) -> KeyRow | None:
        with self.manager.get_session() as session:
            found = session.execute(status_select(user_id)).one_or_none()
        return None if found is None else KeyRow(*found)

    def sealed(self, user_id: UUID) -> tuple[bytes, str] | None:
        with self.manager.get_session() as session:
            found = session.execute(sealed_select(user_id)).one_or_none()
        return None if found is None else (bytes(found[0]), found[1])

    def save(self, user_id: UUID, **values: Any) -> KeyRow:
        with self.manager.get_session() as session:
            return KeyRow(*session.execute(save_statement(user_id, **values)).one())

    def settings(self, user_id: UUID, values: dict[str, Any]) -> bool:
        with self.manager.get_session() as session:
            return session.execute(settings_statement(user_id, values)).rowcount == 1

    def mark(self, user_id: UUID, *, ciphertext: bytes, status: str, reason: str | None, at: datetime) -> bool:
        with self.manager.get_session() as session:
            statement = mark_statement(user_id, ciphertext=ciphertext, status=status, reason=reason, at=at)
            return session.execute(statement).rowcount == 1

    def delete(self, user_id: UUID) -> bool:
        with self.manager.get_session() as session:
            return session.execute(delete_statement(user_id)).rowcount == 1


rows: Rows = PostgresRows()


def set_rows(new_rows: Rows) -> None:
    """Test seam, and how the API's start-up hands this module the shared pool (`PostgresRows(shared)`). Deliberately
    not a `set_db_manager`: the eval swaps every such module onto its own database, and it never touches reader keys."""
    global rows
    rows = new_rows


# --- The rate limit -------------------------------------------------------------------------------------------------


class CheckLimit:
    """At most `limit` checks per account per `window` seconds, in this process."""

    def __init__(self, limit: int = CHECKS_PER_WINDOW, window: float = CHECK_WINDOW_SECONDS) -> None:
        self.limit, self.window = limit, window
        self._seen: dict[UUID, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _current(self, user_id: UUID, now: float) -> deque[float]:
        seen = self._seen[user_id]
        while seen and now - seen[0] >= self.window:
            seen.popleft()
        return seen

    def full(self, user_id: UUID, now: float | None = None) -> bool:
        """Whether the reader's slots are used up; takes none."""
        now = time.monotonic() if now is None else now
        with self._lock:
            return len(self._current(user_id, now)) >= self.limit

    def take(self, user_id: UUID, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            seen = self._current(user_id, now)
            if len(seen) >= self.limit:
                return False
            seen.append(now)
            return True


check_limit = CheckLimit()


# --- The status -----------------------------------------------------------------------------------------------------


def _iso(moment: datetime | None) -> str | None:
    return None if moment is None else moment.isoformat()


def status_of(row: KeyRow | None) -> dict[str, Any]:
    """The status the routes return; an empty setting reads as its default."""
    if row is None:
        return {"available": True, "saved": False, "presets_offered": list(OFFERED_PRESETS)}
    return {
        "available": True,
        "saved": True,
        "hint": row.key_hint,
        "saved_at": _iso(row.updated_at),
        "enabled": bool(row.enabled),
        "preset": row.preset or DEFAULT_PRESET,
        "daily_cap": row.daily_cap or DEFAULT_CAP,
        "status": row.status or WORKING,
        "status_reason": row.status_reason,
        "status_at": _iso(row.status_at),
        "presets_offered": list(OFFERED_PRESETS),
    }


def _gate() -> None:
    if not own_keys_on():
        raise _refuse(404, _NOT_AVAILABLE)


def _read(user_id: UUID) -> KeyRow | None:
    try:
        return rows.read(user_id)
    except Exception as error:  # noqa: BLE001 - a fixed 503, the class in the log
        logger.warning("claude key: reading the row failed (%s)", type(error).__name__)
        raise _refuse(503, _STORE_DOWN) from None


def _write(action: Callable[[], Any]) -> Any:
    try:
        return action()
    except Exception as error:  # noqa: BLE001 - as _read
        logger.warning("claude key: writing the row failed (%s)", type(error).__name__)
        raise _refuse(503, _STORE_DOWN) from None


def _store_that_can_take_a_key(claude_keys: Any) -> Any:
    """The process's key store, if it is configured and its KMS client could not log a key now; else a 503."""
    try:
        store = claude_keys.default_store()
        # Pin, then ask: the client (which pins on its build) is not built before this question any more.
        if claude_keys.logging_unsafe_after_pin():
            raise claude_keys.KeyStoreError("logging_unsafe")
    except claude_keys.KeyStoreError as error:
        logger.warning("claude key: the key store cannot take a key (%s)", error.reason)
        raise _refuse(503, _STORE_DOWN) from None
    return store


# --- The routes -----------------------------------------------------------------------------------------------------


class KeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: SecretStr


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool | None = None
    preset: StrictStr | None = None
    daily_cap: StrictInt | None = None


@router.get("")
def get_status(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:  # noqa: B008
    if not own_keys_on():
        return {"available": False}
    return status_of(_read(user.id))


@router.put("")
def save_key(
    body: KeyIn = Body(...),  # noqa: B008
    user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
) -> dict[str, Any]:
    _gate()
    from agentic_librarian.agents import claude_key_check  # noqa: PLC0415 - not on the API's import path
    from agentic_librarian.core import claude_keys  # noqa: PLC0415 - as above

    raw = body.api_key.get_secret_value().strip()
    if not raw or len(raw) > claude_keys.MAX_KEY_LENGTH or not set(raw) <= _KEY_CHARACTERS:
        raise _refuse(422, {"code": "key_refused", "reason": "malformed", "message": REFUSALS["malformed"]})
    key = claude_keys.ReaderKey(raw)
    raw = ""
    if claude_key_check.is_admin_key(key):
        raise _refuse(422, {"code": "key_refused", "reason": "admin_key", "message": REFUSALS["admin_key"]})
    # Before any slot or request: a service that cannot store a key must not check one (it would tell valid from
    # invalid keys and store nothing). KMS being down is known only when the key is sealed, below.
    store = _store_that_can_take_a_key(claude_keys)
    if not check_limit.take(user.id):
        raise _refuse(429, _TOO_MANY)
    found = claude_key_check.check_key(key)
    if found.outcome in ("key_invalid", "key_no_permission"):
        raise _refuse(422, {"code": "key_refused", "reason": found.outcome, "message": REFUSALS[found.outcome]})
    if found.outcome not in ("ok", "no_credit", "spend_limit"):
        raise _refuse(503, _CHECK_DOWN)
    try:
        sealed = store.seal(key, user_id=user.id, vendor=VENDOR)
    except claude_keys.KeyStoreError as error:
        logger.warning("claude key: the key store refused to seal (%s)", error.reason)
        raise _refuse(503, _STORE_DOWN) from None
    # A key Anthropic accepted that has no credit or is at its spend limit is saved, and marked: Settings says why.
    status, reason = (WORKING, None) if found.outcome == "ok" else (NOT_WORKING, found.outcome)
    at = _now()
    written = _write(
        lambda: rows.save(
            user.id,
            ciphertext=sealed.ciphertext,
            kms_key_name=sealed.kms_key_name,
            hint=key.hint,
            status=status,
            reason=reason,
            at=at,
        )
    )
    logger.info("claude key: saved (%s)", status)
    return status_of(written)


@router.patch("")
def change_settings(
    body: SettingsIn = Body(...),  # noqa: B008
    user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
) -> dict[str, Any]:
    _gate()
    values = body.model_dump(exclude_none=True)
    if not values:
        raise _refuse(422, _INVALID_REQUEST)
    if "preset" in values and values["preset"] not in OFFERED_PRESETS:
        raise _refuse(422, {"code": "preset_not_offered", "message": "That model choice is not offered."})
    if "daily_cap" in values and not MIN_CAP <= values["daily_cap"] <= MAX_CAP:
        raise _refuse(422, {"code": "cap_out_of_range", "message": "The daily limit must be from 1 to 200."})
    if not _write(lambda: rows.settings(user.id, values)):
        raise _refuse(404, _NO_KEY)
    return status_of(_read(user.id))


@router.post("/check")
def try_again(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:  # noqa: B008
    _gate()
    from agentic_librarian.agents import claude_key_check  # noqa: PLC0415
    from agentic_librarian.core import claude_keys  # noqa: PLC0415

    # No read and no decrypt for a reader whose slots are used up; the slot itself is taken right before the request.
    if check_limit.full(user.id):
        raise _refuse(429, _TOO_MANY)
    stored = _write(lambda: rows.sealed(user.id))
    if stored is None:
        raise _refuse(404, _NO_KEY)
    ciphertext, kms_key_name = stored
    store = _store_that_can_take_a_key(claude_keys)
    try:
        key = store.open(ciphertext=ciphertext, kms_key_name=kms_key_name, user_id=user.id, vendor=VENDOR)
    except claude_keys.KeyStoreError as error:
        logger.warning("claude key: the key store refused to open (%s)", error.reason)
        raise _refuse(503, _STORE_DOWN) from None
    # The slot is taken only for a key that opened, right before the one request.
    if not check_limit.take(user.id):
        raise _refuse(429, _TOO_MANY)
    found = claude_key_check.check_key(key)
    key = None
    if found.outcome == "ok":
        status, reason = WORKING, None
    elif found.outcome in claude_key_check.KEY_FINDINGS:
        status, reason = NOT_WORKING, found.outcome
    else:
        raise _refuse(503, _CHECK_DOWN)
    if not _write(lambda: rows.mark(user.id, ciphertext=ciphertext, status=status, reason=reason, at=_now())):
        raise _refuse(409, _KEY_CHANGED)  # replaced or removed while it was being checked: its state stays its own
    logger.info("claude key: checked again (%s)", status)
    return status_of(_read(user.id))


@router.delete("")
def remove_key(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:  # noqa: B008
    _gate()
    _write(lambda: rows.delete(user.id))
    logger.info("claude key: removed")
    return {"saved": False}
