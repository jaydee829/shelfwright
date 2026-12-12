"""Telling a provider outage from a failure about one subject (GH #72; ADR-078).

Its own module so that the scout (``scout.py``) and the pipeline (``pipeline.py``, which
imports from the scout) can both use it without an import cycle. ``pipeline`` re-exports
both names.
"""

from __future__ import annotations

# HTTP statuses that mean "the provider, not this subject": rate limit and quota (429),
# server errors, and a key that is missing, invalid, unpaid or not allowed (401, 403).
_OUTAGE_STATUS_CODES = frozenset({401, 403, 429, 500, 502, 503, 504})
# A 400 is normally about the request, except when it is about the key or the account.
_ACCOUNT_MARKERS = ("api key", "api_key", "billing", "credit", "quota", "permission")
_TRANSPORT_ERROR_NAMES = ("timeout", "connecterror", "connectionerror", "networkerror", "remoteprotocolerror")


class ProviderOutageError(RuntimeError):
    """The model provider failed in a way that says nothing about the subject. Nothing may
    be stored for it; a batch should stop rather than spend on the next subject."""


def is_provider_outage(error: BaseException) -> bool:
    """Whether an exception from a model call is the provider's failure, not the subject's.

    The SDK already retries 429 and 5xx with backoff (``llm_retry.RETRY_OPTIONS``), so one
    of those reaching here has outlasted five attempts.

    Args:
        error: The exception a model call raised.

    Returns:
        True for a rate limit, quota or credit exhaustion, a server error, a rejected key,
        or a timeout or connection failure.
    """
    if isinstance(error, ProviderOutageError):
        return True
    code = getattr(error, "code", None)
    if isinstance(code, int):
        if code in _OUTAGE_STATUS_CODES:
            return True
        if code == 400:
            text = f"{getattr(error, 'status', '')} {getattr(error, 'message', '')} {error}".lower()
            return any(marker in text for marker in _ACCOUNT_MARKERS)
        return False
    if isinstance(error, TimeoutError | ConnectionError):
        return True
    name = type(error).__name__.lower()
    return any(marker in name for marker in _TRANSPORT_ERROR_NAMES)
