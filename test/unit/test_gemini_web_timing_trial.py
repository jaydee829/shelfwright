"""The timing trial of the web request per idea on a Gemini model (scripts/gemini_web_timing_trial.py, GH #193).

Nothing leaves the process: the helper's SDK client is a fake that answers with real google-genai response objects or
raises real google-genai errors, and the key is a fake string planted so that any leak of it is found."""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import sys
import threading
import time
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from google.genai import errors, types

from agentic_librarian.agents import gemini_helper
from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest
from agentic_librarian.agents.prompts import CHAT_PROMPTS
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.ideas import web
from agentic_librarian.ideas.cycle import LIMITS
from agentic_librarian.ideas.web import WebBook, WebFinds

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "gemini_web_timing_trial.py"
_spec = importlib.util.spec_from_file_location("gemini_web_timing_trial", _SCRIPT)
trial = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = trial  # its dataclasses look their module up while the class is made
_spec.loader.exec_module(trial)

TODAY = date(2027, 1, 1)
MODEL = "gemini-helium"
FAKE_KEY = "FAKE-GEMINI-KEY-d41d8cd98f00"
MARKER = "SECRET-REQUEST-TEXT-MARKER"
# gemini-helium: $1.50 / $7.50 per million; Google Search grounding $14 per 1,000 (evals/prices.toml).
CEILING = 8_000 * 1.50 / 1e6 + 8_192 * 7.50 / 1e6 + 2 * 14.0 / 1000


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """No chat switch, helper setting, model setting or key of the developer's environment reaches the trial."""
    for name in list(os.environ):
        upper = name.upper()
        if upper.startswith(("CHAT_", "CLAUDE_", "ANTHROPIC", "GEMINI_", "GOOGLE_")) or upper.endswith(
            ("_MODEL", "_THINKING")
        ):
            monkeypatch.delenv(name)


