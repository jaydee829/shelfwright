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

import json
import os
import tomllib
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.records import CaseRecord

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

# Per-turn token defaults (input, output) from the tracing spike (design spec, "Spike
# results"): one recommendation turn was about 57k input tokens over 12 model calls.
RECOMMEND_TURN_TOKENS = (57_000, 1_400)
OTHER_TURN_TOKENS = (9_000, 300)
# About 41k of the 57k were the Librarian's own calls. The spike did not split the rest, so
# it is shared equally by the three specialists.
RECOMMEND_SHARES: dict[AgentName, float] = {
    "librarian": 41 / 57,
    "analyst": 16 / 57 / 3,
    "critic": 16 / 57 / 3,
    "explorer": 16 / 57 / 3,
}
# Gemini bills each search a grounded request runs; one request runs about two.
SEARCHES_PER_GROUNDED_REQUEST = 2
EXPLORER_AGENT_NAME = "Explorer"

COMPARISON_CAP_USD = 15.0
MONTH_CAP_USD = 60.0
DEFAULT_LEDGER = Path.home() / ".shelfwright-eval" / "spend.json"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EvalConfig(_Strict):
    """One configuration to run the suite with.

    Attributes:
        name: Names the configuration in run parameters.
        backend: The agent backend; only the ADK mesh today.
        models: The model id for each of the four chat agents.
        repeats: Runs of every case.
        workers: Cases run at once (MLflow's evaluation thread pool).
        max_usd: This run's cap on the estimated cost.
        settings: Further environment settings for the run.
    """

    name: str = Field(min_length=1)
    backend: Literal["adk"] = "adk"
    models: dict[AgentName, str]
    repeats: int = Field(default=3, ge=1)
    workers: int = Field(default=2, ge=1)
    max_usd: float = Field(gt=0)
    settings: dict[str, str] = {}

    @model_validator(mode="after")
    def _complete(self) -> EvalConfig:
        missing = [agent for agent in AGENTS if agent not in self.models]
        if missing:
            raise ValueError(f"models needs a model for every agent; missing: {', '.join(missing)}")
        reserved = sorted(set(self.settings) & _RESERVED_SETTINGS)
        if reserved:
            raise ValueError(f"settings may not set {', '.join(reserved)}")
        return self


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


# --- prices -----------------------------------------------------------------------------------


class MissingPriceError(LookupError):
    """A model has no price in the prices file."""


class ModelPrice(_Strict):
    """A model's price per million tokens, with where and when it was read."""

    input_per_million_usd: float = Field(gt=0)
    output_per_million_usd: float = Field(gt=0)
    source: str = Field(min_length=1)
    read_on: date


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


def _tokens_usd(input_tokens: float, output_tokens: float, price: ModelPrice) -> float:
    return (input_tokens * price.input_per_million_usd + output_tokens * price.output_per_million_usd) / 1e6


def estimate_usd(cases: list[Case], config: EvalConfig, prices: Prices) -> float:
    """The estimated cost of running the cases with a configuration, before any call.

    Assumptions, chosen so the estimate does not come in low without saying so:

    - Each message step whose expected move is ``recommend`` costs ``RECOMMEND_TURN_TOKENS``,
      split across the agents by ``RECOMMEND_SHARES`` and priced at each agent's model. Every
      other message step costs ``OTHER_TURN_TOKENS``, all at the Librarian's model. Press
      steps call no model.
    - Each ``recommend`` step calls the Explorer once, billed as
      ``SEARCHES_PER_GROUNDED_REQUEST`` searches, unless the step lists the Explorer in
      ``tools_none``. The monthly free search allowance is ignored: prod's scouts share it.

    Residual: these are one spike's averages. A Librarian that loops through several rounds
    of the specialists, or an Explorer called more than once, costs more than estimated; the
    measured cost (``measured_usd``) is what reaches the ledger.

    Args:
        cases: The cases to run.
        config: The configuration (models and repeats).
        prices: The prices.

    Returns:
        The estimated dollars for all repeats.

    Raises:
        MissingPriceError: If a configured model has no price.
    """
    agent_prices = {agent: prices.price_of(config.models[agent]) for agent in AGENTS}
    search_usd = SEARCHES_PER_GROUNDED_REQUEST * prices.search_per_1000_usd / 1000
    recommend_usd = sum(
        _tokens_usd(share * RECOMMEND_TURN_TOKENS[0], share * RECOMMEND_TURN_TOKENS[1], agent_prices[agent])
        for agent, share in RECOMMEND_SHARES.items()
    )
    other_usd = _tokens_usd(*OTHER_TURN_TOKENS, agent_prices["librarian"])
    total = 0.0
    for case in cases:
        for step in case.steps:
            if step.expect is None:
                continue
            if step.expect.move == "recommend":
                total += recommend_usd
                if EXPLORER_AGENT_NAME not in step.expect.tools_none:
                    total += search_usd
            else:
                total += other_usd
    return total * config.repeats


