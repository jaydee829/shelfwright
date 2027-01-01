"""Eval configuration, prices, the cost estimate and the spend guard.

No model is called and no database is touched: these are pure functions over small
hand-built cases, prices and a ledger file in a temporary directory.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentic_librarian.evals.cases import Case, Step
from agentic_librarian.evals.config import (
    COMPARISON_CAP_USD,
    HELPER_TOKENS,
    MODEL_SETTINGS,
    MONTH_CAP_USD,
    OTHER_TURN_TOKENS,
    RECOMMEND_LIBRARIAN_SHARE,
    RECOMMEND_TURN_TOKENS,
    SEARCHES_PER_GROUNDED_REQUEST,
    EvalConfig,
    LedgerError,
    MissingPriceError,
    ModelPrice,
    OverBudgetError,
    Prices,
    SpendLedger,
    apply_config,
    check_budget,
    estimate_usd,
    load_config,
    load_prices,
    measured_usd,
    run_cost,
    step_estimate_usd,
)
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.records import CaseRecord, ModelCall, ReaderState, StepRecord

REPO_ROOT = Path(__file__).resolve().parents[2]
TODAY = date(2031, 3, 10)
SOURCE = "https://example.invalid/pricing"


def _config(**overrides: object) -> EvalConfig:
    values: dict[str, object] = {
        "name": "test",
        "models": {"librarian": "lib-model", "analyst": "lib-model", "critic": "lib-model", "explorer": "lib-model"},
        "repeats": 1,
        "max_usd": 5.0,
    }
    values.update(overrides)
    return EvalConfig.model_validate(values)


def _price(input_usd: float, output_usd: float) -> ModelPrice:
    return ModelPrice(input_per_million_usd=input_usd, output_per_million_usd=output_usd, source=SOURCE, read_on=TODAY)


def _prices(**models: ModelPrice) -> Prices:
    return Prices(models=models, search_per_1000_usd=14.0, search_source=SOURCE, search_read_on=TODAY)


def _case(*moves: str, tools_none: list[str] | None = None) -> Case:
    steps = [
        {"say": f"message {i}", "expect": {"move": move, "tools_none": tools_none or []}}
        for i, move in enumerate(moves)
    ]
    return Case.model_validate({"id": "c", "reader": "r", "steps": steps})


# --- configuration ----------------------------------------------------------------------------


def test_apply_config_sets_each_model_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    for setting in (*MODEL_SETTINGS.values(), "PITCH_COOLDOWN_DAYS"):
        monkeypatch.setenv(setting, "before")  # monkeypatch restores what was there
    config = _config(
        models={"librarian": "m-lib", "analyst": "m-ana", "critic": "m-cri", "explorer": "m-exp"},
        settings={"PITCH_COOLDOWN_DAYS": "7"},
    )

    apply_config(config)

    assert os.environ["LIBRARIAN_MODEL"] == "m-lib"
    assert os.environ["ANALYST_MODEL"] == "m-ana"
    assert os.environ["CRITIC_MODEL"] == "m-cri"
    # The Explorer's model is the grounding model (agents/services.py _grounding_model).
    assert os.environ["GROUNDING_MODEL"] == "m-exp"
    assert os.environ["PITCH_COOLDOWN_DAYS"] == "7"


def test_a_text_files_digest_does_not_depend_on_its_line_endings(tmp_path: Path) -> None:
    import hashlib

    from agentic_librarian.evals.config import text_sha256

    body = b'[models]\nname = "x"\n'
    (tmp_path / "lf.toml").write_bytes(body)
    (tmp_path / "crlf.toml").write_bytes(body.replace(b"\n", b"\r\n"))

    # An LF file's digest is the plain sha256 of its bytes, so digests already recorded stay valid.
    assert text_sha256(tmp_path / "lf.toml") == text_sha256(tmp_path / "crlf.toml") == hashlib.sha256(body).hexdigest()


def test_config_needs_a_model_for_every_agent() -> None:
    with pytest.raises(EvalInputError, match="explorer"):
        _config(models={"librarian": "m", "analyst": "m", "critic": "m"})


@pytest.mark.parametrize("key", ["DATABASE_URL", "LIBRARIAN_MODEL", "GROUNDING_MODEL"])
def test_settings_may_not_name_the_database_or_a_model_setting(key: str) -> None:
    with pytest.raises(EvalInputError, match=key):
        _config(settings={key: "x"})


def test_unknown_setting_is_refused() -> None:
    from agentic_librarian.evals.config import KNOWN_SETTINGS

    # A one-letter slip would otherwise run a whole comparison on the wrong arm, silently.
    with pytest.raises(EvalInputError) as raised:
        _config(settings={"CHAT_INTERACTION_API": "on"})
    message = str(raised.value)
    assert "CHAT_INTERACTION_API" in message
    assert all(known in message for known in KNOWN_SETTINGS)


def test_known_settings_are_the_ambient_ones_and_the_chat_switches() -> None:
    from agentic_librarian.evals import suite
    from agentic_librarian.evals.config import CHAT_SWITCHES, KNOWN_SETTINGS

    assert set(suite.AMBIENT_SETTINGS) <= KNOWN_SETTINGS
    assert set(CHAT_SWITCHES) == {
        "CHAT_CRITIC_VERDICT",
        "CHAT_EXPLORER_LIST",
        "CHAT_INTERACTIONS_API",
        "CHAT_READER_PROFILE",
        "CHAT_GENRE_SEARCH",
        "CHAT_SERIES_ORDER",
        "CHAT_IDEAS",
        "CHAT_CYCLE_CRITIC",
        "CHAT_FINDING_SCOUTS",
    }
    # A switch a run refuses when stray must also be one a configuration may set and a run records.
    assert set(CHAT_SWITCHES) <= set(suite.AMBIENT_SETTINGS)
    assert len(set(suite.AMBIENT_SETTINGS)) == len(suite.AMBIENT_SETTINGS)
    assert frozenset(suite.AMBIENT_SETTINGS) == KNOWN_SETTINGS


def test_the_reader_profile_switch_is_the_setting_the_analyst_reads() -> None:
    from agentic_librarian.agents.switches import READER_PROFILE_SETTING
    from agentic_librarian.evals.config import CHAT_SWITCHES, KNOWN_SETTINGS

    # constants.py imports nothing from the app, so the name is written twice; this ties them.
    assert READER_PROFILE_SETTING == "CHAT_READER_PROFILE"
    assert READER_PROFILE_SETTING in KNOWN_SETTINGS and READER_PROFILE_SETTING in CHAT_SWITCHES


def test_a_configuration_that_sets_the_reader_profile_switch_turns_it_on_for_the_mesh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentic_librarian.agents import switches

    for setting in (*MODEL_SETTINGS.values(), "CHAT_READER_PROFILE"):
        monkeypatch.setenv(setting, "")  # monkeypatch restores what was there
    assert switches.reader_profile_on() is False

    apply_config(_config(settings={"CHAT_READER_PROFILE": "on"}))

    assert os.environ["CHAT_READER_PROFILE"] == "on"
    assert switches.reader_profile_on() is True


# The agents ignore genre search without the reader profile, so a configuration carries both.
_BESIDE = {
    "CHAT_GENRE_SEARCH": {"CHAT_READER_PROFILE": "on"},
    "CHAT_IDEAS": {"ANALYST_IDEAS_MODEL": "gemini-3.5-flash-lite"},
}


@pytest.mark.parametrize(
    ("genres", "profile"),
    [("on", "on"), (" ON ", "On"), ("on", None), ("on", "off"), ("On", "true"), ("on", ""), ("off", None), ("", None)],
)
def test_a_configuration_asking_for_genre_search_loads_only_when_the_agents_would_use_it(
    monkeypatch: pytest.MonkeyPatch, genres: str, profile: str | None
) -> None:
    """The owner's rule (GH #334, question 9): with the profile off the agents ignore the switch,
    and the run would be a plain baseline under another name."""
    from agentic_librarian.agents import switches

    settings = {"CHAT_GENRE_SEARCH": genres, **({} if profile is None else {"CHAT_READER_PROFILE": profile})}
    for name in ("CHAT_GENRE_SEARCH", "CHAT_READER_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    asked, used = switches.switched_on("CHAT_GENRE_SEARCH"), switches.genre_search_on()

    if asked and not used:
        with pytest.raises(EvalInputError, match="CHAT_GENRE_SEARCH needs CHAT_READER_PROFILE"):
            _config(settings=settings)
    else:
        assert _config(settings=settings).settings == settings


def test_a_configuration_file_with_genre_search_and_no_profile_is_refused_when_it_is_read(tmp_path: Path) -> None:
    text = (REPO_ROOT / "evals" / "configs" / "genre-search.toml").read_text(encoding="utf-8")
    assert 'CHAT_READER_PROFILE = "on"' in text
    alone = tmp_path / "alone.toml"
    alone.write_text(text.replace('CHAT_READER_PROFILE = "on"', ""), encoding="utf-8")

    with pytest.raises(EvalInputError, match="CHAT_GENRE_SEARCH needs CHAT_READER_PROFILE"):
        load_config(alone)


def test_the_genre_search_switch_is_the_setting_the_agents_read(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentic_librarian.agents import switches
    from agentic_librarian.evals.config import CHAT_SWITCHES, KNOWN_SETTINGS

    assert switches.GENRE_SEARCH_SETTING == "CHAT_GENRE_SEARCH"
    assert switches.GENRE_SEARCH_SETTING in KNOWN_SETTINGS and switches.GENRE_SEARCH_SETTING in CHAT_SWITCHES
    for setting in (*MODEL_SETTINGS.values(), "CHAT_READER_PROFILE", "CHAT_GENRE_SEARCH", "ADK_MAX_LLM_CALLS"):
        monkeypatch.setenv(setting, "")  # monkeypatch restores what was there
    monkeypatch.setenv("WEB_FALLBACK_MODE", "")

    apply_config(load_config(REPO_ROOT / "evals" / "configs" / "reader-profile.toml"))
    assert switches.reader_profile_on() is True and switches.genre_search_on() is False
    apply_config(load_config(REPO_ROOT / "evals" / "configs" / "genre-search.toml"))
    assert switches.reader_profile_on() is True and switches.genre_search_on() is True


def test_the_series_order_switch_is_the_setting_the_agents_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """The candidate configuration must build the presenting tool with the rule, and its base without:
    a name the agents do not read would run the base twice."""
    from agentic_librarian.agents import switches
    from agentic_librarian.agents.tool_registry import agent_tools
    from agentic_librarian.evals.config import CHAT_SWITCHES, KNOWN_SETTINGS
    from agentic_librarian.mcp import server

    assert switches.SERIES_ORDER_SETTING == "CHAT_SERIES_ORDER"
    assert switches.SERIES_ORDER_SETTING in KNOWN_SETTINGS and switches.SERIES_ORDER_SETTING in CHAT_SWITCHES
    for setting in (*MODEL_SETTINGS.values(), "CHAT_READER_PROFILE", "CHAT_SERIES_ORDER", "ADK_MAX_LLM_CALLS"):
        monkeypatch.setenv(setting, "")  # monkeypatch restores what was there
    monkeypatch.setenv("WEB_FALLBACK_MODE", "")

    for name, on, tool in (
        ("reader-profile", False, server.present_recommendations),
        ("series-order", True, server.present_recommendations_in_order),
    ):
        apply_config(load_config(REPO_ROOT / "evals" / "configs" / f"{name}.toml"))
        assert switches.reader_profile_on() is True and switches.genre_search_on() is False
        assert switches.series_order_on() is on
        assert tool in [getattr(spec, "fn", None) for spec in agent_tools()["Librarian"]]


def test_the_ideas_switch_and_its_model_are_the_settings_the_app_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """The candidate configuration must give the Librarian find_books and its base today's search, and the model the
    run records has to be the one that is asked."""
    from agentic_librarian.agents import switches
    from agentic_librarian.agents.tool_registry import agent_tools
    from agentic_librarian.evals.config import CHAT_SWITCHES, IDEAS_MODEL_SETTING, IDEAS_SWITCH, KNOWN_SETTINGS
    from agentic_librarian.ideas import analyst
    from agentic_librarian.ideas.cycle import find_books

    assert switches.IDEAS_SETTING == IDEAS_SWITCH == "CHAT_IDEAS"
    assert analyst.MODELS["gemini"][0] == IDEAS_MODEL_SETTING
    assert {IDEAS_SWITCH, IDEAS_MODEL_SETTING} <= KNOWN_SETTINGS and IDEAS_SWITCH in CHAT_SWITCHES
    set_by_them = ("CHAT_READER_PROFILE", "CHAT_SERIES_ORDER", IDEAS_SWITCH, "ADK_MAX_LLM_CALLS")
    for setting in (*MODEL_SETTINGS.values(), *set_by_them):
        monkeypatch.setenv(setting, "")  # monkeypatch restores what was there
    monkeypatch.setenv(IDEAS_MODEL_SETTING, "")
    monkeypatch.setenv("WEB_FALLBACK_MODE", "")

    for name, on in (("series-order", False), ("ideas", True)):
        apply_config(load_config(REPO_ROOT / "evals" / "configs" / f"{name}.toml"))
        # On both sides what production runs since 2026-12-29: the profile, and the refusal of later volumes.
        assert switches.reader_profile_on() is True and switches.series_order_on() is True
        assert switches.ideas_on() is on
        assert (find_books in [getattr(spec, "fn", None) for spec in agent_tools()["Librarian"]]) is on
    # The trial's model, which is also what the app takes when nothing is set: the run only says so.
    assert analyst.model_name("gemini") == analyst.MODELS["gemini"][1]


def test_a_run_of_the_ideas_says_which_model_thinks_them_up_and_names_nothing_that_has_no_effect() -> None:
    model = {"ANALYST_IDEAS_MODEL": "gemini-3.5-flash-lite"}
    with pytest.raises(EvalInputError, match="ANALYST_IDEAS_MODEL in the same configuration"):
        _config(settings={"CHAT_IDEAS": "on"})
    with pytest.raises(EvalInputError, match="nobody asks that model"):
        _config(settings=model)
    with pytest.raises(EvalInputError, match="nobody asks that model"):
        _config(settings={"CHAT_IDEAS": "off", **model})
    with pytest.raises(EvalInputError, match="CHAT_GENRE_SEARCH has no effect"):
        _config(settings={"CHAT_IDEAS": "on", **model, "CHAT_READER_PROFILE": "on", "CHAT_GENRE_SEARCH": "on"})
    assert _config(settings={"CHAT_IDEAS": "on", **model}).settings["CHAT_IDEAS"] == "on"


def test_a_model_of_the_ideas_set_around_the_run_is_refused_like_a_switch() -> None:
    from agentic_librarian.evals.config import refuse_stray_switches

    with pytest.raises(EvalInputError, match="ANALYST_IDEAS_MODEL is set in the environment") as raised:
        refuse_stray_switches(_config(), {"ANALYST_IDEAS_MODEL": "stray-value-913"})
    assert "stray-value-913" not in str(raised.value)


def test_the_critics_switch_and_model_set_around_the_run_are_refused_and_recorded() -> None:
    """The Critic's fixed step is on main (#370, ADR-130). Set around a run, it would change the run unrecorded."""
    from agentic_librarian.agents import switches
    from agentic_librarian.evals.config import CHAT_SWITCHES, KNOWN_SETTINGS, refuse_stray_switches
    from agentic_librarian.evals.constants import AMBIENT_SETTINGS
    from agentic_librarian.ideas import critic

    assert switches.CYCLE_CRITIC_SETTING in CHAT_SWITCHES and critic.MODELS["gemini"][0] in AMBIENT_SETTINGS
    assert {switches.CYCLE_CRITIC_SETTING, critic.MODELS["gemini"][0]} <= KNOWN_SETTINGS
    for name in (switches.CYCLE_CRITIC_SETTING, critic.MODELS["gemini"][0]):
        with pytest.raises(EvalInputError, match=f"{name} is set in the environment"):
            refuse_stray_switches(_config(), {name: "on"})


