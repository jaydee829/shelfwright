"""The eval on the Claude route (GH #190 slice 5): prices, the cost of a call and of a repeat, the estimate, the cap
and the configuration. Offline: nothing is run, no model is called.

The arithmetic under test, stated once: for a Claude call, `input_tokens` is every input token, so
(input - cache reads - cache writes) x input rate + reads x cached rate + writes x 5-minute write rate
+ output (thinking included) x output rate + searches x the model's search price.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from agentic_librarian.agents import claude_chat
from agentic_librarian.evals import config as cfg
from agentic_librarian.evals import suite, tracing
from agentic_librarian.evals.config import (
    CLAUDE_ACCEPTED_MODELS,
    ImpossibleUsageError,
    MissingPriceError,
    calls_usd,
    estimate_usd,
    load_config,
    load_prices,
    price_call,
)
from agentic_librarian.evals.constants import DEFAULT_PRICES, REPO_ROOT
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.records import ModelCall
from agentic_librarian.evals.usage_check import ClaudeRow, claude_rows_usd

CONFIG = REPO_ROOT / "evals" / "configs" / "claude.toml"


@pytest.fixture(scope="module")
def prices():
    return load_prices(DEFAULT_PRICES)


# --- 1. Prices ---------------------------------------------------------------------------------------------------


def test_the_eval_knows_the_routes_models_by_the_same_names() -> None:
    assert CLAUDE_ACCEPTED_MODELS == claude_chat.ACCEPTED_MODELS
    assert cfg.CLAUDE_DEFAULT_MODEL == claude_chat.DEFAULT_MODEL
    assert {
        m for m in claude_chat.ACCEPTED_MODELS if claude_chat.accepts_disabled_thinking(m)
    } == cfg.CLAUDE_STOPPABLE_MODELS
    assert (cfg.CLAUDE_EXPLORER_SETTING, cfg.CLAUDE_DEFAULT_SETTING) == (
        claude_chat.EXPLORER_MODEL_SETTING,
        claude_chat.DEFAULT_MODEL_SETTING,
    )
    assert (cfg.CLAUDE_THINKING_SETTING, cfg.CLAUDE_CACHE_SETTING) == (
        claude_chat.THINKING_SETTING,
        claude_chat.CACHE_SETTING,
    )


@pytest.mark.parametrize("model", sorted(CLAUDE_ACCEPTED_MODELS))
def test_every_model_the_route_accepts_has_a_complete_price_with_its_source(prices, model: str) -> None:
    """A newly accepted model without prices turns this red."""
    price = prices.price_of(model)
    for field in ("input_per_million_usd", "output_per_million_usd", "cached_input_per_million_usd"):
        assert getattr(price, field) is not None, field
    assert price.cache_write_per_million_usd is not None and price.search_per_1000_usd == 10.0
    assert price.source == "https://platform.claude.com/docs/en/about-claude/pricing"
    assert price.search_source == "https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool"
    assert str(price.read_on) == str(price.search_read_on) == "2026-12-30"
    # Haiku 5.5 alone has a second rate (above 100,000 input tokens); no model has a ceiling the page does not name.
    assert (price.long_over_input_tokens is not None) == (model == "claude-haiku-5-5")
    assert price.max_priced_input_tokens is None


# --- 2. The cost of a call ------------------------------------------------------------------------------------------


def _row(model: str, i: int, o: int, read: int = 0, write: int = 0, searches: int = 0) -> ClaudeRow:
    return ClaudeRow(model, i, o, read, write, searches)


@pytest.mark.parametrize(
    ("row", "usd"),
    [
        # Haiku 5.5: $0.10 input, $0.01 read, $0.125 write, $0.50 output per million; $10 per 1,000 searches.
        # 100,000 input tokens: within Haiku's base tier and Sonnet's priced size.
        (_row("claude-haiku-5-5", 100_000, 0), 0.010),
        (_row("claude-haiku-5-5", 100_000, 0, read=100_000), 0.001),
        (_row("claude-haiku-5-5", 100_000, 0, write=100_000), 0.0125),
        (_row("claude-haiku-5-5", 0, 1_000_000), 0.50),
        (_row("claude-haiku-5-5", 0, 0, searches=1000), 10.0),
        # Sonnet 5.5: $2, $0.10 read (0.05x), $2.50 write, $10.
        (_row("claude-sonnet-5-5", 100_000, 0), 0.20),
        (_row("claude-sonnet-5-5", 100_000, 0, read=100_000), 0.010),
        (_row("claude-sonnet-5-5", 100_000, 0, write=100_000), 0.250),
        (_row("claude-sonnet-5-5", 0, 1_000_000), 10.0),
        # Opus 5.5: $4, $0.20, $5, $20. Opus 5: $5, $0.50, $6.25, $25. Sonnet 5: $2, $0.20, $2.50, $10.
        (
            _row("claude-opus-5-5", 100_000, 10_000, read=50_000, write=20_000),
            (30_000 * 4 + 50_000 * 0.2 + 20_000 * 5 + 10_000 * 20) / 1e6,
        ),
        (
            _row("claude-opus-5", 100_000, 10_000, read=50_000, write=20_000),
            (30_000 * 5 + 50_000 * 0.5 + 20_000 * 6.25 + 10_000 * 25) / 1e6,
        ),
        (
            _row("claude-sonnet-5", 100_000, 10_000, read=50_000, write=20_000),
            (30_000 * 2 + 50_000 * 0.2 + 20_000 * 2.5 + 10_000 * 10) / 1e6,
        ),
    ],
)
def test_each_quantity_is_priced_at_its_own_rate(prices, row: ClaudeRow, usd: float) -> None:
    assert claude_rows_usd([row], prices) == pytest.approx(usd)


def test_a_hand_computed_turn_with_cache_reads_writes_thinking_and_two_searches(prices) -> None:
    """Sonnet 5.5. The Librarian: 20,000 in (15,000 read, 3,000 written), 1,500 out of which 1,000 thinking:
    2,000 x $2 + 15,000 x $0.10 + 3,000 x $2.50 + 1,500 x $10 = $0.0280. The Explorer: 5,000 in (1,000 written),
    400 out, two searches: 4,000 x $2 + 1,000 x $2.50 + 400 x $10 = $0.0145, + 2 x $0.01 = $0.0345. Turn: $0.0625.
    The same from the usage rows and from the records the cap reads."""
    rows = [
        _row("claude-sonnet-5-5", 20_000, 1_500, read=15_000, write=3_000),
        _row("claude-sonnet-5-5", 5_000, 400, write=1_000, searches=2),
    ]
    calls = [
        ModelCall("Librarian", "claude-sonnet-5-5", None, 20_000, 1_500, None, 15_000, cache_write_input_tokens=3_000),
        ModelCall("Explorer", "claude-sonnet-5-5", None, 5_000, 400, 2, 0, cache_write_input_tokens=1_000),
    ]

    assert claude_rows_usd(rows, prices) == pytest.approx(0.0625)
    assert calls_usd(calls, prices) == pytest.approx(0.0625)


def test_a_claude_explorer_call_is_billed_its_exact_searches_not_googles_floor(prices) -> None:
    one_search = ModelCall("Explorer", "claude-haiku-5-5", None, 0, 0, 1)

    cost = price_call(one_search, prices)

    assert (cost.searches, cost.search_usd) == (1, pytest.approx(0.01))


@pytest.mark.parametrize(
    "row",
    [_row("claude-haiku-5-5", 1000, 10, read=800, write=300), _row("claude-haiku-5-5", 1000, -1)],
    ids=["reads and writes above input", "below zero"],
)
def test_counts_that_cannot_be_priced_are_an_error_not_a_negative_cost(prices, row: ClaudeRow) -> None:
    with pytest.raises(ImpossibleUsageError):
        claude_rows_usd([row], prices)


def test_haiku_above_100000_input_tokens_takes_the_long_rates(prices) -> None:
    at = claude_rows_usd([_row("claude-haiku-5-5", 100_000, 0)], prices)
    above = claude_rows_usd([_row("claude-haiku-5-5", 100_001, 0)], prices)

    assert at == pytest.approx(100_000 * 0.10 / 1e6)
    assert above == pytest.approx(100_001 * 0.50 / 1e6)


def test_the_four_others_have_one_rate_at_any_size_as_the_page_says(prices) -> None:
    """ "Claude 4.6 and later models (except Claude Haiku 5.5) ... include the full 1M token context window at standard
    pricing" (the page's long-context section, read 2026-12-30)."""
    assert claude_rows_usd([_row("claude-sonnet-5-5", 900_000, 0)], prices) == pytest.approx(900_000 * 2 / 1e6)


