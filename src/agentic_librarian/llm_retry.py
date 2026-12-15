"""Shared transient-error retry config for every Gemini call (mesh agents, enrichment scouts, and
embeddings). Gemini 2.5 capacity is being squeezed (503 "model experiencing high demand"); retrying
transient 5xx / 429 with exponential backoff lets a single call ride through a demand spike instead
of crashing the whole recommendation run (REC-020).

google-genai exposes this as `HttpRetryOptions`. It attaches three ways:
  * direct genai clients (scouts / embeddings): `genai.Client(http_options=genai_http_options())`
  * ADK agents: `Gemini(model=..., retry_options=RETRY_OPTIONS)` (ADK's Gemini model field)
  * the Interactions API (`client.interactions`, the grounded scouts' default transport): the SDK
    turns `attempts` into that many RETRIES (one try more than generateContent) and sleeps any
    `Retry-After` the server sends, uncapped (a 120 s header slept 120 s per retry, inside a
    Cloud Run request with a 300 s deadline). So its own retry is switched off
    (`without_sdk_retries`) and `call_with_retries` applies RETRY_OPTIONS instead: the same
    tries, codes and backoff, every wait capped at `max_delay`. The timeout still comes from
    `genai_http_options()` and applies to each try.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import Any, TypeVar

import httpx
from google.genai import _interactions as interactions_errors
from google.genai import types

from agentic_librarian.core.provider_errors import status_code_of

T = TypeVar("T")

# Retry transient HTTP failures with exponential backoff: 429 (rate limit) + 5xx (server/overload).
RETRY_OPTIONS = types.HttpRetryOptions(
    attempts=5,
    initial_delay=1.0,
    max_delay=30.0,
    exp_base=2.0,
    http_status_codes=[429, 500, 502, 503, 504],
)

# Client-side request timeout in MILLISECONDS (HttpOptions.timeout unit — NOT seconds;
# the requests-based scouts use seconds, don't copy values between the two). 120s
# accommodates grounded deep-scout generations that legitimately run ~a minute; without
# it a hung Gemini call pins its thread + DB connection until Cloud Run kills the request.
GENAI_TIMEOUT_MS = 120_000


def genai_http_options() -> types.HttpOptions:
    """HttpOptions carrying the shared retry config + timeout, for `genai.Client(http_options=...)`."""
    return types.HttpOptions(retry_options=RETRY_OPTIONS, timeout=GENAI_TIMEOUT_MS)


# google-genai's own default jitter for generateContent retries (seconds); RETRY_OPTIONS sets none.
_DEFAULT_JITTER = 1.0


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def without_sdk_retries(interactions: Any) -> Any:
    """``client.interactions`` with the SDK's own retry switched off; returns the same resource.

    ``HttpRetryOptions`` cannot do this (the SDK raises ``attempts=0`` to 1, which it then
    reads as one retry), so the resource's retry config is cleared, which makes the SDK send
    each request once. Idempotent; the resource is per client, so nothing else is affected.
    A fake without an SDK configuration is returned unchanged.
    """
    config = getattr(interactions, "sdk_configuration", None)
    if config is not None:
        config.retry_config = None
    return interactions


def backoff_delay(retry: int, jitter: float | None = None) -> float:
    """Seconds to wait before retry number ``retry`` (0-based): exponential from
    ``initial_delay`` plus up to ``jitter`` seconds, never more than ``max_delay``."""
    spread = random.uniform(0, _DEFAULT_JITTER) if jitter is None else jitter
    delay = RETRY_OPTIONS.initial_delay * RETRY_OPTIONS.exp_base**retry + spread
    return min(RETRY_OPTIONS.max_delay, delay)


def is_retryable(error: BaseException) -> bool:
    """Whether a failed Interactions call may succeed if sent again: a status in
    ``RETRY_OPTIONS.http_status_codes`` (429, 5xx), a timeout or a connection failure. Any
    other 4xx is about the request or the key and is not retried."""
    status = status_code_of(error)
    if status is not None:
        return status in RETRY_OPTIONS.http_status_codes
    return isinstance(
        error,
        interactions_errors.APIConnectionError
        | httpx.TimeoutException
        | httpx.NetworkError
        | TimeoutError
        | ConnectionError,
    )


def call_with_retries(call: Callable[[], T]) -> T:
    """Run ``call``, retrying it the way the SDK retries generateContent.

    At most ``RETRY_OPTIONS.attempts`` tries; between them ``backoff_delay``, which a server's
    ``Retry-After`` cannot stretch past ``max_delay``.

    Args:
        call: One model call, sent once (``without_sdk_retries``).

    Returns:
        What the first successful try returns.

    Raises:
        Exception: The last try's error, or the first error that is not retryable.
    """
    attempts = RETRY_OPTIONS.attempts
    for retry in range(attempts):
        try:
            return call()
        except Exception as error:
            if retry == attempts - 1 or not is_retryable(error):
                raise
            _sleep(backoff_delay(retry))
    raise AssertionError("unreachable: the last try returns or raises")
