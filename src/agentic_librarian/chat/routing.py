"""Which route a web chat turn runs on (GH #190 slice 7): Gemini for everyone, Claude for an allow-listed account.

The allow-list, `CLAUDE_WEB_ALLOWED_USERS`, holds Shelfwright account ids (`users.id`), comma-separated; never emails
or sign-in ids. In production it comes from Secret Manager (the repo and its Actions logs are public). It is empty by
default, and empty, every turn is Gemini's exactly as before.

`web_route` decides, in this order:

1. the list unset or blank: Gemini, nothing logged (every reader, today);
2. any entry that is not exactly an account id in its canonical form (36 characters, hex and hyphens; upper case is
   read as lower): the whole list is ignored, so a typo can switch Claude off but never widen who gets it;
3. the reader not on the list: Gemini, and nothing about Claude is read (not the key, not the models);
4. on the list, but no key in `CLAUDE_CHAT_API_KEY`, a setting the route would refuse (`CLAUDE_WEB_PRESET` naming no
   preset among them), or a warm-up that failed at start-up and again on the first allow-listed turn: the reason is
   named on the choice (`unavailable`) and the turn stops and asks the reader (ADR-148), never answered elsewhere;
5. otherwise Claude on the app's key, with its models on the route.

A request for the standard model (the reader pressed the button after a stopped turn) is applied to the choice
afterwards by `chosen_standard`: it moves a listed account to Gemini and changes nothing for anyone else.

Anything raised before the reader is known to be on the list is Gemini: a routing fault must never cost an ordinary
reader the turn. Raised after it, the choice is `unavailable` (`routing_failed`). Logs name a reason and a count, never
the list, an entry, the reader's id, a setting's value or the key; only the key's presence is read here. Standard
library and `core.claude_models` only: with the list empty nothing of the Claude route is loaded (a fresh-process test
measures it).
"""

from __future__ import annotations

import asyncio
import functools
import importlib
import logging
import os
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, Route
from agentic_librarian.core import claude_models

logger = logging.getLogger(__name__)

ALLOW_SETTING = "CLAUDE_WEB_ALLOWED_USERS"
KEY_SETTING = claude_models.KEY_SETTING
CLAUDE = "claude"

# An account id as `users.id` prints: the canonical form only. `uuid.UUID` alone would also take braces, a `urn:uuid:`
# prefix and the 32 digits without hyphens, none of which is how an id is written down.
_ACCOUNT_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

# The modules a Claude turn imports, loaded at start-up off the event loop when the list is in use (ADR-101's note: a
# lazy import of the SDK would block the loop on a cold instance's first Claude turn).
_WARM_MODULES = ("anthropic", "google.adk.models.anthropic_llm", "agentic_librarian.agents.claude_chat")

Unavailable = Literal["no_key", "settings", "warm_failed", "routing_failed"]


@dataclass(frozen=True)
class RouteChoice:
    """The route of one web turn, and for an allow-listed account why it is not Claude's.

    Attributes:
        route: The route the turn runs on.
        unavailable: For an allow-listed account whose Claude route cannot be used, why; the turn stops and asks.
            None otherwise.
        standard: True when an allow-listed reader asked for the standard model for this turn.
    """

    route: Route
    unavailable: Unavailable | None = None
    standard: bool = False

    @property
    def listed(self) -> bool:
        """Whether the account was found on the allow-list (every choice but `GEMINI_CHOICE`)."""
        return self.route != GEMINI_APP_ROUTE or self.unavailable is not None or self.standard


GEMINI_CHOICE = RouteChoice(route=GEMINI_APP_ROUTE)
STANDARD_CHOICE = RouteChoice(route=GEMINI_APP_ROUTE, standard=True)


class _Warm:
    """Whether the start-up warm-up of the Claude route failed in this process, and whether it was tried again."""

    failed = False
    retried = False
    lock = threading.Lock()


def _warm_again() -> bool:
    """After a failed start-up warm-up, load the route once more, on the first allow-listed turn; True once loaded.

    Called from `web_route`, which runs in the chat endpoint's worker thread (a sync endpoint), off the event loop. Only
    one try for the instance: a second failure stops every allow-listed turn (`warm_failed`) until the instance is
    replaced.
    The try is made holding the lock, so a listed turn that arrives meanwhile waits for its result and takes the same
    answer. What bounds that wait is the import itself: three modules read from the image's disk, no network, the same
    work start-up does; listed turns are the allow-list's accounts alone, and the endpoint's worker threads (32) are not
    held by anyone else's turn.
    """
    with _Warm.lock:
        if not _Warm.failed:
            return True
        if _Warm.retried:
            return False
        _Warm.retried = True
        try:
            _import_route()
        except Exception as error:  # noqa: BLE001 - the turn stops and asks (`warm_failed`)
            logger.warning("could not load the Claude route on a second try (%s)", type(error).__name__)
            return False
        _Warm.failed = False
        return True


@functools.lru_cache(maxsize=8)
def _allowed(raw: str) -> frozenset[UUID]:
    """The account ids of the list, or none at all when any entry is not one. Cached by the list's own text, so a
    changed list is read anew; the warning is written once a process for each list that is ignored."""
    entries = [entry.strip().lower() for entry in raw.split(",")]
    bad = sum(1 for entry in entries if not _ACCOUNT_ID.fullmatch(entry))
    if bad:
        logger.warning(
            "%s has %d entr%s that %s not an account id; the list is ignored and every turn runs on Gemini",
            ALLOW_SETTING,
            bad,
            "y" if bad == 1 else "ies",
            "is" if bad == 1 else "are",
        )
        return frozenset()
    return frozenset(UUID(entry) for entry in entries)