def test_a_size_the_file_does_not_price_is_refused_not_guessed(prices) -> None:
    """The mechanism stays for a model whose page names a limit and no rate above it."""
    capped = prices.price_of("claude-sonnet-5-5").model_copy(update={"max_priced_input_tokens": 200_000})
    bounded = prices.model_copy(update={"models": {**prices.models, "claude-sonnet-5-5": capped}})

    with pytest.raises(MissingPriceError, match="no price for a call of 200001"):
        claude_rows_usd([_row("claude-sonnet-5-5", 200_001, 0)], bounded)


def test_a_model_without_a_price_is_refused_by_name(prices) -> None:
    with pytest.raises(MissingPriceError, match="claude-fable-5-2"):
        claude_rows_usd([_row("claude-fable-5-2", 10, 1)], prices)


def test_an_unpriced_gemini_call_is_never_priced_by_a_claude_row(prices) -> None:
    """The fallback for an unpriced call stays within its own family."""
    cost = price_call(ModelCall("Librarian", "gemini-unknown", None, 300_000, 10, None), prices)

    assert cost.unpriced and cost.usd > 0


# --- 3. The configuration, its refusals and its estimate ------------------------------------------------------------


def test_the_configuration_loads_and_names_its_models(prices) -> None:
    config = load_config(CONFIG)

    assert cfg.claude_route(config)
    assert cfg.claude_models(config) == dict.fromkeys(
        ("librarian", "analyst", "critic", "explorer"), "claude-haiku-5-5"
    )
    assert config.settings["CLAUDE_THINKING"] == "off" and config.settings["CLAUDE_PROMPT_CACHE"] == "on"
    assert config.models["explorer"].startswith("gemini-")  # GROUNDING_MODEL: the scouts' model, not the Explorer


@pytest.fixture
def isolated_environ(monkeypatch):
    """A copy of the environment for tests that call `apply_config`, which writes `os.environ` directly: a name that
    was absent would otherwise stay set after the test (monkeypatch.delenv on an absent name records nothing)."""
    import os

    monkeypatch.setattr(os, "environ", dict(os.environ))
    return os.environ


