"""deploy.yml and the chat agents' switches (GH #258, GH #334, GH #182, GH #300, GH #347).

`--set-env-vars` replaces the whole set of settings, so a switch that is not in the workflow is
turned off by the next deploy, and nothing would look broken: the chat falls back to the agents
without it.
"""

from __future__ import annotations

import pytest

from agentic_librarian.agents.switches import (
    AGENT_BRIEF_SETTING,
    GENRE_SEARCH_SETTING,
    IDEAS_SETTING,
    READER_PROFILE_SETTING,
    SERIES_ORDER_SETTING,
    reader_profile_on,
)
from test.unit.test_access_deploy_wiring import _flag


def _env() -> dict[str, str]:
    return dict(pair.split("=", 1) for pair in _flag("set-env-vars").split(","))


def test_the_reader_profile_switch_comes_from_a_repo_variable_and_defaults_to_off() -> None:
    assert _env()[READER_PROFILE_SETTING] == "${{ vars.CHAT_READER_PROFILE || 'off' }}"


@pytest.mark.parametrize(("deployed", "expected"), [("off", False), ("on", True)])
def test_what_each_value_deploys(monkeypatch: pytest.MonkeyPatch, deployed: str, expected: bool) -> None:
    monkeypatch.setenv(READER_PROFILE_SETTING, deployed)

    assert reader_profile_on() is expected


def test_genre_search_is_not_deployed() -> None:
    # The owner decides on it after its own comparison (GH #334).
    assert GENRE_SEARCH_SETTING not in _env()


def test_the_agent_brief_is_not_deployed() -> None:
    # The owner decides on it after its own comparison (GH #182).
    assert AGENT_BRIEF_SETTING not in _env()


def test_the_series_order_switch_is_not_deployed() -> None:
    # The owner decides on it after its own comparison (GH #300).
    assert SERIES_ORDER_SETTING not in _env()


def test_the_search_by_way_of_ideas_is_not_deployed() -> None:
    # The owner decides on it after the comparison, and together with the Critic as a fixed step (GH #360).
    assert IDEAS_SETTING not in _env()
