"""Named settings of the style-tag write path (GH #72, #82; ADR-078, ADR-087).

Every value is read from the environment at call time, so production can change one
without a code change.

Pricing facts behind the model and cost settings are in
``docs/runbooks/style-rescout.md`` (checked 2026-12-12, with what could not be verified).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from agentic_librarian.core.tiers import DEFAULT_GROUNDING_MODEL

TAGS = "tags"
OFF = "off"
MODES = (TAGS, OFF)
# Retired with the legacy style tables (ADR-087): they wrote the free-text rows that no
# longer exist. Named so the refusal can say what happened rather than "unknown value".
RETIRED_MODES = ("legacy", "both")


class StyleScoutModeError(ValueError):
    """``STYLE_SCOUT_MODE`` holds a value this code refuses to run with."""


# The model used when neither a style setting nor GROUNDING_MODEL / EXPLORER_MODEL is set:
# the same fallback every other grounded scout has (core/tiers.grounding_model_name).
_FALLBACK_MODEL = DEFAULT_GROUNDING_MODEL


def _positive_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value > 0 else default


def _non_negative_float(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value >= 0 else default


def style_scout_mode() -> str:
    """What deep enrichment does about style: ``STYLE_SCOUT_MODE``.

    ``tags`` (default, also when unset or blank): the evidence scout writes style tags for
    each new book in its own task. ``off``: no style scout runs; the stop lever for its
    paid calls. Queued style-scout tasks then answer ``mode_off``.

    Raises:
        StyleScoutModeError: ``legacy`` or ``both`` (retired with the legacy style tables,
            ADR-087), or any other value. The API checks this at startup
            (`check_style_scout_mode`), so a revision with a bad value never serves.
    """
    value = os.environ.get("STYLE_SCOUT_MODE", "").strip().lower()
    if not value:
        return TAGS
    if value in MODES:
        return value
    if value in RETIRED_MODES:
        raise StyleScoutModeError(
            f"STYLE_SCOUT_MODE={value} was retired with the legacy style tables (ADR-087); set it to {TAGS} or {OFF}"
        )
    raise StyleScoutModeError(f"STYLE_SCOUT_MODE={value!r} is not one of {', '.join(MODES)}")


def check_style_scout_mode() -> str:
    """Startup check: the configured mode, or `StyleScoutModeError` (see `style_scout_mode`)."""
    return style_scout_mode()


def writes_tags(mode: str | None = None) -> bool:
    """Whether the evidence scout runs in this mode."""
    return (mode or style_scout_mode()) == TAGS


def _grounding_default() -> str:
    return os.environ.get("GROUNDING_MODEL") or os.environ.get("EXPLORER_MODEL") or _FALLBACK_MODEL


def research_model() -> str:
    """Model of the grounded research call: ``STYLE_RESEARCH_MODEL``, else the grounding model."""
    return os.environ.get("STYLE_RESEARCH_MODEL") or _grounding_default()


def classify_model() -> str:
    """Model of the ungrounded classify, probe and memory calls: ``STYLE_CLASSIFY_MODEL``,
    else the grounding model."""
    return os.environ.get("STYLE_CLASSIFY_MODEL") or _grounding_default()


@dataclass(frozen=True)
class Intervals:
    """How long after its last scout an entity is due another.

    Attributes:
        thin_recent_days: A thin work first published within ``recent_work_years``.
        thin_older_days: Any other thin entity.
        search_failed_days: An entity whose last attempt failed outright (the search did
            not fire, or the scout raised).
        recent_work_years: How new a work must be to use ``thin_recent_days``.
    """

    thin_recent_days: int = 30
    thin_older_days: int = 180
    search_failed_days: int = 7
    recent_work_years: int = 1


def intervals() -> Intervals:
    """The re-scout intervals: ``STYLE_RESCOUT_THIN_RECENT_DAYS`` (30),
    ``STYLE_RESCOUT_THIN_OLDER_DAYS`` (180), ``STYLE_RESCOUT_SEARCH_FAILED_DAYS`` (7) and
    ``STYLE_RESCOUT_RECENT_WORK_YEARS`` (1)."""
    default = Intervals()
    return Intervals(
        thin_recent_days=_positive_int("STYLE_RESCOUT_THIN_RECENT_DAYS", default.thin_recent_days),
        thin_older_days=_positive_int("STYLE_RESCOUT_THIN_OLDER_DAYS", default.thin_older_days),
        search_failed_days=_positive_int("STYLE_RESCOUT_SEARCH_FAILED_DAYS", default.search_failed_days),
        recent_work_years=_positive_int("STYLE_RESCOUT_RECENT_WORK_YEARS", default.recent_work_years),
    )


def time_budget_seconds() -> int:
    """Seconds one style-scout request may spend starting model calls:
    ``STYLE_SCOUT_TIME_BUDGET_SECONDS`` (150). See enrichment/style_scout.py for why."""
    return _positive_int("STYLE_SCOUT_TIME_BUDGET_SECONDS", 150)


# Published prices per 1M tokens (input, output), paid Standard tier, text. Checked
# 2026-12-12 on https://aistudio.google.com/docs/pricing. gemini-2.5-flash's own row could
# not be read there; its figure is from a secondary listing of that page and is marked
# unverified in docs/runbooks/style-rescout.md. gemini-3.5-flash-lite's row matches
# https://aistudio.google.com/docs/models/gemini-3.5-flash-lite (2026-12-14). An unknown model
# is priced as the fallback model. The 2.5 rows stay for reports on older usage rows.
TOKEN_PRICES: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-3-flash-preview": (0.50, 3.00),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.6-flash": (0.75, 3.75),
    "gemini-3.8-flash": (0.75, 3.75),
}
_DEFAULT_TOKEN_PRICE = TOKEN_PRICES[_FALLBACK_MODEL]

# Grounding with Google Search, by model generation (same page and date):
#   Gemini 2.5: billed per grounded PROMPT; 1,500 a day free (shared by 2.5 Flash and
#     Flash-Lite), then $35 per 1,000. Only a prompt whose answer cites a web source is billed.
#   Gemini 3 and newer: billed per search QUERY the model runs (one prompt can run several,
#     including uncited ones the response metadata leaves out); 5,000 a month free, shared
#     by every Gemini 3+ model, then $14 per 1,000.
PROMPT = "prompt"
QUERY = "query"
DAY = "day"
MONTH = "month"


def grounding_billing(model: str) -> tuple[str, float, int, str]:
    """(billed unit, dollars per 1,000 units, free units, free period) for a research model."""
    if model.startswith(("gemini-2.", "gemini-1.")):
        return PROMPT, 35.0, 1500, DAY
    return QUERY, 14.0, 5000, MONTH


@dataclass(frozen=True)
class CostAssumptions:
    """What the dry run multiplies call counts by. ASSUMPTIONS, not measurements: the
    report prints them beside the estimate, and the pilot batch's printed token counts
    replace the token sizes.

    Attributes:
        grounding_unit: ``prompt`` (one per grounded research call that cites the web) or
            ``query`` (every search the model runs).
        grounding_price_per_1000: Dollars per 1,000 billed units.
        grounding_free_units: Units free per ``grounding_free_period``, shared with every
            other grounded call of the Google Cloud project (production enrichment too).
        grounding_free_period: ``day`` or ``month``.
        queries_per_research_call: Search queries one research call runs; used only when
            the unit is ``query``.
        research_input_per_million / research_output_per_million: Token prices of the
            research model.
        classify_input_per_million / classify_output_per_million: Token prices of the
            classify model.
        research_input_tokens / research_output_tokens: Tokens of one research call
            (output includes thinking).
        classify_input_tokens / classify_output_tokens: Tokens of one ungrounded call.
    """

    grounding_unit: str = PROMPT
    grounding_price_per_1000: float = 35.0
    grounding_free_units: int = 1500
    grounding_free_period: str = DAY
    queries_per_research_call: float = 3.0
    research_input_per_million: float = 0.30
    research_output_per_million: float = 2.50
    classify_input_per_million: float = 0.30
    classify_output_per_million: float = 2.50
    research_input_tokens: int = 1500
    research_output_tokens: int = 1500
    classify_input_tokens: int = 4500
    classify_output_tokens: int = 400


def cost_assumptions() -> CostAssumptions:
    """Cost assumptions for the configured research and classify models.

    The grounding terms and token prices follow the models (`grounding_billing`,
    `TOKEN_PRICES`); each figure can be overridden: ``STYLE_COST_GROUNDING_PER_1000``,
    ``STYLE_COST_GROUNDING_FREE_UNITS``, ``STYLE_COST_QUERIES_PER_RESEARCH_CALL``,
    ``STYLE_COST_RESEARCH_INPUT_PER_M``, ``STYLE_COST_RESEARCH_OUTPUT_PER_M``,
    ``STYLE_COST_CLASSIFY_INPUT_PER_M``, ``STYLE_COST_CLASSIFY_OUTPUT_PER_M``.
    """
    default = CostAssumptions()
    unit, price, free, period = grounding_billing(research_model())
    research_in, research_out = TOKEN_PRICES.get(research_model(), _DEFAULT_TOKEN_PRICE)
    classify_in, classify_out = TOKEN_PRICES.get(classify_model(), _DEFAULT_TOKEN_PRICE)
    return CostAssumptions(
        grounding_unit=unit,
        grounding_price_per_1000=_non_negative_float("STYLE_COST_GROUNDING_PER_1000", price),
        grounding_free_units=int(_non_negative_float("STYLE_COST_GROUNDING_FREE_UNITS", free)),
        grounding_free_period=period,
        queries_per_research_call=_non_negative_float(
            "STYLE_COST_QUERIES_PER_RESEARCH_CALL", default.queries_per_research_call
        ),
        research_input_per_million=_non_negative_float("STYLE_COST_RESEARCH_INPUT_PER_M", research_in),
        research_output_per_million=_non_negative_float("STYLE_COST_RESEARCH_OUTPUT_PER_M", research_out),
        classify_input_per_million=_non_negative_float("STYLE_COST_CLASSIFY_INPUT_PER_M", classify_in),
        classify_output_per_million=_non_negative_float("STYLE_COST_CLASSIFY_OUTPUT_PER_M", classify_out),
        research_input_tokens=default.research_input_tokens,
        research_output_tokens=default.research_output_tokens,
        classify_input_tokens=default.classify_input_tokens,
        classify_output_tokens=default.classify_output_tokens,
    )
