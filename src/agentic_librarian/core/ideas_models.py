"""Which Gemini model each helper behind ``find_books`` calls (GH #347, #193): the one rule, for the app and the eval.

The helpers (`ideas/analyst.py`, `ideas/critic.py`, `ideas/web.py`) read it from the process environment at every call;
the eval's estimate (`evals/config.py`) reads it from the environment its run will have, before anything is sent, so the
model it prices each helper call at is by construction the model the run calls. Standard library and `core` only, as
`core/claude_models.py`: the eval's configuration module may not import the agents package, and the helpers do.

On Claude the helpers take their roles' models instead (`core.claude_models.model_of`).
"""

from __future__ import annotations

from collections.abc import Mapping

from agentic_librarian.core.tiers import grounding_model_from

ANALYST_SETTING = "ANALYST_IDEAS_MODEL"
CRITIC_SETTING = "CRITIC_IDEAS_MODEL"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
# The setting and the model without it, of the Analyst and of the Critic: change a default HERE. `ideas/analyst.MODELS`
# and `ideas/critic.MODELS` hold these same tuples, and nothing else reads a default.
# - The ideas Analyst's: the owner's choice after the trial of 2026-12-28. ANALYST_MODEL and GEMINI_MODEL name the model
#   of the Analyst in today's chat and do not apply.
# - The Critic's step's: what its two trials ran on (GH #360, 2026-12-29). CRITIC_MODEL names today's Critic's.
GEMINI: dict[str, tuple[str, str]] = {
    "analyst": (ANALYST_SETTING, DEFAULT_MODEL),
    "critic": (CRITIC_SETTING, DEFAULT_MODEL),
}
# The web request for each idea's own (GH #193), so that a comparison can move it without moving the look-up scouts, the
# Explorer for one named book and the page reader, which read the grounding model too. Unset, it is the grounding model,
# as before; production sets nothing.
WEB_SETTING = "EXPLORER_IDEAS_MODEL"
HELPERS = ("analyst", "critic", "web")

# A thinking level for the Critic's step and for the web request for each idea alone (GH #193, ADR-153), so that a
# comparison can try a model at a level other than its own default: gemini-helium defaults to high, 3.5 Flash-Lite to
# minimal (Google's thinking page, read 2027-01-01). Unset or empty, no level is sent and the request is what it was.
# No Gemini 4 model but helium takes minimal, nor does 3.8 Flash: set a level only with a model that takes it.
# xhigh is not offered: google-genai 2.34.0's ThinkingLevel cannot name it.
CRITIC_THINKING_SETTING = "CRITIC_IDEAS_THINKING"
WEB_THINKING_SETTING = "EXPLORER_IDEAS_THINKING"
THINKING_LEVELS = ("minimal", "low", "medium", "high")
THINKING_SETTINGS: dict[str, str] = {"critic": CRITIC_THINKING_SETTING, "web": WEB_THINKING_SETTING}
THINKING_PLACES: dict[str, str] = {"critic": "the Critic's step", "web": "the web request for each idea"}


def gemini_model_of(helper: str, settings: Mapping[str, str]) -> str:
    """The Gemini model one helper calls.

    Args:
        helper: ``analyst``, ``critic`` or ``web`` (the web request for each idea).
        settings: The environment the call runs in (the process's, or the one the eval's run will have).

    Returns:
        The Analyst's and the Critic's own setting, else its default (both in ``GEMINI``); for the web request its own setting, else the
        grounding model, the model of the chat's Explorer and of the scouts (``core.tiers.grounding_model_from``).

    Raises:
        ValueError: For a helper not in ``HELPERS``.
    """
    if helper in GEMINI:
        setting, default = GEMINI[helper]
        return settings.get(setting) or default
    if helper == "web":
        return settings.get(WEB_SETTING) or grounding_model_from(settings)
    raise ValueError(f"no helper {helper!r}; the helpers are {', '.join(HELPERS)}")


def thinking_level_of(helper: str, settings: Mapping[str, str]) -> str | None:
    """The thinking level one helper's Gemini request carries.

    Args:
        helper: ``critic`` or ``web``; no other helper has a thinking setting.
        settings: The environment the call runs in.

    Returns:
        The level its setting names; None when the setting is unset or empty, and then no level is sent.

    Raises:
        ValueError: For a value outside ``THINKING_LEVELS``, naming the setting, the place and the levels (never the
            value), and for a helper without a thinking setting.
    """
    if helper not in THINKING_SETTINGS:
        raise ValueError(f"no thinking setting for helper {helper!r}; only {', '.join(THINKING_SETTINGS)} have one")
    setting = THINKING_SETTINGS[helper]
    value = settings.get(setting, "")
    if value == "":
        return None
    if value not in THINKING_LEVELS:
        raise ValueError(
            f"{setting} must be one of {', '.join(THINKING_LEVELS)} (or unset), for {THINKING_PLACES[helper]}; no request"
            " is sent with another value"
        )
    return value
