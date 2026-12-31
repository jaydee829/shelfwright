"""Which Claude model each agent of the Claude route calls (GH #190, ADR-139): the one rule, for the route and the eval.

The route (`agents/claude_chat.py`) reads it from the process environment when a turn opens; the eval
(`evals/config.py`) reads it from the environment its run will have, before anything is sent, so the model its
estimate prices is by construction the model the run calls. Standard library only: the eval's configuration module
may not import the agents package.
"""

from __future__ import annotations

from collections.abc import Mapping

EXPLORER_MODEL_SETTING = "CLAUDE_EXPLORER_MODEL"
# The model of every agent whose own setting is unset. Named, so that leaving a setting unset never picks a model
# that thinks on every call: Haiku 5.5, the cheapest, which accepts `disabled` (the API's model pages, 2026-12-30).
DEFAULT_MODEL_SETTING = "CLAUDE_DEFAULT_MODEL"
DEFAULT_MODEL = "claude-haiku-5-5"
# The models the route runs; any other id is refused by name. Not Fable or Mythos (they always think and cost the
# most), not the 4.x models (their thinking and caching rules differ), not an id nobody has read the rules of.
ACCEPTED_MODELS = frozenset(
    {"claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5"}
)
# The most searches one web request of the search for books may run on Claude (the web search tool's `max_uses`), each
# billed: the owner's choice of 2026-12-30, about what Gemini's grounded request makes, so that a comparison differs in
# the provider and not in how deep it searches. The Claude Explorer tool keeps its own 3. Read by the route
# (`agents/claude_chat.py`) and the eval's estimate (`evals/config.py`), so the two cannot drift.
IDEAS_WEB_SEARCHES = 2
ROLE_SETTINGS: dict[str, str] = {
    "librarian": "LIBRARIAN_MODEL",
    "analyst": "ANALYST_MODEL",
    "critic": "CRITIC_MODEL",
    "explorer": EXPLORER_MODEL_SETTING,
}


def resolve(settings: Mapping[str, str]) -> dict[str, str]:
    """The Claude model of each role: its own setting, else `CLAUDE_DEFAULT_MODEL`, else `DEFAULT_MODEL`.

    `GEMINI_MODEL` is never read: on this route a Gemini id would be sent to Claude.

    Args:
        settings: The environment the turn runs in (the process's, or the one the eval's run will have).

    Returns:
        The model id by role (librarian, analyst, critic, explorer).

    Raises:
        ValueError: Naming each role and id the route does not run (a Gemini id included).
    """
    default = settings.get(DEFAULT_MODEL_SETTING) or DEFAULT_MODEL
    chosen = {role: settings.get(setting) or default for role, setting in ROLE_SETTINGS.items()}
    wrong = sorted(f"{role} ({model})" for role, model in chosen.items() if model not in ACCEPTED_MODELS)
    if wrong:
        raise ValueError(
            f"the Claude route does not run these models: {', '.join(wrong)}; it runs {', '.join(sorted(ACCEPTED_MODELS))}"
        )
    return chosen


def model_of(role: str, settings: Mapping[str, str]) -> str | None:
    """The Claude model of one role by `resolve`'s rule, or None when that model is not one the route runs.

    The helpers of the search for books (`ideas/analyst.py`, `ideas/critic.py`, `ideas/web.py`) take the model of the
    role whose job they do: the ideas Analyst the Analyst's, the cycle's Critic the Critic's, the web requests the
    Explorer's. With `CHAT_CYCLE_CRITIC` on, ADK's Analyst and Critic are built but never called, so these settings
    name exactly who answers.

    Args:
        role: librarian, analyst, critic or explorer.
        settings: The environment the turn runs in.
    """
    default = settings.get(DEFAULT_MODEL_SETTING) or DEFAULT_MODEL
    model = settings.get(ROLE_SETTINGS[role]) or default
    return model if model in ACCEPTED_MODELS else None
