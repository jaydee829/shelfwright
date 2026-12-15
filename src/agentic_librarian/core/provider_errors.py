"""What an exception from a Gemini call says, whichever google-genai API raised it (GH #193).

generateContent raises ``google.genai.errors.APIError`` with the HTTP status in ``code``; the
Interactions API raises the ``google.genai._interactions`` classes (``APIStatusError`` and
subclasses) with it in ``status_code`` and no ``code``. Classifiers read both through here, so a
429 is a 429 on either transport.
"""

from __future__ import annotations

# A 400 is normally about the request, except when it is about the key or the account.
ACCOUNT_MARKERS = ("api key", "api_key", "billing", "credit", "quota", "permission")


def status_code_of(error: BaseException | None) -> int | None:
    """The HTTP status an SDK exception carries, or None when it carries none.

    Args:
        error: An exception from a model call (or None, e.g. a missing ``__cause__``).

    Returns:
        ``error.code`` (generateContent) or ``error.status_code`` (Interactions) when it is an
        int; None otherwise.
    """
    for name in ("code", "status_code"):
        value = getattr(error, name, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def mentions_account_problem(error: BaseException) -> bool:
    """Whether the error's text is about the key, billing, credit, quota or permissions.

    Args:
        error: An exception from a model call.

    Returns:
        True when its status, message or text names one of ``ACCOUNT_MARKERS``.
    """
    text = f"{getattr(error, 'status', '')} {getattr(error, 'message', '')} {error}".lower()
    return any(marker in text for marker in ACCOUNT_MARKERS)