def test_its_settings_reach_the_backend(isolated_environ) -> None:
    """What the runner puts in the environment is what the Claude route reads: Haiku everywhere, not thinking, caching."""
    config = load_config(CONFIG)
    for name in [*cfg.MODEL_SETTINGS.values(), *config.settings]:
        isolated_environ.pop(name, None)

    cfg.apply_config(config)

    chosen = claude_chat.models()
    plan = claude_chat.thinking_plan(chosen)
    assert set(chosen.values()) == {"claude-haiku-5-5"}
    assert plan.stopped == {"librarian", "analyst", "critic"} and plan.limit == claude_chat.ANSWER_FLOOR
    assert claude_chat.caching_on()


@pytest.mark.parametrize(
    ("change", "refused"),
    [
        ({"settings": {"CHAT_IDEAS": "on", "ANALYST_IDEAS_MODEL": "gemini-3.5-flash-lite"}}, "ANALYST_IDEAS_MODEL"),
        (
            {"settings": {"CHAT_IDEAS": "on", "CHAT_CYCLE_CRITIC": "on", "CRITIC_IDEAS_MODEL": "claude-haiku-5-5"}},
            "CRITIC_IDEAS_MODEL",
        ),
        # The web request's Gemini model (GH #193): on Claude it takes CLAUDE_EXPLORER_MODEL.
        ({"settings": {"CHAT_IDEAS": "on", "EXPLORER_IDEAS_MODEL": "gemini-helium"}}, "EXPLORER_IDEAS_MODEL cannot"),
        # The Gemini thinking levels of the Critic's step and of the web request (ADR-153): Claude's thinking is the
        # route's own.
        (
            {"settings": {"CHAT_IDEAS": "on", "CHAT_CYCLE_CRITIC": "on", "CRITIC_IDEAS_THINKING": "minimal"}},
            "CRITIC_IDEAS_THINKING cannot",
        ),
        ({"settings": {"CHAT_IDEAS": "on", "EXPLORER_IDEAS_THINKING": "minimal"}}, "EXPLORER_IDEAS_THINKING cannot"),
        ({"settings": {"CHAT_INTERACTIONS_API": "on"}}, "CHAT_INTERACTIONS_API"),
        ({"models": {"critic": "claude-fable-5-2"}}, "claude-fable-5-2"),
        ({"settings": {"CLAUDE_EXPLORER_MODEL": "gemini-3.5-flash-lite"}}, "explorer"),
    ],
)
def test_the_runner_refuses_what_the_route_refuses(change: dict, refused: str) -> None:
    raw = load_config(CONFIG).model_dump()
    for key, values in change.items():
        raw[key] = {**raw[key], **values}

    with pytest.raises(EvalInputError, match=refused):
        cfg.EvalConfig.model_validate(raw)


def _cases():
    from agentic_librarian.evals.cli import _load_cases
    from agentic_librarian.evals.constants import DEFAULT_CASES, DEFAULT_PERSONAS

    return [c for c in _load_cases(DEFAULT_PERSONAS, DEFAULT_CASES) if "ideas" in c.tags]


def test_the_estimate_prices_the_explorers_own_model_and_its_searches(prices) -> None:
    """Codex on PR #425: the Explorer's model was left out of the preflight estimate. A dearer Explorer costs more."""
    cases = _cases()
    base = load_config(CONFIG)
    dear = base.model_copy(update={"settings": {**base.settings, "CLAUDE_EXPLORER_MODEL": "claude-opus-5-5"}})

    assert estimate_usd(cases, dear, prices) > estimate_usd(cases, base, prices)


def test_the_estimate_refuses_an_explorer_model_without_a_price(prices) -> None:
    config = load_config(CONFIG)
    unpriced = prices.model_copy(update={"models": {k: v for k, v in prices.models.items() if k != "claude-haiku-5-5"}})

    with pytest.raises(MissingPriceError, match="claude-haiku-5-5"):
        estimate_usd(_cases(), config, unpriced)


def test_the_estimate_of_a_side_on_the_default_model_is_the_figure_the_owner_is_shown(prices) -> None:
    """22 cases tagged ideas, three repeats, on Haiku 5.5 with the assumptions of `_claude_step_estimate_usd` ($3.36
    before the Explorer kept its thinking allowance under CLAUDE_THINKING=off, Codex on #431)."""
    config = load_config(CONFIG)
    cases = _cases()

    assert len(cases) == 22
    assert estimate_usd(cases, config, prices) == pytest.approx(3.45, abs=0.01)


# --- 4. The cap and the charge -------------------------------------------------------------------------------------


def test_the_cap_refuses_a_claude_run_whose_estimate_passes_it_as_it_does_on_gemini(prices, tmp_path: Path) -> None:
    from datetime import date

    config = load_config(CONFIG)
    ledger = cfg.SpendLedger(tmp_path / "ledger.json")
    estimate = estimate_usd(_cases(), config, prices)

    assert estimate > config.max_usd
    with pytest.raises(cfg.OverBudgetError):
        cfg.check_budget(estimate, config, ledger, date(2026, 12, 30))
    cfg.check_budget(0.05, config, ledger, date(2026, 12, 30))  # a smoke turn fits


