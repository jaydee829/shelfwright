"""The one free check of a reader's own Claude key (GH #192 slice 2, ADR-150): list one model with it.

`GET /v1/models` is read-only model metadata: no inference runs, so it bills nothing and checks no credit (the SDK's
`Models.list`, anthropic 2.25.0 `resources/models.py`; the API reference's Models page). It proves that Anthropic
accepts the key. What it does not prove: that the key has credit, or that a key scoped to a whole organization can send
a message (the API asks such a key for a workspace on every request; whether listing models does too is not known, plan
section 10). Settings says the first; slice 3 catches the second on the first turn.

The client is the helper's pinned sync client (`claude_helper.make_client`: our key, our address, the SDK's own
headers, no proxy or certificate settings from the environment, no SDK retries, no OpenTelemetry, `ANTHROPIC_LOG`
refused), built for this one request and closed after it. The key travels only in the request's headers, never in the
URL. One try, no retry: a reader pressing "Try again" is the retry, and the endpoint's rate limit bounds it.

What leaves this module is a `KeyCheck`: an outcome word and the HTTP status. Never the API's message, the SDK's error,
the request or the response; logs name the outcome and the error's class only. The SDK's error is dropped inside the
handler that caught it, so nothing raised past this module can reach it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    import httpx2

    from agentic_librarian.core.claude_keys import ReaderKey

logger = logging.getLogger(__name__)

# Seconds for the one request; the endpoint waits on it.
CHECK_SECONDS = 10.0
# Admin keys manage an organization (members, keys, workspaces) and cannot call models; the check refuses them by their
# prefix before any request (spec appendix E: the one prefix the check judges a key by).
ADMIN_KEY_PREFIX = "sk-ant-admin"

Outcome = Literal[
    "ok",
    "admin_key",
    "key_invalid",
    "key_no_permission",
    "no_credit",
    "spend_limit",
    "rate_limited",
    "provider_busy",
    "provider_error",
    "unavailable",
]
# Anthropic answered about the key itself: these say something true about it. The rest say nothing about the key.
KEY_FINDINGS: frozenset[str] = frozenset({"key_invalid", "key_no_permission", "no_credit", "spend_limit"})

# Test seam: builds the HTTP client the check's SDK client uses (None: the SDK's own, `trust_env=False`).
http_client_factory: Callable[[], httpx2.Client | None] = lambda: None  # noqa: E731


@dataclass(frozen=True)
class KeyCheck:
    """What the check found: an outcome word and the HTTP status of the answer (None when no answer came)."""

    outcome: Outcome
    status: int | None = None


def is_admin_key(key: ReaderKey) -> bool:
    return key.reveal().startswith(ADMIN_KEY_PREFIX)


def check_key(key: ReaderKey, *, http_client: httpx2.Client | None = None) -> KeyCheck:
    """Asks Anthropic whether it accepts the key, with the one free request (list one model).

    Args:
        key: The reader's key.
        http_client: An `httpx2.Client` with `trust_env=False`, for tests (a mock transport).

    Returns:
        `ok`; `admin_key` (refused before any request); a finding about the key (`key_invalid`, `key_no_permission`,
        `no_credit`, `spend_limit`); or a failure that says nothing about it (`rate_limited`, `provider_busy`,
        `provider_error`, `unavailable` when no client could be built). Never raises.
    """
    if is_admin_key(key):
        return KeyCheck("admin_key")
    outcome = _ask(key, http_client if http_client is not None else http_client_factory())
    if outcome.outcome != "ok":
        logger.warning("reader key check: %s (status %s)", outcome.outcome, outcome.status)
    return outcome


def _ask(key: ReaderKey, http_client: httpx2.Client | None) -> KeyCheck:
    """The request. The client (which holds the key) and any SDK error are locals of this frame, dropped before it
    returns; the error becomes a word inside its handler."""
    from agentic_librarian.agents import claude_client, claude_helper  # noqa: PLC0415 - not on the API's import path

    client: Any = None
    try:
        try:
            client = claude_helper.make_client(key.reveal(), timeout=CHECK_SECONDS, http_client=http_client)
        except Exception as error:  # noqa: BLE001 - ANTHROPIC_LOG set, or a check of the client failed
            logger.warning("reader key check: no client (%s)", type(error).__name__)
            return KeyCheck("unavailable")
        try:
            client.models.list(limit=1, timeout=CHECK_SECONDS)
        except Exception as error:  # noqa: BLE001 - every SDK error becomes a word; its message is never kept
            kind, status = claude_client.error_kind(error)
            # A failed request is never "ok": only the failure words pass; any other word is a provider error.
            return KeyCheck(kind, status) if kind in _FAILURES else KeyCheck("provider_error", status)
        return KeyCheck("ok", 200)
    finally:
        if client is not None:
            try:
                client.close()
            except Exception as error:  # noqa: BLE001 - a failed close costs nothing the reader sees
                logger.warning("reader key check: closing the client failed (%s)", type(error).__name__)
        client = None


_FAILURES: frozenset[str] = KEY_FINDINGS | {"rate_limited", "provider_busy", "provider_error"}
