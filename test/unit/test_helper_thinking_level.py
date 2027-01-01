"""The Critic's step and the web request for each idea may be given a thinking level (GH #193): CRITIC_IDEAS_THINKING
and EXPLORER_IDEAS_THINKING. Unset, each request is today's to the byte; set, that one request carries the level and
nothing else changes; a value outside the levels is refused before any request is built. No call leaves the machine:
Google's side is a fake HTTP transport under the real SDK."""

from __future__ import annotations

import dataclasses
import json
import logging
from datetime import date
from uuid import UUID

import httpx
import pytest
from google import genai
from google.genai import types

from agentic_librarian.agents import claude_helper, gemini_helper, helpers
from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest, read_answer
from agentic_librarian.core import ideas_models
from agentic_librarian.ideas import analyst, critic, page, web
from agentic_librarian.ideas.analyst import IdeasRequest
from agentic_librarian.ideas.answer import Brainstorm
from agentic_librarian.ideas.critic import CriticRequest, Verdicts
from agentic_librarian.ideas.names import CatalogNames
from agentic_librarian.ideas.web import WebFinds, WebRequest
from test.unit.ideas_harness import idea

LEVELS = ("minimal", "low", "medium", "high")
SETTINGS = ("CRITIC_IDEAS_THINKING", "EXPLORER_IDEAS_THINKING")
_MODELS = (
    "CRITIC_IDEAS_MODEL",
    "EXPLORER_IDEAS_MODEL",
    "ANALYST_IDEAS_MODEL",
    "GROUNDING_MODEL",
    "EXPLORER_MODEL",
    "CLAUDE_EXPLORER_MODEL",
    "CLAUDE_DEFAULT_MODEL",
    "CRITIC_MODEL",
)
NAMES = CatalogNames(
    tropes={"Found Family": UUID(int=2)}, trope_books={"Found Family": 408}, genres={}, moods={}, books=1186
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*SETTINGS, *_MODELS):
        monkeypatch.delenv(name, raising=False)


# --- what each place builds -----------------------------------------------------------------------------------------


def _recording() -> tuple[list[HelperRequest], helpers.Run]:
    sent: list[HelperRequest] = []

    def run(request: HelperRequest) -> HelperAnswer:
        sent.append(request)
        if request.answer is WebFinds:
            return HelperAnswer(data=WebFinds(books=[]))
        if request.answer is Verdicts:
            return read_answer('{"books": [], "best_first": []}', request)
        return HelperAnswer(problem="failed", detail="recorded")

    return sent, run


def _critic_request(provider: str = "gemini") -> tuple[HelperAnswer, list[HelperRequest]]:
    sent, run = _recording()
    answer = critic.ask_the_critic(CriticRequest(message="A secret."), seconds=6.0, provider=provider, run=run)
    return answer, sent


def _web_request(provider: str = "gemini") -> tuple[HelperAnswer, list[HelperRequest]]:
    sent, run = _recording()
    answer = web.ask_the_web(
        WebRequest(idea=idea("Found Family", "Old Rivals", "The Snowed-In Hotel"), today=date(2027, 1, 5)),
        seconds=7.5,
        provider=provider,
        run=run,
    )
    return answer, sent


def _analyst_request() -> HelperRequest:
    sent, run = _recording()
    analyst.think_up_ideas(IdeasRequest(message="Next?"), NAMES, seconds=5.0, run=run)
    return sent[0]


def _page_request() -> HelperRequest:
    sent, run = _recording()
    url = "https://example.org/list"
    page.read_page(url, [f"look at {url}"], run=run)
    return sent[0]


def _todays_critic() -> HelperRequest:
    """The Critic's request as the code before this change built it, field by field."""
    return HelperRequest(
        helper="Critic",
        model="gemini-3.5-flash-lite",
        instructions=critic.CHAT_PROMPTS.load(critic.PROMPT).render(),
        text=critic.request_text(CriticRequest(message="A secret.")),
        answer=Verdicts,
        timeout_seconds=6.0,
    )


def _todays_web() -> HelperRequest:
    return HelperRequest(
        helper="Explorer",
        model="gemini-3.5-flash-lite",
        instructions=web.CHAT_PROMPTS.load(web.PROMPT).render(),
        text=web.request_text(
            WebRequest(idea=idea("Found Family", "Old Rivals", "The Snowed-In Hotel"), today=date(2027, 1, 5))
        ),
        answer=WebFinds,
        timeout_seconds=7.5,
        web_search=True,
        max_searches=None,
    )


