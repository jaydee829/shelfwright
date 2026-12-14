"""Which environment variable holds the Gemini key (GH #193, ADR-089, ADR-090).

Gemini reads ``GEMINI_API_KEY``. Before the key split, one unrestricted key served both Gemini
and the Custom Search JSON API under ``GOOGLE_SEARCH_API_KEY``. Custom Search is gone (Google
shuts it down on 2027-01-01, ADR-090), and nothing deployed mounts ``GOOGLE_SEARCH_API_KEY``
any more: the service and every Cloud Run job read ``GEMINI_API_KEY``.

The fallback to ``GOOGLE_SEARCH_API_KEY`` is deprecated. It stays only so a developer's old
local ``.env`` keeps working; move the key to ``GEMINI_API_KEY``.
"""

from __future__ import annotations

import os

GEMINI_KEY_ENV = "GEMINI_API_KEY"
# Deprecated: read only as the fallback below.
LEGACY_KEY_ENV = "GOOGLE_SEARCH_API_KEY"


def gemini_api_key() -> str | None:
    """The key for every Gemini call.

    Returns:
        ``GEMINI_API_KEY``; else, deprecated and for old local ``.env`` files only, the
        pre-split ``GOOGLE_SEARCH_API_KEY``; else None.
    """
    return os.environ.get(GEMINI_KEY_ENV) or os.environ.get(LEGACY_KEY_ENV) or None
