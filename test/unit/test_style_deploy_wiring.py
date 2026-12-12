"""deploy.yml <-> code contract for the style-scout settings (GH #72; ADR-078).

The mode must survive a deploy (an out-of-band env var is wiped by --set-env-vars) and must
default to `legacy` when the repo Variable is unset, so merging this PR changes nothing in
production until the owner switches it."""

import re

import pytest

from agentic_librarian.style_vocab import settings
from test.unit.test_access_deploy_wiring import _flag


def _expressions() -> dict[str, str]:
    pairs = [pair.split("=", 1) for pair in _flag("set-env-vars").split(",")]
    return {name: value for name, value in pairs if name.startswith("STYLE_")}


def test_the_mode_comes_from_a_repo_variable_and_defaults_to_legacy():
    """Only the mode: it is never empty. The model settings are left out because an unset
    Variable would render as an empty `KEY=` value."""
    env = _expressions()
    assert set(env) == {"STYLE_SCOUT_MODE"}
    assert re.fullmatch(r"\$\{\{ vars\.STYLE_SCOUT_MODE \|\| 'legacy' \}\}", env["STYLE_SCOUT_MODE"])


def test_what_an_unset_variable_deploys_is_what_production_ran_before(monkeypatch):
    """An unset Variable deploys `legacy`, and with no model setting both style models are
    the grounding model production already uses."""
    monkeypatch.setenv("STYLE_SCOUT_MODE", "legacy")
    monkeypatch.delenv("STYLE_RESEARCH_MODEL", raising=False)
    monkeypatch.delenv("STYLE_CLASSIFY_MODEL", raising=False)
    monkeypatch.delenv("GROUNDING_MODEL", raising=False)
    monkeypatch.delenv("EXPLORER_MODEL", raising=False)
    assert settings.style_scout_mode() == settings.LEGACY
    assert not settings.writes_tags()
    assert settings.research_model() == settings.classify_model() == "gemini-2.5-flash"


@pytest.mark.parametrize("mode", ["both", "tags"])
def test_the_mode_names_the_deploy_can_set_are_the_ones_the_code_reads(monkeypatch, mode):
    monkeypatch.setenv("STYLE_SCOUT_MODE", mode)
    assert settings.style_scout_mode() == mode