def test_a_repeat_is_charged_the_higher_of_its_rows_and_its_traces_and_says_when_they_differ(caplog) -> None:
    with caplog.at_level(logging.WARNING):
        assert suite._charged_usd(0.10, None) == 0.10  # Gemini: the traces alone
        assert suite._charged_usd(0.10, 0.104) == 0.104  # within the tolerance: nothing said
        quiet = caplog.text
        assert suite._charged_usd(0.10, 0.15) == 0.15  # the traces missed something: the rows are charged
        assert suite._charged_usd(0.15, 0.10) == 0.15  # a row is missing: the traces are charged

    assert "Claude usage rows" not in quiet
    assert caplog.text.count("Claude usage rows") == 2


def test_rows_that_cannot_be_priced_charge_the_estimate_not_a_low_figure() -> None:
    class Broken:
        def get_session(self):
            raise RuntimeError("database gone")

    config = load_config(CONFIG)

    assert suite._claude_rows_cost(Broken(), config, load_prices(DEFAULT_PRICES), 0.42) == 0.42


def test_a_gemini_repeat_reads_no_claude_rows() -> None:
    config = load_config(REPO_ROOT / "evals" / "configs" / "series-order.toml")

    assert suite._claude_rows_cost(object(), config, load_prices(DEFAULT_PRICES), 1.0) is None


def test_the_eval_writes_each_calls_cache_writes_on_its_span() -> None:
    class Usage:
        cache_creation_input_tokens = 50

    class Response:
        usage_metadata = Usage()

    assert tracing._cache_write_tokens(Response()) == 50
    assert tracing._cache_write_tokens(object()) == 0


# --- 5. The review of #431 -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("config_settings", "ambient", "explorer"),
    [
        ({"CLAUDE_EXPLORER_MODEL": "claude-sonnet-5-5"}, {}, "claude-sonnet-5-5"),
        ({"CLAUDE_EXPLORER_MODEL": None, "CLAUDE_DEFAULT_MODEL": "claude-opus-5"}, {}, "claude-opus-5"),
        ({"CLAUDE_EXPLORER_MODEL": None, "CLAUDE_DEFAULT_MODEL": None}, {}, "claude-haiku-5-5"),
        ({"CLAUDE_EXPLORER_MODEL": None}, {"CLAUDE_EXPLORER_MODEL": "claude-opus-5-5"}, "claude-opus-5-5"),
    ],
    ids=["explorer set", "default set", "both unset", "set only in the environment"],
)
def test_the_estimate_prices_exactly_the_models_the_run_calls(
    isolated_environ, config_settings, ambient, explorer
) -> None:
    """One rule (`core.claude_models.resolve`) for the route and the estimate, over the environment the run will have."""
    raw = load_config(CONFIG).model_dump()
    for name, value in config_settings.items():
        if value is None:
            raw["settings"].pop(name, None)
        else:
            raw["settings"][name] = value
    for name in [*cfg.MODEL_SETTINGS.values(), *raw["settings"], "CLAUDE_EXPLORER_MODEL", "CLAUDE_DEFAULT_MODEL"]:
        isolated_environ.pop(name, None)
    isolated_environ.update(ambient)
    config = cfg.EvalConfig.model_validate(raw)

    estimated = cfg.claude_models(config)
    cfg.apply_config(config)

    assert estimated == claude_chat.models()
    assert estimated["explorer"] == explorer


def test_the_silent_default_is_checked_as_priced_whatever_prices_file_is_given(monkeypatch, prices) -> None:
    raw = load_config(CONFIG).model_dump()
    for name in ("CLAUDE_EXPLORER_MODEL", "CLAUDE_DEFAULT_MODEL"):
        raw["settings"].pop(name)
        monkeypatch.delenv(name, raising=False)
    raw["models"] = {
        **raw["models"],
        "librarian": "claude-sonnet-5-5",
        "analyst": "claude-sonnet-5-5",
        "critic": "claude-sonnet-5-5",
    }
    config = cfg.EvalConfig.model_validate(raw)
    operators_file = prices.model_copy(
        update={"models": {k: v for k, v in prices.models.items() if k != "claude-haiku-5-5"}}
    )

    with pytest.raises(MissingPriceError, match="claude-haiku-5-5"):  # the Explorer's default, named nowhere
        estimate_usd(_cases(), config, operators_file)


def test_a_row_whose_cache_counts_are_null_is_flagged_and_priced_high(prices) -> None:
    from agentic_librarian.evals.usage_check import claude_rows_cost

    unreported = ClaudeRow("claude-sonnet-5-5", 10_000, 100, None, None, 0)

    cost = claude_rows_cost([unreported, _row("claude-sonnet-5-5", 10_000, 100)], prices)

    assert cost.unreported == 1
    # Every unreported input token at the write rate ($2.50), the other row's at the input rate ($2).
    assert cost.usd == pytest.approx((10_000 * 2.5 + 100 * 10 + 10_000 * 2 + 100 * 10) / 1e6)
    with pytest.raises(ImpossibleUsageError, match="no cache counts"):
        claude_rows_usd([unreported], prices)


def test_the_charge_says_when_rows_report_no_cache_counts(monkeypatch, caplog) -> None:
    from contextlib import contextmanager

    class Manager:
        @contextmanager
        def get_session(self):
            yield None

    monkeypatch.setattr(
        suite, "read_claude_rows", lambda session: [ClaudeRow("claude-haiku-5-5", 1000, 10, None, None, 0)]
    )
    with caplog.at_level(logging.WARNING):
        usd = suite._claude_rows_cost(Manager(), load_config(CONFIG), load_prices(DEFAULT_PRICES), 9.0)

    assert usd == pytest.approx((1000 * 0.125 + 10 * 0.5) / 1e6)
    assert "report no cache counts" in caplog.text


