"""deploy.yml <-> code contract for the style-scout settings (GH #72; ADR-078, ADR-087).

The mode must survive a deploy (an out-of-band env var is wiped by --set-env-vars). Since
the legacy style tables were retired (ADR-087) the only modes are `tags` and `off`; an unset
Variable deploys `tags`, and `legacy`/`both` are refused at startup so a stale Variable fails
the revision instead of every enrichment."""

import re

import pytest

from agentic_librarian.style_vocab import settings
from test.unit.test_access_deploy_wiring import _flag


def _expressions() -> dict[str, str]:
    pairs = [pair.split("=", 1) for pair in _flag("set-env-vars").split(",")]
    return {name: value for name, value in pairs if name.startswith("STYLE_")}


def test_the_mode_comes_from_a_repo_variable_and_defaults_to_tags():
    """Only the mode: it is never empty. The model settings are left out because an unset
    Variable would render as an empty `KEY=` value."""
    env = _expressions()
    assert set(env) == {"STYLE_SCOUT_MODE"}
    assert re.fullmatch(r"\$\{\{ vars\.STYLE_SCOUT_MODE \|\| 'tags' \}\}", env["STYLE_SCOUT_MODE"])


def test_what_an_unset_variable_deploys_writes_tags_with_the_grounding_model(monkeypatch):
    monkeypatch.setenv("STYLE_SCOUT_MODE", "tags")
    monkeypatch.delenv("STYLE_RESEARCH_MODEL", raising=False)
    monkeypatch.delenv("STYLE_CLASSIFY_MODEL", raising=False)
    monkeypatch.delenv("GROUNDING_MODEL", raising=False)
    monkeypatch.delenv("EXPLORER_MODEL", raising=False)
    assert settings.style_scout_mode() == settings.TAGS
    assert settings.writes_tags()
    assert settings.research_model() == settings.classify_model() == "gemini-3.5-flash-lite"


@pytest.mark.parametrize(
    ("raw", "mode", "writes"),
    [
        ("tags", "tags", True),
        ("TAGS ", "tags", True),
        ("off", "off", False),
        ("", "tags", True),
        ("   ", "tags", True),
    ],
)
def test_the_modes_the_code_accepts(monkeypatch, raw, mode, writes):
    monkeypatch.setenv("STYLE_SCOUT_MODE", raw)
    assert settings.style_scout_mode() == mode
    assert settings.check_style_scout_mode() == mode
    assert settings.writes_tags() is writes


def test_an_unset_mode_is_tags(monkeypatch):
    monkeypatch.delenv("STYLE_SCOUT_MODE", raising=False)
    assert settings.style_scout_mode() == settings.TAGS


@pytest.mark.parametrize("retired", ["legacy", "both", "Legacy", " BOTH "])
def test_the_retired_modes_are_refused_by_name(monkeypatch, retired):
    monkeypatch.setenv("STYLE_SCOUT_MODE", retired)
    with pytest.raises(settings.StyleScoutModeError, match=r"retired with the legacy style tables \(ADR-087\)"):
        settings.check_style_scout_mode()
    with pytest.raises(settings.StyleScoutModeError):
        settings.writes_tags()


@pytest.mark.parametrize("unknown", ["tag", "legacy-ish", "on", "1"])
def test_an_unknown_mode_is_refused(monkeypatch, unknown):
    monkeypatch.setenv("STYLE_SCOUT_MODE", unknown)
    with pytest.raises(settings.StyleScoutModeError, match="is not one of tags, off"):
        settings.check_style_scout_mode()


def test_the_api_refuses_to_start_with_a_retired_mode(monkeypatch):
    """The startup check runs in the lifespan, after the migration guard: a revision deployed
    with STYLE_SCOUT_MODE=both never becomes ready, so traffic stays on the previous one."""
    from fastapi.testclient import TestClient

    from agentic_librarian.api import main

    monkeypatch.setenv("STYLE_SCOUT_MODE", "both")
    monkeypatch.setattr(main, "check_migrations", lambda _manager: None)
    with pytest.raises(settings.StyleScoutModeError), TestClient(main.app):
        pass
