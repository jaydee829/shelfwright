"""The web request for each idea has a model setting of its own, EXPLORER_IDEAS_MODEL (GH #193). Unset, it asks the
grounding model exactly as before; set, it moves the web request alone. No call leaves the machine."""

from __future__ import annotations

from datetime import date

import pytest

from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest
from agentic_librarian.core import ideas_models, tiers
from agentic_librarian.ideas import analyst, critic, page, web
from agentic_librarian.ideas.web import WebFinds, WebRequest, ask_the_web
from test.unit.ideas_harness import idea

_SETTINGS = (
    "EXPLORER_IDEAS_MODEL",
    "GROUNDING_MODEL",
    "EXPLORER_MODEL",
    "ANALYST_IDEAS_MODEL",
    "CRITIC_IDEAS_MODEL",
    "STYLE_RESEARCH_MODEL",
    "CLAUDE_EXPLORER_MODEL",
    "CLAUDE_DEFAULT_MODEL",
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _SETTINGS:
        monkeypatch.delenv(name, raising=False)


def _sent() -> HelperRequest:
    sent: list[HelperRequest] = []

    def run(request: HelperRequest) -> HelperAnswer:
        sent.append(request)
        return HelperAnswer(data=WebFinds(books=[]))

    ask_the_web(
        WebRequest(idea=idea("Found Family", "Old Rivals", "The Snowed-In Hotel"), today=date(2027, 1, 5)),
        seconds=7.5,
        run=run,
    )
    return sent[0]


def _everyone_else() -> dict[str, str | None]:
    """The other readers of a model: the grounded scouts and the budgets, the ADK Explorer, the page reader, the
    ideas Analyst and the Critic."""
    from agentic_librarian.agents import services

    return {
        "scouts": tiers.grounding_model_name(),
        "explorer agent": services._grounding_model(),
        "page reader": page.MODELS["gemini"](),
        "analyst": analyst.model_name("gemini"),
        "critic": critic.model_name("gemini"),
    }


def test_the_setting_is_named_like_its_siblings() -> None:
    assert ideas_models.WEB_SETTING == "EXPLORER_IDEAS_MODEL"
    assert (ideas_models.ANALYST_SETTING, ideas_models.CRITIC_SETTING) == ("ANALYST_IDEAS_MODEL", "CRITIC_IDEAS_MODEL")


@pytest.mark.parametrize("unset", [None, ""])
def test_unset_the_web_request_is_todays_byte_for_byte(monkeypatch: pytest.MonkeyPatch, unset: str | None) -> None:
    """Production sets nothing: the request is the one built from the grounding model, in every field."""
    if unset is not None:
        monkeypatch.setenv("EXPLORER_IDEAS_MODEL", unset)
    assert _sent().model == "gemini-3.5-flash-lite" == tiers.DEFAULT_GROUNDING_MODEL
    monkeypatch.setenv("GROUNDING_MODEL", "g-model")
    request = _sent()
    assert request.model == "g-model"
    # The whole request is the one an explicit grounding model gives: only `model` could differ, and it does not.
    explicit = ask_request_with(model="g-model")
    assert request == explicit
    monkeypatch.delenv("GROUNDING_MODEL")
    monkeypatch.setenv("EXPLORER_MODEL", "legacy-model")
    assert _sent().model == "legacy-model"
    assert tiers.grounded_model_names() == ("legacy-model",)


def ask_request_with(*, model: str) -> HelperRequest:
    sent: list[HelperRequest] = []

    def run(request: HelperRequest) -> HelperAnswer:
        sent.append(request)
        return HelperAnswer(data=WebFinds(books=[]))

    ask_the_web(
        WebRequest(idea=idea("Found Family", "Old Rivals", "The Snowed-In Hotel"), today=date(2027, 1, 5)),
        seconds=7.5,
        run=run,
        model=model,
    )
    return sent[0]


def test_set_it_moves_the_web_request_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROUNDING_MODEL", "g-model")
    before = _everyone_else()
    monkeypatch.setenv("EXPLORER_IDEAS_MODEL", "gemini-helium")

    assert _sent().model == "gemini-helium"
    assert web.MODELS["gemini"]() == ideas_models.gemini_model_of("web", {"EXPLORER_IDEAS_MODEL": "gemini-helium"})
    assert (
        _everyone_else()
        == before
        == {
            "scouts": "g-model",
            "explorer agent": "g-model",
            "page reader": "g-model",
            "analyst": "gemini-3.5-flash-lite",
            "critic": "gemini-3.5-flash-lite",
        }
    )


def test_its_calls_still_count_against_the_readers_grounded_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """A web request is one of the reader's grounded calls (core/budgets.py counts usage rows by model name), as the
    page reader's is: on another model its rows must still count."""
    monkeypatch.setenv("GROUNDING_MODEL", "g-model")
    assert tiers.grounded_model_names() == ("g-model",)
    monkeypatch.setenv("EXPLORER_IDEAS_MODEL", "g-model")
    assert tiers.grounded_model_names() == ("g-model",)
    monkeypatch.setenv("EXPLORER_IDEAS_MODEL", "gemini-helium")
    assert tiers.grounded_model_names() == ("g-model", "gemini-helium")
    monkeypatch.setenv("STYLE_RESEARCH_MODEL", "r-model")
    assert tiers.grounded_model_names() == ("g-model", "r-model", "gemini-helium")


def test_on_claude_the_setting_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """As the Analyst's and the Critic's Gemini settings: on Claude the web request takes the Claude Explorer's model,
    and a Gemini id is never sent to Claude."""
    monkeypatch.setenv("EXPLORER_IDEAS_MODEL", "gemini-helium")
    assert web.MODELS["claude"]() == "claude-haiku-5-5"
    monkeypatch.setenv("CLAUDE_EXPLORER_MODEL", "claude-sonnet-5-5")
    assert web.MODELS["claude"]() == "claude-sonnet-5-5"


def test_the_grounding_model_wins_over_the_old_explorer_model_everywhere(monkeypatch: pytest.MonkeyPatch) -> None:
    """GROUNDING_MODEL, then EXPLORER_MODEL (kept for older environments), then the default: for the scouts, the page
    reader, the ADK Explorer and the web request when its own setting is unset."""
    from agentic_librarian.agents import services

    monkeypatch.setenv("GROUNDING_MODEL", "g-model")
    monkeypatch.setenv("EXPLORER_MODEL", "legacy-model")
    readers = (tiers.grounding_model_name(), page.MODELS["gemini"](), services._grounding_model(), _sent().model)
    assert readers == ("g-model",) * 4
    assert tiers.grounded_model_names() == ("g-model",)


@pytest.mark.parametrize("helper", ["analyst", "critic"])
def test_a_helpers_default_is_read_from_the_one_place_it_is_written(
    monkeypatch: pytest.MonkeyPatch, helper: str
) -> None:
    """`core.ideas_models.GEMINI` holds each default; the helper's own `MODELS` is that same entry, so a default changed
    there is the model the helper asks, and there is no second copy to change in vain."""
    module = {"analyst": analyst, "critic": critic}[helper]
    assert module.MODELS["gemini"] is ideas_models.GEMINI[helper]
    setting, _ = ideas_models.GEMINI[helper]
    monkeypatch.setitem(ideas_models.GEMINI, helper, (setting, "a-new-default"))
    assert module.model_name("gemini") == "a-new-default"
    monkeypatch.setenv(setting, "chosen-model")
    assert module.model_name("gemini") == "chosen-model"