@pytest.fixture
def sessions(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Counts every database session opened anywhere (the house probe: it must stay 0)."""
    opened = {"sessions": 0}

    def counting(self: object) -> object:
        opened["sessions"] += 1
        raise AssertionError("a database session was opened")

    monkeypatch.setattr(DatabaseManager, "get_session", counting)
    return opened


def _config(model: str = MODEL) -> object:
    return trial.trial_config({"EXPLORER_IDEAS_MODEL": model})


@pytest.fixture
def applied() -> object:
    with trial.applied(_config()) as config:
        yield config


def _money(cap: float = 10.0) -> object:
    with trial.applied(_config()):
        return trial.Money(MODEL, trial.plan_requests(60.0, TODAY)[0].request, cap)


def _cycle_request(web_request: web.WebRequest) -> HelperRequest:
    """What the cycle's `ask_the_web` sends for this request on Gemini, with the cycle's limit."""
    seen: list[HelperRequest] = []

    def recording(request: HelperRequest) -> HelperAnswer:
        seen.append(request)
        return HelperAnswer(data=WebFinds(books=[]))

    web.ask_the_web(web_request, seconds=LIMITS.web, provider="gemini", run=recording)
    return seen[0]


# --- fakes of the SDK ----------------------------------------------------------------------------------------------------


def _response(
    books: int = 2, queries: int = 2, tokens_in: int = 2_500, tokens_out: int = 600, usage: bool = True
) -> Any:
    found = {"books": [WebBook(title=f"Made-up Book {n}", author="Nobody", year=2020, pages_say="x").model_dump()
                       for n in range(books)]}  # fmt: skip
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(parts=[types.Part(text=json.dumps(found))]),
                grounding_metadata=types.GroundingMetadata(web_search_queries=[f"query {n}" for n in range(queries)]),
                finish_reason="STOP",
            )
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=tokens_in - 500, tool_use_prompt_token_count=500, candidates_token_count=tokens_out
        )
        if usage
        else None,
        model_version=MODEL,
    )


def _gateway_timeout() -> errors.ServerError:
    # A message that echoes the request and the key, as an SDK error could: neither may reach any output.
    return errors.ServerError(504, {"error": {"code": 504, "message": f"{MARKER} {FAKE_KEY}", "status": "X"}})


class FakeClient:
    """The SDK client: `models.generate_content` answers by `answer(kwargs)` and records each call."""

    def __init__(self, answer: Any) -> None:
        self.calls: list[dict[str, Any]] = []
        self._answer = answer
        self._lock = threading.Lock()
        self.models = self

    def generate_content(self, **kwargs: Any) -> Any:
        with self._lock:
            self.calls.append(kwargs)
        result = self._answer(kwargs)
        if isinstance(result, BaseException):
            raise result
        return result


def _refuse_to_build() -> object:
    raise AssertionError("a client was built: something would have been sent")


# --- what is sent ----------------------------------------------------------------------------------------------------


def test_the_requests_are_the_cycles_on_the_model_but_for_the_limit(applied: object) -> None:
    planned = trial.plan_requests(60.0, TODAY)

    assert len(planned) == 6
    assert len({p.request.text for p in planned}) == 6
    assert sorted(p.web.idea.reach for p in planned) == ["close"] * 3 + ["stretch"] * 3
    for one in planned:
        request = one.request
        assert request.model == MODEL == web.MODELS["gemini"]()
        assert request.instructions == CHAT_PROMPTS.load(web.PROMPT).render()
        assert request.text == web.request_text(one.web)
        assert request.answer is WebFinds
        assert request.web_search is True
        assert request.max_searches is None  # Gemini's grounding takes no limit
        assert request.read_url is None
        assert request.helper == web.HELPER
        assert request.timeout_seconds == 60.0
        assert replace(request, timeout_seconds=LIMITS.web) == _cycle_request(one.web)


def test_the_configuration_is_the_evals_with_the_model_alone_changed() -> None:
    base = trial.load_config(trial.CONFIG)
    config = _config("gemini-4-neon")
    assert config.settings == {**base.settings, "EXPLORER_IDEAS_MODEL": "gemini-4-neon"}
    assert config.models == base.models
    assert config.name == base.name


def test_on_the_wire_the_sdk_gets_the_cycles_call_and_the_run_reports_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, tmp_path: Path, sessions: dict[str, int]
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    fake = FakeClient(lambda kwargs: _response(books=2, queries=2))
    out_file = tmp_path / "report.json"
    before = (gemini_helper._client, gemini_helper.record_llm_call)

    code = trial.main(["--model", MODEL, "--run", "--cap", "2", "--out", str(out_file)], client=lambda: fake)
    out = capsys.readouterr().out

    assert code == 0
    assert len(fake.calls) == 6
    with trial.applied(_config()):
        planned = {p.request.text: p for p in trial.plan_requests(60.0, date.today())}
    assert sorted(call["contents"] for call in fake.calls) == sorted(planned)
    for call in fake.calls:
        request = planned[call["contents"]].request
        assert call["model"] == MODEL
        assert call["config"] == gemini_helper._config(request)
        cycle = gemini_helper._config(_cycle_request(planned[call["contents"]].web))
        assert call["config"].model_dump(exclude={"http_options"}) == cycle.model_dump(exclude={"http_options"})
        assert (call["config"].http_options.timeout, cycle.http_options.timeout) == (60_000, LIMITS.web * 1000)
        assert call["config"].system_instruction == CHAT_PROMPTS.load(web.PROMPT).render()
        assert call["config"].tools == [types.Tool(google_search=types.GoogleSearch())]
    # The helper is as it was afterwards, and no usage row was written.
    assert (gemini_helper._client, gemini_helper.record_llm_call) == before
    assert sessions["sessions"] == 0
    # What is printed and written.
    assert out.index("Round 1:") < out.index("Round 2:") < out.index("Summary of the 6 requests measured:")
    assert "Ended: done." in out
    assert "Answered: 6 of 6 sent." in out
    assert "Made-up Book" not in out  # no title on stdout
    report = json.loads(out_file.read_text(encoding="utf-8"))
    assert report["model"] == MODEL and report["ended"] == "done" and len(report["requests"]) == 6
    for row in report["requests"]:
        assert row["answered"] is True and row["outcome"] == "answered"
        assert row["search_queries"] == 2 and row["titles_named"] == 2
        assert row["titles"] == ["Made-up Book 0", "Made-up Book 1"]
        assert (row["input_tokens"], row["output_tokens"]) == (2_500, 600)
        assert row["tries"][0]["outcome"] == "response" and len(row["tries"]) == 1
        assert row["round"] in (1, 2)
        assert row["measured_usd"] == pytest.approx(2_500 * 1.5e-6 + 600 * 7.5e-6 + 2 * 0.014, abs=1e-6)
    assert report["summary"]["answered"] == 6
    assert report["summary"]["measured_usd"] == pytest.approx(6 * (2_500 * 1.5e-6 + 600 * 7.5e-6 + 0.028), abs=1e-4)


# --- nothing sent unless asked -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("flags", [[], ["--dry-run"], ["--dry-run", "--run"]], ids=["no-flag", "dry-run", "dry-wins"])
def test_nothing_is_sent_without_run(monkeypatch: pytest.MonkeyPatch, capsys, flags: list[str]) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    monkeypatch.setattr(gemini_helper, "_client", _refuse_to_build)

    code = trial.main(["--model", MODEL, *flags], client=_refuse_to_build)
    out, err = capsys.readouterr()

    assert code == 0
    assert "Nothing was sent." in out
    assert ("Add --run" in out) is (flags == [])
    assert "6 (A1, A2, A3, B1, B2, B3), 2 rounds of 3, limit 60 s each" in out
    assert f"worst case ${CEILING:.4f} a try" in out
    assert f"${6 * CEILING:.4f} for all at one try each" in out
    assert "below one round's worst case: round 1 would not be sent" in out  # $0.15 < 3 x $0.1014
    assert FAKE_KEY not in out + err


# --- the cap -----------------------------------------------------------------------------------------------------------


def test_the_worst_case_of_a_try_is_priced_by_the_evals_rule() -> None:
    money = _money()
    assert money.ceiling == pytest.approx(CEILING) == pytest.approx(0.10144)
    # The eval's own estimate of one web request: 3,000 in, 700 out, two searches.
    assert money.estimate == pytest.approx(3_000 * 1.5e-6 + 700 * 7.5e-6 + 0.028)


def test_a_round_that_could_pass_the_cap_is_not_sent(applied: object) -> None:
    fake = FakeClient(lambda kwargs: _response())
    money = _money(cap=3 * CEILING - 0.0001)

    with trial.watching(lambda: fake):
        rows, ended = trial.run_trial(
            trial.plan_requests(60.0, TODAY), together=3, money=money, make_run=trial.helper_run, out=lambda s: None
        )

    assert rows == [] and fake.calls == []
    assert ended.startswith("round 1 not sent") and "cap" in ended


def test_the_default_cap_sends_nothing_since_one_round_can_cost_more(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """$0.15 is below three tries at their worst case ($0.3043): `--run` alone sends nothing, and says why."""
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    fake = FakeClient(lambda kwargs: _response())

    code = trial.main(["--model", MODEL, "--run"], client=lambda: fake)
    out = capsys.readouterr().out

    assert code == 0 and fake.calls == []
    assert "Ended: round 1 not sent" in out and "could pass the cap of $0.15" in out
    assert "Summary of the 0 requests measured" in out


def test_the_second_round_is_checked_against_what_the_first_was_charged(applied: object) -> None:
    fake = FakeClient(lambda kwargs: _response(tokens_in=2_000, tokens_out=500, queries=1))
    measured = 2_000 * 1.5e-6 + 500 * 7.5e-6 + 2 * 0.014  # one query on the record, billed at the floor of two
    # Round 1's worst case fits; round 1's metered cost plus round 2's worst case does not, by a hair.
    money = _money(cap=3 * measured + 3 * CEILING - 0.0001)

    with trial.watching(lambda: fake):
        rows, ended = trial.run_trial(
            trial.plan_requests(60.0, TODAY), together=3, money=money, make_run=trial.helper_run, out=lambda s: None
        )

    assert len(rows) == 3 and len(fake.calls) == 3
    assert money.charged_total(rows) == pytest.approx(3 * measured)
    assert ended.startswith("round 2 not sent: charged so far $") and "cap" in ended

    money.cap += 0.0002  # with room for it, the second round goes
    with trial.watching(lambda: fake):
        rows, ended = trial.run_trial(
            trial.plan_requests(60.0, TODAY), together=3, money=money, make_run=trial.helper_run, out=lambda s: None
        )
    assert len(rows) == 6 and ended == "done"


def test_a_504_is_charged_each_try_at_worst_case_and_a_round_without_answers_ends_the_run(
    applied: object, caplog: pytest.LogCaptureFixture
) -> None:
    """Google's 504 is retried by the helper (time is left): two tries without a response, each at its worst case. A
    whole round without an answer ends the run, whatever is left of the cap."""
    fake = FakeClient(lambda kwargs: _gateway_timeout())
    money = _money(cap=10.0)
    said: list[str] = []
    caplog.set_level(logging.DEBUG)

    with trial.watching(lambda: fake):
        rows, ended = trial.run_trial(
            trial.plan_requests(60.0, TODAY), together=3, money=money, make_run=trial.helper_run, out=said.append
        )

    assert len(rows) == 3 and len(fake.calls) == 6  # three requests, each tried twice
    assert ended == "round 2 not sent: no request of round 1 was answered"
    for row in rows:
        assert row.outcome == "504" and not row.answered
        assert [a.outcome for a in row.watch.attempts] == ["504", "504"]
        assert money.measured(row.watch) == 0.0
        assert money.charged(row) == pytest.approx(2 * CEILING)
    text = "\n".join(said) + caplog.text + trial.summary_text(trial.summary(rows, money))
    assert MARKER not in text and FAKE_KEY not in text
    assert trial.summary(rows, money)["outcomes"] == {"504": 3}


def test_our_time_out_is_charged_its_worst_case_though_the_response_came_later(applied: object) -> None:
    def slow(kwargs: dict) -> Any:
        time.sleep(0.6)
        return _response(tokens_in=2_000, tokens_out=400, queries=2)

    fake = FakeClient(slow)
    money = _money()

    with trial.watching(lambda: fake):
        rows, _ended = trial.run_trial(
            trial.plan_requests(0.2, TODAY)[:1], together=1, money=money, make_run=trial.helper_run,
            out=lambda s: None, grace=3.0,
        )  # fmt: skip

    (row,) = rows
    assert row.outcome == "our time-out" and not row.answered
    assert row.watch.responses, "the grace did not wait for the late response's usage"
    assert money.measured(row.watch) == pytest.approx(2_000 * 1.5e-6 + 400 * 7.5e-6 + 0.028)
    assert money.charged(row) == pytest.approx(CEILING)  # at least its worst case, the later usage notwithstanding


def test_a_response_reading_more_than_assumed_ends_the_run_before_the_next_round(applied: object) -> None:
    fake = FakeClient(lambda kwargs: _response(tokens_in=trial.ASSUMED_INPUT_TOKENS + 1))
    with trial.watching(lambda: fake):
        rows, ended = trial.run_trial(
            trial.plan_requests(60.0, TODAY), together=3, money=_money(), make_run=trial.helper_run, out=lambda s: None
        )
    assert len(rows) == 3
    assert "more than the worst case assumes (8,000)" in ended


def test_a_record_with_more_searches_than_assumed_ends_the_run_before_the_next_round(applied: object) -> None:
    fake = FakeClient(lambda kwargs: _response(queries=trial.ASSUMED_SEARCHES + 1))
    with trial.watching(lambda: fake):
        rows, ended = trial.run_trial(
            trial.plan_requests(60.0, TODAY), together=3, money=_money(), make_run=trial.helper_run, out=lambda s: None
        )
    assert len(rows) == 3
    assert "shows 3 searches" in ended


# --- no secret in any output -----------------------------------------------------------------------------------------


def test_an_error_never_puts_the_key_the_status_text_or_the_request_in_any_output(
    monkeypatch: pytest.MonkeyPatch, capsys, caplog: pytest.LogCaptureFixture, tmp_path: Path, sessions: dict
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    caplog.set_level(logging.DEBUG)
    out_file = tmp_path / "report.json"
    fake = FakeClient(lambda kwargs: _gateway_timeout())

    code = trial.main(["--model", MODEL, "--run", "--cap", "2", "--out", str(out_file)], client=lambda: fake)
    out, err = capsys.readouterr()
    written = out_file.read_text(encoding="utf-8")

    assert code == 0 and len(fake.calls) == 6
    for text in (out, err, caplog.text, written):
        assert MARKER not in text
        assert FAKE_KEY not in text
        assert "DEADLINE" not in text and "'X'" not in text  # the status text of the error body
        assert "Kind of book" not in text  # the request's text
    for record in caplog.records:
        assert MARKER not in record.getMessage() and MARKER not in str(record.args)
    assert "| 504 |" in out
    assert json.loads(written)["summary"]["outcomes"] == {"504": 3}
    assert sessions["sessions"] == 0


def test_an_error_outside_the_helper_prints_its_kind_alone(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)

    def broken(*args: object, **kwargs: object) -> object:
        raise RuntimeError(f"{MARKER} {FAKE_KEY}")

    monkeypatch.setattr(trial, "run_trial", broken)
    code = trial.main(["--model", MODEL, "--run"], client=_refuse_to_build)
    out, err = capsys.readouterr()

    assert code == 1
    assert "Stopped: RuntimeError" in out
    assert "Summary of the 0 requests measured" in out
    assert MARKER not in out + err and FAKE_KEY not in out + err


# --- the summary ---------------------------------------------------------------------------------------------------------


def _row(seconds: float, answer: HelperAnswer, round_: int = 1) -> object:
    return trial.Row("A1", round_, seconds, answer, trial.Watch())


def test_the_summary_counts_on_fixed_timings() -> None:
    answered = HelperAnswer(data=WebFinds(books=[]))
    rows = [_row(s, answered) for s in (3.0, 7.9, 8.0, 8.1, 14.9, 15.0, 15.1, 40.0)]
    rows += [
        _row(60.0, HelperAnswer(problem="failed", detail="TimeoutError")),
        _row(12.0, HelperAnswer(problem="failed", detail="ServerError 504")),
        _row(1.0, HelperAnswer(problem="failed", detail="ClientError 429")),
        _row(2.0, HelperAnswer(problem="wrong_format", detail="empty")),
    ]
    figures = trial.summary(rows, _money())

    assert figures["sent"] == 12 and figures["answered"] == 8
    assert figures["median_seconds"] == pytest.approx((8.1 + 14.9) / 2)
    assert figures["longest_seconds"] == 40.0
    assert figures["fit_15_s"] == 6  # 3.0 to 15.0; a failure never fits
    assert figures["fit_8_s"] == 3  # 3.0, 7.9, 8.0
    assert figures["outcomes"] == {
        "504": 1,
        "answered": 8,
        "our time-out": 1,
        "status 429": 1,
        "unusable answer (wrong_format: empty)": 1,
    }
    text = trial.summary_text(figures)
    assert "Answered: 8 of 12 sent." in text
    assert "median 11.5 s, longest 40.0 s; within the cycle's 15 s: 6, within 8 s: 3." in text


# --- refusals ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "env", "said"),
    [
        (["--model", "gemini-unpriced-9"], {}, "no price"),
        (["--model", "claude-haiku-5-5"], {}, "not a Gemini model"),
        (["--model", MODEL, "--seconds", "14"], {}, "under the cycle's own limit"),
        (["--model", MODEL], {"CHAT_GENRE_SEARCH": "on"}, "CHAT_GENRE_SEARCH"),
        (["--model", MODEL], {"CHAT_PROVIDER": "gemini"}, "CHAT_PROVIDER"),
    ],
    ids=["unpriced", "claude", "short-limit", "stray-switch", "stray-provider"],
)
def test_it_refuses_before_anything_is_sent(
    monkeypatch: pytest.MonkeyPatch, capsys, args: list[str], env: dict[str, str], said: str
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(gemini_helper, "_client", _refuse_to_build)

    code = trial.main([*args, "--run"], client=_refuse_to_build)
    out, err = capsys.readouterr()

    assert code == 1
    assert said in out
    assert "Refused" in out and "\nRound 1:" not in out
    assert FAKE_KEY not in out + err


def test_it_refuses_to_run_without_the_key(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    code = trial.main(["--model", MODEL, "--run"], client=_refuse_to_build)
    out = capsys.readouterr().out
    assert code == 1 and "GEMINI_API_KEY is not set" in out and "\nRound 1:" not in out


# --- the thinking level (GH #193, on top of EXPLORER_IDEAS_THINKING) -------------------------------------------------------

MINIMAL_CONFIG = Path(__file__).resolve().parents[2] / "evals" / "configs" / "models-web-minimal.toml"


def test_with_a_level_the_requests_are_the_cycles_under_models_web_minimal_but_for_the_limit() -> None:
    with trial.applied(trial.load_config(MINIMAL_CONFIG)):
        cycle = [_cycle_request(p.web) for p in trial.plan_requests(60.0, TODAY)]
    config = trial.trial_config({"EXPLORER_IDEAS_MODEL": MODEL, "EXPLORER_IDEAS_THINKING": "minimal"})
    assert config.settings == trial.load_config(MINIMAL_CONFIG).settings
    with trial.applied(config):
        planned = trial.plan_requests(60.0, TODAY)

    assert len(planned) == len(cycle) == 6
    for one, theirs in zip(planned, cycle, strict=True):
        assert one.request.thinking_level == "minimal" == theirs.thinking_level
        assert one.request.model == MODEL
        assert one.request.timeout_seconds == 60.0
        assert replace(one.request, timeout_seconds=LIMITS.web) == theirs


def _wire_configs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extra: list[str]) -> tuple[list, dict]:
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    fake = FakeClient(lambda kwargs: _response())
    out_file = tmp_path / "report.json"
    code = trial.main(
        [
            "--model",
            MODEL,
            "--rounds",
            "1",
            "--together",
            "3",
            "--run",
            "--cap",
            "0.31",
            "--out",
            str(out_file),
            *extra,
        ],
        client=lambda: fake,
    )
    assert code == 0
    return fake.calls, json.loads(out_file.read_text(encoding="utf-8"))


def test_on_the_wire_the_level_is_the_one_thing_added_to_the_config(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, tmp_path: Path, sessions: dict[str, int]
) -> None:
    """The owner's command: one round of three at minimal under a cap of $0.31 (3 x $0.1014 = $0.3043 fits)."""
    plain_calls, plain_report = _wire_configs(monkeypatch, tmp_path, [])
    plain_out = capsys.readouterr().out
    calls, report = _wire_configs(monkeypatch, tmp_path, ["--thinking-level", "minimal"])
    out = capsys.readouterr().out

    assert len(calls) == len(plain_calls) == 3  # one round, sent: the cap has room for it
    assert report["ended"] == plain_report["ended"] == "done"
    by_text = {call["contents"]: call["config"] for call in plain_calls}
    for call in calls:
        config, plain = call["config"], by_text[call["contents"]]
        assert config.thinking_config == types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL)
        assert plain.thinking_config is None
        assert "thinking_config" not in plain.model_dump(exclude_none=True)
        assert config.model_dump(exclude={"thinking_config"}) == plain.model_dump(exclude={"thinking_config"})
        assert call["model"] == MODEL
    # The level is recorded where the figures are.
    assert report["thinking_level"] == report["summary"]["thinking_level"] == "minimal"
    assert plain_report["thinking_level"] is None and plain_report["summary"]["thinking_level"] is None
    assert "- Thinking level: minimal." in out
    assert "- Thinking level: not set (the model's default)." in plain_out
    assert sessions["sessions"] == 0