def test_a_search_by_ideas_is_estimated_with_the_calls_behind_it_and_two_searches_for_each_web_request() -> None:
    """By ADR-124's count: the Analyst and three web requests a search. The web is most of it."""
    prices = load_prices(REPO_ROOT / "evals" / "prices.toml")
    base, ideas = (load_config(CONFIGS_DIR / f"{name}.toml") for name in ("series-order", "ideas"))
    asking = Step.model_validate({"say": "What next?", "expect": {"move": "recommend"}})
    talking = Step.model_validate({"say": "Thanks!", "expect": {"move": "answer"}})

    a_search = 14.0 / 1000
    assert step_estimate_usd(asking, base, prices) == pytest.approx(0.0486, abs=0.0005)
    with_ideas = step_estimate_usd(asking, ideas, prices)
    assert with_ideas == pytest.approx(0.1113, abs=0.0005)
    assert 6 * a_search == pytest.approx(0.084) and with_ideas > 6 * a_search
    assert step_estimate_usd(talking, ideas, prices) == step_estimate_usd(talking, base, prices)
    # A dearer model for the ideas makes the estimate dearer, and one without a price stops the run.
    dear = Prices.model_validate(
        {
            **prices.model_dump(),
            "models": {
                **prices.model_dump()["models"],
                "big": {
                    "input_per_million_usd": 9,
                    "output_per_million_usd": 9,
                    "source": "x",
                    "read_on": "2026-12-28",
                },
            },
        }
    )
    big = ideas.model_copy(update={"settings": {**ideas.settings, "ANALYST_IDEAS_MODEL": "big"}})
    assert step_estimate_usd(asking, big, dear) > with_ideas
    with pytest.raises(MissingPriceError, match="big"):
        step_estimate_usd(asking, big, prices)


@pytest.mark.parametrize(
    "switch",
    [
        "CHAT_CRITIC_VERDICT",
        "CHAT_EXPLORER_LIST",
        "CHAT_INTERACTIONS_API",
        "CHAT_READER_PROFILE",
        "CHAT_GENRE_SEARCH",
        "CHAT_SERIES_ORDER",
        "CHAT_IDEAS",
    ],
)
def test_a_stray_chat_switch_is_refused_by_name_and_a_configured_one_is_not(switch: str) -> None:
    from agentic_librarian.evals.config import refuse_stray_switches

    with pytest.raises(EvalInputError) as raised:
        refuse_stray_switches(_config(), {switch: "stray-value-913"})
    message = str(raised.value)
    assert switch in message and "stray-value-913" not in message
    assert "'test'" in message and "[settings]" in message

    # Even an "off" value around the run is refused: the configuration must be the one record.
    with pytest.raises(EvalInputError, match=switch):
        refuse_stray_switches(_config(), {switch: "off"})

    refuse_stray_switches(_config(settings={switch: "on", **_BESIDE.get(switch, {})}), {switch: "anything"})
    refuse_stray_switches(_config(), {})


def test_every_stray_chat_switch_is_named_in_one_refusal() -> None:
    from agentic_librarian.evals.config import refuse_stray_switches

    with pytest.raises(EvalInputError) as raised:
        refuse_stray_switches(_config(), {"CHAT_READER_PROFILE": "on", "CHAT_EXPLORER_LIST": "on", "PATH": "x"})
    message = str(raised.value)
    assert "CHAT_EXPLORER_LIST, CHAT_READER_PROFILE are set" in message and "PATH" not in message


@pytest.mark.parametrize("path", sorted((REPO_ROOT / "evals" / "configs").glob("*.toml")), ids=lambda p: p.name)
def test_every_shipped_configuration_loads_under_the_settings_check(path: Path) -> None:
    from agentic_librarian.evals.config import KNOWN_SETTINGS

    assert path.name in {
        "baseline.toml",
        "critic-verdict.toml",
        "explorer-list.toml",
        "interactions.toml",
        "reader-profile.toml",
        "genre-search.toml",
        "series-order.toml",
        "ideas.toml",
        "ideas-critic.toml",
        "ideas-critic-scouts.toml",
        "claude.toml",
        "claude-ideas-critic.toml",
        "claude-smoke2.toml",
        "claude-smoke2-sonnet.toml",
        "models-critic.toml",
        "models-web.toml",
        "models-critic-minimal.toml",
        "models-web-minimal.toml",
    }
    assert set(load_config(path).settings) <= KNOWN_SETTINGS


def test_baseline_config_and_prices_load_and_price_every_baseline_model() -> None:
    config = load_config(REPO_ROOT / "evals" / "configs" / "baseline.toml")
    prices = load_prices(REPO_ROOT / "evals" / "prices.toml")

    assert config.models == {
        "librarian": "gemini-3.5-flash-lite",
        "analyst": "gemini-3.1-flash-lite",
        "critic": "gemini-3.1-flash-lite",
        "explorer": "gemini-3.5-flash-lite",
    }
    # The owner raised the cap from $8 to $9 for the reader-profile comparison (ADR-108, 2026-12-26).
    assert config.max_usd == 9.0
    for model in set(config.models.values()):
        price = prices.price_of(model)
        assert price.input_per_million_usd > 0 and price.output_per_million_usd > 0
        assert price.source.startswith("https://") and price.read_on == date(2026, 12, 15)
    assert prices.search_per_1000_usd > 0 and prices.search_source.startswith("https://")


