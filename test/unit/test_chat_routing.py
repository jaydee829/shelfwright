"""The web chat's routing (GH #190 slice 7): Gemini for every reader, Claude only for an account on the allow-list.

`chat.routing.web_route` is pure over the settings it is handed, so each rule is measured here on a plain mapping:
who is admitted, what voids the list, what is never read for a reader who is not on it, that a fault before the reader
is known to be listed is Gemini, and that a listed account whose route cannot be used is told why (the turn stops and
asks, ADR-148). What a turn on either route then does is `test_api_chat_claude_route.py`'s and
`test_api_chat_claude_fallback.py`'s.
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
    routing._Warm.failed = routing._Warm.retried = False
    yield
    parse.cache_clear()
    routing._Warm.failed = routing._Warm.retried = False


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
def test_an_account_on_the_list_runs_on_claude_with_no_other_route_named(allowed: str) -> None:
    choice = routing.web_route(OWNER, _settings(allowed))

    assert choice == routing.RouteChoice(route=CLAUDE_ROUTE) and choice.listed


@pytest.mark.parametrize(
    "allowed",
    [None, "", "   ", "\n", str(OTHER)],
    ids=["unset", "empty", "spaces", "newline", "another_account"],
)
def test_without_the_account_on_the_list_the_turn_is_geminis_exactly(allowed: str | None) -> None:
    assert routing.web_route(OWNER, _settings(allowed)) is routing.GEMINI_CHOICE
    assert routing.chosen_standard(routing.web_route(OWNER, _settings(allowed))) is routing.GEMINI_CHOICE
    assert routing.RouteChoice(route=GEMINI_APP_ROUTE, unavailable=None, standard=False) == routing.GEMINI_CHOICE
    assert not routing.GEMINI_CHOICE.listed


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
    settings = Reads(_settings(allowed, CLAUDE_WEB_PRESET="best", CLAUDE_THINKING="on"))

    assert routing.web_route(OWNER, settings) is routing.GEMINI_CHOICE
    # GH #192: the own-key gate is read first (unset here: nothing of a key is read; test_own_key_routing.py).
    assert set(settings.read) == {routing.OWN_KEYS_SETTING, routing.ALLOW_SETTING}
    assert routing.KEY_SETTING not in settings.read


def test_a_route_has_no_field_for_a_key_but_whose_key_pays() -> None:
    import dataclasses

    assert [f.name for f in dataclasses.fields(Route) if "key" in f.name.lower()] == ["key_source"]
    assert [f.name for f in dataclasses.fields(routing.RouteChoice) if "key" in f.name.lower()] == []


def test_for_an_account_on_the_list_the_key_is_read_for_its_presence_only() -> None:
    settings = Reads(_settings(str(OWNER)))

    choice = routing.web_route(OWNER, settings)

    assert routing.KEY_SETTING in settings.read
    assert KEY not in repr(choice) and KEY not in repr(choice.route)
    assert [name for name in vars(choice.route) if "key" in name] == ["key_source"]


# --- An account on the list that cannot run on Claude -------------------------------------------------------------


@pytest.mark.parametrize("key", [None, "", "   "], ids=["unset", "empty", "spaces"])
def test_no_key_stops_the_turn_saying_why(key: str | None, caplog) -> None:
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
        {"CLAUDE_WEB_PRESET": "Balanced"},
        {"CLAUDE_WEB_PRESET": "BALANCED"},
        {"CLAUDE_WEB_PRESET": " Best\n"},
        {"CLAUDE_WEB_PRESET": "economy,best"},
        {"CLAUDE_WEB_PRESET": "economy\u200b"},  # a zero-width space is no whitespace: still refused
        {"CLAUDE_WEB_PRESET": "\ufeffeconomy"},  # nor a byte-order mark
        {"CLAUDE_WEB_PRESET": "standard"},
        {"CLAUDE_WEB_PRESET": "claude-haiku-5-5"},
        {"CLAUDE_WEB_PRESET": "gemini-3.5-flash-lite"},
        {"ANTHROPIC_LOG": "debug"},
        {"CLAUDE_THINKING": "sometimes"},
        {"CLAUDE_PROMPT_CACHE": "1"},
        {"CLAUDE_MAX_OUTPUT_TOKENS": "lots"},
        {"CLAUDE_MAX_OUTPUT_TOKENS": "4096"},
        {"CLAUDE_MAX_OUTPUT_TOKENS": "9000", "CLAUDE_THINKING": "on"},
        {"CLAUDE_MAX_OUTPUT_TOKENS": "9000", "CLAUDE_WEB_PRESET": "balanced"},
        {"CLAUDE_MAX_OUTPUT_TOKENS": "\u00b2"},  # a superscript two: `isdigit` takes it, `int` does not
        {"CLAUDE_MAX_OUTPUT_TOKENS": "\u0661\u0662"},  # Arabic-Indic digits: 12, under the floor
    ],
    ids=lambda more: ",".join(f"{k}={v}" for k, v in more.items()),
)
def test_a_setting_the_route_would_refuse_stops_the_turn_saying_why_without_its_value(more: dict, caplog) -> None:
    caplog.set_level(logging.DEBUG)

    choice = routing.web_route(OWNER, _settings(str(OWNER), **more))

    assert choice == routing.RouteChoice(route=GEMINI_APP_ROUTE, unavailable="settings")
    for value in (v for v in more.values() if len(v) > 2):  # not "on" or "1", which any sentence may hold
        assert value not in caplog.text


# The owner's three presets, as the design writes them (decision 4 and question 4 of 2026-12-16): "Balanced":
# Librarian and Critic on Claude Sonnet 5.5, Analyst and Explorer on Claude Haiku 5.5. "Best": Claude Opus 5.5 for
# Librarian and Critic (the Analyst and Explorer as in Balanced). "Economy": Claude Haiku 5.5 for all four.
DESIGN_PRESETS = {
    "economy": {"librarian": "claude-haiku-5-5", "analyst": "claude-haiku-5-5", "critic": "claude-haiku-5-5",
                "explorer": "claude-haiku-5-5"},
    "balanced": {"librarian": "claude-sonnet-5-5", "analyst": "claude-haiku-5-5", "critic": "claude-sonnet-5-5",
                 "explorer": "claude-haiku-5-5"},
    "best": {"librarian": "claude-opus-5-5", "analyst": "claude-haiku-5-5", "critic": "claude-opus-5-5",
             "explorer": "claude-haiku-5-5"},
}  # fmt: skip


def test_the_presets_are_the_designs_three_on_models_the_route_runs() -> None:
    assert claude_models.PRESETS == DESIGN_PRESETS
    for name, models in claude_models.PRESETS.items():
        assert tuple(models) == claude_models.ROLES, name
        assert set(models.values()) <= claude_models.ACCEPTED_MODELS, name
        assert claude_models.check_models(models) == models
    assert claude_models.WEB_PRESET == "economy"  # until the comparison decides; the design's default is Balanced


@pytest.mark.parametrize(
    ("preset", "picked"),
    [
        (None, "economy"),
        ("", "economy"),
        ("   ", "economy"),
        ("economy", "economy"),
        ("balanced", "balanced"),
        ("best", "best"),
        # Stripped, as the list is (a pasted Variable keeps its newline), and not lower-cased.
        ("economy\n", "economy"),
        (" best ", "best"),
        ("balanced\r\n", "balanced"),
    ],
)
def test_the_preset_setting_picks_each_roles_model_and_the_agents_settings_are_never_read(
    preset: str | None, picked: str
) -> None:
    more = {} if preset is None else {"CLAUDE_WEB_PRESET": preset}
    settings = Reads(
        _settings(str(OWNER), LIBRARIAN_MODEL="gemini-3.5-flash-lite", GEMINI_MODEL="gemini-3.1-flash-lite", **more)
    )

    choice = routing.web_route(OWNER, settings)

    assert dict(choice.route.models) == DESIGN_PRESETS[picked]
    assert [role for role, _model in choice.route.models] == list(claude_models.ROLES)
    assert not {"LIBRARIAN_MODEL", "ANALYST_MODEL", "CRITIC_MODEL", "GEMINI_MODEL"} & set(settings.read)


def test_the_claude_path_logs_no_account_id(caplog) -> None:
    caplog.set_level(logging.DEBUG)

    assert routing.web_route(OWNER, _settings(f"{OTHER},{OWNER}")).route.provider == "claude"

    text = caplog.text + repr([(r.msg, r.args, r.getMessage()) for r in caplog.records])
    assert "chat turn on claude" in text
    for leaked in (str(OWNER), OWNER.hex, str(OTHER), OTHER.hex):
        assert leaked not in text


def test_a_failed_warm_up_is_tried_once_more_on_the_first_listed_turn_then_stops_saying_why(monkeypatch) -> None:
    routing._Warm.failed = True
    tried: list[str] = []

    def broken(name: str) -> None:
        tried.append(name)
        raise ImportError("still broken")

    monkeypatch.setattr(routing.importlib, "import_module", broken)

    assert routing.web_route(OTHER, _settings(str(OWNER))) is routing.GEMINI_CHOICE
    assert tried == []  # a reader not on the list never sets it off
    for _ in range(3):
        assert routing.web_route(OWNER, _settings(str(OWNER))) == routing.RouteChoice(
            route=GEMINI_APP_ROUTE, unavailable="warm_failed"
        )
    assert len(tried) == 1  # one more try, not one a turn


@pytest.mark.parametrize("loads", [True, False], ids=["loads", "fails"])
def test_listed_turns_that_overlap_the_second_try_wait_for_it_and_take_its_answer(monkeypatch, loads: bool) -> None:
    """Three listed turns at once after a failed start-up: one import, and all three get what it gave."""
    import threading
    import time

    routing._Warm.failed = True
    imports: list[str] = []
    started = threading.Event()

    def slow_import(name: str) -> None:
        imports.append(name)
        started.set()
        time.sleep(0.3)
        if not loads:
            raise ImportError("still broken")

    monkeypatch.setattr(routing.importlib, "import_module", slow_import)
    choices: list = []

    def turn() -> None:
        choices.append(routing.web_route(OWNER, _settings(str(OWNER))))

    first = threading.Thread(target=turn)
    first.start()
    assert started.wait(5)  # the retry is under way; the other two arrive while it runs
    others = [threading.Thread(target=turn) for _ in range(2)]
    for thread in others:
        thread.start()
    for thread in (first, *others):
        thread.join(10)

    assert imports[:1] == [routing._WARM_MODULES[0]] and len(imports) == (len(routing._WARM_MODULES) if loads else 1)
    expected = (
        routing.RouteChoice(route=CLAUDE_ROUTE)
        if loads
        else routing.RouteChoice(route=GEMINI_APP_ROUTE, unavailable="warm_failed")
    )
    assert choices == [expected] * 3


def test_a_second_try_that_loads_the_route_puts_the_listed_account_back_on_claude(monkeypatch) -> None:
    routing._Warm.failed = True
    loaded: list[str] = []
    monkeypatch.setattr(routing.importlib, "import_module", loaded.append)

    assert routing.web_route(OWNER, _settings(str(OWNER))).route == CLAUDE_ROUTE
    assert loaded == list(routing._WARM_MODULES) and routing._Warm.failed is False


def test_anything_raised_before_the_reader_is_known_to_be_listed_is_gemini(monkeypatch, caplog) -> None:
    def broken(_raw: str) -> frozenset:
        raise RuntimeError(f"parse fault holding {OWNER}")

    monkeypatch.setattr(routing, "_allowed", broken)
    caplog.set_level(logging.DEBUG)

    assert routing.web_route(OWNER, _settings(str(OWNER))) is routing.GEMINI_CHOICE
    assert routing.chosen_standard(routing.web_route(OWNER, _settings(str(OWNER)))) is routing.GEMINI_CHOICE
    assert "RuntimeError" in caplog.text and str(OWNER) not in caplog.text


def test_anything_raised_after_the_reader_is_known_to_be_listed_stops_the_turn(monkeypatch, caplog) -> None:
    """ADR-148: an allow-listed account is never answered on Gemini without being asked, a routing fault included."""

    def broken(_env):
        raise RuntimeError(f"preset fault holding {OWNER} {KEY}")

    monkeypatch.setattr(claude_models, "web_models", broken)
    caplog.set_level(logging.DEBUG)

    choice = routing.web_route(OWNER, _settings(str(OWNER)))

    assert choice == routing.RouteChoice(route=GEMINI_APP_ROUTE, unavailable="routing_failed") and choice.listed
    assert routing.web_route(OTHER, _settings(str(OWNER))) is routing.GEMINI_CHOICE
    assert "RuntimeError" in caplog.text and str(OWNER) not in caplog.text and KEY not in caplog.text


@pytest.mark.parametrize(
    "more",
    [{}, {routing.KEY_SETTING: ""}, {"CLAUDE_WEB_PRESET": "Best"}],
    ids=["claude_ready", "no_key", "bad_preset"],
)
def test_asking_for_the_standard_model_moves_a_listed_account_to_gemini_whatever_its_route(more: dict) -> None:
    choice = routing.chosen_standard(routing.web_route(OWNER, _settings(str(OWNER), **more)))

    assert choice is routing.STANDARD_CHOICE and choice.route == GEMINI_APP_ROUTE and choice.listed
    assert choice.unavailable is None and choice.standard


def test_asking_for_the_standard_model_changes_nothing_for_an_account_not_listed() -> None:
    assert routing.chosen_standard(routing.GEMINI_CHOICE) is routing.GEMINI_CHOICE
    assert routing.chosen_standard(routing.web_route(OTHER, _settings(str(OWNER)))) is routing.GEMINI_CHOICE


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
    {"CLAUDE_MAX_OUTPUT_TOKENS": "\u00b2"},
    {"CLAUDE_MAX_OUTPUT_TOKENS": "\u0661\u0666\u0663\u0668\u0664"},  # 16384 in Arabic-Indic digits
]


@pytest.mark.parametrize("preset", ["economy", "balanced", "best"])
@pytest.mark.parametrize("more", _GRID, ids=lambda more: ",".join(f"{k}={v}" for k, v in more.items()) or "none")
def test_routing_refuses_exactly_what_the_claude_backend_would_refuse_to_open(
    preset: str, more: dict, monkeypatch
) -> None:
    """Routing reads the route's rules without loading the route; this ties the two, so the web's choice of Gemini
    for bad settings and the backend's refusal cannot drift apart."""
    from agentic_librarian.agents.claude_chat import ClaudeChatBackend
    from agentic_librarian.chat.backend import TurnRequest

    for name in (*more, "CLAUDE_THINKING", "CLAUDE_PROMPT_CACHE", "CLAUDE_MAX_OUTPUT_TOKENS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in more.items():
        monkeypatch.setenv(name, value)
    settings = _settings(str(OWNER), CLAUDE_WEB_PRESET=preset, **more)
    route = Route("claude", "app", models=tuple(claude_models.PRESETS[preset].items()))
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