def test_the_report_shows_cache_writes_per_model_call() -> None:
    """A head that changes silently writes on every call: this line shows it."""
    from agentic_librarian.evals import scorers
    from test.unit.test_evals_scorers import record, step

    calls = (
        ModelCall("Librarian", "claude-haiku-5-5", None, 5000, 10, None, 0, cache_write_input_tokens=3000),
        ModelCall("Librarian", "claude-haiku-5-5", None, 6000, 10, None, 3000, cache_write_input_tokens=1000),
    )
    out = scorers.cost_and_speed(record(step(1, model_calls=calls)), load_prices(DEFAULT_PRICES))

    assert out["cache_write_tokens_per_model_call"] == pytest.approx(2000)


# --- 6. The smoke turn's preflight: the key, by the name the route reads -----------------------------------------


def test_the_eval_and_the_route_read_the_key_from_the_same_setting() -> None:
    assert cfg.CLAUDE_KEY_SETTING == claude_chat.KEY_SETTING == "CLAUDE_CHAT_API_KEY"


@pytest.mark.parametrize(
    "environ", [{}, {"CLAUDE_CHAT_API_KEY": "   "}, {"ANTHROPIC_API_KEY": "sk-ant-api03-NOT-HERE"}]
)
def test_a_claude_run_without_the_key_is_refused_naming_the_setting_and_no_value(environ: dict) -> None:
    """The owner may have named it otherwise locally: the message says plainly which name was looked for."""
    with pytest.raises(EvalInputError) as refused:
        cfg.require_claude_key(load_config(CONFIG), environ)

    message = str(refused.value)
    assert "CLAUDE_CHAT_API_KEY" in message and "Nothing was sent" in message
    assert "sk-ant" not in message and "NOT-HERE" not in message


def test_a_claude_run_with_the_key_passes_and_a_gemini_run_is_not_asked_for_it() -> None:
    cfg.require_claude_key(load_config(CONFIG), {"CLAUDE_CHAT_API_KEY": "sk-ant-api03-FAKE"})
    cfg.require_claude_key(load_config(REPO_ROOT / "evals" / "configs" / "series-order.toml"), {})


def test_the_cli_refuses_the_smoke_turn_before_anything_when_the_key_is_missing(monkeypatch, capsys) -> None:
    """`run --config evals/configs/claude.toml --smoke` stops at the preflight: no MLflow, no database, no call."""
    from agentic_librarian.evals import cli

    monkeypatch.delenv("CLAUDE_CHAT_API_KEY", raising=False)
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)  # were it reached, it would refuse on this instead

    code = cli.main(["run", "--config", str(CONFIG), "--smoke"])

    out = capsys.readouterr()
    assert code != 0
    assert "CLAUDE_CHAT_API_KEY" in out.err + out.out and "MLFLOW_TRACKING_URI" not in out.err + out.out


def test_no_test_here_leaves_the_claude_route_switched_on() -> None:
    """The CI failure of #431: a test's apply_config left CHAT_PROVIDER=claude for every later test of the process."""
    import os

    assert os.environ.get("CHAT_PROVIDER", "") != "claude"


# --- 7. Codex on #431's last heads: searches kept when the row failed; the cache-write line weighted by calls -----


def test_a_helper_call_whose_row_failed_is_charged_the_searches_it_logged(prices) -> None:
    """The Explorer's usage row was not written, but the API's search count was logged and captured: three searches
    are $0.03, never $0 (Codex on #431)."""
    from agentic_librarian.evals.helper_calls import _Asked, _model_calls

    asked = _Asked("t", None, "Explorer", "claude-haiku-5-5")
    asked.searches.append(3)
    asked.answer = {"books": []}
    asked.done.set()

    (call,) = _model_calls(asked)
    cost = price_call(call, prices)

    assert call.assumed and call.search_queries == 3
    assert cost.search_usd == pytest.approx(0.03)


def test_a_claude_explorer_call_with_no_known_search_count_is_charged_its_ceiling(prices) -> None:
    """Unknown is not zero: the ceiling the helper sends (`max_uses`, 3) is charged, as the estimate assumes."""
    unknown = ModelCall("Explorer", "claude-haiku-5-5", None, 0, 0, None)

    cost = price_call(unknown, prices)

    assert (cost.searches, cost.search_usd) == (cfg.CLAUDE_SEARCHES_PER_EXPLORER_CALL, pytest.approx(0.03))


def test_a_claude_agent_that_runs_no_search_is_charged_none(prices) -> None:
    """The Librarian, Analyst and Critic run no search on Claude: an unknown count there is no search."""
    cost = price_call(ModelCall("Librarian", "claude-haiku-5-5", None, 1000, 10, None), prices)

    assert (cost.searches, cost.search_usd) == (0, 0.0)
    assert cost.usd == pytest.approx((1000 * 0.10 + 10 * 0.50) / 1e6)


def _one_step_record(writes: list[int]):
    from test.unit.test_evals_scorers import record, step

    calls = tuple(
        ModelCall("Librarian", "claude-haiku-5-5", None, 20_000, 10, None, 0, cache_write_input_tokens=w)
        for w in writes
    )
    return record(step(1, model_calls=calls))