def test_the_newer_gemini_models_carry_the_prices_the_page_gave_on_30_december() -> None:
    """Read from https://aistudio.google.com/docs/pricing itself (GH #193): Standard tier, per million tokens, thinking
    billed as output. 3.8 and 3.6 Flash at their prices from 1 January 2027, when every run of the comparisons falls."""
    prices = load_prices(REPO_ROOT / "evals" / "prices.toml")
    expected = {
        "gemini-helium": (1.50, 7.50, 0.075),
        "gemini-4-hydrogen": (1.50, 7.50, 0.075),
        "gemini-4-neon": (3.00, 15.00, 0.15),
        "gemini-4-carbon": (4.00, 20.00, 0.20),
        "gemini-3.8-flash": (1.50, 7.50, 0.15),
        "gemini-3.6-flash": (1.50, 7.50, 0.15),
        "gemini-3.1-pro-preview": (2.00, 12.00, 0.20),
    }
    for model, figures in expected.items():
        price = prices.price_of(model)
        read = (price.input_per_million_usd, price.output_per_million_usd, price.cached_input_per_million_usd)
        assert read == figures, model
        assert price.source == "https://aistudio.google.com/docs/pricing" and price.read_on == date(2026, 12, 30)
        # Gemini's search is the file's Google Search price, not a row's own (which would drop the two-search floor).
        assert price.search_per_1000_usd is None and price.cache_write_per_million_usd is None
    # Only prompts up to 200k tokens were read for the Pro preview; a longer call is refused, never guessed.
    assert prices.price_of("gemini-3.1-pro-preview").max_priced_input_tokens == 200_000


def test_missing_model_price_is_an_error_not_zero() -> None:
    prices = _prices(**{"lib-model": _price(1.0, 1.0)})
    with pytest.raises(MissingPriceError, match="other-model"):
        prices.price_of("other-model")
    with pytest.raises(MissingPriceError, match="other-model"):
        estimate_usd([_case("recommend")], _config(models={**_config().models, "critic": "other-model"}), prices)


def test_prices_file_without_a_source_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "prices.toml"
    path.write_text(
        'search_per_1000_usd = 14.0\nsearch_source = "https://x.invalid"\nsearch_read_on = 2026-12-15\n'
        '[models."m"]\ninput_per_million_usd = 1.0\noutput_per_million_usd = 2.0\n',
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="source"):
        load_prices(path)


# --- the estimate -----------------------------------------------------------------------------


def _turn_usd(tokens: tuple[int, int], price: ModelPrice) -> float:
    return (tokens[0] * price.input_per_million_usd + tokens[1] * price.output_per_million_usd) / 1e6


def test_estimate_scales_with_turns_repeats_and_models() -> None:
    cheap, dear = _price(1.0, 2.0), _price(10.0, 20.0)
    prices = _prices(cheap=cheap, dear=dear)
    all_cheap = {"librarian": "cheap", "analyst": "cheap", "critic": "cheap", "explorer": "cheap"}
    search = SEARCHES_PER_GROUNDED_REQUEST * 14.0 / 1000

    one_recommend = estimate_usd([_case("recommend")], _config(models=all_cheap), prices)
    assert one_recommend == pytest.approx(_turn_usd(RECOMMEND_TURN_TOKENS, cheap) + search)

    # A second turn (not a recommendation) adds the smaller per-turn default and no search.
    two_turns = estimate_usd([_case("recommend", "answer")], _config(models=all_cheap), prices)
    assert two_turns == pytest.approx(one_recommend + _turn_usd(OTHER_TURN_TOKENS, cheap))

    # Repeats and cases multiply.
    assert estimate_usd([_case("recommend")] * 2, _config(models=all_cheap, repeats=3), prices) == pytest.approx(
        6 * one_recommend
    )

    # Every agent but the Librarian, and every turn that is not a recommendation, is priced at
    # the dearest configured model (input and output separately): the spike did not split them.
    config = _config(models={**all_cheap, "explorer": "dear"})
    dear_explorer = estimate_usd([_case("recommend")], config, prices)
    rest = 1 - RECOMMEND_LIBRARIAN_SHARE
    delta = rest * (RECOMMEND_TURN_TOKENS[0] * (10.0 - 1.0) + RECOMMEND_TURN_TOKENS[1] * (20.0 - 2.0)) / 1e6
    assert dear_explorer == pytest.approx(one_recommend + delta)
    assert estimate_usd([_case("recommend", "answer")], config, prices) == pytest.approx(
        dear_explorer + _turn_usd(OTHER_TURN_TOKENS, dear)
    )


def test_one_dear_specialist_prices_the_shared_part_at_the_dearest_input_and_output() -> None:
    # Dear input on one model, dear output on another: each side takes its own maximum.
    prices = _prices(cheap=_price(1.0, 2.0), dear_in=_price(10.0, 2.0), dear_out=_price(1.0, 30.0))
    config = _config(models={"librarian": "cheap", "analyst": "dear_in", "critic": "dear_out", "explorer": "cheap"})
    share = RECOMMEND_LIBRARIAN_SHARE
    expected = (
        share * (RECOMMEND_TURN_TOKENS[0] * 1.0 + RECOMMEND_TURN_TOKENS[1] * 2.0)
        + (1 - share) * (RECOMMEND_TURN_TOKENS[0] * 10.0 + RECOMMEND_TURN_TOKENS[1] * 30.0)
        + OTHER_TURN_TOKENS[0] * 10.0
        + OTHER_TURN_TOKENS[1] * 30.0
    ) / 1e6 + SEARCHES_PER_GROUNDED_REQUEST * 14.0 / 1000
    assert estimate_usd([_case("recommend", "clarify")], config, prices) == pytest.approx(expected)


def test_recommend_shares_follow_the_spike() -> None:
    # Spike: about 41k of a recommendation turn's 57k input tokens were the Librarian's own.
    assert abs(RECOMMEND_LIBRARIAN_SHARE - 41 / 57) < 1e-12
    assert RECOMMEND_TURN_TOKENS == (57_000, 1_400) and OTHER_TURN_TOKENS == (9_000, 300)


def test_estimate_leaves_out_search_only_when_the_case_forbids_the_explorer() -> None:
    prices = _prices(**{"lib-model": _price(1.0, 2.0)})
    with_search = estimate_usd([_case("recommend")], _config(), prices)
    without = estimate_usd([_case("recommend", tools_none=["Explorer"])], _config(), prices)
    assert with_search - without == pytest.approx(SEARCHES_PER_GROUNDED_REQUEST * 14.0 / 1000)


def test_press_steps_cost_nothing() -> None:
    prices = _prices(**{"lib-model": _price(1.0, 2.0)})
    press_case = Case.model_validate(
        {
            "id": "c",
            "reader": "r",
            "steps": [{"say": "hi", "expect": {"move": "recommend"}}, {"press": "save", "pick": 1}],
        }
    )
    assert estimate_usd([press_case], _config(), prices) == pytest.approx(
        estimate_usd([_case("recommend")], _config(), prices)
    )


# --- the budget -------------------------------------------------------------------------------


def test_budget_refuses_over_run_cap(tmp_path: Path) -> None:
    ledger = SpendLedger(tmp_path / "spend.json")
    with pytest.raises(OverBudgetError, match="5.00"):
        check_budget(5.01, _config(max_usd=5.0), ledger, TODAY)
    # The config cannot raise the cap past the standing per-comparison budget.
    with pytest.raises(OverBudgetError, match="15.00"):
        check_budget(COMPARISON_CAP_USD + 0.01, _config(max_usd=100.0), ledger, TODAY)
    check_budget(5.0, _config(max_usd=5.0), ledger, TODAY)


def test_budget_counts_what_this_run_already_spent_against_its_cap(tmp_path: Path) -> None:
    ledger = SpendLedger(tmp_path / "spend.json")
    ledger.add(4.0, "this-run-repeat-1", TODAY)  # already in the ledger, so not added twice for the month
    check_budget(1.0, _config(max_usd=5.0), ledger, TODAY, spent_in_run=4.0)
    with pytest.raises(OverBudgetError, match=r"4\.00 already spent"):
        check_budget(1.01, _config(max_usd=5.0), ledger, TODAY, spent_in_run=4.0)


def test_budget_refuses_when_month_would_pass_60(tmp_path: Path) -> None:
    ledger = SpendLedger(tmp_path / "spend.json")
    ledger.add(56.0, "earlier-run", TODAY.replace(day=1))
    ledger.add(30.0, "last-month", date(2031, 2, 28))  # another month: not counted

    check_budget(4.0, _config(), ledger, TODAY)
    with pytest.raises(OverBudgetError, match="60.00"):
        check_budget(4.01, _config(), ledger, TODAY)
    assert MONTH_CAP_USD == 60.0


def test_missing_ledger_is_zero(tmp_path: Path) -> None:
    assert SpendLedger(tmp_path / "absent" / "spend.json").month_total(TODAY) == 0.0


@pytest.mark.parametrize("content", ["{not json", '{"entries": [{"usd": "lots"}]}', "[]"])
def test_unreadable_ledger_refuses(tmp_path: Path, content: str) -> None:
    path = tmp_path / "spend.json"
    path.write_text(content, encoding="utf-8")
    ledger = SpendLedger(path)
    with pytest.raises(LedgerError):
        ledger.month_total(TODAY)
    with pytest.raises(LedgerError):
        check_budget(0.01, _config(), ledger, TODAY)
    with pytest.raises(LedgerError):
        ledger.add(1.0, "run", TODAY)
    assert path.read_text(encoding="utf-8") == content  # a corrupt ledger is never overwritten


def test_ledger_add_keeps_every_entry(tmp_path: Path) -> None:
    path = tmp_path / "dir" / "spend.json"
    ledger = SpendLedger(path)
    ledger.add(1.25, "run-1", TODAY)
    ledger.add(0.5, "run-2", TODAY)

    assert ledger.month_total(TODAY) == pytest.approx(1.75)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["entries"] == [
        {"date": "2031-03-10", "run": "run-1", "usd": 1.25},
        {"date": "2031-03-10", "run": "run-2", "usd": 0.5},
    ]


def test_a_pending_entry_counts_at_its_estimate_until_settled(tmp_path: Path) -> None:
    ledger = SpendLedger(tmp_path / "spend.json")
    ledger.add(1.0, "earlier", TODAY)
    entry = ledger.add_pending(2.5, "eval_run_x", TODAY)

    # A process killed now leaves the estimate counted as spent, and visible as pending.
    assert ledger.month_total(TODAY) == pytest.approx(3.5)
    assert [(e["run"], e["usd"]) for e in ledger.pending(TODAY)] == [("eval_run_x", 2.5)]

    ledger.settle(entry, 1.75, "mlflow-run-1")
    assert ledger.month_total(TODAY) == pytest.approx(2.75)
    assert ledger.pending(TODAY) == []
    runs = [e["run"] for e in json.loads((tmp_path / "spend.json").read_text(encoding="utf-8"))["entries"]]
    assert runs == ["earlier", "mlflow-run-1"]


def test_settling_an_unknown_entry_is_refused(tmp_path: Path) -> None:
    ledger = SpendLedger(tmp_path / "spend.json")
    ledger.add(1.0, "earlier", TODAY)
    with pytest.raises(LedgerError, match="no entry"):
        ledger.settle("missing", 1.0, "run")


def test_default_ledger_lives_in_the_eval_home() -> None:
    assert SpendLedger().path == Path.home() / ".shelfwright-eval" / "spend.json"


# --- measured cost ----------------------------------------------------------------------------