def test_the_dry_run_of_the_owners_command_prints_the_level_and_the_caps_arithmetic(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(gemini_helper, "_client", _refuse_to_build)
    argv = ["--model", MODEL, "--thinking-level", "minimal", "--rounds", "1", "--together", "3", "--dry-run"]

    code = trial.main([*argv, "--cap", "0.31"], client=_refuse_to_build)
    out = capsys.readouterr().out

    assert code == 0 and "Nothing was sent." in out
    assert "thinking level minimal." in out
    assert "Requests: 3 (A1, A2, A3), 1 rounds of 3" in out
    assert f"Round 1 at worst: 3 x ${CEILING:.4f} = ${3 * CEILING:.4f}, fits the cap of $0.31." in out
    assert "Round 2" not in out and "NOTE" not in out

    trial.main([*argv], client=_refuse_to_build)  # the default cap: the same round does not fit
    out = capsys.readouterr().out
    assert "= $0.3043, does not fit the cap of $0.15." in out and "round 1 would not be sent" in out


def test_a_level_in_the_environment_alone_is_refused(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    monkeypatch.setenv("EXPLORER_IDEAS_THINKING", "minimal")

    code = trial.main(["--model", MODEL, "--run", "--cap", "2"], client=_refuse_to_build)
    out = capsys.readouterr().out

    assert code == 1 and "EXPLORER_IDEAS_THINKING" in out and "Refused" in out


# --- where the key is found: as the helper finds it (core.api_keys.gemini_api_key) ---------------------------------------

LEGACY_FAKE_KEY = "FAKE-LEGACY-SEARCH-KEY-9e107d9d372b"


def test_the_legacy_key_name_alone_is_enough_as_it_is_for_the_helper(
    monkeypatch: pytest.MonkeyPatch, capsys, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    """The helper takes GOOGLE_SEARCH_API_KEY when GEMINI_API_KEY is unset (an old local .env): so does the pre-check."""
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", LEGACY_FAKE_KEY)
    caplog.set_level(logging.DEBUG)
    fake = FakeClient(lambda kwargs: _response())
    out_file = tmp_path / "report.json"

    code = trial.main(
        ["--model", MODEL, "--rounds", "1", "--run", "--cap", "0.31", "--out", str(out_file)], client=lambda: fake
    )
    out, err = capsys.readouterr()

    assert code == 0 and len(fake.calls) == 3
    assert "GEMINI_API_KEY is not set" not in out and "Ended: done." in out
    for text in (out, err, caplog.text, out_file.read_text(encoding="utf-8")):
        assert LEGACY_FAKE_KEY not in text


def test_with_neither_key_name_it_refuses_naming_gemini_api_key(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(gemini_helper, "_client", _refuse_to_build)

    code = trial.main(["--model", MODEL, "--rounds", "1", "--run", "--cap", "0.31"], client=_refuse_to_build)
    out = capsys.readouterr().out

    assert code == 1
    assert "Refused: GEMINI_API_KEY is not set" in out and "\nRound 1:" not in out


# --- a round that is interrupted or loses a worker is reported whole (review of #474) --------------------------------------

MEASURED = 2_500 * 1.5e-6 + 600 * 7.5e-6 + 2 * 0.014  # `_response()`'s defaults, priced by the eval's rule


def _one_held_back(release: threading.Event) -> FakeClient:
    """Answers at once, but for the request on the cozy village idea (A1), which waits for `release`."""

    def answer(kwargs: dict) -> Any:
        if "cozy village mystery" in kwargs["contents"]:
            release.wait(10)
        return _response()

    return FakeClient(answer)


def _interrupt_when(done: int):
    """In the place of `wait_all`: Ctrl-C once `done` requests of the round have come back."""

    def interrupted(futures: list) -> None:
        deadline = time.monotonic() + 5
        while sum(f.done() for f in futures) < done and time.monotonic() < deadline:
            time.sleep(0.01)
        raise KeyboardInterrupt

    return interrupted


def test_an_interrupt_keeps_every_sent_request_in_the_rows(applied: object, monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    fake = _one_held_back(release)
    monkeypatch.setattr(trial, "wait_all", _interrupt_when(2))
    money = _money()
    try:
        with trial.watching(lambda: fake):
            rows, ended = trial.run_trial(
                trial.plan_requests(60.0, TODAY), together=3, money=money, make_run=trial.helper_run, out=lambda s: None
            )
    finally:
        release.set()

    assert len(fake.calls) == 3 and len(rows) == 3  # round 2 never went
    done = [row for row in rows if row.answered]
    (out,) = [row for row in rows if not row.answered]
    assert len(done) == 2 and all(money.charged(row) == pytest.approx(MEASURED) for row in done)
    assert out.label == "A1" and out.outcome == "interrupted (still out)"
    assert money.charged(out) == pytest.approx(CEILING)  # its one try started, at the worst case
    assert money.charged_total(rows) == pytest.approx(2 * MEASURED + CEILING)
    assert ended == "interrupted in round 1: 1 of 3 requests still out, each charged its worst case"


def test_an_interrupted_run_reports_the_round_in_the_summary_and_the_json(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    release = threading.Event()
    fake = _one_held_back(release)
    monkeypatch.setattr(trial, "wait_all", _interrupt_when(2))
    out_file = tmp_path / "report.json"
    try:
        code = trial.main(
            ["--model", MODEL, "--rounds", "1", "--run", "--cap", "0.31", "--out", str(out_file)], client=lambda: fake
        )
    finally:
        release.set()
    out = capsys.readouterr().out
    report = json.loads(out_file.read_text(encoding="utf-8"))

    assert code == 130
    assert "Ended: interrupted in round 1: 1 of 3 requests still out" in out
    assert "Summary of the 3 requests measured:" in out and "Answered: 2 of 3 sent." in out
    assert report["ended"].startswith("interrupted in round 1") and len(report["requests"]) == 3
    assert report["summary"]["charged_usd"] == pytest.approx(2 * MEASURED + CEILING, abs=1e-4)
    assert sorted(r["charged_usd"] for r in report["requests"]) == pytest.approx(
        sorted([MEASURED, MEASURED, CEILING]), abs=1e-6
    )


def test_an_exception_in_one_worker_loses_none_of_the_others(applied: object) -> None:
    fake = FakeClient(lambda kwargs: _response())
    made = iter(range(99))

    def make_run(watch: object):
        if next(made) == 1:
            raise RuntimeError(f"broken before sending {MARKER}")
        return trial.helper_run(watch)

    money = _money()
    with trial.watching(lambda: fake):
        rows, ended = trial.run_trial(
            trial.plan_requests(60.0, TODAY)[:3], together=3, money=money, make_run=make_run, out=lambda s: None
        )

    assert len(rows) == 3 and len(fake.calls) == 2
    broken = [row for row in rows if not row.answered]
    assert [row.outcome for row in broken] == ["error RuntimeError"]
    assert money.charged(broken[0]) == pytest.approx(CEILING)  # whether it sent is not known: its worst case
    assert money.charged_total(rows) == pytest.approx(2 * MEASURED + CEILING)
    assert ended == "done"
    assert MARKER not in trial.table(rows, money)


# --- each response keeps its own usage and its own searches (review of #474) ----------------------------------------------


def test_a_response_without_usage_is_priced_at_worst_case_tokens_with_its_own_searches() -> None:
    money = _money()
    watch = trial.Watch()
    for usage, queries in (((2_000, 500), 1), (None, 3), ((3_000, 600), 2)):
        attempt = watch.begin_try()
        watch.end_try(attempt, 1.0, "response", trial.Response(answered_by=MODEL, tokens=usage, queries=queries))

    first = 2_000 * 1.5e-6 + 500 * 7.5e-6 + 2 * 0.014  # one search on the record, billed at the eval's floor of two
    middle = 8_000 * 1.5e-6 + 8_192 * 7.5e-6 + 3 * 0.014  # no usage: the worst case for its tokens, its own 3 searches
    last = 3_000 * 1.5e-6 + 600 * 7.5e-6 + 2 * 0.014
    assert [r.queries for r in watch.responses] == [1, 3, 2]
    assert money.measured(watch) == pytest.approx(first + middle + last)
    assert watch.searches() == 6
    assert watch.tokens() == (5_000, 1_100)  # the known tokens only
    assert watch.responses_without_usage == 1


def test_on_the_wire_a_response_without_usage_metadata_is_charged_at_worst_case(applied: object) -> None:
    fake = FakeClient(lambda kwargs: _response(queries=3, usage=False))
    money = _money()
    with trial.watching(lambda: fake):
        rows, _ended = trial.run_trial(
            trial.plan_requests(60.0, TODAY)[:1], together=1, money=money, make_run=trial.helper_run, out=lambda s: None
        )

    (row,) = rows
    assert row.answered
    assert [(r.tokens, r.queries) for r in row.watch.responses] == [(None, 3)]
    assert money.charged(row) == pytest.approx(8_000 * 1.5e-6 + 8_192 * 7.5e-6 + 3 * 0.014)
