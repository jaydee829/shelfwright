"""Off-by-default switches of the chat agents, read when the agents are built (GH #258).

A switch is on only when its setting is the word ``on`` (any case, spaces ignored). Unset,
blank or any other value is off, so a typo cannot switch a change on. Production takes
``CHAT_READER_PROFILE`` and ``CHAT_SERIES_ORDER`` from repo Variables of those names
(``deploy.yml``, off when unset) and sets no other.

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
# On: code adds a block of the turn's own facts to every request the Librarian hands a helper, and
# the Critic's searches also leave out what the Librarian's left out (GH #182, ADR-116). It stands
# alone, except that not moving up a genre the reader asked to avoid needs genre search too.
AGENT_BRIEF_SETTING = "CHAT_AGENT_BRIEF"
# On: the Librarian's presenting tool refuses a book further on in a series than the reader's next
# volume, where the series' order matters (GH #300, ADR-118). It stands alone.
SERIES_ORDER_SETTING = "CHAT_SERIES_ORDER"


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


def agent_brief_on() -> bool:
    """Whether the helpers are told the turn's facts by code (``CHAT_AGENT_BRIEF=on``)."""
    return switched_on(AGENT_BRIEF_SETTING)


def series_order_on() -> bool:
    """Whether later volumes are refused as picks (``CHAT_SERIES_ORDER=on``)."""
    return switched_on(SERIES_ORDER_SETTING)