def _state() -> ReaderState:
    empty: frozenset[str] = frozenset()
    return ReaderState(empty, empty, empty, empty, empty, empty)


def _record(*calls: ModelCall, case_id: str = "c", turn_id: str | None = None) -> CaseRecord:
    step = StepRecord(
        index=1,
        kind="message",
        turn_id=turn_id,
        text="hi",
        reply="hello",
        tool_calls=(),
        model_calls=calls,
        picks=(),
        refusals=(),
        state_before=_state(),
        state_after=_state(),
        seconds=1.0,
        error=None,
        applicable=True,
    )
    return CaseRecord(case_id=case_id, reader="r", steps=(step,))


def test_measured_cost_prices_each_call_and_bills_explorer_searches() -> None:
    prices = _prices(cheap=_price(1.0, 2.0), dear=_price(10.0, 20.0))
    records = [
        _record(
            ModelCall("Librarian", "cheap", None, 1_000_000, 100_000, None),
            # The grounding record shows one query; a grounded request bills about two.
            ModelCall("Explorer", "dear", None, 100_000, 10_000, 1),
        ),
        _record(ModelCall("Explorer", "dear", None, 0, 0, 5)),
    ]
    expected = (1.0 + 0.2) + (1.0 + 0.2) + (2 + 5) * 14.0 / 1000
    assert measured_usd(records, prices) == pytest.approx(expected)


def test_measured_cost_of_an_unpriced_model_uses_the_dearest_price() -> None:
    prices = _prices(cheap=_price(1.0, 2.0), dear=_price(10.0, 20.0))
    record = _record(ModelCall("Librarian", "unlisted", None, 1_000_000, 0, None))
    assert measured_usd([record], prices) == pytest.approx(10.0)


def test_a_turn_that_ran_without_recorded_model_calls_is_charged_its_estimate_never_zero() -> None:
    prices = _prices(**{"lib-model": _price(1.0, 2.0)})
    config = _config()
    cases = {
        "a": _case("recommend").model_copy(update={"id": "a"}),
        "b": _case("answer").model_copy(update={"id": "b"}),
    }
    measured = ModelCall("Librarian", "lib-model", None, 1_000_000, 0, None)
    records = [
        _record(case_id="a", turn_id="t1"),  # ran, but the trace showed no model call
        _record(measured, case_id="b", turn_id="t2"),  # measured: charged what it used
        _record(case_id="b"),  # never ran (no turn id): nothing to charge
    ]

    cost = run_cost(records, cases, config, prices)

    assert cost.usd == pytest.approx(estimate_usd([cases["a"]], config, prices) + 1.0)
    assert cost.unmeasured_steps == 1
    assert (cost.untraced_case_ids, cost.failed_early_case_ids) == (("a",), ())


def test_a_turn_that_failed_before_any_model_call_is_told_apart_from_lost_calls() -> None:
    prices = _prices(**{"lib-model": _price(1.0, 2.0)})
    cases = {"a": _case("answer").model_copy(update={"id": "a"}), "b": _case("answer").model_copy(update={"id": "b"})}
    failed = replace(_record(case_id="b", turn_id="t2").steps[0], error="RuntimeError: opener failed")
    records = [_record(case_id="a", turn_id="t1"), CaseRecord(case_id="b", reader="r", steps=(failed,))]

    cost = run_cost(records, cases, _config(), prices)

    # Both are charged their estimate; only the diagnosis differs.
    assert cost.usd == pytest.approx(2 * estimate_usd([cases["a"]], _config(), prices))
    assert (cost.untraced_steps, cost.untraced_case_ids) == (1, ("a",))
    assert (cost.failed_early_steps, cost.failed_early_case_ids) == (1, ("b",))
    assert cost.unmeasured_steps == 2
    assert cost.message_steps == 2 and cost.errored_steps == {"failed_before_model_call": 1}


def test_a_trace_that_could_not_be_read_is_its_own_kind_and_charged_its_estimate() -> None:
    from agentic_librarian.evals.records import NOT_RUN, TRACE_UNREADABLE

    prices = _prices(**{"lib-model": _price(1.0, 2.0)})
    cases = {
        "a": _case("answer", "answer").model_copy(update={"id": "a"}),
        "b": _case("answer").model_copy(update={"id": "b"}),
    }
    unreadable = replace(
        _record(case_id="a", turn_id="t1").steps[0], error="could not read the trace", error_kind=TRACE_UNREADABLE
    )
    not_run = replace(
        _record(case_id="b").steps[0], error="not run: the run was stopped", error_kind=NOT_RUN, reply=None
    )
    records = [
        CaseRecord(case_id="a", reader="r", steps=(unreadable,)),  # its second step never ran
        CaseRecord(case_id="b", reader="r", steps=(not_run,)),
    ]

    cost = run_cost(records, cases, _config(), prices)

    assert cost.usd == pytest.approx(estimate_usd([cases["b"]], _config(), prices))
    assert (cost.trace_unreadable_steps, cost.trace_unreadable_case_ids) == (1, ("a",))
    assert (cost.untraced_steps, cost.failed_early_steps) == (0, 0)
    # Three scripted message steps: one unreadable, two that never ran (one recorded, one missing).
    assert cost.message_steps == 3
    assert cost.errored_steps == {TRACE_UNREADABLE: 1, NOT_RUN: 2}


def test_the_baseline_pins_the_web_fallback_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentic_librarian.enrichment import web_fallback

    config = load_config(REPO_ROOT / "evals" / "configs" / "baseline.toml")
    assert config.settings["WEB_FALLBACK_MODE"] == "off"
    monkeypatch.setenv("WEB_FALLBACK_MODE", "on")  # prod's value
    for setting in MODEL_SETTINGS.values():
        monkeypatch.setenv(setting, "")
    monkeypatch.setenv("ADK_MAX_LLM_CALLS", "")
    apply_config(config)
    assert web_fallback.enabled() is False


def test_cached_input_tokens_are_priced_at_the_cached_rate() -> None:
    cached = ModelPrice(
        input_per_million_usd=1.0,
        output_per_million_usd=2.0,
        cached_input_per_million_usd=0.1,
        source=SOURCE,
        read_on=TODAY,
    )
    prices = _prices(m=cached, plain=_price(1.0, 2.0))
    call = ModelCall("Librarian", "m", None, 1_000_000, 0, None, cached_input_tokens=400_000)
    # 600k at the full rate, 400k at the cached rate.
    assert measured_usd([_record(call)], prices) == pytest.approx(0.6 + 0.04)
    # A model whose cached rate is not in the file pays the full input rate for cached tokens.
    plain_call = replace(call, model="plain")
    assert measured_usd([_record(plain_call)], prices) == pytest.approx(1.0)


def test_baseline_prices_carry_a_cached_rate_below_the_input_rate() -> None:
    prices = load_prices(REPO_ROOT / "evals" / "prices.toml")
    for model in ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite"):
        price = prices.models[model]
        assert price.cached_input_per_million_usd is not None
        assert 0 < price.cached_input_per_million_usd < price.input_per_million_usd


def test_a_stored_record_from_before_the_cached_and_kind_fields_still_loads() -> None:
    old = _record(ModelCall("Librarian", "m", None, 10, 1, None)).to_dict()
    for step in old["steps"]:
        del step["error_kind"]
        for model_call in step["model_calls"]:
            del model_call["cached_input_tokens"]
    loaded = CaseRecord.from_dict(old)
    assert loaded.steps[0].model_calls[0].cached_input_tokens == 0
    assert loaded.steps[0].error_kind is None


def test_a_rerouted_call_is_priced_at_the_model_that_answered() -> None:
    from agentic_librarian.evals.config import price_call

    prices = _prices(cheap=_price(1.0, 2.0), dear=_price(10.0, 20.0))
    same = price_call(ModelCall("Librarian", "cheap", "cheap-001", 1_000_000, 0, None), prices)
    assert (same.usd, same.rerouted, same.unpriced) == (pytest.approx(1.0), False, False)
    moved = price_call(ModelCall("Librarian", "cheap", "dear-002", 1_000_000, 0, None), prices)
    assert (moved.usd, moved.rerouted, moved.priced_as, moved.unpriced) == (pytest.approx(10.0), True, "dear", False)
    # Rerouted to a model the file does not price: the dearest, counted as unpriced.
    lost = price_call(ModelCall("Librarian", "cheap", "mystery-model", 1_000_000, 0, None), prices)
    assert (lost.usd, lost.rerouted, lost.unpriced) == (pytest.approx(10.0), True, True)
    empty = price_call(ModelCall("Librarian", "", None, 1_000_000, 0, None), prices)
    assert (empty.usd, empty.unpriced) == (pytest.approx(10.0), True)


def test_two_writers_at_once_lose_no_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    ledger = SpendLedger(tmp_path / "spend.json")
    real_write = SpendLedger._write
    inside, release = threading.Event(), threading.Event()
    first = threading.Lock()

    def paused_write(self: SpendLedger, entries: list[dict]) -> None:
        # The first writer stops between reading the file and replacing it.
        if first.acquire(blocking=False):
            inside.set()
            assert release.wait(30)
        real_write(self, entries)

    monkeypatch.setattr(SpendLedger, "_write", paused_write)
    a = threading.Thread(target=ledger.add, args=(1.0, "run-a", TODAY))
    b = threading.Thread(target=SpendLedger(tmp_path / "spend.json").add, args=(2.0, "run-b", TODAY))
    a.start()
    assert inside.wait(30)
    b.start()
    b.join(0.5)  # with the lock, b waits for a; without it, b would write now and be overwritten
    release.set()
    a.join(30)
    b.join(30)

    assert sorted(e["run"] for e in json.loads((tmp_path / "spend.json").read_text(encoding="utf-8"))["entries"]) == [
        "run-a",
        "run-b",
    ]
    assert not list(tmp_path.glob("*.tmp")) and not list(tmp_path.glob("*.lock"))


def test_a_lock_held_too_long_is_refused_not_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agentic_librarian.evals import config as config_module

    monkeypatch.setattr(config_module, "LEDGER_LOCK_TIMEOUT_SECONDS", 0.05)
    ledger = SpendLedger(tmp_path / "spend.json")
    (tmp_path / "spend.json.lock").write_text("", encoding="utf-8")
    with pytest.raises(LedgerError, match="locked"):
        ledger.add(1.0, "run", TODAY)


CONFIGS_DIR = REPO_ROOT / "evals" / "configs"


def _differences(candidate: EvalConfig, baseline: EvalConfig) -> list[str]:
    """What a candidate changes: each model that differs, each setting added, removed or
    changed, and every other field except the name, which always differs, and the dollar cap.

    The cap is bookkeeping, not something a run measures (``compare.FREE_WITHIN_SIDE``): the
    owner raised it to $9 for the reader-profile comparison only (ADR-108), so the older
    candidates keep $8 while the baseline holds $9."""
    found = [f"models.{a}" for a in baseline.models if candidate.models[a] != baseline.models[a]]
    for key in sorted(set(candidate.settings) | set(baseline.settings)):
        if candidate.settings.get(key) != baseline.settings.get(key):
            found.append(f"settings.{key}")
    skipped = {"name", "models", "settings", "max_usd"}
    found += [f for f in EvalConfig.model_fields if f not in skipped and getattr(candidate, f) != getattr(baseline, f)]
    return found


