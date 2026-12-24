"""Every test starts with `CHAT_READER_PROFILE` unset (GH #258).

`test/conftest.py` loads the developer's `.env`. With the switch on there, tests that build
the mesh and expect today's Analyst (`test_agent_services.py` among them) would go red on that
machine only. This module puts the switch on for its whole run, before the per-test fixtures,
and asserts the tests still see it off.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

from agentic_librarian.agents.switches import READER_PROFILE_SETTING, reader_profile_on


@pytest.fixture(scope="module", autouse=True)
def switch_on_around_the_module() -> Iterator[None]:
    """Stands in for a developer's `.env`: set before any function-scoped fixture runs."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(READER_PROFILE_SETTING, "on")
        yield


def test_a_switch_set_around_the_run_is_off_inside_a_test(monkeypatch: pytest.MonkeyPatch) -> None:
    assert READER_PROFILE_SETTING not in os.environ
    assert reader_profile_on() is False

    monkeypatch.setenv("GOOGLE_API_KEY", "test-adk-key")
    from agentic_librarian.agents.services import create_agent_mesh

    assert [tool.name for tool in create_agent_mesh()["analyst"].tools] == ["get_user_trope_preferences"]


def test_a_test_that_wants_the_switch_on_sets_it_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(READER_PROFILE_SETTING, "on")
    assert reader_profile_on() is True