@pytest.mark.parametrize(
    ("cases", "expected"),
    [
        ([[1000], [0] * 9], 100.0),  # Codex's example: one call writing 1,000 and nine writing none
        ([[11_552], [9_739, 0, 0, 0, 0, 0], [152]], 21_443 / 8),  # the paid smoke run's shape: 2,680.4, not 4,442
    ],
    ids=["codex example", "smoke run shape"],
)
def test_the_report_weights_cache_writes_by_model_calls_not_by_steps(prices, cases, expected) -> None:
    """The report's whole-run figure (and so compare's, which reads it) is total writes over total model calls."""
    from agentic_librarian.evals import report

    measures = report._measures([_one_step_record(writes) for writes in cases], prices)

    assert measures["cache_write_tokens_per_model_call"] == pytest.approx(expected)
    # The other per-step measures are still weighted by message steps.
    assert measures["model_calls_per_step"] == pytest.approx(sum(len(w) for w in cases) / len(cases))


# --- 8. Codex on #431 (ce2b7dd1): settings inherited from the environment; the Explorer's thinking in the estimate --


def _config_without(*names: str):
    raw = load_config(CONFIG).model_dump()
    for name in names:
        raw["settings"].pop(name, None)
    return cfg.EvalConfig.model_validate(raw)


def test_an_ambient_claude_setting_the_configuration_omits_is_refused_by_name() -> None:
    """Estimated as the default, run as the ambient value: refused before anything is sent."""
    config = _config_without("CLAUDE_EXPLORER_MODEL")

    with pytest.raises(EvalInputError) as refused:
        cfg.refuse_stray_switches(config, {"CLAUDE_EXPLORER_MODEL": "claude-opus-5"})

    message = str(refused.value)
    assert "CLAUDE_EXPLORER_MODEL" in message and "claude-opus-5" not in message  # the name, never the value
    assert "Unset it" in message and "[settings]" in message  # what to do


@pytest.mark.parametrize(
    "name", ["CLAUDE_DEFAULT_MODEL", "CLAUDE_THINKING", "CLAUDE_PROMPT_CACHE", "CLAUDE_MAX_OUTPUT_TOKENS"]
)
def test_each_claude_behaviour_setting_is_refused_when_only_ambient(name: str) -> None:
    with pytest.raises(EvalInputError, match=name):
        cfg.refuse_stray_switches(_config_without(name), {name: "x"})


def test_an_ambient_provider_switch_cannot_redirect_a_gemini_configuration() -> None:
    gemini = load_config(REPO_ROOT / "evals" / "configs" / "series-order.toml")

    with pytest.raises(EvalInputError, match="CHAT_PROVIDER"):
        cfg.refuse_stray_switches(gemini, {"CHAT_PROVIDER": "claude"})


def test_the_shipped_claude_configuration_passes_clean_and_with_the_environment_set_as_it_sets_it() -> None:
    config = load_config(CONFIG)

    cfg.refuse_stray_switches(config, {})
    cfg.refuse_stray_switches(config, dict(config.settings))


@pytest.mark.parametrize("shipped", ["claude.toml", "series-order.toml", "baseline.toml"])
def test_the_key_is_never_a_stray_setting(shipped: str) -> None:
    """The local settings hold CLAUDE_CHAT_API_KEY: a Claude run needs it, and a Gemini run reads nothing of it."""
    config = load_config(REPO_ROOT / "evals" / "configs" / shipped)

    cfg.refuse_stray_switches(config, {"CLAUDE_CHAT_API_KEY": "sk-ant-api03-FAKE"})


def test_a_gemini_configuration_ignores_ambient_claude_behaviour_settings_nothing_reads() -> None:
    gemini = load_config(REPO_ROOT / "evals" / "configs" / "series-order.toml")

    cfg.refuse_stray_switches(gemini, {"CLAUDE_THINKING": "on", "CLAUDE_EXPLORER_MODEL": "claude-opus-5"})


def test_the_explorers_estimate_keeps_the_thinking_allowance_and_the_librarians_does_not(prices) -> None:
    """The Explorer's helper always asks for adaptive thinking (claude_helper sends it whatever CLAUDE_THINKING says),
    so only the ADK roles whose thinking is disabled are estimated without the allowance."""
    from agentic_librarian.evals.cases import Expect, Step

    config = load_config(CONFIG)  # Haiku 5.5 everywhere, thinking off
    p = prices.price_of("claude-haiku-5-5")
    recommend = Step(say="x", expect=Expect(move="recommend"))
    no_explorer = Step(say="x", expect=Expect(move="recommend", tools_none=["Explorer"]))

    with_explorer = cfg.step_estimate_usd(recommend, config, prices)
    without = cfg.step_estimate_usd(no_explorer, config, prices)

    explorer_in, explorer_out = cfg.HELPER_TOKENS[cfg.EXPLORER_AGENT_NAME]
    rate_in = max(p.input_per_million_usd, p.cache_write_per_million_usd)
    explorer_usd = (
        explorer_in * rate_in + explorer_out * cfg.CLAUDE_THINKING_OUTPUT_FACTOR * p.output_per_million_usd
    ) / 1e6 + cfg.CLAUDE_SEARCHES_PER_EXPLORER_CALL * 10.0 / 1000
    assert with_explorer - without == pytest.approx(explorer_usd)
    # The Librarian's share: no allowance (its thinking is disabled).
    share, (tin, tout) = cfg.RECOMMEND_LIBRARIAN_SHARE, cfg.RECOMMEND_TURN_TOKENS
    rest = max(1 - share, 0)
    assert without == pytest.approx((tin * rate_in + tout * p.output_per_million_usd) / 1e6 * (share + rest))


