"""Which environment variable holds which Google key (GH #193, ADR-089).

Gemini and the Custom Search JSON API need different key types: the Cloud Console refuses to
restrict one key to both. So Gemini reads ``GEMINI_API_KEY`` and Custom Search reads
``GOOGLE_SEARCH_API_KEY``. Until every deployment mounts ``GEMINI_API_KEY`` (the service, each
Cloud Run job, local ``.env`` files), Gemini falls back to ``GOOGLE_SEARCH_API_KEY``, which
held one unrestricted key for both before the split. Custom Search never falls back to the
Gemini key: a Gemini-only key cannot call it.
"""

from __future__ import annotations

import os

GEMINI_KEY_ENV = "GEMINI_API_KEY"
CUSTOM_SEARCH_KEY_ENV = "GOOGLE_SEARCH_API_KEY"


def gemini_api_key() -> str | None:
    """The key for every Gemini call: ``GEMINI_API_KEY``, else ``GOOGLE_SEARCH_API_KEY``."""
    return os.environ.get(GEMINI_KEY_ENV) or os.environ.get(CUSTOM_SEARCH_KEY_ENV) or None


def custom_search_api_key() -> str | None:
    """The key for the Custom Search JSON API: ``GOOGLE_SEARCH_API_KEY`` only."""
    return os.environ.get(CUSTOM_SEARCH_KEY_ENV) or None