def test_the_settings_and_levels_are_named_in_the_one_place() -> None:
    assert (ideas_models.CRITIC_THINKING_SETTING, ideas_models.WEB_THINKING_SETTING) == SETTINGS
    assert ideas_models.THINKING_LEVELS == LEVELS
    # google-genai 2.34.0 has no XHIGH in ThinkingLevel: a level the SDK cannot name is not offered.
    assert {level.upper() for level in LEVELS} <= set(types.ThinkingLevel.__members__)
    assert "XHIGH" not in types.ThinkingLevel.__members__
    assert HelperRequest.thinking_level is None


@pytest.mark.parametrize("unset", [None, ""])
def test_unset_the_critics_and_the_web_requests_are_todays(monkeypatch: pytest.MonkeyPatch, unset: str | None) -> None:
    if unset is not None:
        for name in SETTINGS:
            monkeypatch.setenv(name, unset)
    critic_answer, critic_sent = _critic_request()
    web_answer, web_sent = _web_request()

    assert critic_sent == [_todays_critic()] and web_sent == [_todays_web()]
    assert critic_sent[0].thinking_level is None and web_sent[0].thinking_level is None
    assert critic_answer == HelperAnswer(data=Verdicts(books=[], best_first=[]))
    assert web_answer == HelperAnswer(data=WebFinds(books=[]))


@pytest.mark.parametrize("level", LEVELS)
def test_set_the_critics_request_carries_that_level_and_nothing_else_changes(
    monkeypatch: pytest.MonkeyPatch, level: str
) -> None:
    before = {"web": _web_request()[1], "analyst": _analyst_request(), "page": _page_request()}
    monkeypatch.setenv("CRITIC_IDEAS_THINKING", level)

    answer, sent = _critic_request()

    assert sent == [dataclasses.replace(_todays_critic(), thinking_level=level)]
    assert answer == HelperAnswer(data=Verdicts(books=[], best_first=[]))
    # Only that place: the web request, the ideas Analyst and the page reader are what they were.
    after = {"web": _web_request()[1], "analyst": _analyst_request(), "page": _page_request()}
    assert after == before
    assert after["web"] == [_todays_web()]
    assert all(one.thinking_level is None for one in (*after["web"], after["analyst"], after["page"]))
    # And the look-ups' and the chat agents' models did not move with it.
    assert critic.model_name("gemini") == web.MODELS["gemini"]() == analyst.model_name("gemini")


@pytest.mark.parametrize("level", LEVELS)
def test_set_the_web_request_carries_that_level_and_nothing_else_changes(
    monkeypatch: pytest.MonkeyPatch, level: str
) -> None:
    before = {"critic": _critic_request()[1], "analyst": _analyst_request(), "page": _page_request()}
    monkeypatch.setenv("EXPLORER_IDEAS_THINKING", level)

    answer, sent = _web_request()

    assert sent == [dataclasses.replace(_todays_web(), thinking_level=level)]
    assert answer == HelperAnswer(data=WebFinds(books=[]))
    after = {"critic": _critic_request()[1], "analyst": _analyst_request(), "page": _page_request()}
    assert after == before
    assert after["critic"] == [_todays_critic()]
    assert all(one.thinking_level is None for one in (*after["critic"], after["analyst"], after["page"]))


@pytest.mark.parametrize("bad", ["MINIMAL", "xhigh", "off", " low", "none", "2"])
@pytest.mark.parametrize(("setting", "ask"), [("CRITIC_IDEAS_THINKING", "critic"), ("EXPLORER_IDEAS_THINKING", "web")])
def test_a_bad_value_is_refused_before_any_request_is_built(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, bad: str, setting: str, ask: str
) -> None:
    monkeypatch.setenv(setting, bad)
    built: list[object] = []
    real = helpers.HelperRequest.__init__

    def counting(self, *args, **kwargs) -> None:  # noqa: ANN001
        built.append(kwargs.get("helper"))
        real(self, *args, **kwargs)

    monkeypatch.setattr(helpers.HelperRequest, "__init__", counting)
    with caplog.at_level(logging.ERROR):
        answer, sent = _critic_request() if ask == "critic" else _web_request()

    assert sent == [] and built == []
    assert (answer.data, answer.problem, answer.detail) == (None, "failed", f"{setting} refused")
    (record,) = [r for r in caplog.records if r.levelno >= logging.ERROR]
    message = record.getMessage()
    assert setting in message and "minimal, low, medium, high" in message
    assert ("the Critic's step" if ask == "critic" else "the web request for each idea") in message
    assert repr(bad) not in message


