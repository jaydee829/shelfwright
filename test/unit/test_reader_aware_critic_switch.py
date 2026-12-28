"""`CHAT_READER_AWARE_CRITIC` counts only where genre search does (GH #334, ADR-115).

The design's rule for a later switch: it requires the earlier ones, in code, so the prompts and
tools exist in one line of variants. The module sets all three around itself, standing in for a
developer's `.env`, and asserts the tests still start with them off.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

from agentic_librarian.agents.switches import (
    GENRE_SEARCH_SETTING,
    READER_AWARE_CRITIC_SETTING,
    READER_PROFILE_SETTING,
    reader_aware_critic_on,
)

SETTINGS = (READER_PROFILE_SETTING, GENRE_SEARCH_SETTING, READER_AWARE_CRITIC_SETTING)


@pytest.fixture(scope="module", autouse=True)
def switches_on_around_the_module() -> Iterator[None]:
    """Set before any function-scoped fixture runs, as `.env` is."""
    with pytest.MonkeyPatch.context() as patch:
        for setting in SETTINGS:
            patch.setenv(setting, "on")
        yield


def test_switches_set_around_the_run_are_off_inside_a_test() -> None:
    assert READER_AWARE_CRITIC_SETTING == "CHAT_READER_AWARE_CRITIC"
    assert not [setting for setting in SETTINGS if setting in os.environ]
    assert reader_aware_critic_on() is False


@pytest.mark.parametrize(
    ("profile", "genres", "critic", "on"),
    [
        (None, None, None, False),
        (None, None, "on", False),
        ("on", None, "on", False),
        (None, "on", "on", False),
        ("off", "on", "on", False),
        ("on", "true", "on", False),
        ("on", "on", None, False),
        ("on", "on", "", False),
        ("on", "on", "true", False),
        ("on", "on", "1", False),
        ("on", "on", "on", True),
        (" ON ", "On", " on", True),
    ],
)
def test_the_reader_aware_critic_needs_all_three_settings_to_say_on(
    monkeypatch: pytest.MonkeyPatch, profile: str | None, genres: str | None, critic: str | None, on: bool
) -> None:
    for setting, value in zip(SETTINGS, (profile, genres, critic), strict=True):
        if value is not None:
            monkeypatch.setenv(setting, value)
    assert reader_aware_critic_on() is on
