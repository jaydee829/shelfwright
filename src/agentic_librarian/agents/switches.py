"""Off-by-default switches of the chat agents, read when the agents are built (GH #258).

A switch is on only when its setting is the word ``on`` (any case, spaces ignored). Unset,
blank or any other value is off, so a typo cannot switch a change on. Production takes
``CHAT_READER_PROFILE``, ``CHAT_SERIES_ORDER``, ``CHAT_IDEAS`` and ``CHAT_CYCLE_CRITIC`` from repo
Variables of those names (``deploy.yml``, off when unset) and sets no other.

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
# On: the Librarian has one tool for finding books, ``find_books``, in the place of the Analyst and of
# the candidate search, and code runs the steps behind it (GH #347, ADR-124). It works with each of the
# others but genre search, which then has no effect: it steers the search that is no longer asked. Nor does
# the reader profile's switch do anything for the Librarian then: the new Analyst always reads the profile.
IDEAS_SETTING = "CHAT_IDEAS"
# On, together with the ideas: code has the Critic check and rank every set of books that ``find_books`` hands over, and
# the Librarian no longer holds the Critic as a tool (GH #360, ADR-130). Without the ideas it does nothing.
CYCLE_CRITIC_SETTING = "CHAT_CYCLE_CRITIC"
# On, together with the ideas: Hardcover and Open Library are searched for each idea beside the web, and the Analyst writes
# a few search words for them (GH #360 slice 3, ADR-131). Without the ideas it does nothing. Hardcover's terms ask for a
# credit line where its data is shown, which the app does not have yet: it must not go on before that exists.
FINDING_SCOUTS_SETTING = "CHAT_FINDING_SCOUTS"


def switched_on(setting: str) -> bool:
    """Whether ``setting`` is set to ``on`` in the environment."""
    return os.environ.get(setting, "").strip().lower() == "on"


def reader_profile_on() -> bool:
    """Whether the Analyst is built with the reader profile (``CHAT_READER_PROFILE=on``)."""
    return switched_on(READER_PROFILE_SETTING)


def genre_search_on() -> bool:
    """Whether the agents are built with genre search (``CHAT_GENRE_SEARCH=on``).

    False whenever the reader profile is off, whatever the setting says: without the profile
    the Analyst sees no genres to choose from (the owner's decision, 2026-12-26). False as well
    with ``CHAT_IDEAS`` on: a kind of book is then part of each idea.
    """
    return reader_profile_on() and not ideas_on() and switched_on(GENRE_SEARCH_SETTING)


def agent_brief_on() -> bool:
    """Whether the helpers are told the turn's facts by code (``CHAT_AGENT_BRIEF=on``)."""
    return switched_on(AGENT_BRIEF_SETTING)


def ideas_on() -> bool:
    """Whether the app looks for books by way of ideas (``CHAT_IDEAS=on``)."""
    return switched_on(IDEAS_SETTING)


def cycle_critic_on() -> bool:
    """Whether the Critic is a fixed step of the search for books (``CHAT_CYCLE_CRITIC=on``). False whenever the search
    by way of ideas is off, whatever the setting says."""
    return ideas_on() and switched_on(CYCLE_CRITIC_SETTING)


def finding_scouts_on() -> bool:
    """Whether Hardcover and Open Library are asked for books beside the web (``CHAT_FINDING_SCOUTS=on``). False whenever
    the search by way of ideas is off, whatever the setting says."""
    return ideas_on() and switched_on(FINDING_SCOUTS_SETTING)


def series_order_on() -> bool:
    """Whether later volumes are refused as picks (``CHAT_SERIES_ORDER=on``)."""
    return switched_on(SERIES_ORDER_SETTING)