def test_the_rule_refuses_a_bad_value_and_reads_empty_as_unset() -> None:
    assert ideas_models.thinking_level_of("critic", {}) is None
    assert ideas_models.thinking_level_of("critic", {"CRITIC_IDEAS_THINKING": ""}) is None
    assert ideas_models.thinking_level_of("web", {"EXPLORER_IDEAS_THINKING": "low"}) == "low"
    assert ideas_models.thinking_level_of("critic", {"EXPLORER_IDEAS_THINKING": "low"}) is None
    with pytest.raises(ValueError, match="CRITIC_IDEAS_THINKING must be one of minimal, low, medium, high"):
        ideas_models.thinking_level_of("critic", {"CRITIC_IDEAS_THINKING": "xhigh"})
    with pytest.raises(ValueError, match="no thinking setting for helper 'analyst'"):
        ideas_models.thinking_level_of("analyst", {})


def test_a_request_itself_refuses_a_level_it_does_not_know() -> None:
    with pytest.raises(ValueError, match="minimal, low, medium, high"):
        HelperRequest(helper="x", model="m", instructions="i", text="t", answer=Verdicts, thinking_level="xhigh")
    assert HelperRequest(helper="x", model="m", instructions="i", text="t", answer=Verdicts).thinking_level is None


def test_on_claude_the_settings_are_not_read_and_no_level_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    """As the Gemini model settings: on Claude the helpers take the roles' models, and a Gemini level is never sent."""
    for name in SETTINGS:
        monkeypatch.setenv(name, "minimal")
    _answer, critic_sent = _critic_request("claude")
    _answer, web_sent = _web_request("claude")

    assert [one.thinking_level for one in (*critic_sent, *web_sent)] == [None, None]
    assert [one.model for one in (*critic_sent, *web_sent)] == ["claude-haiku-5-5", "claude-haiku-5-5"]


def test_the_claude_helper_refuses_a_request_with_a_level_and_sends_nothing() -> None:
    class Client:
        class messages:  # noqa: N801
            @staticmethod
            def create(**_params: object) -> None:
                pytest.fail("Claude was asked")

    helper = claude_helper.ClaudeHelper(client=Client(), meter=lambda *_: None)  # type: ignore[arg-type]
    request = HelperRequest(
        helper="Critic", model="claude-haiku-5-5", instructions="i", text="t", answer=Verdicts, thinking_level="low"
    )

    assert helper(request) == HelperAnswer(problem="failed", detail="thinking_level:not_on_this_provider")


# --- what Google is sent --------------------------------------------------------------------------------------------


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    sent: list[dict] = []
    answer = {"books": [], "best_first": []}

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        body = {
            "candidates": [
                {"content": {"parts": [{"text": json.dumps(answer)}], "role": "model"}, "finishReason": "STOP"}
            ],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
            "modelVersion": "gemini-3.5-flash-lite",
        }
        return httpx.Response(200, json=body)

    def client() -> genai.Client:
        http = httpx.Client(transport=httpx.MockTransport(handle))
        return genai.Client(api_key="not-a-key", http_options=types.HttpOptions(httpx_client=http))

    monkeypatch.setattr(gemini_helper, "_client", client)
    monkeypatch.setattr(gemini_helper, "record_llm_call", lambda **_row: None)
    return sent


def _todays_config(request: HelperRequest) -> types.GenerateContentConfig:
    """`gemini_helper._config` as it was before this change."""
    return types.GenerateContentConfig(
        system_instruction=request.instructions,
        response_mime_type="application/json",
        response_json_schema=request.answer.model_json_schema(),
        max_output_tokens=request.max_output_tokens,
        tools=gemini_helper._tools(request),
        http_options=types.HttpOptions(timeout=int(max(request.timeout_seconds, 10.0) * 1000)),
    )