# --- The new cycle on the Claude route (GH #190) -------------------------------------------------------------------

NEW_CYCLE = REPO_ROOT / "evals" / "configs" / "claude-ideas-critic.toml"
GEMINI_NEW_CYCLE = REPO_ROOT / "evals" / "configs" / "ideas-critic.toml"


def _recommend_step():
    from agentic_librarian.evals.cases import Case

    return Case.model_validate(
        {"id": "c", "reader": "cosy", "steps": [{"say": "What next?", "expect": {"move": "recommend"}}]}
    ).steps[0]


def test_the_claude_side_of_the_new_cycle_has_the_gemini_sides_switches_and_only_claudes_models() -> None:
    claude, gemini = load_config(NEW_CYCLE), load_config(GEMINI_NEW_CYCLE)
    switches = set(cfg.CHAT_SWITCHES) | {"ADK_MAX_LLM_CALLS", "WEB_FALLBACK_MODE"}

    assert {k: v for k, v in claude.settings.items() if k in switches} == {
        k: v for k, v in gemini.settings.items() if k in switches
    }
    assert cfg.claude_route(claude) and claude.workers == gemini.workers == 1
    assert set(cfg.claude_models(claude).values()) == {"claude-haiku-5-5"}
    assert not {cfg.IDEAS_MODEL_SETTING, cfg.CRITIC_MODEL_SETTING} & set(claude.settings)


def test_a_recommend_step_of_the_new_cycle_on_claude_is_priced_helper_by_helper(prices) -> None:
    """Haiku 5.5: input at the 5-minute write rate ($0.125/M, caching on), output $0.50/M, $10 a thousand searches.
    With CLAUDE_THINKING off (the shipped configuration) the Librarian, the ideas Analyst and the Critic are told not
    to think (x1); the web requests carry the search tool and think (x4, PR #431's assumption). On, every call may."""
    base = load_config(NEW_CYCLE)
    thinking = base.model_copy(update={"settings": {**base.settings, "CLAUDE_THINKING": "on"}})

    def expected(factor: float, web_factor: float) -> float:
        librarian = 41 / 57 * (57_000 * 0.125 + 1_400 * factor * 0.50) / 1e6
        ideas_analyst = (9_000 * 0.125 + 700 * factor * 0.50) / 1e6
        one_web_request = (3_000 * 0.125 + 700 * web_factor * 0.50) / 1e6 + 2 * 10.0 / 1000
        the_critic = (3_400 * 0.125 + 670 * factor * 0.50) / 1e6
        return librarian + ideas_analyst + 3 * one_web_request + the_critic

    assert cfg.step_estimate_usd(_recommend_step(), base, prices) == pytest.approx(expected(1.0, 4.0))
    assert cfg.step_estimate_usd(_recommend_step(), thinking, prices) == pytest.approx(expected(4.0, 4.0))


def test_the_estimate_prices_three_ideas_at_the_two_searches_the_web_request_allows(prices, monkeypatch) -> None:
    from agentic_librarian.core import claude_models
    from agentic_librarian.ideas import web

    config, step = load_config(NEW_CYCLE), _recommend_step()
    at_two = cfg.step_estimate_usd(step, config, prices)
    monkeypatch.setattr(cfg, "CLAUDE_SEARCHES_PER_WEB_REQUEST", 3)

    assert cfg.step_estimate_usd(step, config, prices) - at_two == pytest.approx(3 * 1 * 10.0 / 1000)
    assert cfg.CLAUDE_SEARCHES_PER_EXPLORER_CALL == claude_chat.EXPLORER_SEARCHES
    assert claude_models.IDEAS_WEB_SEARCHES == web.CLAUDE_SEARCHES == 2


def test_the_cycles_critic_and_the_finding_scouts_add_their_calls_on_claude_as_on_gemini(prices) -> None:
    base = load_config(NEW_CYCLE)
    step = _recommend_step()
    no_critic = base.model_copy(update={"settings": {**base.settings, "CHAT_CYCLE_CRITIC": "off"}})
    scouts = base.model_copy(update={"settings": {**base.settings, "CHAT_FINDING_SCOUTS": "on"}})

    full = cfg.step_estimate_usd(step, base, prices)
    assert full - cfg.step_estimate_usd(step, no_critic, prices) == pytest.approx((3_400 * 0.125 + 670 * 0.50) / 1e6)
    assert cfg.step_estimate_usd(step, scouts, prices) - full == pytest.approx((250 * 0.125 + 60 * 0.50) / 1e6)


def test_the_smoke_run_of_the_claude_side_of_the_new_cycle_fits_its_cap(prices, tmp_path: Path) -> None:
    from datetime import date

    from agentic_librarian.evals.cli import _load_cases
    from agentic_librarian.evals.constants import DEFAULT_CASES, DEFAULT_PERSONAS

    config = load_config(NEW_CYCLE).model_copy(update={"repeats": 1})
    smoke = [c for c in _load_cases(DEFAULT_PERSONAS, DEFAULT_CASES) if "smoke" in c.tags]
    estimate = estimate_usd(smoke, config, prices)

    assert sorted(c.id for c in smoke) == [
        "smoke-chat-presents-nothing",
        "smoke-constraint-no-gore",
        "smoke-plain-request",
    ]
    assert estimate == pytest.approx(0.148, abs=0.001)
    thinking = config.model_copy(update={"settings": {**config.settings, "CLAUDE_THINKING": "on"}})
    assert estimate_usd(smoke, thinking, prices) == pytest.approx(0.155, abs=0.001)
    # A turn may search twice: the cap holds that too.
    assert 2 * estimate < config.max_usd
    cfg.check_budget(estimate, config, cfg.SpendLedger(tmp_path / "ledger.json"), date(2026, 12, 30))


