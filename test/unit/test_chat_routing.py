"""The web chat's routing (GH #190 slice 7): Gemini for every reader, Claude only for an account on the allow-list.

`chat.routing.web_route` is pure over the settings it is handed, so each rule is measured here on a plain mapping:
who is admitted, what voids the list, what is never read for a reader who is not on it, and that every fault is
Gemini. What a turn on either route then does is `test_api_chat_claude_route.py`'s.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator, Mapping
from uuid import UUID

import pytest

from agentic_librarian.chat import routing
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, Route
from agentic_librarian.core import claude_models

OWNER = UUID("0f1e2d3c-4b5a-4968-8776-655443322110")
OTHER = UUID("a0b1c2d3-e4f5-4a6b-8c7d-8e9f0a1b2c3d")
KEY = "sk-ant-api03-ROUTING-CANARY-NOT-A-KEY-55e1"
CLAUDE_ROUTE = Route(
    provider="claude",
    key_source="app",
    models=(
        ("librarian", "claude-haiku-5-5"),
        ("analyst", "claude-haiku-5-5"),
        ("critic", "claude-haiku-5-5"),
        ("explorer", "claude-haiku-5-5"),
    ),
)


@pytest.fixture(autouse=True)
def fresh_parse() -> Iterator[None]:
    parse = routing._allowed  # a test may replace it; the cache to clear is the module's own
    parse.cache_clear()
    routing._Warm.failed = False
    yield
    parse.cache_clear()
    routing._Warm.failed = False


class Reads(Mapping[str, str]):
    """Settings that remember every name looked up, so a test can say what was never read."""

    def __init__(self, values: dict[str, str]) -> None:
        self._values = values
        self.read: list[str] = []

    def __getitem__(self, name: str) -> str:
        self.read.append(name)
        return self._values[name]

    def get(self, name: str, default: object = None):  # type: ignore[override]
        self.read.append(name)
        return self._values.get(name, default)

    def __contains__(self, name: object) -> bool:
        self.read.append(str(name))
        return name in self._values

    def __iter__(self):
        raise AssertionError("routing must look settings up by name, never list them")

    def __len__(self) -> int:
        return len(self._values)


def _settings(allowed: str | None, **more: str) -> dict[str, str]:
    values = {routing.KEY_SETTING: KEY, **more}
    if allowed is not None:
        values[routing.ALLOW_SETTING] = allowed
    return values


# --- Who is admitted --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "allowed",
    [
        str(OWNER),
        str(OWNER).upper(),
        f"  {OWNER}  ",
        f"{OTHER},{OWNER}",
        f"{OTHER} , {OWNER}\n",
        f"{OWNER},{OWNER}",
    ],
    ids=["one", "upper", "spaces", "two", "two_spaced", "twice"],
)
def test_an_account_on_the_list_runs_on_claude_with_gemini_as_its_fallback(allowed: str) -> None:
    choice = routing.web_route(OWNER, _settings(allowed))

    assert choice == routing.RouteChoice(route=CLAUDE_ROUTE, fallback=GEMINI_APP_ROUTE)


@pytest.mark.parametrize(
    "allowed",
    [None, "", "   ", "\n", str(OTHER)],
    ids=["unset", "empty", "spaces", "newline", "another_account"],
)
def test_without_the_account_on_the_list_the_turn_is_geminis_exactly(allowed: str | None) -> None:
    assert routing.web_route(OWNER, _settings(allowed)) is routing.GEMINI_CHOICE
    assert routing.RouteChoice(route=GEMINI_APP_ROUTE, fallback=None, unavailable=None) == routing.GEMINI_CHOICE


# A list with one entry that is not exactly an account id in its canonical form is ignored as a whole: the owner's
# valid id beside it does not get through, and no spelling of an id that `uuid.UUID` would also read gets through.
_NOT_AN_ID = [
    f"{{{OWNER}}}",  # braces
    f"urn:uuid:{OWNER}",
    OWNER.hex,  # 32 digits, no hyphens
    str(OWNER)[:-1],  # one short
    f"{OWNER}0",  # one long
    str(OWNER).replace("-", "", 1),
    str(OWNER).replace("a", "g"),
    "",  # an empty entry: a stray comma
    "reader@example.test",
    "*",
    "all",
    f"{OWNER};{OTHER}",
    f"{OWNER} {OTHER}",
    f'"{OWNER}"',
    str(OWNER).replace("-", "‐"),  # a Unicode hyphen
    str(OWNER).replace("0", "٠"),  # an Arabic-Indic zero, which int() and isdigit() accept
]


@pytest.mark.parametrize("entry", _NOT_AN_ID)
def test_one_entry_that_is_not_an_account_id_voids_the_whole_list(entry: str, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    allowed = f"{OWNER},{entry}"

    assert routing.web_route(OWNER, _settings(allowed)) is routing.GEMINI_CHOICE
    assert routing.web_route(OTHER, _settings(allowed)) is routing.GEMINI_CHOICE
    assert "the list is ignored" in caplog.text
    # The warning names a count, never the list, an entry or the reader.
    for leaked in (str(OWNER), OWNER.hex, str(OTHER), entry.strip() or "\x00"):
        assert leaked not in caplog.text


@pytest.mark.parametrize("entry", [e for e in _NOT_AN_ID if e])
def test_a_spelling_alone_is_no_account_id_either(entry: str) -> None:
    """Without the valid id beside it: a list of that spelling alone admits nobody, the owner included."""
    assert routing.web_route(OWNER, _settings(entry)) is routing.GEMINI_CHOICE


def test_the_id_compared_is_the_verified_account_id_and_nothing_spelled_like_it() -> None:
    allowed = _settings(str(OWNER))

    assert routing.web_route(str(OWNER), allowed) is routing.GEMINI_CHOICE  # type: ignore[arg-type]
    assert routing.web_route(OWNER.hex, allowed) is routing.GEMINI_CHOICE  # type: ignore[arg-type]
    assert routing.web_route(None, allowed) is routing.GEMINI_CHOICE  # type: ignore[arg-type]


def test_a_changed_list_is_read_anew() -> None:
    assert routing.web_route(OWNER, _settings(str(OWNER))).route == CLAUDE_ROUTE
    assert routing.web_route(OWNER, _settings(str(OTHER))) is routing.GEMINI_CHOICE
    assert routing.web_route(OWNER, _settings(f"{OWNER},x")) is routing.GEMINI_CHOICE
    assert routing.web_route(OWNER, _settings(str(OWNER))).route == CLAUDE_ROUTE


# --- What is never read -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("allowed", [None, "", str(OTHER), f"{OWNER},nope"], ids=["unset", "blank", "other", "void"])
def test_for_a_reader_not_on_the_list_nothing_but_the_list_is_read(allowed: str | None) -> None:
    settings = Reads(_settings(allowed, CLAUDE_WEB_MODEL="claude-opus-5-5", CLAUDE_THINKING="on"))

    assert routing.web_route(OWNER, settings) is routing.GEMINI_CHOICE
    assert set(settings.read) == {routing.ALLOW_SETTING}
    assert routing.KEY_SETTING not in settings.read


def test_for_an_account_on_the_list_the_key_is_read_for_its_presence_only() -> None:
    settings = Reads(_settings(str(OWNER)))

    choice = routing.web_route(OWNER, settings)

    assert routing.KEY_SETTING in settings.read
    assert KEY not in repr(choice) and KEY not in repr(choice.route)
    assert [name for name in vars(choice.route) if "key" in name] == ["key_source"]


# --- An account on the list that cannot run on Claude -------------------------------------------------------------


@pytest.mark.parametrize("key", [None, "", "   "], ids=["unset", "empty", "spaces"])
def test_no_key_is_gemini_saying_why(key: str | None, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    settings = {routing.ALLOW_SETTING: str(OWNER)}
    if key is not None:
        settings[routing.KEY_SETTING] = key

    choice = routing.web_route(OWNER, settings)

    assert choice == routing.RouteChoice(route=GEMINI_APP_ROUTE, unavailable="no_key")
    assert str(OWNER) not in caplog.text


@pytest.mark.parametrize(
    "more",
    [
        {"CLAUDE_WEB_MODEL": "gemini-3.5-flash-lite"},
        {"CLAUDE_WEB_MODEL": "claude-fable-5-2"},
        {"CLAUDE_WEB_MODEL": "claude-haiku"},
        {"ANTHROPIC_LOG": "debug"},
        {"CLAUDE_THINKING": "sometimes"},
        {"CLAUDE_PROMPT_CACHE": "1"},
        {"CLAUDE_MAX_OUTPUT_TOKENS": "lots"},
        {"CLAUDE_MAX_OUTPUT_TOKENS": "4096"},
        {"CLAUDE_MAX_OUTPUT_TOKENS": "9000", "CLAUDE_THINKING": "on"},
        {"CLAUDE_MAX_OUTPUT_TOKENS": "9000", "CLAUDE_WEB_MODEL": "claude-sonnet-5-5"},
    ],
    ids=lambda more: ",".join(f"{k}={v}" for k, v in more.items()),
)
def test_a_setting_the_route_would_refuse_is_gemini_saying_why_without_its_value(more: dict, caplog) -> None:
    caplog.set_level(logging.DEBUG)

    choice = routing.web_route(OWNER, _settings(str(OWNER), **more))

    assert choice == routing.RouteChoice(route=GEMINI_APP_ROUTE, unavailable="settings")
    for value in (v for v in more.values() if len(v) > 2):  # not "on" or "1", which any sentence may hold
        assert value not in caplog.text


def test_the_web_model_setting_picks_every_roles_model_and_the_agents_settings_are_never_read() -> None:
    settings = Reads(
        _settings(
            str(OWNER),
            CLAUDE_WEB_MODEL="claude-sonnet-5-5",
            LIBRARIAN_MODEL="gemini-3.5-flash-lite",
            GEMINI_MODEL="gemini-3.1-flash-lite",
        )
    )

    choice = routing.web_route(OWNER, settings)

    assert dict(choice.route.models) == dict.fromkeys(claude_models.ROLES, "claude-sonnet-5-5")
    assert not {"LIBRARIAN_MODEL", "ANALYST_MODEL", "CRITIC_MODEL", "GEMINI_MODEL"} & set(settings.read)


def test_a_failed_warm_up_is_gemini_saying_why() -> None:
    routing._Warm.failed = True

    assert routing.web_route(OWNER, _settings(str(OWNER))) == routing.RouteChoice(
        route=GEMINI_APP_ROUTE, unavailable="warm_failed"
    )
    assert routing.web_route(OTHER, _settings(str(OWNER))) is routing.GEMINI_CHOICE


def test_anything_raised_while_routing_is_gemini(monkeypatch, caplog) -> None:
    def broken(_raw: str) -> frozenset:
        raise RuntimeError(f"parse fault holding {OWNER}")

    monkeypatch.setattr(routing, "_allowed", broken)
    caplog.set_level(logging.DEBUG)

    assert routing.web_route(OWNER, _settings(str(OWNER))) is routing.GEMINI_CHOICE
    assert "RuntimeError" in caplog.text and str(OWNER) not in caplog.text


# --- One rule with the route's own refusals ------------------------------------------------------------------------


_GRID = [
    {},
    {"CLAUDE_THINKING": "on"},
    {"CLAUDE_THINKING": "OFF "},
    {"CLAUDE_THINKING": "yes"},
    {"CLAUDE_PROMPT_CACHE": "off"},
    {"CLAUDE_PROMPT_CACHE": "true"},
    {"CLAUDE_MAX_OUTPUT_TOKENS": "8192"},
    {"CLAUDE_MAX_OUTPUT_TOKENS": "8191"},
    {"CLAUDE_MAX_OUTPUT_TOKENS": " 20000 "},
    {"CLAUDE_MAX_OUTPUT_TOKENS": "16384", "CLAUDE_THINKING": "on"},
    {"CLAUDE_MAX_OUTPUT_TOKENS": "16383", "CLAUDE_THINKING": "on"},
    {"CLAUDE_MAX_OUTPUT_TOKENS": "-1"},
    {"CLAUDE_MAX_OUTPUT_TOKENS": "1e5"},
]


@pytest.mark.parametrize("model", ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5"])
@pytest.mark.parametrize("more", _GRID, ids=lambda more: ",".join(f"{k}={v}" for k, v in more.items()) or "none")
def test_routing_refuses_exactly_what_the_claude_backend_would_refuse_to_open(
    model: str, more: dict, monkeypatch
) -> None:
    """Routing reads the route's rules without loading the route; this ties the two, so the web's choice of Gemini
    for bad settings and the backend's refusal cannot drift apart."""
    from agentic_librarian.agents.claude_chat import ClaudeChatBackend
    from agentic_librarian.chat.backend import TurnRequest

    for name in (*more, "CLAUDE_THINKING", "CLAUDE_PROMPT_CACHE", "CLAUDE_MAX_OUTPUT_TOKENS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in more.items():
        monkeypatch.setenv(name, value)
    settings = _settings(str(OWNER), CLAUDE_WEB_MODEL=model, **more)
    route = Route("claude", "app", models=tuple((role, model) for role in claude_models.ROLES))
    request = TurnRequest(user_id=str(OWNER), session_id=OWNER.hex, history=[], on_event=None, route=route)

    try:
        asyncio.run(ClaudeChatBackend(api_key=KEY).open(request))
        backend_opens = True
    except ValueError:
        backend_opens = False

    assert (routing.web_route(OWNER, settings).route.provider == "claude") is backend_opens


# --- The warm-up ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("settings", "in_use"),
    [
        ({}, False),
        ({routing.ALLOW_SETTING: str(OWNER)}, False),
        ({routing.KEY_SETTING: KEY}, False),
        ({routing.ALLOW_SETTING: f"{OWNER},bad", routing.KEY_SETTING: KEY}, False),
        ({routing.ALLOW_SETTING: str(OWNER), routing.KEY_SETTING: KEY}, True),
    ],
    ids=["nothing", "no_key", "no_list", "void_list", "both"],
)
def test_the_route_is_loaded_at_start_up_only_with_a_list_and_a_key(settings: dict, in_use: bool, monkeypatch) -> None:
    loaded: list[str] = []
    monkeypatch.setattr(routing.importlib, "import_module", lambda name: loaded.append(name))

    asyncio.run(routing.warm_claude(settings))

    assert routing.claude_in_use(settings) is in_use
    assert loaded == (list(routing._WARM_MODULES) if in_use else [])


def test_a_failed_warm_up_never_fails_start_up(monkeypatch, caplog) -> None:
    def broken(name: str) -> None:
        raise ImportError(f"no module holding {KEY}")

    monkeypatch.setattr(routing.importlib, "import_module", broken)
    caplog.set_level(logging.DEBUG)

    asyncio.run(routing.warm_claude({routing.ALLOW_SETTING: str(OWNER), routing.KEY_SETTING: KEY}))

    assert routing._Warm.failed is True
    assert "ImportError" in caplog.text and KEY not in caplog.text