# What each candidate is compared with, where that is not the baseline: genre search needs the
# reader profile, so its base is the profile alone (GH #334, question 6). The series rule's base was what
# production ran then, the reader profile (GH #300). It is on in production since 2026-12-29, so that it is now the
# base of what comes after it (GH #347).
_COMPARED_WITH = {
    "genre-search.toml": "reader-profile.toml",
    "series-order.toml": "reader-profile.toml",
    "ideas.toml": "series-order.toml",
    # The candidate of the main comparison is the whole cycle against production; this is what it adds to the ideas
    # (GH #360). The scouts' own comparison has the Critic's cycle for its base.
    "ideas-critic.toml": "ideas.toml",
    "ideas-critic-scouts.toml": "ideas-critic.toml",
    # Production's chat with every agent on Claude (GH #190 slice 5).
    "claude.toml": "series-order.toml",
    # Production's new cycle with every agent and every helper behind find_books on Claude (GH #190).
    "claude-ideas-critic.toml": "ideas-critic.toml",
    # The second smoke turn (GH #190): claude.toml once, with a short history window; then the same on Sonnet 5.5.
    "claude-smoke2.toml": "claude.toml",
    "claude-smoke2-sonnet.toml": "claude-smoke2.toml",
    # Comparisons 1 and 2 of GH #193: one helper's model each, against the new cycle as production runs it.
    "models-critic.toml": "ideas-critic.toml",
    "models-web.toml": "ideas-critic.toml",
    # The same two at minimal thinking (ADR-153): one setting each on top of its sibling.
    "models-critic-minimal.toml": "models-critic.toml",
    "models-web-minimal.toml": "models-web.toml",
}
# The model that thinks up the ideas is part of the switch: nobody asks it without (GH #347).
# And the two of that comparison run one case at a time, which the series rule's own, now done, did not.
_ONE_CHANGE = {
    "ideas.toml": ["settings.ANALYST_IDEAS_MODEL", "settings.CHAT_IDEAS"],
    "series-order.toml": ["settings.CHAT_SERIES_ORDER", "workers"],
    "ideas-critic.toml": ["settings.CHAT_CYCLE_CRITIC", "settings.CRITIC_IDEAS_MODEL"],
    "ideas-critic-scouts.toml": ["settings.CHAT_FINDING_SCOUTS"],
    # One change, the provider: its switch, and the models and Claude settings it needs named (ADR-139).
    "claude.toml": [
        "models.librarian",
        "models.analyst",
        "models.critic",
        "settings.CHAT_PROVIDER",
        "settings.CLAUDE_DEFAULT_MODEL",
        "settings.CLAUDE_EXPLORER_MODEL",
        "settings.CLAUDE_PROMPT_CACHE",
        "settings.CLAUDE_THINKING",
    ],
    # The same one change on the new cycle; the ideas models of Gemini's helpers go, since Claude's helpers take the
    # roles' models and a Claude configuration refuses those two settings (ADR-141).
    "claude-ideas-critic.toml": [
        "models.librarian",
        "models.analyst",
        "models.critic",
        "settings.ANALYST_IDEAS_MODEL",
        "settings.CHAT_PROVIDER",
        "settings.CLAUDE_DEFAULT_MODEL",
        "settings.CLAUDE_EXPLORER_MODEL",
        "settings.CLAUDE_PROMPT_CACHE",
        "settings.CLAUDE_THINKING",
        "settings.CRITIC_IDEAS_MODEL",
    ],
    # A smoke turn: one repeat, and three earlier messages so that a third turn's history starts with a reply.
    "claude-smoke2.toml": ["settings.CHAT_HISTORY_SEED_LIMIT", "repeats"],
    # The model, and nothing else: every agent and the Explorer on Sonnet 5.5, which thinks.
    "claude-smoke2-sonnet.toml": [
        "models.librarian",
        "models.analyst",
        "models.critic",
        "settings.CLAUDE_DEFAULT_MODEL",
        "settings.CLAUDE_EXPLORER_MODEL",
    ],
}


def test_the_comparison_of_the_ideas_runs_one_case_at_a_time() -> None:
    """One search looks up to nine titles up. Two at once pass Hardcover's sixty requests a minute, and the ideas side
    alone would pay for it: late look-ups, and new books without a genre (ADR-124; review of PR #367)."""
    assert [load_config(CONFIGS_DIR / f"{name}.toml").workers for name in ("series-order", "ideas")] == [1, 1]


def test_each_candidate_config_differs_from_its_base_in_one_thing() -> None:
    baseline = load_config(CONFIGS_DIR / "baseline.toml")
    candidates = sorted(p for p in CONFIGS_DIR.glob("*.toml") if p.name != "baseline.toml")
    assert {p.name for p in candidates} == {
        "critic-verdict.toml",
        "explorer-list.toml",
        "interactions.toml",
        "reader-profile.toml",
        "genre-search.toml",
        "series-order.toml",
        "ideas.toml",
        "ideas-critic.toml",
        "ideas-critic-scouts.toml",
        "claude.toml",
        "claude-ideas-critic.toml",
        "claude-smoke2.toml",
        "claude-smoke2-sonnet.toml",
        "models-critic.toml",
        "models-web.toml",
        "models-critic-minimal.toml",
        "models-web-minimal.toml",
    }
    for path in candidates:
        candidate, base = load_config(path), load_config(CONFIGS_DIR / _COMPARED_WITH.get(path.name, "baseline.toml"))
        assert candidate.name == path.stem != baseline.name, path.name
        found = _differences(candidate, base)
        assert found == _ONE_CHANGE.get(path.name, found[:1]) and found, (path.name, found)


def test_the_candidates_change_what_their_names_say() -> None:
    baseline = load_config(CONFIGS_DIR / "baseline.toml")
    assert _differences(load_config(CONFIGS_DIR / "critic-verdict.toml"), baseline) == ["settings.CHAT_CRITIC_VERDICT"]
    assert _differences(load_config(CONFIGS_DIR / "explorer-list.toml"), baseline) == ["settings.CHAT_EXPLORER_LIST"]
    assert load_config(CONFIGS_DIR / "critic-verdict.toml").settings["CHAT_CRITIC_VERDICT"] == "on"
    assert load_config(CONFIGS_DIR / "explorer-list.toml").settings["CHAT_EXPLORER_LIST"] == "on"
    assert _differences(load_config(CONFIGS_DIR / "interactions.toml"), baseline) == ["settings.CHAT_INTERACTIONS_API"]
    assert load_config(CONFIGS_DIR / "interactions.toml").settings["CHAT_INTERACTIONS_API"] == "on"
    assert _differences(load_config(CONFIGS_DIR / "reader-profile.toml"), baseline) == ["settings.CHAT_READER_PROFILE"]
    assert load_config(CONFIGS_DIR / "reader-profile.toml").settings["CHAT_READER_PROFILE"] == "on"
    profile, genres = (load_config(CONFIGS_DIR / f"{name}.toml") for name in ("reader-profile", "genre-search"))
    assert _differences(genres, profile) == ["settings.CHAT_GENRE_SEARCH"]
    assert genres.settings["CHAT_GENRE_SEARCH"] == "on" and genres.max_usd == profile.max_usd == 9.0
    series = load_config(CONFIGS_DIR / "series-order.toml")
    assert _differences(series, profile) == ["settings.CHAT_SERIES_ORDER", "workers"]
    assert series.settings["CHAT_SERIES_ORDER"] == "on" and series.max_usd == 9.0


@pytest.mark.parametrize(
    ("name", "base"),
    [("reader-profile", "baseline"), ("genre-search", "reader-profile"), ("series-order", "reader-profile")],
)
def test_a_candidate_costs_and_caps_what_its_base_does(name: str, base: str) -> None:
    """Both arms of the comparison run the same cases under the same cap, at the same estimate."""
    from agentic_librarian.evals.cases import default_cases, load_cases
    from agentic_librarian.evals.personas import load_personas

    baseline = load_config(CONFIGS_DIR / f"{base}.toml")
    candidate = load_config(CONFIGS_DIR / f"{name}.toml")
    personas = load_personas(REPO_ROOT / "evals" / "personas")
    # A run without --cases: the Claude smoke turn's cases are not in it (GH #190).
    cases = default_cases(load_cases(REPO_ROOT / "evals" / "cases", [*personas, "reader_a", "reader_b"]))
    prices = load_prices(REPO_ROOT / "evals" / "prices.toml")

    assert candidate.models == baseline.models and candidate.max_usd == baseline.max_usd
    assert candidate.max_usd == 9.0
    assert estimate_usd(cases, candidate, prices) == estimate_usd(cases, baseline, prices)
    # Since the cases of GH #347 a full run of three repeats is over the owner's cap for one run ($10.13; $11.30 with the
    # eight of GH #360), so `run` refuses it. Two fit. Every comparison since runs the cases of its tag.
    assert estimate_usd(cases, candidate, prices) == pytest.approx(11.30, abs=0.005)
    twice = candidate.model_copy(update={"repeats": 2})
    assert estimate_usd(cases, twice, prices) < min(candidate.max_usd, COMPARISON_CAP_USD)


def test_the_comparison_of_the_ideas_fits_under_the_caps_and_costs_what_the_notes_say() -> None:
    from agentic_librarian.evals.cases import load_cases
    from agentic_librarian.evals.personas import load_personas

    personas = load_personas(REPO_ROOT / "evals" / "personas")
    cases = load_cases(REPO_ROOT / "evals" / "cases", [*personas, "reader_a", "reader_b"])
    prices = load_prices(REPO_ROOT / "evals" / "prices.toml")
    base, ideas = (load_config(CONFIGS_DIR / f"{name}.toml") for name in ("series-order", "ideas"))
    tagged = {tag: [c for c in cases if tag in c.tags] for tag in ("ideas", "ideas_look")}

    sides = [estimate_usd(tagged["ideas"], side, prices) for side in (base, ideas)]
    look = estimate_usd(tagged["ideas_look"], ideas.model_copy(update={"repeats": 1}), prices)

    assert sides == [pytest.approx(4.24, abs=0.005), pytest.approx(9.69, abs=0.005)]
    assert look == pytest.approx(0.67, abs=0.005)
    assert sides[0] < base.max_usd and sides[1] < ideas.max_usd == 10.0
    assert look + sum(sides) < COMPARISON_CAP_USD

    # What the plan asks of the first look: three repeats as dear as it was, by the estimate's own measure, have to fit
    # under the run's cap. One turn in it that searches twice is already too much (review of PR #367).
    looks_a_repeat = sides[1] / ideas.repeats / look
    assert looks_a_repeat == pytest.approx(4.84, abs=0.005)
    assert ideas.max_usd / ideas.repeats / looks_a_repeat == pytest.approx(0.69, abs=0.005)
    price = prices.price_of("gemini-3.5-flash-lite")

    def asked(helper: str) -> float:
        given, written = HELPER_TOKENS[helper]
        return (given * price.input_per_million_usd + written * price.output_per_million_usd) / 1e6

    second_search = asked("Analyst") + 3 * (asked("Explorer") + 2 * prices.search_per_1000_usd / 1000)
    assert second_search == pytest.approx(0.096, abs=0.001)
    caps = [ideas.repeats * looks_a_repeat * (look + n * second_search) for n in (1, 2)]
    assert caps == [pytest.approx(11.09, abs=0.01), pytest.approx(12.48, abs=0.01)]