def measured_usd(records: Iterable[CaseRecord], prices: Prices) -> float:
    """What the recorded model calls cost.

    Each call is priced at its requested model; a model missing from the prices file is
    priced at the dearest listed model rather than at zero. Every Explorer model call is
    billed at least ``SEARCHES_PER_GROUNDED_REQUEST`` searches, or the queries its grounding
    record shows when that is more: Gemini 3 leaves uncited searches out of that record.

    Args:
        records: The case records of a run.
        prices: The prices.

    Returns:
        Dollars.
    """
    dearest = max(prices.models.values(), key=lambda p: p.input_per_million_usd + p.output_per_million_usd)
    total = 0.0
    searches = 0
    for record in records:
        for step in record.steps:
            for call in step.model_calls:
                price = prices.models.get(call.model, dearest)
                total += _tokens_usd(call.input_tokens, call.output_tokens, price)
                if call.agent == EXPLORER_AGENT_NAME:
                    searches += max(call.search_queries or 0, SEARCHES_PER_GROUNDED_REQUEST)
    return total + searches * prices.search_per_1000_usd / 1000


# --- the spend guard --------------------------------------------------------------------------


class OverBudgetError(RuntimeError):
    """A run would pass its cap, the comparison budget or the month's budget."""


class LedgerError(RuntimeError):
    """The spend ledger exists but cannot be read; it is never treated as "nothing spent"."""


class SpendLedger:
    """The local running total of what eval runs cost, one entry per run.

    The file is ``{"entries": [{"date": "YYYY-MM-DD", "run": str, "usd": float}, ...]}``.
    A missing file means nothing spent yet; a file that does not parse refuses every read
    and write, so a corrupt ledger can neither hide spend nor be overwritten.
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
        except Exception as exc:  # noqa: BLE001 - any unreadable shape is the same refusal
            raise LedgerError(f"the spend ledger {self.path} cannot be read ({exc}); fix or move it") from exc
        return entries

    def month_total(self, today: date) -> float:
        """Dollars recorded in ``today``'s calendar month."""
        return sum(
            float(e["usd"])
            for e in self._entries()
            if (d := date.fromisoformat(e["date"])).year == today.year and d.month == today.month
        )

    def add(self, usd: float, run: str, today: date) -> None:
        """Record one run's measured cost.

        The file is replaced atomically. Concurrent writers (two runs at once) are not
        locked against each other; the runner adds from one thread.
        """
        entries = self._entries()
        entries.append({"date": today.isoformat(), "run": run, "usd": usd})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"entries": entries}, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, self.path)


def check_budget(estimate: float, config: EvalConfig, ledger: SpendLedger, today: date) -> None:
    """Refuse a run whose estimate passes a cap.

    Args:
        estimate: The run's estimated dollars (``estimate_usd``).
        config: The configuration; ``max_usd`` caps this run, never above
            ``COMPARISON_CAP_USD``.
        ledger: The month's spend so far.
        today: Which month counts.

    Raises:
        OverBudgetError: If the estimate passes the run cap, or the month's total with it
            would pass ``MONTH_CAP_USD``.
        LedgerError: If the ledger cannot be read.
    """
    spent = ledger.month_total(today)
    cap = min(config.max_usd, COMPARISON_CAP_USD)
    if estimate > cap:
        raise OverBudgetError(f"estimated ${estimate:.2f} is over this run's cap of ${cap:.2f}")
    if spent + estimate > MONTH_CAP_USD:
        raise OverBudgetError(
            f"estimated ${estimate:.2f} with ${spent:.2f} already spent this month passes the"
            f" monthly budget of ${MONTH_CAP_USD:.2f}"
        )