@pytest.mark.parametrize(
    ("ambient", "named"),
    [
        ({"ANALYST_IDEAS_MODEL": "gemini-3.5-flash-lite"}, "ANALYST_IDEAS_MODEL"),
        ({"CRITIC_IDEAS_MODEL": "gemini-3.5-flash-lite"}, "CRITIC_IDEAS_MODEL"),
        ({"EXPLORER_IDEAS_MODEL": "gemini-3.5-flash-lite"}, "EXPLORER_IDEAS_MODEL"),
        ({"CRITIC_IDEAS_THINKING": "gemini-3.5-flash-lite"}, "CRITIC_IDEAS_THINKING"),
        ({"EXPLORER_IDEAS_THINKING": "gemini-3.5-flash-lite"}, "EXPLORER_IDEAS_THINKING"),
        (
            {"ANALYST_IDEAS_MODEL": "gemini-3.5-flash-lite", "CRITIC_IDEAS_MODEL": "gemini-3.5-flash-lite"},
            "ANALYST_IDEAS_MODEL, CRITIC_IDEAS_MODEL",
        ),
    ],
)
def test_the_ideas_models_in_the_environment_are_refused_on_claude_with_the_one_cure_there_is(
    ambient: dict, named: str
) -> None:
    """A Claude configuration may not set these, so the refusal does not offer [settings] (review of PR #443)."""
    config = load_config(NEW_CYCLE)

    with pytest.raises(EvalInputError) as refused:
        cfg.refuse_stray_switches(config, ambient)

    assert str(refused.value) == (
        f"{named} set in the environment: configuration 'claude-ideas-critic' runs on Claude, where these settings are"
        " for Gemini's helpers, which a Claude run does not call, and its [settings] may not hold them. Unset them"
        " (and remove them from .env)"
    )
    assert "gemini-3.5-flash-lite" not in str(refused.value)


# --- 8. The second smoke turn (not run) ------------------------------------------------------------------------------

SMOKE2 = {"claude-smoke2.toml": "claude-haiku-5-5", "claude-smoke2-sonnet.toml": "claude-sonnet-5-5"}


def _smoke2_cases():
    from agentic_librarian.evals.cli import _load_cases, select_cases
    from agentic_librarian.evals.constants import DEFAULT_CASES, DEFAULT_PERSONAS

    return select_cases(_load_cases(DEFAULT_PERSONAS, DEFAULT_CASES), "claude_smoke", DEFAULT_PERSONAS)


def test_the_second_smoke_cases_exercise_each_gap_of_the_first_by_design() -> None:
    """The Explorer's search, the Critic, and a history that starts with a reply (GH #190, the first smoke turn's
    analysis); made-up readers only, and no case of the first smoke turn's set or of the main comparison's."""
    from agentic_librarian.evals.constants import REAL_READERS

    cases = {case.id: case for case in _smoke2_cases()}

    assert set(cases) == {"claude-smoke-explorer-searches", "claude-smoke-critic-ranks", "claude-smoke-three-turns"}
    assert cases["claude-smoke-explorer-searches"].steps[0].expect.tools_any == ["Explorer"]
    assert cases["claude-smoke-critic-ranks"].steps[0].expect.tools_any == ["Critic"]
    turns = cases["claude-smoke-three-turns"].steps
    assert [step.expect.move for step in turns] == ["recommend", "recommend", "answer"]
    for case in cases.values():
        assert case.reader not in REAL_READERS
        assert not {"smoke", "ideas"} & set(case.tags)


@pytest.mark.parametrize(("name", "model"), SMOKE2.items())
def test_each_second_smoke_configuration_runs_one_model_everywhere_with_a_history_window_of_three(
    name: str, model: str
) -> None:
    """Three earlier messages: the third turn's history is (reply, message, reply), so it starts with a reply."""
    config = load_config(REPO_ROOT / "evals" / "configs" / name)

    assert cfg.claude_models(config) == dict.fromkeys(cfg.CLAUDE_ROLES, model)
    assert config.settings["CHAT_HISTORY_SEED_LIMIT"] == "3" and config.repeats == 1
    assert claude_chat.accepts_disabled_thinking(model) is (model == "claude-haiku-5-5")
    cfg.refuse_stray_switches(config, {})


@pytest.mark.parametrize(
    ("name", "estimate", "cap"), [("claude-smoke2.toml", 0.16, 0.5), ("claude-smoke2-sonnet.toml", 1.09, 2.0)]
)
def test_the_second_smoke_estimates_and_caps_are_the_figures_the_owner_is_shown(
    prices, name: str, estimate: float, cap: float
) -> None:
    """Five message steps once. The first smoke turn measured $0.0043 against an estimate of $0.08: the estimate leans
    high, and each cap leaves room for a turn that loops."""
    config = load_config(REPO_ROOT / "evals" / "configs" / name)

    figure = estimate_usd(_smoke2_cases(), config, prices)

    assert figure == pytest.approx(estimate, abs=0.005)
    assert config.max_usd == cap and figure < cap