def test_the_one_change_check_catches_zero_and_two_differences() -> None:
    baseline = load_config(CONFIGS_DIR / "baseline.toml")
    assert _differences(baseline.model_copy(update={"name": "same"}), baseline) == []
    two = baseline.model_copy(
        update={
            "models": {**baseline.models, "critic": "other-model"},
            "settings": {**baseline.settings, "CHAT_CRITIC_VERDICT": "on"},
        }
    )
    assert len(_differences(two, baseline)) == 2


def test_the_baseline_leaves_both_chat_switches_unset() -> None:
    settings = load_config(CONFIGS_DIR / "baseline.toml").settings
    assert "CHAT_CRITIC_VERDICT" not in settings and "CHAT_EXPLORER_LIST" not in settings
    assert "CHAT_INTERACTIONS_API" not in settings
    assert "CHAT_READER_PROFILE" not in settings and "CHAT_GENRE_SEARCH" not in settings
    assert "CHAT_SERIES_ORDER" not in settings


# --- the Critic's step and the finding scouts (GH #360) ------------------------------------------------------------------

_IDEAS = {"CHAT_IDEAS": "on", "ANALYST_IDEAS_MODEL": "gemini-3.5-flash-lite"}
_CRITIC = {**_IDEAS, "CHAT_CYCLE_CRITIC": "on", "CRITIC_IDEAS_MODEL": "gemini-3.5-flash-lite"}
_SCOUTS = {**_CRITIC, "CHAT_FINDING_SCOUTS": "on"}


def test_the_finding_scouts_switch_is_known_recorded_and_refused_when_set_around_the_run() -> None:
    from agentic_librarian.agents import switches
    from agentic_librarian.evals.config import CHAT_SWITCHES, KNOWN_SETTINGS, refuse_stray_switches
    from agentic_librarian.evals.constants import AMBIENT_SETTINGS

    assert switches.FINDING_SCOUTS_SETTING in CHAT_SWITCHES and switches.FINDING_SCOUTS_SETTING in AMBIENT_SETTINGS
    assert switches.FINDING_SCOUTS_SETTING in KNOWN_SETTINGS
    with pytest.raises(EvalInputError, match="CHAT_FINDING_SCOUTS is set in the environment") as raised:
        refuse_stray_switches(_config(), {"CHAT_FINDING_SCOUTS": "stray-value-913"})
    assert "stray-value-913" not in str(raised.value)
    refuse_stray_switches(_config(settings=_SCOUTS), {"CHAT_FINDING_SCOUTS": "anything"})


def test_what_the_scouts_need_is_never_a_recorded_setting() -> None:
    """``env.<NAME>`` records a setting's value: a key or a contact address must never be among them."""
    from agentic_librarian.evals.config import KNOWN_SETTINGS, SCOUT_ACCESS
    from agentic_librarian.evals.constants import AMBIENT_SETTINGS

    assert set(SCOUT_ACCESS) == {"HARDCOVER_API_KEY", "OPEN_LIBRARY_CONTACT"}
    assert not set(SCOUT_ACCESS) & (set(AMBIENT_SETTINGS) | KNOWN_SETTINGS)


def test_the_critics_step_and_the_scouts_load_only_where_the_chat_would_use_them() -> None:
    model = {"CRITIC_IDEAS_MODEL": "gemini-3.5-flash-lite"}
    with pytest.raises(EvalInputError, match="CHAT_CYCLE_CRITIC has no effect without CHAT_IDEAS"):
        _config(settings={"CHAT_CYCLE_CRITIC": "on", **model})
    with pytest.raises(EvalInputError, match="CRITIC_IDEAS_MODEL in the same configuration"):
        _config(settings={**_IDEAS, "CHAT_CYCLE_CRITIC": "on"})
    with pytest.raises(EvalInputError, match="CRITIC_IDEAS_MODEL needs CHAT_CYCLE_CRITIC"):
        _config(settings={**_IDEAS, **model})
    with pytest.raises(EvalInputError, match="CRITIC_IDEAS_MODEL needs CHAT_CYCLE_CRITIC"):
        _config(settings={**_IDEAS, "CHAT_CYCLE_CRITIC": "off", **model})
    with pytest.raises(EvalInputError, match="CHAT_FINDING_SCOUTS has no effect without CHAT_IDEAS"):
        _config(settings={"CHAT_FINDING_SCOUTS": "on"})
    # ADR-131: the sources' requests carry no refusals, so the switch goes on only with the Critic.
    with pytest.raises(EvalInputError, match="CHAT_FINDING_SCOUTS needs CHAT_CYCLE_CRITIC"):
        _config(settings={**_IDEAS, "CHAT_FINDING_SCOUTS": "on"})
    assert _config(settings=_CRITIC).settings["CHAT_CYCLE_CRITIC"] == "on"
    assert _config(settings=_SCOUTS).settings["CHAT_FINDING_SCOUTS"] == "on"
    # Off is no change, and may be written down.
    assert _config(settings={**_IDEAS, "CHAT_FINDING_SCOUTS": "off"}).settings["CHAT_FINDING_SCOUTS"] == "off"


@pytest.mark.parametrize(
    ("environ", "missing"),
    [
        ({}, ["HARDCOVER_API_KEY", "OPEN_LIBRARY_CONTACT"]),
        ({"HARDCOVER_API_KEY": "secret-key-77"}, ["OPEN_LIBRARY_CONTACT"]),
        ({"OPEN_LIBRARY_CONTACT": "someone@example.invalid"}, ["HARDCOVER_API_KEY"]),
        ({"HARDCOVER_API_KEY": "  ", "OPEN_LIBRARY_CONTACT": "someone@example.invalid"}, ["HARDCOVER_API_KEY"]),
        ({"HARDCOVER_API_KEY": "secret-key-77", "OPEN_LIBRARY_CONTACT": "someone@example.invalid"}, []),
    ],
)
def test_a_run_of_the_scouts_refuses_to_start_without_their_key_and_contact(environ, missing) -> None:
    """Without them every Hardcover scout is `not_asked` and Open Library's queries take a second each of the imports'
    pace (ADR-131): the run would measure scouts that production does not have. Presence only; no value is printed."""
    from agentic_librarian.evals.config import require_scout_access

    if not missing:
        require_scout_access(_config(settings=_SCOUTS), environ)
        return
    with pytest.raises(EvalInputError) as raised:
        require_scout_access(_config(settings=_SCOUTS), environ)
    message = str(raised.value)
    assert all(name in message for name in missing)
    assert not {"HARDCOVER_API_KEY", "OPEN_LIBRARY_CONTACT"} - set(missing) & set(message.split())
    assert "secret-key-77" not in message and "someone@example.invalid" not in message
    # Without the switch nothing is asked of the environment.
    require_scout_access(_config(settings=_CRITIC), {})
    require_scout_access(_config(), {})


def test_the_critic_is_estimated_at_its_measured_size_and_the_scouts_add_the_analysts_words() -> None:
    """ADR-130's calculation for a usual set of ten books: 3,400 tokens in and 670 out. The Analyst's instruction with
    search words is about 935 characters longer, and its answer a few words an idea."""
    from agentic_librarian.evals.config import ANALYST_WORDS_TOKENS, CRITIC_AGENT_NAME

    assert CRITIC_AGENT_NAME == "Critic" and HELPER_TOKENS[CRITIC_AGENT_NAME] == (3_400, 670)
    assert ANALYST_WORDS_TOKENS == (250, 60)
    prices = load_prices(REPO_ROOT / "evals" / "prices.toml")
    ideas, critic, scouts = (
        load_config(CONFIGS_DIR / f"{n}.toml") for n in ("ideas", "ideas-critic", "ideas-critic-scouts")
    )
    asking = Step.model_validate({"say": "What next?", "expect": {"move": "recommend"}})
    talking = Step.model_validate({"say": "Thanks!", "expect": {"move": "answer"}})
    lite = prices.price_of("gemini-3.5-flash-lite")

    def at_lite(tokens: tuple[int, int]) -> float:
        return (tokens[0] * lite.input_per_million_usd + tokens[1] * lite.output_per_million_usd) / 1e6

    with_ideas = step_estimate_usd(asking, ideas, prices)
    assert step_estimate_usd(asking, critic, prices) == pytest.approx(with_ideas + at_lite((3_400, 670)))
    assert at_lite((3_400, 670)) == pytest.approx(0.0027, abs=0.00005)
    assert step_estimate_usd(asking, scouts, prices) == pytest.approx(
        with_ideas + at_lite((3_400, 670)) + at_lite((250, 60))
    )
    assert step_estimate_usd(talking, scouts, prices) == step_estimate_usd(talking, ideas, prices)
    # A Critic's model without a price stops the run, as the Analyst's does.
    nameless = critic.model_copy(update={"settings": {**critic.settings, "CRITIC_IDEAS_MODEL": "big"}})
    with pytest.raises(MissingPriceError, match="big"):
        step_estimate_usd(asking, nameless, prices)


def _ideas_cases() -> list[Case]:
    from agentic_librarian.evals.cases import load_cases
    from agentic_librarian.evals.personas import load_personas

    personas = load_personas(REPO_ROOT / "evals" / "personas")
    cases = load_cases(REPO_ROOT / "evals" / "cases", [*personas, "reader_a", "reader_b"])
    return [case for case in cases if "ideas" in case.tags]


