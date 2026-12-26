"""`CHAT_GENRE_SEARCH` counts only with `CHAT_READER_PROFILE` on (GH #334).

The owner's rule (2026-12-26): genre search takes effect only when the reader profile is also
on, enforced in code. The module sets both around itself, standing in for a developer's
`.env`, and asserts the tests still start with both off.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

from agentic_librarian.agents.switches import GENRE_SEARCH_SETTING, READER_PROFILE_SETTING, genre_search_on


@pytest.fixture(scope="module", autouse=True)
def switches_on_around_the_module() -> Iterator[None]:
    """Set before any function-scoped fixture runs, as `.env` is."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(READER_PROFILE_SETTING, "on")
        patch.setenv(GENRE_SEARCH_SETTING, "on")
        yield


def test_switches_set_around_the_run_are_off_inside_a_test() -> None:
    assert GENRE_SEARCH_SETTING == "CHAT_GENRE_SEARCH"
    assert GENRE_SEARCH_SETTING not in os.environ and READER_PROFILE_SETTING not in os.environ
    assert genre_search_on() is False


@pytest.mark.parametrize(
    ("profile", "genres", "on"),
    [
        (None, None, False),
        (None, "on", False),
        ("off", "on", False),
        ("true", "on", False),
        ("on", None, False),
        ("on", "", False),
        ("on", "true", False),
        ("on", "1", False),
        ("on", "on", True),
        (" ON ", "On", True),
    ],
)
def test_genre_search_needs_both_settings_to_say_on(
    monkeypatch: pytest.MonkeyPatch, profile: str | None, genres: str | None, on: bool
) -> None:
    for setting, value in ((READER_PROFILE_SETTING, profile), (GENRE_SEARCH_SETTING, genres)):
        if value is not None:
            monkeypatch.setenv(setting, value)
    assert genre_search_on() is on
