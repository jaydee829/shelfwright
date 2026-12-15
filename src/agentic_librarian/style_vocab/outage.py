"""Telling a provider outage from a failure about one subject (GH #72; ADR-078).

Its own module so that the scout (``scout.py``) and the pipeline (``pipeline.py``, which
imports from the scout) can both use it without an import cycle. ``pipeline`` re-exports
both names.
"""

from __future__ import annotations

from google.genai.errors import ContinuationInterruptedError

from agentic_librarian.core.provider_errors import mentions_account_problem, status_code_of

# HTTP statuses that mean "the provider, not this subject": rate limit and quota (429),
# server errors, and a key that is missing, invalid, unpaid or not allowed (401, 403).
_OUTAGE_STATUS_CODES = frozenset({401, 403, 429, 500, 502, 503, 504})
_TRANSPORT_ERROR_NAMES = ("timeout", "connecterror", "connectionerror", "networkerror", "remoteprotocolerror")


class ProviderOutageError(RuntimeError):
    """The model provider failed in a way that says nothing about the subject. Nothing may
    be stored for it; a batch should stop rather than spend on the next subject."""


def is_provider_outage(error: BaseException) -> bool:
    """Whether an exception from a model call is the provider's failure, not the subject's.

    429 and 5xx are retried with backoff before they get here (``llm_retry.RETRY_OPTIONS``,
    applied by the SDK on generateContent and by ``llm_retry.call_with_retries`` on the
    Interactions API), so one of those has outlasted the configured attempts.

    Args:
        error: The exception a model call raised, from either google-genai API.

    Returns:
        True for a rate limit, quota or credit exhaustion, a server error, a rejected key,
        a timeout or connection failure, or an answer the provider broke off mid-way.
    """
    if isinstance(error, ProviderOutageError | ContinuationInterruptedError):
        return True
    code = status_code_of(error)
    if code is not None:
        if code in _OUTAGE_STATUS_CODES:
            return True
        if code == 400:
            return mentions_account_problem(error)
        return False
    if isinstance(error, TimeoutError | ConnectionError):
        return True
    name = type(error).__name__.lower()
    return any(marker in name for marker in _TRANSPORT_ERROR_NAMES)