def test_each_helper_behind_find_books_is_priced_at_its_own_model() -> None:
    """GH #193: one dearer helper used to price every helper call, and every talking turn, at its price, so a candidate
    with one Gemini 4 role was refused under the $15 cap. Now each call is priced at the model that answers it."""
    prices = load_prices(REPO_ROOT / "evals" / "prices.toml")
    cases = _ideas_cases()
    recommending = sum(1 for case in cases for step in case.steps if step.expect and step.expect.move == "recommend")
    assert (len(cases), recommending) == (22, 29)
    base = load_config(CONFIGS_DIR / "ideas-critic.toml").model_copy(update={"repeats": 2})

    def moved(setting: str, model: str = "gemini-helium") -> EvalConfig:
        return base.model_copy(update={"settings": {**base.settings, setting: model}})

    # The base is what it was before the change, to the cent and below.
    assert estimate_usd(cases, base, prices) == pytest.approx(6.6138275, abs=1e-6)
    # Helium against 3.5 Flash-Lite: $1.20 more a million tokens in, $5.00 more out. 29 searches a repeat, two repeats.
    critic = 2 * 29 * (3_400 * 1.20 + 670 * 5.00) / 1e6
    assert critic == pytest.approx(0.43094)
    assert estimate_usd(cases, moved("CRITIC_IDEAS_MODEL"), prices) == pytest.approx(6.6138275 + critic, abs=1e-6)
    analyst = 2 * 29 * (9_000 * 1.20 + 700 * 5.00) / 1e6
    assert analyst == pytest.approx(0.8294)
    assert estimate_usd(cases, moved("ANALYST_IDEAS_MODEL"), prices) == pytest.approx(6.6138275 + analyst, abs=1e-6)
    # The one talking turn stays at the chat agents' dearest: no helper is asked outside a search.
    talking = Step.model_validate({"say": "Thanks!", "expect": {"move": "answer"}})
    assert step_estimate_usd(talking, moved("CRITIC_IDEAS_MODEL"), prices) == step_estimate_usd(talking, base, prices)
    # A helper's model without a price still stops the run, by its name.
    for setting in ("CRITIC_IDEAS_MODEL", "ANALYST_IDEAS_MODEL"):
        with pytest.raises(MissingPriceError, match="nameless-model"):
            estimate_usd(cases, moved(setting, "nameless-model"), prices)


def test_with_the_finding_scouts_the_analysts_words_are_priced_at_the_analysts_model() -> None:
    prices = _prices(cheap=_price(1.0, 2.0), dear=_price(10.0, 20.0))
    models = {"librarian": "cheap", "analyst": "cheap", "critic": "cheap", "explorer": "cheap"}
    asking = Step.model_validate({"say": "What next?", "expect": {"move": "recommend"}})
    settings = {**_SCOUTS, "ANALYST_IDEAS_MODEL": "cheap", "CRITIC_IDEAS_MODEL": "cheap"}
    cheap = step_estimate_usd(asking, _config(models=models, settings=settings), prices)
    dear = step_estimate_usd(
        asking, _config(models=models, settings={**settings, "ANALYST_IDEAS_MODEL": "dear"}), prices
    )
    words = (250 * 9.0 + 60 * 18.0) / 1e6
    analyst = (9_000 * 9.0 + 700 * 18.0) / 1e6
    assert dear == pytest.approx(cheap + analyst + words)


def test_the_estimate_reads_each_helpers_model_by_the_rule_the_app_calls_it_by(monkeypatch: pytest.MonkeyPatch) -> None:
    """The estimate cannot drift from what runs: the app's helpers and the eval read one function
    (core/ideas_models.gemini_model_of), which imports no agents package."""
    from agentic_librarian.core import ideas_models
    from agentic_librarian.evals.config import gemini_helper_models
    from agentic_librarian.ideas import analyst, critic, web

    for name in ("ANALYST_IDEAS_MODEL", "CRITIC_IDEAS_MODEL", "GROUNDING_MODEL", "EXPLORER_MODEL"):
        monkeypatch.delenv(name, raising=False)
    defaults = (analyst.model_name("gemini"), critic.model_name("gemini"), web.MODELS["gemini"]())
    assert defaults == ("gemini-3.5-flash-lite",) * 3
    assert analyst.MODELS["gemini"] == (ideas_models.ANALYST_SETTING, "gemini-3.5-flash-lite")
    assert critic.MODELS["gemini"] == (ideas_models.CRITIC_SETTING, "gemini-3.5-flash-lite")
    monkeypatch.setenv("ANALYST_IDEAS_MODEL", "a-model")
    monkeypatch.setenv("CRITIC_IDEAS_MODEL", "c-model")
    monkeypatch.setenv("GROUNDING_MODEL", "w-model")
    assert (analyst.model_name("gemini"), critic.model_name("gemini"), web.MODELS["gemini"]()) == (
        "a-model",
        "c-model",
        "w-model",
    )
    for helper, app in (("analyst", "a-model"), ("critic", "c-model"), ("web", "w-model")):
        assert ideas_models.gemini_model_of(helper, os.environ) == app

    # The eval resolves them over the environment its run will have: the configuration's settings, and the Explorer's
    # model as GROUNDING_MODEL, over this process's.
    config = _config(
        models={"librarian": "l", "analyst": "l", "critic": "l", "explorer": "x-model"},
        settings={**_CRITIC, "ANALYST_IDEAS_MODEL": "a2", "CRITIC_IDEAS_MODEL": "c2"},
    )
    assert gemini_helper_models(config) == {"analyst": "a2", "critic": "c2", "web": "x-model"}
    # The web request's own setting (GH #193) moves it alone.
    web_moved = config.model_copy(update={"settings": {**config.settings, "EXPLORER_IDEAS_MODEL": "w2"}})
    assert gemini_helper_models(web_moved) == {"analyst": "a2", "critic": "c2", "web": "w2"}


# --- the web request's own model (GH #193) ------------------------------------------------------------------------------


def test_the_web_requests_model_is_known_recorded_and_refused_when_set_around_the_run() -> None:
    from agentic_librarian.core import ideas_models
    from agentic_librarian.evals.config import KNOWN_SETTINGS, WEB_MODEL_SETTING, refuse_stray_switches
    from agentic_librarian.evals.constants import AMBIENT_SETTINGS

    assert WEB_MODEL_SETTING == ideas_models.WEB_SETTING == "EXPLORER_IDEAS_MODEL"
    assert WEB_MODEL_SETTING in AMBIENT_SETTINGS and WEB_MODEL_SETTING in KNOWN_SETTINGS
    with pytest.raises(EvalInputError, match="EXPLORER_IDEAS_MODEL is set in the environment") as raised:
        refuse_stray_switches(_config(), {"EXPLORER_IDEAS_MODEL": "stray-value-913"})
    assert "stray-value-913" not in str(raised.value)
    configured = _config(settings={**_IDEAS, "EXPLORER_IDEAS_MODEL": "gemini-helium"})
    refuse_stray_switches(configured, {"EXPLORER_IDEAS_MODEL": "anything"})


def test_the_web_requests_model_loads_only_where_the_chat_would_ask_it() -> None:
    model = {"EXPLORER_IDEAS_MODEL": "gemini-helium"}
    with pytest.raises(EvalInputError, match="EXPLORER_IDEAS_MODEL needs CHAT_IDEAS"):
        _config(settings=model)
    with pytest.raises(EvalInputError, match="EXPLORER_IDEAS_MODEL needs CHAT_IDEAS"):
        _config(settings={"CHAT_IDEAS": "off", **model})
    # Unlike its siblings it may be left out: the web request then asks models.explorer, as it always has.
    assert "EXPLORER_IDEAS_MODEL" not in _config(settings=_IDEAS).settings
    assert _config(settings={**_IDEAS, **model}).settings["EXPLORER_IDEAS_MODEL"] == "gemini-helium"


def test_the_web_requests_own_model_is_priced_for_the_web_requests_alone() -> None:
    prices = load_prices(REPO_ROOT / "evals" / "prices.toml")
    cases = _ideas_cases()
    base = load_config(CONFIGS_DIR / "ideas-critic.toml").model_copy(update={"repeats": 2})
    web = base.model_copy(update={"settings": {**base.settings, "EXPLORER_IDEAS_MODEL": "gemini-helium"}})
    # Three web requests a search at helium against 3.5 Flash-Lite; their searches cost what they did.
    requests = 2 * 29 * 3 * (3_000 * 1.20 + 700 * 5.00) / 1e6
    assert requests == pytest.approx(1.2354)
    assert estimate_usd(cases, web, prices) == pytest.approx(6.6138275 + requests, abs=1e-6)
    talking = Step.model_validate({"say": "Thanks!", "expect": {"move": "answer"}})
    assert step_estimate_usd(talking, web, prices) == step_estimate_usd(talking, base, prices)
    nameless = base.model_copy(update={"settings": {**base.settings, "EXPLORER_IDEAS_MODEL": "nameless-model"}})
    with pytest.raises(MissingPriceError, match="nameless-model"):
        estimate_usd(cases, nameless, prices)
    # Refused before the step's kind is looked at: a case set with no recommending step is refused too.
    chat_only = [_case("answer", "clarify")]
    for setting in ("EXPLORER_IDEAS_MODEL", "ANALYST_IDEAS_MODEL", "CRITIC_IDEAS_MODEL"):
        unpriced = base.model_copy(update={"settings": {**base.settings, setting: "nameless-model"}})
        with pytest.raises(MissingPriceError, match="nameless-model"):
            estimate_usd(chat_only, unpriced, prices)


def test_the_two_comparisons_of_models_cost_what_the_pr_says_and_each_pair_fits_under_15() -> None:
    """GH #193, comparisons 1 and 2 of the plan: one base, the 22 `ideas` cases at 2 repeats. Each candidate's first
    look is its four `ideas_look` cases once."""
    from agentic_librarian.evals.cases import load_cases
    from agentic_librarian.evals.personas import load_personas

    personas = load_personas(REPO_ROOT / "evals" / "personas")
    every = load_cases(REPO_ROOT / "evals" / "cases", [*personas, "reader_a", "reader_b"])
    look_cases = [case for case in every if "ideas_look" in case.tags]
    prices = load_prices(REPO_ROOT / "evals" / "prices.toml")
    cases = _ideas_cases()
    base, critic, web = (
        load_config(CONFIGS_DIR / f"{n}.toml").model_copy(update={"repeats": 2})
        for n in ("ideas-critic", "models-critic", "models-web")
    )
    sides = [estimate_usd(cases, side, prices) for side in (base, critic, web)]
    assert sides == [
        pytest.approx(6.6138, abs=0.00005),
        pytest.approx(7.0448, abs=0.00005),
        pytest.approx(7.8492, abs=0.00005),
    ]
    looks = [estimate_usd(look_cases, side.model_copy(update={"repeats": 1}), prices) for side in (critic, web)]
    assert looks == [pytest.approx(0.7281, abs=0.00005), pytest.approx(0.8113, abs=0.00005)]
    # Base and candidate fit under the owner's $15 a comparison, and each side under its own cap at 2 repeats.
    assert sides[0] + sides[1] == pytest.approx(13.6586, abs=0.0001) and sides[0] + sides[1] < COMPARISON_CAP_USD
    assert sides[0] + sides[2] == pytest.approx(14.4630, abs=0.0001) and sides[0] + sides[2] < COMPARISON_CAP_USD
    assert max(sides) < min(side.max_usd for side in (base, critic, web)) == 10.0
    # With its look the Critic's comparison still fits; the web's does not, by 27 cents.
    assert sides[0] + sides[1] + looks[0] < COMPARISON_CAP_USD
    assert sides[0] + sides[2] + looks[1] == pytest.approx(15.2743, abs=0.0001)
    # At 3 repeats (the configurations' own) the candidates pass their $10 cap: run them with --repeats 2.
    assert estimate_usd(cases, critic.model_copy(update={"repeats": 3}), prices) > critic.max_usd
    assert estimate_usd(cases, web.model_copy(update={"repeats": 3}), prices) > web.max_usd
    # But the base at its own 3 repeats is NOT refused, and with a candidate at 2 it passes $15: only --repeats 2 on the
    # base's command keeps the comparison under the owner's cap (key_facts.md, "The comparisons of models").
    base_at_3 = estimate_usd(cases, base.model_copy(update={"repeats": 3}), prices)
    assert base_at_3 == pytest.approx(9.9207, abs=0.0001) and base_at_3 < base.max_usd
    assert (base_at_3 + sides[1], base_at_3 + sides[2]) == (
        pytest.approx(16.9655, abs=0.0001),
        pytest.approx(17.7699, abs=0.0001),
    )


