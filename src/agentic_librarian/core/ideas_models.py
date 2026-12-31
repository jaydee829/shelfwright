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