@pytest.mark.parametrize("request_of", [_todays_critic, _todays_web])
def test_unset_the_config_is_todays_and_holds_no_thinking_config_at_all(request_of) -> None:  # noqa: ANN001
    request = request_of()
    config = gemini_helper._config(request)

    assert config == _todays_config(request)
    assert config.thinking_config is None
    assert "thinking_config" not in config.model_dump(exclude_none=True)


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("request_of", [_todays_critic, _todays_web])
def test_set_the_config_is_todays_plus_that_level_alone(request_of, level: str) -> None:  # noqa: ANN001
    request = dataclasses.replace(request_of(), thinking_level=level)
    config = gemini_helper._config(request)

    expected = _todays_config(request).model_copy(
        update={"thinking_config": types.ThinkingConfig(thinking_level=types.ThinkingLevel[level.upper()])}
    )
    assert config == expected
    assert config.thinking_config.model_dump(exclude_none=True) == {
        "thinking_level": types.ThinkingLevel[level.upper()]
    }


def test_the_wire_body_unset_has_no_thinking_config_and_set_differs_by_that_key_alone(
    monkeypatch: pytest.MonkeyPatch, google: list[dict]
) -> None:
    critic.ask_the_critic(CriticRequest(message="A secret."), seconds=6.0)
    monkeypatch.setenv("CRITIC_IDEAS_THINKING", "minimal")
    critic.ask_the_critic(CriticRequest(message="A secret."), seconds=6.0)

    unset, minimal = google
    assert "thinkingConfig" not in unset["generationConfig"]
    assert "thinkingConfig" not in json.dumps(unset)
    # google-genai 2.34.0 writes the fields inside thinkingConfig in snake case (thinking_budget too); the API's JSON
    # takes either spelling of a field name.
    assert minimal["generationConfig"].pop("thinkingConfig") == {"thinking_level": "MINIMAL"}
    assert minimal == unset


def test_the_wire_body_of_the_web_request_carries_its_level_alone(
    monkeypatch: pytest.MonkeyPatch, google: list[dict]
) -> None:
    monkeypatch.setenv("CRITIC_IDEAS_THINKING", "high")  # another place's setting
    web.ask_the_web(
        WebRequest(idea=idea("Found Family", "Old Rivals", "The Snowed-In Hotel"), today=date(2027, 1, 5)), seconds=7.5
    )
    monkeypatch.setenv("EXPLORER_IDEAS_THINKING", "low")
    web.ask_the_web(
        WebRequest(idea=idea("Found Family", "Old Rivals", "The Snowed-In Hotel"), today=date(2027, 1, 5)), seconds=7.5
    )

    unset, low = google
    assert "thinkingConfig" not in json.dumps(unset)
    assert unset["tools"] == [{"googleSearch": {}}]
    assert low["generationConfig"].pop("thinkingConfig") == {"thinking_level": "LOW"}
    assert low == unset


def test_the_analysts_ideas_call_never_carries_a_level(monkeypatch: pytest.MonkeyPatch, google: list[dict]) -> None:
    for name in SETTINGS:
        monkeypatch.setenv(name, "minimal")
    analyst.think_up_ideas(IdeasRequest(message="Next?"), NAMES, seconds=5.0)

    (sent,) = google
    assert "thinkingConfig" not in json.dumps(sent)
    assert sent["generationConfig"]["responseJsonSchema"] == Brainstorm.model_json_schema()


def test_a_level_the_model_does_not_take_fails_like_any_other_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Google refuses such a level (400 INVALID_ARGUMENT): one try, no usage row, a `failed` answer, no exception."""
    sent: list[dict] = []
    rows: list[dict] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        error = {
            "error": {"code": 400, "message": "Thinking level minimal is not supported.", "status": "INVALID_ARGUMENT"}
        }
        return httpx.Response(400, json=error)

    def client() -> genai.Client:
        http = httpx.Client(transport=httpx.MockTransport(handle))
        return genai.Client(api_key="not-a-key", http_options=types.HttpOptions(httpx_client=http))

    monkeypatch.setattr(gemini_helper, "_client", client)
    monkeypatch.setattr(gemini_helper, "record_llm_call", lambda **row: rows.append(row))
    monkeypatch.setenv("CRITIC_IDEAS_MODEL", "gemini-4-other")
    monkeypatch.setenv("CRITIC_IDEAS_THINKING", "minimal")

    answer = critic.ask_the_critic(CriticRequest(message="A secret."), seconds=6.0)

    assert (answer.data, answer.problem, answer.detail) == (None, "failed", "ClientError 400")
    assert len(sent) == 1 and sent[0]["generationConfig"]["thinkingConfig"] == {"thinking_level": "MINIMAL"}
    assert rows == []
    assert "not supported" not in caplog.text and "secret" not in caplog.text.lower()