def test_the_comparisons_of_models_change_one_model_each() -> None:
    base, critic, web = (
        load_config(CONFIGS_DIR / f"{n}.toml") for n in ("ideas-critic", "models-critic", "models-web")
    )
    assert _differences(critic, base) == ["settings.CRITIC_IDEAS_MODEL"]
    assert _differences(web, base) == ["settings.EXPLORER_IDEAS_MODEL"]
    assert critic.settings["CRITIC_IDEAS_MODEL"] == web.settings["EXPLORER_IDEAS_MODEL"] == "gemini-helium"
    assert critic.models == web.models == base.models and critic.workers == web.workers == 1


# --- the thinking levels of the Critic's step and of the web request (GH #193, ADR-153) --------------------------------

_THINKING = ("CRITIC_IDEAS_THINKING", "EXPLORER_IDEAS_THINKING")


def test_the_thinking_levels_are_known_recorded_and_refused_when_set_around_the_run() -> None:
    from agentic_librarian.core import ideas_models
    from agentic_librarian.evals import suite
    from agentic_librarian.evals.config import (
        CRITIC_THINKING_SETTING,
        GEMINI_HELPER_SETTINGS,
        KNOWN_SETTINGS,
        WEB_THINKING_SETTING,
        refuse_stray_switches,
    )
    from agentic_librarian.evals.constants import AMBIENT_SETTINGS

    assert (CRITIC_THINKING_SETTING, WEB_THINKING_SETTING) == _THINKING
    assert (ideas_models.CRITIC_THINKING_SETTING, ideas_models.WEB_THINKING_SETTING) == _THINKING
    for name in _THINKING:
        assert name in AMBIENT_SETTINGS and name in KNOWN_SETTINGS and name in GEMINI_HELPER_SETTINGS
        assert suite.ambient_params({})[f"env.{name}"] == suite.UNSET
        assert suite.ambient_params({name: "minimal"})[f"env.{name}"] == "minimal"
        with pytest.raises(EvalInputError, match=f"{name} is set in the environment") as raised:
            refuse_stray_switches(_config(), {name: "stray-value-913"})
        assert "stray-value-913" not in str(raised.value)
    refuse_stray_switches(
        _config(settings={**_CRITIC, "CRITIC_IDEAS_THINKING": "minimal"}), {"CRITIC_IDEAS_THINKING": "x"}
    )
    refuse_stray_switches(
        _config(settings={**_IDEAS, "EXPLORER_IDEAS_THINKING": "low"}), {"EXPLORER_IDEAS_THINKING": "x"}
    )
    # The other place's setting set around the run is still refused.
    with pytest.raises(EvalInputError, match="EXPLORER_IDEAS_THINKING is set in the environment"):
        refuse_stray_switches(
            _config(settings={**_CRITIC, "CRITIC_IDEAS_THINKING": "minimal"}), {"EXPLORER_IDEAS_THINKING": "low"}
        )


@pytest.mark.parametrize("level", ["minimal", "low", "medium", "high"])
def test_each_level_loads_where_the_chat_would_send_it(level: str) -> None:
    critic = _config(settings={**_CRITIC, "CRITIC_IDEAS_THINKING": level})
    web = _config(settings={**_IDEAS, "EXPLORER_IDEAS_THINKING": level})

    assert critic.settings == {**_CRITIC, "CRITIC_IDEAS_THINKING": level}
    assert web.settings == {**_IDEAS, "EXPLORER_IDEAS_THINKING": level}


def test_a_thinking_level_loads_only_with_its_place_switched_on() -> None:
    with pytest.raises(EvalInputError, match="CRITIC_IDEAS_THINKING needs CHAT_CYCLE_CRITIC"):
        _config(settings={**_IDEAS, "CRITIC_IDEAS_THINKING": "minimal"})
    with pytest.raises(EvalInputError, match="CRITIC_IDEAS_THINKING needs CHAT_CYCLE_CRITIC"):
        _config(settings={**_IDEAS, "CHAT_CYCLE_CRITIC": "off", "CRITIC_IDEAS_THINKING": "minimal"})
    with pytest.raises(EvalInputError, match="EXPLORER_IDEAS_THINKING needs CHAT_IDEAS"):
        _config(settings={"EXPLORER_IDEAS_THINKING": "minimal"})
    with pytest.raises(EvalInputError, match="EXPLORER_IDEAS_THINKING needs CHAT_IDEAS"):
        _config(settings={"CHAT_IDEAS": "off", "EXPLORER_IDEAS_THINKING": "minimal"})
    # Like the web request's model, neither needs to be named: unset, each request thinks at its model's default.
    assert not set(_THINKING) & set(_config(settings=_CRITIC).settings)


@pytest.mark.parametrize("bad", ["", "MINIMAL", "xhigh", "off", " low"])
@pytest.mark.parametrize("setting", _THINKING)
def test_a_thinking_level_outside_the_levels_is_refused_on_load_without_its_value(bad: str, setting: str) -> None:
    with pytest.raises(EvalInputError) as raised:
        _config(settings={**_CRITIC, setting: bad})

    message = str(raised.value)
    assert f"{setting} must be one of minimal, low, medium, high" in message
    assert repr(bad) not in message


def test_the_thinking_levels_do_not_move_the_estimate() -> None:
    """The estimate counts a fixed number of output tokens a helper call (HELPER_TOKENS): a higher level, whose thinking
    is billed as output, is not reflected in it, and a lower one not either. What is charged is what the rows say."""
    prices = load_prices(REPO_ROOT / "evals" / "prices.toml")
    cases = _ideas_cases()
    for name in ("models-critic", "models-web"):
        side = load_config(CONFIGS_DIR / f"{name}.toml")
        minimal = load_config(CONFIGS_DIR / f"{name}-minimal.toml")
        assert estimate_usd(cases, minimal, prices) == estimate_usd(cases, side, prices)


def test_the_comparisons_at_minimal_thinking_change_one_setting_each() -> None:
    critic, web = (load_config(CONFIGS_DIR / f"{n}.toml") for n in ("models-critic", "models-web"))
    critic_min, web_min = (load_config(CONFIGS_DIR / f"{n}-minimal.toml") for n in ("models-critic", "models-web"))

    assert (critic_min.name, web_min.name) == ("models-critic-minimal", "models-web-minimal")
    assert _differences(critic_min, critic) == ["settings.CRITIC_IDEAS_THINKING"]
    assert _differences(web_min, web) == ["settings.EXPLORER_IDEAS_THINKING"]
    assert critic_min.settings["CRITIC_IDEAS_THINKING"] == web_min.settings["EXPLORER_IDEAS_THINKING"] == "minimal"
    assert critic_min.model_dump(exclude={"name", "settings"}) == critic.model_dump(exclude={"name", "settings"})
    assert web_min.model_dump(exclude={"name", "settings"}) == web.model_dump(exclude={"name", "settings"})
    assert critic_min.settings["CRITIC_IDEAS_MODEL"] == web_min.settings["EXPLORER_IDEAS_MODEL"] == "gemini-helium"


def test_the_two_new_configurations_change_one_thing_each_and_run_one_case_at_a_time() -> None:
    ideas, critic, scouts = (
        load_config(CONFIGS_DIR / f"{n}.toml") for n in ("ideas", "ideas-critic", "ideas-critic-scouts")
    )
    assert _differences(critic, ideas) == ["settings.CHAT_CYCLE_CRITIC", "settings.CRITIC_IDEAS_MODEL"]
    assert _differences(scouts, critic) == ["settings.CHAT_FINDING_SCOUTS"]
    assert critic.workers == scouts.workers == 1
    assert critic.models == scouts.models == ideas.models


def test_the_comparisons_of_the_critic_and_of_the_scouts_cost_what_the_notes_say_and_fit_their_caps() -> None:
    """key_facts.md, "Measuring the Critic's step and the finding scouts": the numbers the owner is asked to approve."""
    from agentic_librarian.evals.cases import load_cases
    from agentic_librarian.evals.personas import load_personas

    personas = load_personas(REPO_ROOT / "evals" / "personas")
    cases = load_cases(REPO_ROOT / "evals" / "cases", [*personas, "reader_a", "reader_b"])
    prices = load_prices(REPO_ROOT / "evals" / "prices.toml")
    base, critic, scouts = (
        load_config(CONFIGS_DIR / f"{n}.toml") for n in ("series-order", "ideas-critic", "ideas-critic-scouts")
    )

    def tagged(*tags: str) -> list[Case]:
        return [case for case in cases if set(tags) & set(case.tags)]

    once = critic.model_copy(update={"repeats": 1})
    main = [estimate_usd(tagged("ideas"), side, prices) for side in (base, critic)]
    look = estimate_usd(tagged("ideas_look"), once, prices)
    critic_look = estimate_usd(tagged("critic_step"), once, prices)
    assert main == [pytest.approx(4.24, abs=0.005), pytest.approx(9.92, abs=0.005)]
    assert (look, critic_look) == (pytest.approx(0.68, abs=0.005), pytest.approx(0.57, abs=0.005))
    assert sum(main) + look == pytest.approx(14.84, abs=0.01) and sum(main) + look < COMPARISON_CAP_USD
    assert sum(main) + look + critic_look > COMPARISON_CAP_USD  # so the Critic's own cases are a run of their own
    # Three repeats as dear as the look, by the estimate's own measure, fit under the candidate's cap.
    looks_a_repeat = main[1] / critic.repeats / look
    assert looks_a_repeat == pytest.approx(4.84, abs=0.005)
    assert critic.max_usd == 10.0 and critic.max_usd / critic.repeats / looks_a_repeat == pytest.approx(0.69, abs=0.005)
    assert main[1] < critic.max_usd
    # The scouts' comparison: its base is the Critic's cycle, over new releases, the precise cases and its own.
    union = tagged("new_release", "precise", "scouts")
    sides = [estimate_usd(union, side, prices) for side in (critic, scouts)]
    scouts_look = estimate_usd(tagged("scouts"), scouts.model_copy(update={"repeats": 1}), prices)
    assert sides == [pytest.approx(3.76, abs=0.005), pytest.approx(3.77, abs=0.005)]
    assert scouts_look == pytest.approx(0.34, abs=0.005)
    assert sides[1] * 1.3 < scouts.max_usd == 5.0 and sides[0] < critic.max_usd
