"""deploy.yml and the chat agents' switches (GH #258, GH #334, GH #182, GH #300, GH #347, GH #360).

`--set-env-vars` replaces the whole set of settings, so a switch that is not in the workflow is
turned off by the next deploy, and nothing would look broken: the chat falls back to the agents
without it.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from agentic_librarian.agents.switches import (
    AGENT_BRIEF_SETTING,
    CYCLE_CRITIC_SETTING,
    FINDING_SCOUTS_SETTING,
    GENRE_SEARCH_SETTING,
    IDEAS_SETTING,
    READER_PROFILE_SETTING,
    SERIES_ORDER_SETTING,
    cycle_critic_on,
    ideas_on,
    reader_profile_on,
    series_order_on,
)
from test.unit.test_access_deploy_wiring import _flag


def _env() -> dict[str, str]:
    return dict(pair.split("=", 1) for pair in _flag("set-env-vars").split(","))


@pytest.mark.parametrize("setting", [READER_PROFILE_SETTING, SERIES_ORDER_SETTING, IDEAS_SETTING, CYCLE_CRITIC_SETTING])
def test_a_deployed_switch_comes_from_a_repo_variable_and_defaults_to_off(setting: str) -> None:
    assert _env()[setting] == f"${{{{ vars.{setting} || 'off' }}}}"


@pytest.mark.parametrize(
    ("setting", "switch"),
    [(READER_PROFILE_SETTING, reader_profile_on), (SERIES_ORDER_SETTING, series_order_on), (IDEAS_SETTING, ideas_on)],
)
@pytest.mark.parametrize(("deployed", "expected"), [("off", False), ("on", True)])
def test_what_each_value_deploys(
    monkeypatch: pytest.MonkeyPatch, setting: str, switch: Callable[[], bool], deployed: str, expected: bool
) -> None:
    monkeypatch.setenv(setting, deployed)

    assert switch() is expected


def test_genre_search_is_not_deployed() -> None:
    # The owner decides on it after its own comparison (GH #334).
    assert GENRE_SEARCH_SETTING not in _env()


def test_the_agent_brief_is_not_deployed() -> None:
    # The owner decides on it after its own comparison (GH #182).
    assert AGENT_BRIEF_SETTING not in _env()


@pytest.mark.parametrize(
    ("ideas", "critic", "expected"),
    [("off", "off", False), ("off", "on", False), ("on", "off", False), ("on", "on", True)],
)
def test_the_critics_step_deploys_only_with_the_ideas(
    monkeypatch: pytest.MonkeyPatch, ideas: str, critic: str, expected: bool
) -> None:
    # The two Variables are set apart: the Critic's alone must not change the chat (GH #360, ADR-130).
    monkeypatch.setenv(IDEAS_SETTING, ideas)
    monkeypatch.setenv(CYCLE_CRITIC_SETTING, critic)

    assert cycle_critic_on() is expected


def test_the_finding_scouts_are_not_deployed() -> None:
    # Hardcover's terms ask for a credit line where its data is shown, and the app has none yet (GH #360, ADR-131).
    assert FINDING_SCOUTS_SETTING not in _env()
