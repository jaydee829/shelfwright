"""Which Claude model each agent of the Claude route calls (GH #190, ADR-139): the one rule, for the route and the eval.

The route (`agents/claude_chat.py`) reads it from the process environment when a turn opens; the eval
(`evals/config.py`) reads it from the environment its run will have, before anything is sent, so the model its
estimate prices is by construction the model the run calls. Standard library only: the eval's configuration module
may not import the agents package, and the web chat's routing (`chat/routing.py`) must decide a turn's route without
loading the Claude route's modules.

The web chat's route carries its own models (`web_models`, from one of the owner's three presets, `PRESETS`), because
the agents' shared settings (`LIBRARIAN_MODEL` ...) hold Gemini ids in production. While a turn on such a route runs, `serving_models` puts them in the turn's context,
and `model_of` (what the helpers behind `find_books` ask) answers from there first.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator, Mapping
from contextvars import ContextVar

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
ROLES: tuple[str, ...] = tuple(ROLE_SETTINGS)

# Server configuration: the key Shelfwright's own Claude turns pay with (`agents/claude_chat.py` reads it when a turn
# opens). Not an `ANTHROPIC_*` name, which the SDK and other tools read by themselves.
KEY_SETTING = "CLAUDE_CHAT_API_KEY"
# The web chat's Claude preset (GH #190 slice 7): one of `PRESETS`, its name exact and lower case once surrounding
# whitespace (a pasted newline) is stripped; unset, empty or blank, `WEB_PRESET`.
PRESET_SETTING = "CLAUDE_WEB_PRESET"
_HAIKU, _SONNET, _OPUS = "claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"
# The owner's three presets (decision 4 of 2026-12-16, the design's question 4): which model runs which agent. One
# table, for the web chat's allow-listed account now and for a reader's choice in Settings later (#192). The design
# names only the Librarian and the Critic for "Best"; its Analyst and Explorer stay on Haiku, as in "Balanced".
PRESETS: dict[str, dict[str, str]] = {
    "economy": {"librarian": _HAIKU, "analyst": _HAIKU, "critic": _HAIKU, "explorer": _HAIKU},
    "balanced": {"librarian": _SONNET, "analyst": _HAIKU, "critic": _SONNET, "explorer": _HAIKU},
    "best": {"librarian": _OPUS, "analyst": _HAIKU, "critic": _OPUS, "explorer": _HAIKU},
}
# The design's default is Balanced, "confirmed or changed by the comparison"; until then the web's is Economy, the only
# preset that has run on this route (both smoke runs were Haiku 5.5). Sonnet 5.5 and Opus 5.5 think on every call.
WEB_PRESET = "economy"
# The settings the route refuses to open with, read here so the web chat's routing can refuse first (fail closed to
# Gemini) without loading the route. `agents/claude_chat.py` and `agents/claude_client.py` use these names.
LOG_SETTING = "ANTHROPIC_LOG"
THINKING_SETTING = "CLAUDE_THINKING"
CACHE_SETTING = "CLAUDE_PROMPT_CACHE"
OUTPUT_LIMIT_SETTING = "CLAUDE_MAX_OUTPUT_TOKENS"
# The models the route may tell not to think (the API's thinking pages, 2026-12-30); see `agents/claude_chat.py`.
ACCEPTS_DISABLED_THINKING = frozenset({"claude-haiku-5-5", "claude-opus-5", "claude-sonnet-5", "claude-sonnet-4-6"})
# The output limit's floor: the answer's 8,192, doubled where a model may think (`claude_chat.output_limit`).
ANSWER_FLOOR = 8192
THINKING_FLOOR = 2 * ANSWER_FLOOR

# The models of the Claude turn running in this context, set by the Claude backend for the length of a web turn whose
# route carries them (`serving_models`). A context variable, so it reaches the threads the turn's tools and helpers
# run in (they copy the context) and no other turn.
_turn_models: ContextVar[Mapping[str, str] | None] = ContextVar("claude_turn_models", default=None)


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
    """The Claude model of one role: the running turn's own (`serving_models`) when it carries them, else by `resolve`'s
    rule, or None when that model is not one the route runs.

    The helpers of the search for books (`ideas/analyst.py`, `ideas/critic.py`, `ideas/web.py`) take the model of the
    role whose job they do: the ideas Analyst the Analyst's, the cycle's Critic the Critic's, the web requests the
    Explorer's. With `CHAT_CYCLE_CRITIC` on, ADK's Analyst and Critic are built but never called, so these settings
    name exactly who answers.

    Args:
        role: librarian, analyst, critic or explorer.
        settings: The environment the turn runs in.
    """
    turn = _turn_models.get()
    if turn is not None:
        return turn[role]
    default = settings.get(DEFAULT_MODEL_SETTING) or DEFAULT_MODEL
    model = settings.get(ROLE_SETTINGS[role]) or default
    return model if model in ACCEPTED_MODELS else None


def check_models(models: Mapping[str, str]) -> dict[str, str]:
    """A route's models, checked: exactly one for each role, each one the route runs.

    Args:
        models: The model id by role.

    Returns:
        A copy, as a dict.

    Raises:
        ValueError: For a missing or unknown role, or a model the route does not run.
    """
    chosen = dict(models)
    if sorted(chosen) != sorted(ROLES):
        raise ValueError(f"a Claude route names a model for each of {', '.join(ROLES)}, and nothing else")
    wrong = sorted(f"{role} ({model})" for role, model in chosen.items() if model not in ACCEPTED_MODELS)
    if wrong:
        raise ValueError(f"the Claude route does not run these models: {', '.join(wrong)}")
    return chosen


def preset_models(preset: str) -> dict[str, str]:
    """The model of each role under one of `PRESETS`.

    Args:
        preset: `economy`, `balanced` or `best`, exactly.

    Returns:
        A copy of the preset's model id by role.

    Raises:
        ValueError: For any other name.
    """
    if preset not in PRESETS:
        raise ValueError(f"no Claude preset of that name; the presets are {', '.join(PRESETS)}")
    return dict(PRESETS[preset])


def web_models(settings: Mapping[str, str]) -> dict[str, str]:
    """The web chat's Claude models: the preset `CLAUDE_WEB_PRESET` names, `WEB_PRESET` when it is unset or blank.

    Surrounding whitespace is stripped, as the allow-list's is (a Variable pasted with its newline); the name is then
    compared exactly: "Best", "BALANCED" or "economy,best" name no preset. The agents' own settings (`LIBRARIAN_MODEL`
    ...) are never read: in production they name Gemini models.

    Raises:
        ValueError: When `CLAUDE_WEB_PRESET` names no preset.
    """
    return preset_models((settings.get(PRESET_SETTING) or "").strip() or WEB_PRESET)


def route_setting_problems(settings: Mapping[str, str], models: Mapping[str, str]) -> list[str]:
    """The names of the settings the Claude route would refuse to open a turn with, for a turn on `models`.

    The rules of `agents/claude_client.refuse_sdk_logging`, `claude_chat.thinking_on`, `claude_chat.caching_on` and
    `claude_chat.output_limit` with `claude_chat.thinking_plan`'s floor (only the three ADK agents count), read over
    `settings` (a test ties the two). Only names are returned, never values.

    Args:
        settings: The environment the turn would run in.
        models: The model id by role.

    Returns:
        The names of the settings at fault; empty when the route would open.
    """
    problems = []
    if settings.get(LOG_SETTING):
        problems.append(LOG_SETTING)
    switches = {}
    for name in (THINKING_SETTING, CACHE_SETTING):
        value = (settings.get(name) or "").strip().lower()
        switches[name] = value
        if value not in ("", "off", "on"):
            problems.append(name)
    limit = settings.get(OUTPUT_LIMIT_SETTING)
    if limit:
        may_think = switches[THINKING_SETTING] == "on" or any(
            models[role] not in ACCEPTS_DISABLED_THINKING for role in ("librarian", "analyst", "critic")
        )
        floor = THINKING_FLOOR if may_think else ANSWER_FLOOR
        try:
            # `isdigit` takes "²", which `int` refuses: the route then refuses too, so this must say so, not raise.
            too_low = not limit.strip().isdigit() or int(limit) < floor
        except ValueError:
            too_low = True
        if too_low:
            problems.append(OUTPUT_LIMIT_SETTING)
    return problems


@contextlib.contextmanager
def serving_models(models: Mapping[str, str]) -> Iterator[None]:
    """Let `model_of` answer with the turn's own models for the length of the block (one turn).

    Args:
        models: The model id by role, checked (`check_models`).
    """
    token = _turn_models.set(dict(models))
    try:
        yield
    finally:
        _turn_models.reset(token)


def turn_models() -> Mapping[str, str] | None:
    """The models of the Claude turn running in this context, or None outside one."""
    return _turn_models.get()
