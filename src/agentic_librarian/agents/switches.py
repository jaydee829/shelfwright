"""Off-by-default switches of the chat agents, read when the agents are built (GH #258).

A switch is on only when its setting is the word ``on`` (any case, spaces ignored). Unset,
blank or any other value is off, so a typo cannot switch a change on. Production takes
``CHAT_READER_PROFILE`` from a repo Variable (``deploy.yml``) and sets no other.

This module imports only the standard library: the tool registry reads it, and the registry
must load without ADK. (``agents/services.py`` reads it too; the prompts module does not.)
"""

from __future__ import annotations

import os

# On: the Analyst reads the rating-aware reader profile (the tool ``get_reader_profile`` and
# the prompt ``analyst_profile``) in place of the trope preference list (ADR-103).
READER_PROFILE_SETTING = "CHAT_READER_PROFILE"
# On, together with the reader profile: the catalog search can be asked for genres, and the
# Analyst names them from the profile's rated genres (GH #334, ADR-112).
GENRE_SEARCH_SETTING = "CHAT_GENRE_SEARCH"
# On, together with genre search: each candidate says how this reader rated the books like it, and
# the Critic (or the Librarian ranking alone) may set a book aside for that (GH #334, ADR-115).
READER_AWARE_CRITIC_SETTING = "CHAT_READER_AWARE_CRITIC"


def switched_on(setting: str) -> bool:
    """Whether ``setting`` is set to ``on`` in the environment."""
    return os.environ.get(setting, "").strip().lower() == "on"


def reader_profile_on() -> bool:
    """Whether the Analyst is built with the reader profile (``CHAT_READER_PROFILE=on``)."""
    return switched_on(READER_PROFILE_SETTING)


def genre_search_on() -> bool:
    """Whether the agents are built with genre search (``CHAT_GENRE_SEARCH=on``).

    False whenever the reader profile is off, whatever the setting says: without the profile
    the Analyst sees no genres to choose from (the owner's decision, 2026-12-26).
    """
    return reader_profile_on() and switched_on(GENRE_SEARCH_SETTING)


def reader_aware_critic_on() -> bool:
    """Whether the agents are built with the reader-aware Critic (``CHAT_READER_AWARE_CRITIC=on``).

    False whenever genre search is off, whatever the setting says. Each later switch requires the
    earlier ones, so its prompts and tools are written once and not for every combination.
    """
    return genre_search_on() and switched_on(READER_AWARE_CRITIC_SETTING)
