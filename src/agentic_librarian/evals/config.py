"""Eval run configuration, model prices, the cost estimate and the spend guard.

A configuration names a model per chat agent and how many times to run each case. Prices
come from ``evals/prices.toml``, where every number carries its source and the date it was
read. Before a run the estimate is checked against the run's cap, the standing budget for
one comparison and the month's running total in a local ledger; after a run the cost
measured from the records' model calls is added to the ledger.

Like ``records.py`` this module imports neither ADK nor the agents package, so it can be
loaded before ``tracing.configure_tracing`` runs.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import tomllib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from agentic_librarian.core import claude_models as claude_model_rule
from agentic_librarian.core import ideas_models
from agentic_librarian.core.search_log import is_rerouted
from agentic_librarian.evals import money
from agentic_librarian.evals.cases import Case, Step
from agentic_librarian.evals.constants import AMBIENT_SETTINGS
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.records import NOT_RUN, TRACE_UNREADABLE, CaseRecord, ModelCall, error_kind_of

AgentName = Literal["librarian", "analyst", "critic", "explorer"]
AGENTS: tuple[AgentName, ...] = ("librarian", "analyst", "critic", "explorer")

# The setting each agent's model is read from when the mesh is built (agents/services.py:
# model_for; the Explorer uses the grounding model, core/tiers.grounding_model_name).
MODEL_SETTINGS: dict[AgentName, str] = {
    "librarian": "LIBRARIAN_MODEL",
    "analyst": "ANALYST_MODEL",
    "critic": "CRITIC_MODEL",
    "explorer": "GROUNDING_MODEL",
}
# Settings a configuration may not set: the database is the runner's to choose, and a model
# belongs in `models`, where the estimate and the run parameters see it.
_RESERVED_SETTINGS = frozenset({"DATABASE_URL", *MODEL_SETTINGS.values()})
# Every other setting a configuration may carry. A name outside this set is refused: a typo
# (CHAT_INTERACTION_API) would otherwise run a comparison's candidate arm as a second baseline.
KNOWN_SETTINGS: frozenset[str] = frozenset(AMBIENT_SETTINGS)
# The chat switches a comparison is about: a run refuses one set only in the environment.
# The last four are agents/switches.READER_PROFILE_SETTING (GH #258), GENRE_SEARCH_SETTING
# (GH #334), SERIES_ORDER_SETTING (GH #300) and IDEAS_SETTING (GH #347); tests tie the names, since
# this module may not import the agents package.
READER_PROFILE_SWITCH = "CHAT_READER_PROFILE"
GENRE_SEARCH_SWITCH = "CHAT_GENRE_SEARCH"
SERIES_ORDER_SWITCH = "CHAT_SERIES_ORDER"
IDEAS_SWITCH = "CHAT_IDEAS"
# The Critic as a fixed step of the search (agents/switches.CYCLE_CRITIC_SETTING, GH #360, ADR-130) and the finding
# scouts (FINDING_SCOUTS_SETTING, ADR-131). Each counts only with CHAT_IDEAS on (ADR-133).
CYCLE_CRITIC_SWITCH = "CHAT_CYCLE_CRITIC"
FINDING_SCOUTS_SWITCH = "CHAT_FINDING_SCOUTS"
CHAT_SWITCHES: tuple[str, ...] = (
    "CHAT_CRITIC_VERDICT",
    "CHAT_EXPLORER_LIST",
    "CHAT_INTERACTIONS_API",
    READER_PROFILE_SWITCH,
    GENRE_SEARCH_SWITCH,
    SERIES_ORDER_SWITCH,
    IDEAS_SWITCH,
    CYCLE_CRITIC_SWITCH,
    FINDING_SCOUTS_SWITCH,
)
# The model that thinks up the ideas (core/ideas_models, as ideas/analyst reads it). ``models.analyst`` names the
# Analyst of today's chat, which nobody calls with CHAT_IDEAS on.
IDEAS_MODEL_SETTING = ideas_models.ANALYST_SETTING
# The Critic's model (core/ideas_models, as ideas/critic reads it), refused when set around a run like the switches.
CRITIC_MODEL_SETTING = ideas_models.CRITIC_SETTING
# The web request for each idea's own model (GH #193). Unlike the two above it may be left out with CHAT_IDEAS on: the
# request then asks models.explorer, as it always has.
WEB_MODEL_SETTING = ideas_models.WEB_SETTING
# The thinking levels of the Critic's step and of the web request (GH #193, ADR-153), each allowed only where its place
# runs, as its model setting is, and only one of ideas_models.THINKING_LEVELS. Neither need be named: unset, no level is
# sent and the model thinks at its own default.
CRITIC_THINKING_SETTING = ideas_models.CRITIC_THINKING_SETTING
WEB_THINKING_SETTING = ideas_models.WEB_THINKING_SETTING
# Gemini's helper settings: a Claude configuration refuses them, since on Claude the helpers take the roles' models and
# the route's own thinking.
GEMINI_HELPER_SETTINGS: tuple[str, ...] = (
    IDEAS_MODEL_SETTING,
    CRITIC_MODEL_SETTING,
    WEB_MODEL_SETTING,
    CRITIC_THINKING_SETTING,
    WEB_THINKING_SETTING,
)
# What the finding scouts need from the environment, as production has it (ADR-131): Hardcover's key, or every Hardcover
# scout is `not_asked`; Open Library's contact, or its queries take a second each of the imports' pace. Checked for
# presence only. Never a known setting: `env.<NAME>` records a setting's value.
SCOUT_ACCESS: tuple[str, ...] = ("HARDCOVER_API_KEY", "OPEN_LIBRARY_CONTACT")

# Per-turn token defaults (input, output) from the tracing spike (design spec, "Spike
# results"): one recommendation turn was about 57k input tokens over 12 model calls.
RECOMMEND_TURN_TOKENS = (57_000, 1_400)
OTHER_TURN_TOKENS = (9_000, 300)
# About 41k of the 57k were the Librarian's own calls. The spike did not split the rest by
# agent, so the estimate prices it at the dearest configured model.
RECOMMEND_LIBRARIAN_SHARE = 41 / 57
# Gemini bills each search a grounded request runs; one request runs about two.
SEARCHES_PER_GROUNDED_REQUEST = 2
EXPLORER_AGENT_NAME = "Explorer"
ANALYST_AGENT_NAME = "Analyst"
CRITIC_AGENT_NAME = "Critic"
# With CHAT_IDEAS on, one search for books makes these calls behind the tool (ADR-124): the Analyst's, and
# one web request for each idea. (input, output) tokens a call: the Analyst's instruction and trope names
# are about 8,000 of its 8,500 tokens and it answered for $0.003 in the trial of 2026-12-28; a web
# request's are not measured, and are taken generously. What is charged is what the usage rows say.
# With CHAT_CYCLE_CRITIC on, one call of the Critic a search: ADR-130's calculation for a usual set of ten books (its
# trials of 2026-12-29 answered for 0.18 cents a call, below this). With CHAT_FINDING_SCOUTS on, the Analyst's
# instruction with search words is about 935 characters longer and its answer a few words an idea (ANALYST_WORDS_TOKENS).
WEB_REQUESTS_PER_SEARCH = 3
HELPER_TOKENS: dict[str, tuple[int, int]] = {
    ANALYST_AGENT_NAME: (9_000, 700),
    EXPLORER_AGENT_NAME: (3_000, 700),
    CRITIC_AGENT_NAME: (3_400, 670),
}
ANALYST_WORDS_TOKENS = (250, 60)

COMPARISON_CAP_USD = 15.0
MONTH_CAP_USD = 60.0
DEFAULT_LEDGER = Path.home() / ".shelfwright-eval" / "spend.json"
LEDGER_LOCK_TIMEOUT_SECONDS = 10.0
LEDGER_LOCK_POLL_SECONDS = 0.05


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def switched_on(settings: Mapping[str, str], switch: str) -> bool:
    """Whether the agents would read ``switch`` as on (``agents/switches.switched_on``'s rule)."""
    return settings.get(switch, "").strip().lower() == "on"


class EvalConfig(_Strict):
    """One configuration to run the suite with.

    Attributes:
        name: Names the configuration in run parameters.
        backend: The agent backend; only the ADK mesh today.
        models: The model id for each of the four chat agents.
        repeats: Runs of every case.
        workers: Cases run at once (MLflow's evaluation thread pool).
        max_usd: This run's cap on the estimated cost.
        turn_timeout_seconds: How long one chat turn may run before it is recorded as timed
            out (see ``runner.run_case`` for what a timeout can and cannot stop).
        settings: Further environment settings for the run.
    """

    name: str = Field(min_length=1)
    backend: Literal["adk"] = "adk"
    models: dict[AgentName, str]
    repeats: int = Field(default=3, ge=1)
    workers: int = Field(default=2, ge=1)
    max_usd: float = Field(gt=0)
    turn_timeout_seconds: float = Field(default=300.0, gt=0)
    settings: dict[str, str] = {}

    @classmethod
    def model_validate(cls, obj: object, **kwargs: object) -> EvalConfig:  # type: ignore[override]
        """Validate, raising the plain ``EvalInputError`` for a refusal written for the operator.

        Pydantic wraps an error raised inside a validator in a ``ValidationError``, whose
        printed form (``cli_db.describe_error``) hides the message, since in general it quotes
        input. Our own refusals carry no input values, so when every problem is one of them it
        is raised as itself. Any other problem stays a ``ValidationError``.
        """
        try:
            return super().model_validate(obj, **kwargs)  # type: ignore[arg-type]
        except ValidationError as error:
            causes = [problem.get("ctx", {}).get("error") for problem in error.errors(include_url=False)]
            if causes and all(isinstance(cause, EvalInputError) for cause in causes):
                raise EvalInputError("; ".join(str(cause) for cause in causes)) from error
            raise

    @model_validator(mode="after")
    def _complete(self) -> EvalConfig:
        missing = [agent for agent in AGENTS if agent not in self.models]
        if missing:
            raise EvalInputError(f"models needs a model for every agent; missing: {', '.join(missing)}")
        reserved = sorted(set(self.settings) & _RESERVED_SETTINGS)
        if reserved:
            raise EvalInputError(f"settings may not set {', '.join(reserved)}")
        unknown = sorted(set(self.settings) - KNOWN_SETTINGS)
        if unknown:
            raise EvalInputError(
                f"unknown setting {', '.join(unknown)}; the known settings are {', '.join(sorted(KNOWN_SETTINGS))}"
            )
        if switched_on(self.settings, GENRE_SEARCH_SWITCH) and not switched_on(self.settings, READER_PROFILE_SWITCH):
            # The owner's decision (GH #334, 2026-12-26): genre search works only with the profile.
            raise EvalInputError(
                f'{GENRE_SEARCH_SWITCH} needs {READER_PROFILE_SWITCH} = "on" in the same configuration: without it'
                " the agents ignore genre search, and the run would be a baseline under another name"
            )
        ideas = switched_on(self.settings, IDEAS_SWITCH)
        if ideas and switched_on(self.settings, GENRE_SEARCH_SWITCH):
            raise EvalInputError(
                f"{GENRE_SEARCH_SWITCH} has no effect with {IDEAS_SWITCH} on: a run of both would name a change that"
                " the chat did not make"
            )
        claude = claude_route(self)
        if claude:
            named_gemini = [name for name in GEMINI_HELPER_SETTINGS if name in self.settings]
            if named_gemini:
                # On Claude the search's helpers take the roles' models (core.claude_models.model_of): these name the
                # Gemini models of the same helpers, which nobody calls on a Claude run.
                raise EvalInputError(
                    f'{", ".join(named_gemini)} cannot be set with {CLAUDE_PROVIDER_SETTING} = "claude": on Claude the'
                    " ideas Analyst takes models.analyst, the Critic models.critic and the web requests"
                    f" {CLAUDE_EXPLORER_SETTING}, and a helper's thinking is the route's own"
                )
            if switched_on(self.settings, "CHAT_INTERACTIONS_API"):
                raise EvalInputError(
                    f'CHAT_INTERACTIONS_API is Gemini\'s and cannot run with {CLAUDE_PROVIDER_SETTING} = "claude"'
                )
            claude_models(self)
        if ideas and not claude and not self.settings.get(IDEAS_MODEL_SETTING, "").strip():
            raise EvalInputError(
                f"{IDEAS_SWITCH} needs {IDEAS_MODEL_SETTING} in the same configuration: the run has to say which model"
                " thought up the ideas, and models.analyst is not it"
            )
        for setting in (CRITIC_THINKING_SETTING, WEB_THINKING_SETTING):
            if setting in self.settings and self.settings[setting] not in ideas_models.THINKING_LEVELS:
                # The value is not quoted: this module's refusals never carry input.
                raise EvalInputError(
                    f"{setting} must be one of {', '.join(ideas_models.THINKING_LEVELS)}; leave it out for the model's"
                    " own default"
                )
        for setting in (IDEAS_MODEL_SETTING, WEB_MODEL_SETTING, WEB_THINKING_SETTING):
            if setting in self.settings and not ideas:
                raise EvalInputError(
                    f'{setting} needs {IDEAS_SWITCH} = "on" in the same configuration: nobody asks that model without it'
                )
        critic = switched_on(self.settings, CYCLE_CRITIC_SWITCH)
        scouts = switched_on(self.settings, FINDING_SCOUTS_SWITCH)
        for switch in (CYCLE_CRITIC_SWITCH, FINDING_SCOUTS_SWITCH):
            if switched_on(self.settings, switch) and not ideas:
                raise EvalInputError(
                    f"{switch} has no effect without {IDEAS_SWITCH} on: the run would name a change that the chat did"
                    " not make"
                )
        if critic and not claude and not self.settings.get(CRITIC_MODEL_SETTING, "").strip():
            raise EvalInputError(
                f"{CYCLE_CRITIC_SWITCH} needs {CRITIC_MODEL_SETTING} in the same configuration: the run has to say"
                " which model checked the books, and models.critic is not it"
            )
        for setting in (CRITIC_MODEL_SETTING, CRITIC_THINKING_SETTING):
            if setting in self.settings and not critic:
                raise EvalInputError(
                    f'{setting} needs {CYCLE_CRITIC_SWITCH} = "on" in the same configuration: nobody asks that'
                    " model without it"
                )
        if scouts and not critic:
            # ADR-131: the sources' requests carry no refusals; it goes on only with the Critic.
            raise EvalInputError(
                f'{FINDING_SCOUTS_SWITCH} needs {CYCLE_CRITIC_SWITCH} = "on" in the same configuration: production may'
                " not switch the scouts on without the Critic, so a run without it measures nothing it could run"
            )
        return self


def refuse_stray_switches(config: EvalConfig, environ: Mapping[str, str] | None = None) -> None:
    """Refuse a chat switch, the ideas' model, or a Claude route setting, set in the environment that the configuration
    does not set.

    ``apply_config`` only adds settings, and ``librarian-eval`` loads ``.env``: a switch set
    around the run would make it run with that switch while its configuration says nothing of
    it, and both sides of a comparison would record it as ``env.<NAME>``, so the comparison
    would show only the configured difference.

    Args:
        config: The configuration about to run.
        environ: The environment; ``os.environ`` when None. Values are never read.

    Raises:
        EvalInputError: Naming each such switch, never its value.
    """
    environ = os.environ if environ is None else environ
    # The provider switch always (an ambient CHAT_PROVIDER=claude would redirect a Gemini configuration, GH #190);
    # the Claude route's behaviour and model settings on a Claude configuration, which would otherwise be estimated as
    # their defaults and run as the ambient values. Never the key (CLAUDE_CHAT_API_KEY): a Claude run needs it there.
    claude = CLAUDE_BEHAVIOUR_SETTINGS if claude_route(config) else ()
    named = (*CHAT_SWITCHES, *GEMINI_HELPER_SETTINGS, CLAUDE_PROVIDER_SETTING, *claude)
    stray = [name for name in named if name in environ and name not in config.settings]
    gemini_helpers = [name for name in stray if name in GEMINI_HELPER_SETTINGS]
    if claude_route(config) and gemini_helpers:
        # A Claude configuration refuses these on load (its helpers take the roles' models), so the only cure is
        # to unset them.
        raise EvalInputError(
            f"{', '.join(gemini_helpers)} set in the environment: configuration {config.name!r} runs on Claude, where"
            " these settings are for Gemini's helpers, which a Claude run does not call, and its [settings] may not"
            " hold them. Unset them (and remove them from .env)"
        )
    if stray:
        raise EvalInputError(
            f"{', '.join(stray)} {'is' if len(stray) == 1 else 'are'} set in the environment but not in configuration"
            f" {config.name!r}: the run would use it unrecorded by the configuration. Unset it (and remove it from"
            " .env), or set it in the configuration's [settings]"
        )


def require_claude_key(config: EvalConfig, environ: Mapping[str, str] | None = None) -> None:
    """Refuse a Claude run before anything is spent when the route's key is not where the route reads it.

    Without it every case would open, fail on its first turn and be recorded as failed. The message names the one
    setting the route reads and never a value (a key under another name is not looked for).

    Args:
        config: The configuration about to run.
        environ: The environment; ``os.environ`` when None. Only whether the name holds more than spaces is read.

    Raises:
        EvalInputError: When the configuration runs on Claude and the setting is missing or blank.
    """
    if not claude_route(config):
        return
    env = os.environ if environ is None else environ
    if not env.get(CLAUDE_KEY_SETTING, "").strip():
        raise EvalInputError(
            f"the Claude route reads its API key from the setting {CLAUDE_KEY_SETTING}, which is not set (or is blank)"
            " in this process's environment; set the key under exactly that name. Nothing was sent."
        )


def require_scout_access(config: EvalConfig, environ: Mapping[str, str] | None = None) -> None:
    """Refuse a run of the finding scouts without Hardcover's key or Open Library's contact (``SCOUT_ACCESS``).

    Without them the run would measure scouts that production does not have: every Hardcover scout ``not_asked``, and
    Open Library paced at one query a second.

    Args:
        config: The configuration about to run.
        environ: The environment; ``os.environ`` when None. Only whether a name holds more than spaces is read.

    Raises:
        EvalInputError: Naming each one that is missing, never a value.
    """
    if not switched_on(config.settings, FINDING_SCOUTS_SWITCH):
        return
    environ = os.environ if environ is None else environ
    missing = [name for name in SCOUT_ACCESS if not environ.get(name, "").strip()]
    if missing:
        raise EvalInputError(
            f"configuration {config.name!r} switches the finding scouts on, and {' and '.join(missing)}"
            f" {'is' if len(missing) == 1 else 'are'} not set: set {'it' if len(missing) == 1 else 'them'} as"
            " production does (in .env or the shell), or the run measures scouts that cannot ask"
        )


def crlf_to_lf(data: bytes) -> bytes:
    """``data`` with every CRLF read as LF.

    A file's digest must not depend on the checkout: ``core.autocrlf`` or an editor can give a
    Windows working copy CRLF where the repository holds LF. LF bytes come back unchanged, so a
    digest taken of an LF file before this normalisation existed is still the same digest.
    """
    return data.replace(b"\r\n", b"\n")


def text_sha256(path: Path) -> str:
    """The sha256 of a text file's bytes, CRLF read as LF (``crlf_to_lf``)."""
    return hashlib.sha256(crlf_to_lf(Path(path).read_bytes())).hexdigest()


def load_config(path: Path) -> EvalConfig:
    """Read a configuration file (TOML).

    Args:
        path: The file, e.g. ``evals/configs/baseline.toml``.

    Returns:
        The validated configuration.
    """
    with Path(path).open("rb") as handle:
        return EvalConfig.model_validate(tomllib.load(handle))


def apply_config(config: EvalConfig) -> None:
    """Put a configuration's models and settings in the environment.

    The mesh reads them when it is built, so this must run before the first mesh is built.
    The caller restores the previous values when the run ends.

    Args:
        config: The configuration.
    """
    for agent, setting in MODEL_SETTINGS.items():
        os.environ[setting] = config.models[agent]
    os.environ.update(config.settings)


# --- the Claude route (GH #190) -----------------------------------------------------------------
# Named here, not imported: this module may not import the agents package. Tests tie each to agents/claude_chat.py.
CLAUDE_PROVIDER_SETTING = "CHAT_PROVIDER"
CLAUDE_EXPLORER_SETTING = claude_model_rule.EXPLORER_MODEL_SETTING
CLAUDE_DEFAULT_SETTING = claude_model_rule.DEFAULT_MODEL_SETTING
CLAUDE_THINKING_SETTING = "CLAUDE_THINKING"
# Where the Claude route reads its key (claude_chat.KEY_SETTING); a test ties the two names.
CLAUDE_KEY_SETTING = "CLAUDE_CHAT_API_KEY"
CLAUDE_CACHE_SETTING = "CLAUDE_PROMPT_CACHE"
CLAUDE_DEFAULT_MODEL = claude_model_rule.DEFAULT_MODEL
CLAUDE_ACCEPTED_MODELS = claude_model_rule.ACCEPTED_MODELS
# Settings of the Claude route's behaviour and models that only the configuration may set (``refuse_stray_switches``).
CLAUDE_BEHAVIOUR_SETTINGS: tuple[str, ...] = (
    "CLAUDE_EXPLORER_MODEL",
    "CLAUDE_DEFAULT_MODEL",
    "CLAUDE_THINKING",
    "CLAUDE_PROMPT_CACHE",
    "CLAUDE_MAX_OUTPUT_TOKENS",
)
# The models the route tells not to think unless CLAUDE_THINKING is on (claude_chat.accepts_disabled_thinking), its ADK
# agents and its helper calls alike; a test ties the two.
CLAUDE_STOPPABLE_MODELS = frozenset({"claude-haiku-5-5", "claude-opus-5", "claude-sonnet-5"})
# The most searches one Explorer call may run (claude_chat.EXPLORER_SEARCHES): the estimate prices them all.
CLAUDE_SEARCHES_PER_EXPLORER_CALL = 3
# The most searches one web request of the search for books may run on Claude (ideas/web.CLAUDE_SEARCHES): the same
# constant, so the estimate prices what the request allows.
CLAUDE_SEARCHES_PER_WEB_REQUEST = claude_model_rule.IDEAS_WEB_SEARCHES
# AN ASSUMPTION, NOT A MEASUREMENT: a model that may think writes this many times the output the spike measured on
# Gemini (thinking bills as output). The paid smoke turn measures it; until then the estimate leans high.
CLAUDE_THINKING_OUTPUT_FACTOR = 4.0
CLAUDE_ROLES: tuple[str, ...] = ("librarian", "analyst", "critic", "explorer")


def claude_route(config: EvalConfig) -> bool:
    """Whether the configuration runs every agent on Claude (``CHAT_PROVIDER = "claude"``)."""
    return config.settings.get(CLAUDE_PROVIDER_SETTING, "").strip().lower() == "claude"


def run_environment(config: EvalConfig) -> dict[str, str]:
    """The environment the run's turns will read: this process's, with what ``apply_config`` writes over it."""
    return {**os.environ, **{MODEL_SETTINGS[agent]: config.models[agent] for agent in AGENTS}, **config.settings}


def claude_models(config: EvalConfig) -> dict[str, str]:
    """The Claude model each role of the run will call: ``core.claude_models.resolve``, the route's own rule, over the
    environment the run will have (``run_environment``), so the estimate prices exactly what the run calls.

    ``models.explorer`` is not the Claude Explorer's: it stays the grounded scouts' Gemini model (``GROUNDING_MODEL``).

    Raises:
        EvalInputError: Naming each role whose model the route does not run.
    """
    try:
        return claude_model_rule.resolve(run_environment(config))
    except ValueError as error:
        raise EvalInputError(str(error)) from None


def gemini_helper_models(config: EvalConfig) -> dict[str, str]:
    """The Gemini model each helper behind ``find_books`` will call (``analyst``, ``critic``, ``web``): the helpers' own
    rule (``core.ideas_models.gemini_model_of``) over the environment the run will have (``run_environment``), so the
    estimate prices exactly what the run calls. The web request's is ``models.explorer``, which the run sets as
    ``GROUNDING_MODEL``."""
    environment = run_environment(config)
    return {helper: ideas_models.gemini_model_of(helper, environment) for helper in ideas_models.HELPERS}


# --- prices -----------------------------------------------------------------------------------


class MissingPriceError(LookupError):
    """A model has no price in the prices file."""


class ModelPrice(_Strict):
    """A model's price per million tokens, with where and when it was read.

    ``cached_input_per_million_usd`` prices input tokens served from the provider's cache;
    when the file gives none, cached tokens are priced at the full input rate.
    """

    input_per_million_usd: float = Field(gt=0)
    output_per_million_usd: float = Field(gt=0)
    cached_input_per_million_usd: float | None = Field(default=None, gt=0)
    source: str = Field(min_length=1)
    read_on: date
    # Claude (GH #190). The 5-minute cache write; the route never asks for the 1-hour one.
    cache_write_per_million_usd: float | None = Field(default=None, gt=0)
    # The model's own price per search, counted exactly by the API; without it, the file's Google Search price and
    # its floor of searches per Explorer call (``billed_searches``) apply.
    search_per_1000_usd: float | None = Field(default=None, gt=0)
    search_source: str | None = None
    search_read_on: date | None = None
    # A call above this many input tokens has no price read from a source: refused, never guessed.
    max_priced_input_tokens: int | None = Field(default=None, gt=0)
    # A higher rate for a call above ``long_over_input_tokens`` (Haiku 5.5 above 100,000).
    long_over_input_tokens: int | None = Field(default=None, gt=0)
    long_input_per_million_usd: float | None = Field(default=None, gt=0)
    long_output_per_million_usd: float | None = Field(default=None, gt=0)
    long_cached_input_per_million_usd: float | None = Field(default=None, gt=0)
    long_cache_write_per_million_usd: float | None = Field(default=None, gt=0)

    @property
    def cached_rate(self) -> float:
        """Dollars per million cached input tokens: the cached rate, else the full input rate."""
        return (
            self.input_per_million_usd
            if self.cached_input_per_million_usd is None
            else self.cached_input_per_million_usd
        )


class Prices(_Strict):
    """Every model's price, and the price of Google Search grounding."""

    models: dict[str, ModelPrice]
    search_per_1000_usd: float = Field(gt=0)
    search_source: str = Field(min_length=1)
    search_read_on: date

    def price_of(self, model: str) -> ModelPrice:
        """The price of one model.

        Raises:
            MissingPriceError: If the model is not in the file (never priced at zero).
        """
        try:
            return self.models[model]
        except KeyError:
            raise MissingPriceError(f"no price for model {model!r} in the prices file") from None


def load_prices(path: Path) -> Prices:
    """Read the prices file (TOML).

    Args:
        path: The file, e.g. ``evals/prices.toml``.

    Returns:
        The validated prices.
    """
    with Path(path).open("rb") as handle:
        return Prices.model_validate(tomllib.load(handle))


class ImpossibleUsageError(ValueError):
    """A call's counts cannot be priced: cache reads and writes above its input, or a count below zero."""


def _tokens_usd(
    input_tokens: float,
    output_tokens: float,
    price: ModelPrice,
    cached_input_tokens: float = 0,
    cache_write_input_tokens: float = 0,
    *,
    model: str = "?",
) -> float:
    """Dollars for a call's tokens.

    ``input_tokens`` is every input token; ``cached_input_tokens`` (read from the cache) and
    ``cache_write_input_tokens`` (written to it) are parts of it. So: (input - reads - writes) at the input rate,
    reads at the cached rate, writes at the 5-minute write rate, output (thinking included) at the output rate. A call
    above ``long_over_input_tokens`` takes the long rates.

    Raises:
        ImpossibleUsageError: When reads and writes exceed the input, or a count is below zero.
        MissingPriceError: For writes on a model with no write price, or a call above ``max_priced_input_tokens``.
    """
    if min(input_tokens, output_tokens, cached_input_tokens, cache_write_input_tokens) < 0:
        raise ImpossibleUsageError(f"a call of {model} has a count below zero")
    if cached_input_tokens + cache_write_input_tokens > input_tokens:
        raise ImpossibleUsageError(
            f"a call of {model} read {cached_input_tokens:g} and wrote {cache_write_input_tokens:g} cached tokens of"
            f" {input_tokens:g} input"
        )
    if price.max_priced_input_tokens is not None and input_tokens > price.max_priced_input_tokens:
        raise MissingPriceError(
            f"no price for a call of {input_tokens:g} input tokens on {model}: the file prices up to"
            f" {price.max_priced_input_tokens}"
        )
    long = price.long_over_input_tokens is not None and input_tokens > price.long_over_input_tokens
    input_rate = price.long_input_per_million_usd if long else price.input_per_million_usd
    output_rate = price.long_output_per_million_usd if long else price.output_per_million_usd
    cached_rate = price.long_cached_input_per_million_usd if long else price.cached_rate
    write_rate = price.long_cache_write_per_million_usd if long else price.cache_write_per_million_usd
    if cache_write_input_tokens and write_rate is None:
        raise MissingPriceError(f"no cache-write price for {model} in the prices file")
    uncached = input_tokens - cached_input_tokens - cache_write_input_tokens
    return (
        uncached * input_rate
        + cached_input_tokens * cached_rate
        + cache_write_input_tokens * (write_rate or 0.0)
        + output_tokens * output_rate
    ) / 1e6


def step_estimate_usd(step: Step, config: EvalConfig, prices: Prices) -> float:
    """The estimated cost of one step of one run (see ``estimate_usd`` for the assumptions).

    Args:
        step: The step.
        config: The configuration (models).
        prices: The prices.

    Returns:
        Dollars; 0 for a press step.

    Raises:
        MissingPriceError: If a configured model has no price.
    """
    if claude_route(config):
        return _claude_step_estimate_usd(step, config, prices)
    configured = [prices.price_of(config.models[agent]) for agent in AGENTS]
    ideas = switched_on(config.settings, IDEAS_SWITCH)
    critic = ideas and switched_on(config.settings, CYCLE_CRITIC_SWITCH)
    helpers = gemini_helper_models(config)
    # Every helper the run will ask is priced before the step's kind is looked at, so an unpriced one refuses any run.
    helper_price = {
        name: prices.price_of(helpers[name])
        for name, asked in (("analyst", ideas), ("web", ideas), ("critic", critic))
        if asked
    }
    if step.expect is None:
        return 0.0
    librarian = prices.price_of(config.models["librarian"])
    # The chat agents' dearest only: the helpers are asked only inside find_books, which this estimate places on a
    # recommending step, each at its own model.
    dearest_in = max(p.input_per_million_usd for p in configured)
    dearest_out = max(p.output_per_million_usd for p in configured)

    def at_dearest(input_tokens: float, output_tokens: float) -> float:
        return (input_tokens * dearest_in + output_tokens * dearest_out) / 1e6

    if step.expect.move != "recommend":
        return at_dearest(*OTHER_TURN_TOKENS)
    rest = 1 - RECOMMEND_LIBRARIAN_SHARE
    usd = _tokens_usd(
        RECOMMEND_LIBRARIAN_SHARE * RECOMMEND_TURN_TOKENS[0],
        RECOMMEND_LIBRARIAN_SHARE * RECOMMEND_TURN_TOKENS[1],
        librarian,
    )
    search_usd = SEARCHES_PER_GROUNDED_REQUEST * prices.search_per_1000_usd / 1000
    if ideas:
        usd += _tokens_usd(*HELPER_TOKENS[ANALYST_AGENT_NAME], helper_price["analyst"])
        usd += WEB_REQUESTS_PER_SEARCH * (
            _tokens_usd(*HELPER_TOKENS[EXPLORER_AGENT_NAME], helper_price["web"]) + search_usd
        )
        if critic:
            usd += _tokens_usd(*HELPER_TOKENS[CRITIC_AGENT_NAME], helper_price["critic"])
        if switched_on(config.settings, FINDING_SCOUTS_SWITCH):
            # Hardcover and Open Library charge nothing
            usd += _tokens_usd(*ANALYST_WORDS_TOKENS, helper_price["analyst"])
        return usd
    usd += at_dearest(rest * RECOMMEND_TURN_TOKENS[0], rest * RECOMMEND_TURN_TOKENS[1])
    if EXPLORER_AGENT_NAME not in step.expect.tools_none:
        usd += search_usd
    return usd


def _claude_step_estimate_usd(step: Step, config: EvalConfig, prices: Prices) -> float:
    """One step on the Claude route, before any call (see ``estimate_usd``): every role's own model, priced high.

    - Every input token at the higher of the input and the 5-minute write rate when caching is on (any token may be
      written), else at the input rate: no cache read discount.
    - Output times ``CLAUDE_THINKING_OUTPUT_FACTOR`` on a call that may think (an assumption): with ``CLAUDE_THINKING``
      on, on a model that cannot be stopped, or on a helper call with web search (the Explorer's, the web requests).
    - A ``recommend`` step: the Librarian's share at its model, the rest at the dearer of the Analyst's and the
      Critic's, and, unless the step lists the Explorer in ``tools_none``, one Explorer call (``HELPER_TOKENS``) at the
      Explorer's model with ``CLAUDE_SEARCHES_PER_EXPLORER_CALL`` searches at its own search price.
    - With ``CHAT_IDEAS`` on, as on Gemini, the calls behind ``find_books`` take the place of the rest and of the
      Explorer: the ideas Analyst at the Analyst's model (with ``ANALYST_WORDS_TOKENS`` more with the finding scouts),
      ``WEB_REQUESTS_PER_SEARCH`` web requests at the Explorer's model with ``CLAUDE_SEARCHES_PER_WEB_REQUEST`` searches
      each, and with ``CHAT_CYCLE_CRITIC`` the Critic at the Critic's model.
    """
    chosen = claude_models(config)
    price = {role: prices.price_of(model) for role, model in chosen.items()}
    thinking = switched_on(config.settings, CLAUDE_THINKING_SETTING)
    caching = config.settings.get(CLAUDE_CACHE_SETTING, "").strip().lower() != "off"

    def usd(role: str, tokens: tuple[float, float], share: float = 1.0, *, tool: bool = False) -> float:
        p = price[role]
        rate_in = (
            max(p.input_per_million_usd, p.cache_write_per_million_usd or 0.0) if caching else p.input_per_million_usd
        )
        # One rule for the route (claude_chat.thinking_plan, helper_thinking, claude_helper.ClaudeHelper._stopped): a
        # call thinks when CLAUDE_THINKING is on, when its model cannot be stopped, or when it carries a tool (the web
        # search of the Explorer and of the web requests); the allowance is only for a call that thinks.
        stopped = not tool and not thinking and chosen[role] in CLAUDE_STOPPABLE_MODELS
        factor = 1.0 if stopped else CLAUDE_THINKING_OUTPUT_FACTOR
        return share * (tokens[0] * rate_in + tokens[1] * factor * p.output_per_million_usd) / 1e6

    if step.expect is None:
        return 0.0
    if step.expect.move != "recommend":
        return max(usd(role, OTHER_TURN_TOKENS) for role in ("librarian", "analyst", "critic"))
    total = usd("librarian", RECOMMEND_TURN_TOKENS, RECOMMEND_LIBRARIAN_SHARE)
    if switched_on(config.settings, IDEAS_SWITCH):
        return total + _claude_search_usd(config, prices, chosen, usd)
    total += max(usd(role, RECOMMEND_TURN_TOKENS, 1 - RECOMMEND_LIBRARIAN_SHARE) for role in ("analyst", "critic"))
    if EXPLORER_AGENT_NAME not in step.expect.tools_none:
        explorer = price["explorer"]
        if explorer.search_per_1000_usd is None:
            raise MissingPriceError(f"no search price for {chosen['explorer']} in the prices file")
        total += usd("explorer", HELPER_TOKENS[EXPLORER_AGENT_NAME], tool=True)
        total += CLAUDE_SEARCHES_PER_EXPLORER_CALL * explorer.search_per_1000_usd / 1000
    return total


def _claude_search_usd(
    config: EvalConfig, prices: Prices, chosen: Mapping[str, str], usd: Callable[..., float]
) -> float:
    """One ``find_books`` on Claude: the ideas Analyst, the web requests with their searches, and the Critic."""
    web = prices.price_of(chosen["explorer"])
    if web.search_per_1000_usd is None:
        raise MissingPriceError(f"no search price for {chosen['explorer']} in the prices file")
    total = usd("analyst", HELPER_TOKENS[ANALYST_AGENT_NAME])
    if switched_on(config.settings, FINDING_SCOUTS_SWITCH):
        total += usd("analyst", ANALYST_WORDS_TOKENS)  # Hardcover and Open Library charge nothing
    total += WEB_REQUESTS_PER_SEARCH * (
        usd("explorer", HELPER_TOKENS[EXPLORER_AGENT_NAME], tool=True)
        + CLAUDE_SEARCHES_PER_WEB_REQUEST * web.search_per_1000_usd / 1000
    )
    if switched_on(config.settings, CYCLE_CRITIC_SWITCH):
        total += usd("critic", HELPER_TOKENS[CRITIC_AGENT_NAME])
    return total


def estimate_usd(cases: list[Case], config: EvalConfig, prices: Prices) -> float:
    """The estimated cost of running the cases with a configuration, before any call.

    Assumptions, chosen so the estimate does not come in low without saying so:

    - Every input token is priced at the full input rate: the cache discount the measured
      cost applies (``ModelCall.cached_input_tokens``) is left out, so the estimate is the
      uncached, conservative figure.

    - Each message step whose expected move is ``recommend`` costs ``RECOMMEND_TURN_TOKENS``:
      the Librarian's share (``RECOMMEND_LIBRARIAN_SHARE``) at the Librarian's model, the
      rest at the dearest configured model. Every other message step costs
      ``OTHER_TURN_TOKENS`` at the dearest configured model. "Dearest" takes the highest
      input price and the highest output price separately, so it can price above any one
      model. Press steps call no model.
    - Each ``recommend`` step calls the Explorer once, billed as
      ``SEARCHES_PER_GROUNDED_REQUEST`` searches, unless the step lists the Explorer in
      ``tools_none``. The monthly free search allowance is ignored: prod's scouts share it.
    - With ``CHAT_IDEAS`` on, each ``recommend`` step searches for books once: the Librarian's share as
      above, and in the place of the rest the calls behind the tool (``HELPER_TOKENS``), the web asked for
      each of the three ideas. A turn may search twice; that is not in the estimate. ``CHAT_CYCLE_CRITIC`` adds the
      Critic's call, ``CHAT_FINDING_SCOUTS`` the Analyst's search words (``ANALYST_WORDS_TOKENS``); the book sources
      charge nothing. Each of these calls is priced at the model that helper will call (``gemini_helper_models``),
      never at the dearest, and the helpers' models take no part in the dearest of the other turns (GH #193).

    Residual: these are one spike's averages. A Librarian that loops through several rounds
    of the specialists, or an Explorer called more than once, costs more than estimated; the
    run's measured cost (``run_cost``) is what reaches the ledger, and the runner checks the
    budget again between repeats.

    Args:
        cases: The cases to run.
        config: The configuration (models and repeats).
        prices: The prices.

    Returns:
        The estimated dollars for all repeats.

    Raises:
        MissingPriceError: If a configured model has no price.
    """
    for agent in AGENTS:
        prices.price_of(config.models[agent])
    if claude_route(config):  # every model the Claude route calls, the Explorer's included (Codex, PR #425)
        for model in claude_models(config).values():
            prices.price_of(model)
    per_repeat = sum(step_estimate_usd(step, config, prices) for case in cases for step in case.steps)
    return per_repeat * config.repeats


@dataclass(frozen=True)
class CallCost:
    """How one model call was priced.

    Attributes:
        usd: Its tokens' dollars (searches are counted apart, in ``searches``).
        searches: The searches it is billed (``billed_searches``).
        priced_as: The model whose price was used; None when it was the dearest.
        rerouted: The answering model (``model_version``) is another model than the one
            requested (``core.search_log.is_rerouted``).
        unpriced: Neither the requested nor the answering model is in the prices file (an
            empty model name included), so the dearest price was used.
    """

    usd: float
    searches: int
    priced_as: str | None
    rerouted: bool
    unpriced: bool
    # The searches' dollars: at the model's own search price when it has one, else at Google Search's.
    search_usd: float = 0.0


def billed_searches(call: ModelCall) -> int:
    """Searches a call is billed: an Explorer call at least ``SEARCHES_PER_GROUNDED_REQUEST``.

    The grounding record's own count is used when it is more; Gemini 3 leaves uncited searches
    out of that record, so the floor is an assumption (ADR-095). Other agents run no search. A web
    request behind ``find_books`` is an Explorer call too, with the count the app logs for it.
    """
    if call.agent != EXPLORER_AGENT_NAME:
        return 0
    return max(call.search_queries or 0, SEARCHES_PER_GROUNDED_REQUEST)


def _dearest(prices: Prices, model: str = "") -> ModelPrice:
    """The dearest listed model of the call's own family (Claude's for a ``claude-`` name, else the others'), so an
    unpriced Gemini call is never priced, or refused, by a Claude row's rules."""
    claude = model.startswith("claude-")
    family = [p for name, p in prices.models.items() if name.startswith("claude-") == claude] or list(
        prices.models.values()
    )
    return max(family, key=lambda p: p.input_per_million_usd + p.output_per_million_usd)


def _priced_name(model: str, prices: Prices) -> str | None:
    """The prices-file model a model name stands for: itself, or the entry it is a dated build of."""
    if model in prices.models:
        return model
    return next((name for name in prices.models if model and not is_rerouted(name, model)), None)


def price_call(call: ModelCall, prices: Prices) -> CallCost:
    """Price one model call: the single pricing rule the ledger and the report both use.

    The call is priced at the model that answered when it was rerouted to another model
    the file prices, else at the requested model; a model the file does not price (an
    empty name included) is priced at the dearest listed model, never at zero, and counted
    as unpriced. Cached input tokens are priced at the model's cached rate.

    Args:
        call: The model call.
        prices: The prices.

    Returns:
        Its cost and how it was priced.
    """
    rerouted = bool(call.model and call.model_version) and is_rerouted(call.model, call.model_version or "")
    name = _priced_name(call.model_version or "", prices) if rerouted else _priced_name(call.model, prices)
    price = prices.models[name] if name is not None else _dearest(prices, call.model_version or call.model)
    if price.search_per_1000_usd is not None:  # counted exactly by the API (Claude): no floor
        if call.search_queries is not None:
            searches = call.search_queries
        elif call.agent == EXPLORER_AGENT_NAME:
            # Unknown is not zero (Codex on #431): the ceiling the helper sends, as the estimate assumes.
            searches = CLAUDE_SEARCHES_PER_EXPLORER_CALL
        else:
            searches = 0  # the Librarian, Analyst and Critic run no search on Claude
        search_rate = price.search_per_1000_usd
    else:
        searches = billed_searches(call)
        search_rate = prices.search_per_1000_usd
    return CallCost(
        usd=_tokens_usd(
            call.input_tokens,
            call.output_tokens,
            price,
            call.cached_input_tokens,
            call.cache_write_input_tokens,
            model=name or call.model,
        ),
        searches=searches,
        priced_as=name,
        rerouted=rerouted,
        unpriced=name is None,
        search_usd=searches * search_rate / 1000,
    )


def calls_usd(calls: Iterable[ModelCall], prices: Prices) -> float:
    """What a set of model calls cost: their tokens (``price_call``) plus their billed searches."""
    costs = [price_call(call, prices) for call in calls]
    return sum(c.usd + c.search_usd for c in costs)


def measured_usd(records: Iterable[CaseRecord], prices: Prices) -> float:
    """What the recorded model calls cost (``calls_usd`` over every step of every record).

    Args:
        records: The case records of a run.
        prices: The prices.

    Returns:
        Dollars.
    """
    return calls_usd((call for record in records for step in record.steps for call in step.model_calls), prices)


@dataclass(frozen=True)
class RunCost:
    """What a run is charged, the message steps whose model calls were not recorded, and its errors.

    A message step that ran (it has a turn id) with no model call recorded is one of three
    kinds:

    - untraced: no error on the step, so the turn ran and its calls were lost (tracing is
      not capturing them);
    - trace unreadable: the case's trace could not be read back, or its turn spans did not
      match its message steps, so the calls are unknown;
    - failed early: the step has its own error, so the turn failed before its first model
      request (opening the conversation, building the runner, a database read).

    Attributes:
        usd: Measured cost, plus each unmeasured step's estimate.
        untraced_steps: Steps of the first kind.
        untraced_case_ids: Their cases, sorted.
        failed_early_steps: Steps of the third kind.
        failed_early_case_ids: Their cases, sorted.
        trace_unreadable_steps: Steps of the second kind.
        trace_unreadable_case_ids: Their cases, sorted.
        message_steps: The message steps the cases script.
        errored_steps: Errored message steps by ``records.error_kind_of``; a scripted
            message step missing from its record (the case ended earlier) counts as
            ``NOT_RUN``.
    """

    usd: float
    untraced_steps: int = 0
    untraced_case_ids: tuple[str, ...] = ()
    failed_early_steps: int = 0
    failed_early_case_ids: tuple[str, ...] = ()
    trace_unreadable_steps: int = 0
    trace_unreadable_case_ids: tuple[str, ...] = ()
    message_steps: int = 0
    errored_steps: Mapping[str, int] = field(default_factory=dict)

    @property
    def unmeasured_steps(self) -> int:
        """Steps of any of the three kinds."""
        return self.untraced_steps + self.failed_early_steps + self.trace_unreadable_steps

    @property
    def errored_share(self) -> float:
        """Errored message steps over scripted message steps; 0 when there are none."""
        return sum(self.errored_steps.values()) / self.message_steps if self.message_steps else 0.0


def errored_message_steps(record: CaseRecord, case: Case) -> Counter[str]:
    """One case's errored message steps by kind; scripted ones missing from the record are ``NOT_RUN``."""
    counts: Counter[str] = Counter()
    recorded = {step.index: step for step in record.steps}
    for number, scripted in enumerate(case.steps, start=1):
        if scripted.say is None:
            continue
        step = recorded.get(number)
        kind = NOT_RUN if step is None else error_kind_of(step)
        if kind is not None:
            counts[kind] += 1
    return counts


def run_cost(records: Iterable[CaseRecord], cases: Mapping[str, Case], config: EvalConfig, prices: Prices) -> RunCost:
    """The cost to put in the ledger for a run's records; never $0 for a turn that ran.

    A message step that ran but shows no model call in its trace is charged its estimate
    (``step_estimate_usd``) and counted by kind (see ``RunCost``), so the caller can stop
    the run and say why. The calls behind a tool (``ModelCall.behind``) are no sign that the trace
    holds the others; what they cost counts towards that estimate.

    Args:
        records: The run's case records.
        cases: The cases by id.
        config: The configuration.
        prices: The prices.

    Returns:
        The run's cost.
    """
    records = list(records)
    usd = measured_usd(records, prices)
    unmeasured: dict[str, list[str]] = {"untraced": [], "unreadable": [], "failed_early": []}
    errored: Counter[str] = Counter()
    message_steps = 0
    for record in records:
        case = cases[record.case_id]
        message_steps += sum(1 for scripted in case.steps if scripted.say is not None)
        errored += errored_message_steps(record, case)
        for step in record.steps:
            traced = any(call.behind is None for call in step.model_calls)
            if step.kind == "message" and step.turn_id is not None and not traced:
                estimate = step_estimate_usd(case.steps[step.index - 1], config, prices)
                usd += max(estimate - calls_usd(step.model_calls, prices), 0.0)
                if step.error is None:
                    unmeasured["untraced"].append(record.case_id)
                elif step.error_kind == TRACE_UNREADABLE:
                    unmeasured["unreadable"].append(record.case_id)
                else:
                    unmeasured["failed_early"].append(record.case_id)
    return RunCost(
        usd=usd,
        untraced_steps=len(unmeasured["untraced"]),
        untraced_case_ids=tuple(sorted(set(unmeasured["untraced"]))),
        failed_early_steps=len(unmeasured["failed_early"]),
        failed_early_case_ids=tuple(sorted(set(unmeasured["failed_early"]))),
        trace_unreadable_steps=len(unmeasured["unreadable"]),
        trace_unreadable_case_ids=tuple(sorted(set(unmeasured["unreadable"]))),
        message_steps=message_steps,
        errored_steps=dict(errored),
    )


# --- the spend guard --------------------------------------------------------------------------


class OverBudgetError(RuntimeError):
    """A run would pass its cap, the comparison budget or the month's budget."""


class LedgerError(RuntimeError):
    """The spend ledger exists but cannot be read; it is never treated as "nothing spent"."""


class SpendLedger:
    """The local running total of what eval runs cost, one entry per repeat.

    The file is ``{"entries": [{"date": "YYYY-MM-DD", "run": str, "usd": float}, ...]}``;
    an entry may also carry ``"id"`` and ``"pending": true``. A repeat writes a pending entry
    at its estimate before any case runs and replaces it with the measured cost when it
    ends (``add_pending`` / ``settle``), so a process killed mid-repeat leaves its estimate
    behind, and every total counts it as spent. A missing file means nothing spent yet; a
    file that does not parse refuses every read and write, so a corrupt ledger can neither
    hide spend nor be overwritten.
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else DEFAULT_LEDGER

    def _entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            entries = data["entries"]
            for entry in entries:
                date.fromisoformat(entry["date"])
                if not isinstance(entry["usd"], (int, float)) or not isinstance(entry["run"], str):
                    raise TypeError("an entry has a non-numeric usd or a non-string run")
                if not isinstance(entry.get("pending", False), bool) or not isinstance(entry.get("id", ""), str):
                    raise TypeError("an entry has a non-boolean pending or a non-string id")
        except Exception as exc:  # noqa: BLE001 - any unreadable shape is the same refusal
            raise LedgerError(f"the spend ledger {self.path} cannot be read ({exc}); fix or move it") from exc
        return entries

    def _write(self, entries: list[dict]) -> None:
        # A temporary file per writer: two processes never share one.
        temporary = self.path.with_name(f"{self.path.name}.{os.getpid()}.{uuid4().hex[:8]}.tmp")
        temporary.write_text(json.dumps({"entries": entries}, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, self.path)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Hold the ledger's lock file around one read-modify-write.

        The lock is a file created exclusively beside the ledger, so two runs at once (two
        processes, or two threads) take turns. Residual: a process killed while holding it
        (a few milliseconds per write) leaves the file behind; later writes then refuse with
        ``LedgerError`` after ``LEDGER_LOCK_TIMEOUT_SECONDS``, naming it, rather than
        guessing that it is stale.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_name(self.path.name + ".lock")
        deadline = time.monotonic() + LEDGER_LOCK_TIMEOUT_SECONDS
        while True:
            try:
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                break
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise LedgerError(
                        f"the spend ledger is locked by {lock}; if no eval run is writing, delete that file"
                    ) from None
                time.sleep(LEDGER_LOCK_POLL_SECONDS)
        try:
            yield
        finally:
            lock.unlink(missing_ok=True)

    def month_total(self, today: date) -> float:
        """Dollars recorded in ``today``'s calendar month, pending entries at their estimate."""
        return sum(
            float(e["usd"])
            for e in self._entries()
            if (d := date.fromisoformat(e["date"])).year == today.year and d.month == today.month
        )

    def pending(self, today: date) -> list[dict]:
        """The pending entries dated ``today``: a repeat under way, or one whose process died."""
        return [e for e in self._entries() if e.get("pending") and e["date"] == today.isoformat()]

    def add(self, usd: float, run: str, today: date) -> None:
        """Record one finished cost.

        The file is replaced atomically, under the ledger's lock (``_locked``).
        """
        with self._locked():
            entries = self._entries()
            entries.append({"date": today.isoformat(), "run": run, "usd": usd})
            self._write(entries)

    def add_pending(self, usd: float, run: str, today: date) -> str:
        """Record a repeat about to start, at its estimate; returns the entry's id for ``settle``."""
        entry_id = uuid4().hex
        with self._locked():
            entries = self._entries()
            entries.append({"date": today.isoformat(), "run": run, "usd": usd, "pending": True, "id": entry_id})
            self._write(entries)
        return entry_id

    def discard(self, entry_id: str) -> None:
        """Remove a pending entry whose repeat started no case (nothing was spent)."""
        with self._locked():
            entries = self._entries()
            kept = [e for e in entries if e.get("id") != entry_id]
            if len(kept) != len(entries):
                self._write(kept)

    def settle(self, entry_id: str, usd: float, run: str, *, pending: bool = False) -> None:
        """Replace a pending entry's amount and run; it stays pending only when asked.

        Raises:
            LedgerError: If no entry has that id (the amount is then added by hand).
        """
        with self._locked():
            entries = self._entries()
            for entry in entries:
                if entry.get("id") == entry_id:
                    entry.update(usd=usd, run=run)
                    if pending:
                        entry["pending"] = True
                    else:
                        entry.pop("pending", None)
                    break
            else:
                raise LedgerError(f"the spend ledger {self.path} has no entry {entry_id}")
            self._write(entries)


def check_budget(
    estimate: float, config: EvalConfig, ledger: SpendLedger, today: date, *, spent_in_run: float = 0.0
) -> None:
    """Refuse a run (or its next repeat) whose cost would pass a cap.

    Args:
        estimate: Estimated dollars still to spend (``estimate_usd``, or the remaining repeats'
            share of it between repeats).
        config: The configuration; ``max_usd`` caps the whole run, never above
            ``COMPARISON_CAP_USD``.
        ledger: The month's spend so far (including this run's finished repeats).
        today: Which month counts.
        spent_in_run: What this run's finished repeats cost; already in the ledger, so it
            counts against the run cap only.

    Raises:
        OverBudgetError: If spent plus estimate passes the run cap, or the month's total
            plus the estimate would pass ``MONTH_CAP_USD``.
        LedgerError: If the ledger cannot be read.
    """
    spent = ledger.month_total(today)
    cap = min(config.max_usd, COMPARISON_CAP_USD)
    if spent_in_run + estimate > cap:
        raise OverBudgetError(
            f"estimated {money.usd(estimate)} more, with {money.usd(spent_in_run)} already spent by this run, is over"
            f" this run's cap of {money.usd(cap)}"
        )
    if spent + estimate > MONTH_CAP_USD:
        raise OverBudgetError(
            f"estimated {money.usd(estimate)} with {money.usd(spent)} already spent this month passes the"
            f" monthly budget of {money.usd(MONTH_CAP_USD)}"
        )
