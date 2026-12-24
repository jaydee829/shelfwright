"""Off-by-default switches of the chat agents, read when the agents are built (GH #258).

A switch is on only when its setting is the word ``on`` (any case, spaces ignored). Unset,
blank or any other value is off, so a typo cannot switch a change on. Production sets none.

This module imports only the standard library: the tool registry reads it, and the registry
must load without ADK. (``agents/services.py`` reads it too; the prompts module does not.)
"""

from __future__ import annotations

import os

# On: the Analyst reads the rating-aware reader profile (the tool ``get_reader_profile`` and
# the prompt ``analyst_profile``) in place of the trope preference list (ADR-103).
READER_PROFILE_SETTING = "CHAT_READER_PROFILE"


def switched_on(setting: str) -> bool:
    """Whether ``setting`` is set to ``on`` in the environment."""
    return os.environ.get(setting, "").strip().lower() == "on"


def reader_profile_on() -> bool:
    """Whether the Analyst is built with the reader profile (``CHAT_READER_PROFILE=on``)."""
    return switched_on(READER_PROFILE_SETTING)