def _blank(value: object) -> bool:
    return not isinstance(value, str) or not value.strip()


def web_route(user_id: UUID, settings: Mapping[str, str] | None = None) -> RouteChoice:
    """The route of one web chat turn (the module says how it is chosen).

    Args:
        user_id: The reader's account id, from the verified sign-in (`AuthenticatedUser.id`).
        settings: The environment to read; None is the process's.

    Returns:
        The choice. Never raises.
    """
    env = os.environ if settings is None else settings
    listed = False
    try:
        raw = env.get(ALLOW_SETTING)
        if _blank(raw):
            return GEMINI_CHOICE
        if not isinstance(user_id, UUID) or user_id not in _allowed(raw.strip()):
            return GEMINI_CHOICE
        listed = True
        if _blank(env.get(KEY_SETTING)):
            logger.warning("chat turn of an allow-listed account stopped: %s is not set", KEY_SETTING)
            return RouteChoice(route=GEMINI_APP_ROUTE, unavailable="no_key")
        try:
            models = claude_models.web_models(env)
        except ValueError:
            logger.warning(
                "chat turn of an allow-listed account stopped: %s names no preset", claude_models.PRESET_SETTING
            )
            return RouteChoice(route=GEMINI_APP_ROUTE, unavailable="settings")
        problems = claude_models.route_setting_problems(env, models)
        if problems:
            logger.warning(
                "chat turn of an allow-listed account stopped: the Claude route refuses %s", ", ".join(problems)
            )
            return RouteChoice(route=GEMINI_APP_ROUTE, unavailable="settings")
        if _Warm.failed and not _warm_again():
            logger.warning("chat turn of an allow-listed account stopped: the Claude route failed to load")
            return RouteChoice(route=GEMINI_APP_ROUTE, unavailable="warm_failed")
        logger.info("chat turn on claude (allow-listed)")
        route = Route(
            provider=CLAUDE, key_source="app", models=tuple((role, models[role]) for role in claude_models.ROLES)
        )
        return RouteChoice(route=route)
    except Exception as error:  # noqa: BLE001 - a routing fault must never cost an ordinary reader the turn
        if listed:
            logger.warning("chat routing failed (%s); the allow-listed account's turn stops", type(error).__name__)
            return RouteChoice(route=GEMINI_APP_ROUTE, unavailable="routing_failed")
        logger.warning("chat routing failed (%s); the turn runs on Gemini", type(error).__name__)
        return GEMINI_CHOICE


def chosen_standard(choice: RouteChoice) -> RouteChoice:
    """The choice for a turn whose request asks for the standard model (ADR-148): Gemini's route for an account on the
    allow-list, whatever its own route was; the choice unchanged for any other account, so the field can only move a
    listed account's turn to Gemini and never reaches Claude."""
    return STANDARD_CHOICE if choice.listed else choice


# The vendor a route's provider bills as (the usage rows' word): the chat provider `claude` is Anthropic's.
_VENDORS = {CLAUDE: "anthropic"}


def vendor_of(provider: str) -> str:
    """The vendor a route's provider bills as, the word a usage row and a stored reply use (GH #190 slice 7, S4)."""
    return _VENDORS.get(provider, provider)


def librarian_model_of(route: Route) -> str:
    """The model the route's Librarian runs on, as a stored reply names it (ADR-146): never an empty name.

    A Claude route that names its models (the web's) gives its own; one that does not (the eval's) gives what the eval's
    backend chose by the same rule (`core.claude_models.resolve` over the environment, as `claude_chat.models`).
    Gemini's is the Librarian's configured model (`services.model_for`), imported only when it is needed.
    """
    if route.provider == CLAUDE:
        return dict(route.models).get("librarian") or claude_models.resolve(os.environ)["librarian"]
    from agentic_librarian.agents.services import model_for  # noqa: PLC0415 - not on a plain turn's path

    return model_for("librarian")


def claude_in_use(settings: Mapping[str, str] | None = None) -> bool:
    """Whether an account may be routed to Claude at all: the list names one and the key is set. Never raises."""
    env = os.environ if settings is None else settings
    try:
        raw = env.get(ALLOW_SETTING)
        return not _blank(raw) and bool(_allowed(raw.strip())) and not _blank(env.get(KEY_SETTING))
    except Exception:  # noqa: BLE001
        return False


def _import_route() -> None:
    for name in _WARM_MODULES:
        importlib.import_module(name)


async def warm_claude(settings: Mapping[str, str] | None = None) -> None:
    """At start-up: load the Claude route's modules in a worker thread when the list is in use; nothing otherwise.

    A failure is logged by its class alone; every allow-listed account's turn then stops and asks (`warm_failed`) unless
    the second try on its first turn loads the route. Start-up never fails because of it.
    """
    if not claude_in_use(settings):
        return
    try:
        await asyncio.to_thread(_import_route)
    except Exception as error:  # noqa: BLE001 - never block or fail start-up on this
        _Warm.failed = True
        logger.warning(
            "could not load the Claude route at start-up (%s); allow-listed turns will stop and ask",
            type(error).__name__,
        )
