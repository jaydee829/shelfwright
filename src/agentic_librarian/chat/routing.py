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

**A reader's own Claude key (GH #192 slice 3, ADR-151)** comes first, and only while `CLAUDE_OWN_KEYS=enabled` (off,
nothing of a key is read; the steps above are today's exactly). Then the reader's `anthropic` row is read (slice 2's
column-explicit status read, never the ciphertext): no row, or the key switched off, and the steps above decide as
before (an allow-listed account keeps the app's key). A row that cannot be read stops the turn for every reader
(`key_unread`): nobody can tell whether a key is on, and no other model answers without the reader's press. A key
switched on wins over the list: marked "not working", the turn stops with the stored kind; a preset that is not
offered, a setting the route refuses or a failed warm-up stop it too; otherwise the route is the reader's key with the
preset's models, and `turn_hold` gives the stream what it needs to count the turn: the stream, once it runs, takes the
turn's place under the reader's cap and Shelfwright's bound of 200 with `take_place` (one database transaction under
the reader's advisory lock: exact across instances; at either limit the turn stops as `daily_cap`), and gives it back
with `give_back` when no call was sent. Every one of those stops happens before any key is opened or any vendor is
asked: the key is opened by the Claude backend, last. A fault after the row was found switched on stops (`key_state`):
the reader's key is never used uncounted.

A request for the standard model (the reader pressed the button after a stopped turn) is applied to the choice
afterwards by `chosen_standard`: it moves a listed account, or a reader whose own key is on, to Gemini and changes
nothing for anyone else.

Anything raised before the reader is known to be on the list is Gemini: a routing fault must never cost an ordinary
reader the turn. Raised after it, the choice is `unavailable` (`routing_failed`). Logs name a reason and a count, never
the list, an entry, the reader's id, a setting's value or the key; only the key's presence is read here. Standard
library and `core.claude_models` at import; `api.claude_key` (the reader's row) and `core.budgets` (the own-key count)
only inside the own-key steps, with the gate on. Never the key store: this module opens no key. With the list empty and
the gate off nothing of the Claude route is loaded (fresh-process tests measure it).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import importlib
import logging
import os
import re
import threading
from collections.abc import Iterator, Mapping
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

Unavailable = Literal[
    "no_key", "settings", "warm_failed", "routing_failed", "key_marked", "daily_cap", "key_state", "key_unread"
]

# A reader's own key (GH #192): the feature gate, as `api.claude_key.own_keys_on` reads it (a test ties the two).
OWN_KEYS_SETTING = "CLAUDE_OWN_KEYS"
# Shelfwright's own bound of own-key turns a day per reader, over the reader's own cap (owner's decision 5, 31 Dec).
DAILY_BOUND = 200
# The kinds a marked key stops with: what the vendor said about the key itself (slice 2's `KEY_FINDINGS`).
KEY_KINDS = frozenset({"key_invalid", "key_no_permission", "no_credit", "spend_limit"})
# The route of a turn of a reader's own key that stopped at routing: nothing is opened on it (`run_turn` raises first);
# it says whose key the stop is about.
READER_STOP_ROUTE = Route(provider=CLAUDE, key_source="reader")


@dataclass(frozen=True)
class RouteChoice:
    """The route of one web turn, and for an allow-listed account why it is not Claude's.

    Attributes:
        route: The route the turn runs on.
        unavailable: For an allow-listed account whose Claude route cannot be used, why; the turn stops and asks.
            None otherwise.
        standard: True when an allow-listed reader asked for the standard model for this turn.
        stop_kind: For a turn that stops at routing, the kind it stops with: `unavailable`, or for a reader's own key
            the marked key's stored kind or `daily_cap`. None when the turn runs.
        daily_cap: On a reader's own key, the reader's cap, for `turn_hold`.
    """

    route: Route
    unavailable: Unavailable | None = None
    standard: bool = False
    stop_kind: str | None = None
    daily_cap: int | None = None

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
    own = _own_key_choice(user_id, env)
    if own is not None:
        return own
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


def own_keys_on(settings: Mapping[str, str] | None = None) -> bool:
    """The own-key feature gate: `CLAUDE_OWN_KEYS=enabled` (surrounding whitespace stripped), nothing else."""
    env = os.environ if settings is None else settings
    value = env.get(OWN_KEYS_SETTING)
    return isinstance(value, str) and value.strip() == "enabled"


def _stop(reason: Unavailable, kind: str = "unavailable") -> RouteChoice:
    return RouteChoice(route=READER_STOP_ROUTE, unavailable=reason, stop_kind=kind)


def _own_key_choice(user_id: UUID, env: Mapping[str, str]) -> RouteChoice | None:
    """The choice for a reader whose own key is switched on, or None to decide as before. Never raises."""
    try:
        if not own_keys_on(env) or not isinstance(user_id, UUID):
            return None
        from agentic_librarian.api import claude_key  # noqa: PLC0415 - only with the gate on

        row = claude_key.rows.read(user_id)
    except Exception as error:  # noqa: BLE001 - whose key is on is unknown: stop and ask, never answer elsewhere
        logger.warning("own key routing could not read the key's row (%s); the turn stops", type(error).__name__)
        return _stop("key_unread", "key_unread")
    if row is None or row.enabled is not True:
        return None
    try:
        if row.status == claude_key.NOT_WORKING:
            kind = row.status_reason if row.status_reason in KEY_KINDS else "unavailable"
            logger.warning("chat turn on a reader's own key stopped: the key is marked not working (%s)", kind)
            return _stop("key_marked", kind)
        preset = row.preset or claude_key.DEFAULT_PRESET
        if preset not in claude_key.OFFERED_PRESETS:
            logger.warning("chat turn on a reader's own key stopped: its preset is not offered")
            return _stop("key_state")
        models = claude_models.preset_models(preset)
        problems = claude_models.route_setting_problems(env, models)
        if problems:
            logger.warning("chat turn on a reader's own key stopped: the Claude route refuses %s", ", ".join(problems))
            return _stop("settings")
        if _Warm.failed and not _warm_again():
            logger.warning("chat turn on a reader's own key stopped: the Claude route failed to load")
            return _stop("warm_failed")
        route = Route(
            provider=CLAUDE, key_source="reader", models=tuple((role, models[role]) for role in claude_models.ROLES)
        )
        cap = row.daily_cap if row.daily_cap is not None else claude_key.DEFAULT_CAP
        return RouteChoice(route=route, daily_cap=cap)
    except Exception as error:  # noqa: BLE001 - the key is on: never answered elsewhere without asking
        logger.warning("own key routing failed after the key was found on (%s); the turn stops", type(error).__name__)
        return _stop("key_state")


@dataclass
class TurnHold:
    """A turn on a reader's own key, for the stream to count under the reader's cap (`take_place`, `give_back`).

    Attributes:
        user_id: The reader.
        turn_id: The turn's id (the plan's), which its placeholder row and its real usage rows share.
        limit: The reader's cap, at most `DAILY_BOUND`.
        placed: Whether the placeholder row is written.
        sent: Whether a request went to the vendor (set by the backend right before the first send): from then on the
            turn counts, whether or not an answer came back.
    """

    user_id: UUID
    turn_id: UUID
    limit: int
    placed: bool = False
    sent: bool = False

    def note_sent(self) -> None:
        self.sent = True


def turn_hold(choice: RouteChoice, user_id: UUID, turn_id: UUID) -> TurnHold | None:
    """The hold of a turn about to run on a reader's own key; None for every other choice. Reads nothing."""
    if choice.route.key_source != "reader" or choice.unavailable is not None:
        return None
    cap = choice.daily_cap if choice.daily_cap is not None else DAILY_BOUND
    return TurnHold(user_id=user_id, turn_id=turn_id, limit=min(cap, DAILY_BOUND))


# How long a second message of the same reader on this instance waits for the first one's hold before it stops: at most
# one pooled connection per reader per instance waits on the database's lock (`budgets.LOCK_TIMEOUT_MS`).
HOLD_WAIT_SECONDS = 5.0


class _ReaderLocks:
    """One `threading.Lock` per reader with a hold in progress on this instance. An entry is made by the first caller and
    removed by the last one to leave (holder or waiter), so the map holds only readers who are counting right now."""

    guard = threading.Lock()
    entries: dict[UUID, list] = {}  # noqa: RUF012 - reader -> [lock, callers inside]

    @classmethod
    @contextlib.contextmanager
    def one_at_a_time(cls, user_id: UUID, timeout: float) -> Iterator[bool]:
        with cls.guard:
            entry = cls.entries.setdefault(user_id, [threading.Lock(), 0])
            entry[1] += 1
        got = entry[0].acquire(timeout=timeout)
        try:
            yield got
        finally:
            if got:
                entry[0].release()
            with cls.guard:
                entry[1] -= 1
                if entry[1] == 0:
                    del cls.entries[user_id]


def take_place(hold: TurnHold) -> tuple[Unavailable, str] | None:
    """Take the turn's place under the reader's cap: one database transaction (`budgets.hold_own_key_turn`), so call it
    in a worker thread.

    A second message of the same reader on this instance waits here, in process, for up to `HOLD_WAIT_SECONDS`, and
    opens no database session meanwhile; past it, it stops like a failed count.

    Returns:
        None when the turn may run (its placeholder is written); `("daily_cap", "daily_cap")` at the reader's cap or the
        bound; `("key_state", "unavailable")` when counting failed, the database's lock timed out or the wait here did
        (the cap fails closed). Never raises.
    """
    try:
        from agentic_librarian.core import budgets  # noqa: PLC0415 - only for a reader's own key

        with _ReaderLocks.one_at_a_time(hold.user_id, HOLD_WAIT_SECONDS) as got:
            if not got:
                logger.warning("chat turn on a reader's own key stopped: another of their messages was being counted")
                return ("key_state", "unavailable")
            placed = budgets.hold_own_key_turn(hold.user_id, hold.turn_id, hold.limit)
    except Exception as error:  # noqa: BLE001 - the cap protects the reader's money: it fails closed
        logger.warning("own key routing could not count today's turns (%s); the turn stops", type(error).__name__)
        return ("key_state", "unavailable")
    if not placed:
        logger.warning("chat turn on a reader's own key stopped: the key's daily limit is reached")
        return ("daily_cap", "daily_cap")
    hold.placed = True
    logger.info("chat turn on claude (own key)")
    return None


def give_back(hold: TurnHold) -> None:
    """When the turn has ended: its placeholder is deleted unless a request was sent, so a turn that sent nothing does
    not count; one that sent a request counts once, by its placeholder and its real rows alike. Never raises."""
    if not hold.placed or hold.sent:
        return
    try:
        from agentic_librarian.core import budgets  # noqa: PLC0415

        budgets.drop_own_key_turn_hold(hold.user_id, hold.turn_id)
        hold.placed = False
    except Exception as error:  # noqa: BLE001 - it then counts one turn: errs toward the reader's cap
        logger.warning("could not give back an own-key turn's place (%s); it counts one turn", type(error).__name__)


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
    """At start-up: load the Claude route's modules in a worker thread when the list is in use or a reader's own key may
    be (`CLAUDE_OWN_KEYS=enabled`); nothing otherwise.

    A failure is logged by its class alone; every allow-listed account's turn then stops and asks (`warm_failed`) unless
    the second try on its first turn loads the route. Start-up never fails because of it.
    """
    if not claude_in_use(settings) and not own_keys_on(settings):
        return
    try:
        await asyncio.to_thread(_import_route)
    except Exception as error:  # noqa: BLE001 - never block or fail start-up on this
        _Warm.failed = True
        logger.warning(
            "could not load the Claude route at start-up (%s); allow-listed turns will stop and ask",
            type(error).__name__,
        )
