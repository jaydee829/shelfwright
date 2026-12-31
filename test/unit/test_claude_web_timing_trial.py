"""The timing trial of Claude's web request per idea (scripts/claude_web_timing_trial.py, GH #190). Nothing leaves the
process: the requests go to fake `Run`s, or to a fake Claude API at the HTTP wire (`claude_wire`), and the key is a
fake string planted so that any leak of it is found."""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import sys
import threading
import time
from dataclasses import fields, replace
from datetime import date
from pathlib import Path

import httpx2
import pytest

from agentic_librarian.agents import claude_chat
from agentic_librarian.agents.claude_helper import ClaudeUsage
from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest
from agentic_librarian.agents.prompts import CHAT_PROMPTS
from agentic_librarian.ideas import web
from agentic_librarian.ideas.cycle import LIMITS
from agentic_librarian.ideas.web import WebBook, WebFinds
from test.unit import claude_wire as cw

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "claude_web_timing_trial.py"
_spec = importlib.util.spec_from_file_location("claude_web_timing_trial", _SCRIPT)
trial = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = trial  # its dataclasses look their module up while the class is made
_spec.loader.exec_module(trial)

TODAY = date(2026, 12, 31)
MODEL = "claude-haiku-5-5"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """No chat switch, Claude setting, model setting or key of the developer's environment reaches the trial."""
    for name in list(os.environ):
        upper = name.upper()
        if upper.startswith(("CHAT_", "CLAUDE_", "ANTHROPIC")) or upper.endswith("_MODEL"):
            monkeypatch.delenv(name)
    monkeypatch.setattr(trial, "HTTP_CLIENTS", None)


@pytest.fixture
def applied() -> object:
    """The eval's Claude configuration in the environment, as the trial runs with it."""
    with trial.applied(trial.load_config(trial.CONFIG)) as config:
        yield config


def _book(n: int) -> WebBook:
    return WebBook(title=f"Made-up Book {n}", author="Nobody Real", year=2020, pages_say="Says nothing.")


def _usage(
    input_tokens: int = 2000, output: int = 500, searches: int = 2, read: int = 0, write: int = 0
) -> ClaudeUsage:
    return ClaudeUsage(
        input_tokens=input_tokens,
        output_tokens=output,
        cache_read_input_tokens=read,
        cache_creation_input_tokens=write,
        web_search_requests=searches,
    )


def _money(cap: float = 0.5) -> object:
    config = trial.load_config(trial.CONFIG)
    with trial.applied(config):
        return trial.Money.for_model(MODEL, cap=cap, request=trial.plan_requests(30.0, TODAY)[0].request)


# --- what is sent ----------------------------------------------------------------------------------------------------


def _cycle_request(web_request: web.WebRequest) -> HelperRequest:
    """What the cycle's `ask_the_web` sends for this request on Claude, with the cycle's limit."""
    seen: list[HelperRequest] = []

    def recording(request: HelperRequest) -> HelperAnswer:
        seen.append(request)
        return HelperAnswer(data=WebFinds(books=[]))

    web.ask_the_web(web_request, seconds=LIMITS.web, provider="claude", run=recording)
    return seen[0]


def test_the_six_requests_are_the_cycles_but_for_the_limit(applied: object) -> None:
    planned = trial.plan_requests(30.0, TODAY)

    assert len(planned) == 6
    assert sorted(p.web.idea.reach for p in planned) == ["close"] * 3 + ["stretch"] * 3
    assert sum(1 for p in planned if p.web.avoid) == 3  # one wish carries a refusal, for its three ideas
    for one in planned:
        request = one.request
        assert request.instructions == CHAT_PROMPTS.load(web.PROMPT).render()
        assert request.text == web.request_text(one.web)
        assert request.model == MODEL
        assert request.web_search is True
        assert request.max_searches == web.CLAUDE_SEARCHES == 2
        assert request.answer is WebFinds
        assert request.timeout_seconds == 30.0
        assert request.helper == web.HELPER
        assert request.read_url is None
        assert replace(request, timeout_seconds=LIMITS.web) == _cycle_request(one.web)


def test_the_helper_is_the_cycles_but_for_its_meter_and_a_watching_client(applied: object) -> None:
    thinking = claude_chat.thinking_plan(claude_chat.models())
    cycle = claude_chat.search_helper(
        claude_chat.TurnClients(adk=None, helper=None),
        key_source="app",
        cache=claude_chat.caching_on(),
        thinking=thinking,
    )
    watch = trial.Watch()
    helper = trial.trial_helper(cycle, object(), watch)

    for one in fields(cycle):
        if one.name not in ("client", "meter"):
            assert getattr(helper, one.name) == getattr(cycle, one.name), one.name
    assert helper.cache_instructions is True  # CLAUDE_PROMPT_CACHE = "on" in the configuration
    assert helper.stops_thinking is claude_chat.accepts_disabled_thinking  # CLAUDE_THINKING = "off"
    assert helper.meter == watch.meter


def test_the_trial_sends_exactly_the_planned_requests_three_at_a_time(applied: object) -> None:
    planned = trial.plan_requests(30.0, TODAY)
    sent: list[HelperRequest] = []
    lock = threading.Lock()
    now = {"in flight": 0, "most": 0}

    def make_run(watch: object):
        def run(request: HelperRequest) -> HelperAnswer:
            with lock:
                sent.append(request)
                now["in flight"] += 1
                now["most"] = max(now["most"], now["in flight"])
            time.sleep(0.05)
            watch.meter(MODEL, _usage())
            with lock:
                now["in flight"] -= 1
            return HelperAnswer(data=WebFinds(books=[_book(1)]))

        return run

    rows = trial.run_trial(planned, together=3, money=_money(), make_run=make_run, out=lambda line: None)

    assert len(rows) == 6
    assert now["most"] == 3
    assert sorted(sent, key=lambda r: r.text) == sorted((p.request for p in planned), key=lambda r: r.text)


# --- the cap ---------------------------------------------------------------------------------------------------------


def test_the_cap_refuses_a_round_that_could_pass_it(applied: object) -> None:
    money = _money()
    money.cap = 3 * money.ceiling - 0.0001
    called: list[int] = []
    said: list[str] = []

    def make_run(watch: object):
        return lambda request: called.append(1) or HelperAnswer(data=WebFinds(books=[]))

    rows = trial.run_trial(
        trial.plan_requests(30.0, TODAY), together=3, money=money, make_run=make_run, out=said.append
    )

    assert rows == [] and called == []
    assert any("cap" in line for line in said)


def test_the_cap_stops_between_rounds_when_failures_are_charged_their_ceiling(applied: object) -> None:
    money = _money()
    money.cap = 5 * money.ceiling  # the first round of three fits; with its three failures charged, a second does not
    said: list[str] = []

    def make_run(watch: object):
        return lambda request: HelperAnswer(problem="failed", detail="provider_error 500")

    rows = trial.run_trial(
        trial.plan_requests(30.0, TODAY), together=3, money=money, make_run=make_run, out=said.append
    )

    assert len(rows) == 3
    assert money.charged_total(rows) == pytest.approx(3 * money.ceiling)
    assert any("cap" in line for line in said)


def test_the_estimated_worst_case_assumes_the_price_breakpoint_as_the_input(applied: object) -> None:
    """Haiku 5.5: 100,000 input tokens (where its dearer rates begin; nothing enforces it) at the cache-write rate, the
    dearer one, and 8,192 output tokens, for each of three responses (a call and its two continuations), plus two
    searches."""
    money = _money()
    per_response = 100_000 * 0.125 / 1e6 + 8192 * 0.50 / 1e6
    assert money.ceiling == pytest.approx(3 * per_response + 2 * 10.0 / 1000) == pytest.approx(0.069788)
    assert money.assumed_input == 100_000
    assert 6 * money.ceiling <= trial.CAP_USD < 8 * money.ceiling  # the six of 31 Dec fit; seven by the estimate


def test_a_metered_response_above_the_breakpoint_is_priced_at_the_dearer_rates(applied: object) -> None:
    money = _money()
    watch = trial.Watch()
    watch.meter(MODEL, _usage(input_tokens=150_000, output=1_000, searches=0))
    assert money.measured(watch) == pytest.approx((150_000 * 0.50 + 1_000 * 2.50) / 1e6)
    assert watch.largest_input() == 150_000


def _reads(inputs: list[int]):
    """A fake helper whose n-th request meters a response that read inputs[n] tokens."""
    asked = iter(inputs)
    lock = threading.Lock()

    def make_run(watch: object):
        def run(request: HelperRequest) -> HelperAnswer:
            with lock:
                tokens = next(asked)
            watch.meter(MODEL, _usage(input_tokens=tokens, output=500))
            return HelperAnswer(data=WebFinds(books=[]))

        return run

    return make_run


def test_a_response_that_reads_more_than_the_estimate_assumes_stops_the_trial(applied: object) -> None:
    """The estimate assumes no response reads more than 100,000 tokens, and nothing enforces it: a round that shows it
    false is the last one, whatever is left of the cap."""
    money = _money(cap=50.0)
    said: list[str] = []

    rows = trial.run_trial(
        trial.plan_requests(30.0, TODAY),
        together=3,
        money=money,
        make_run=_reads([2_000, 150_000, 2_000, 2_000, 2_000, 2_000]),
        out=said.append,
    )

    assert len(rows) == 3
    assert any(
        "a response read 150,000 input tokens, more than the estimate assumes (100,000); no further round is sent"
        in line
        for line in said
    )
    (big,) = [row for row in rows if row.watch.largest_input() == 150_000]
    assert money.measured(big.watch) == pytest.approx((150_000 * 0.50 + 500 * 2.50) / 1e6 + 2 * 10.0 / 1000)
    summary = trial.summary(rows, money)
    assert "Largest input one response read: 150,000 tokens" in summary
    assert "the estimate assumes at most 100,000" in summary


def test_a_run_that_stays_under_the_assumed_input_sends_every_round(applied: object) -> None:
    said: list[str] = []
    rows = trial.run_trial(
        trial.plan_requests(30.0, TODAY),
        together=3,
        money=_money(),
        make_run=_reads([2_000, 99_000, 2_000, 2_000, 100_000, 2_000]),
        out=said.append,
    )
    assert len(rows) == 6 and not any("no further round" in line for line in said)
    assert "Largest input one response read: 100,000 tokens" in trial.summary(rows, _money())


# --- the report ------------------------------------------------------------------------------------------------------


class FakeClock:
    """Time that moves only when a fake request says so: the durations are the test's, not the machine's."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _scripted(clock: FakeClock):
    """Six answers by idea number: in time, late, failed at once, cut off by our limit, cut off by length, refused."""
    order = iter(range(6))

    def make_run(watch: object):
        n = next(order)

        def run(request: HelperRequest) -> HelperAnswer:
            if n == 0:
                clock.now += 4.2
                watch.meter(MODEL, _usage(searches=2, read=1000, write=0))
                watch.note_stop("end_turn", thinking_blocks=1)
                return HelperAnswer(data=WebFinds(books=[_book(1), _book(2), _book(3)]))
            if n == 1:
                clock.now += 12.6
                watch.meter(MODEL, _usage(searches=1))
                watch.note_stop("end_turn", thinking_blocks=1)
                return HelperAnswer(data=WebFinds(books=[_book(1)]))
            if n == 2:
                clock.now += 0.8
                return HelperAnswer(problem="failed", detail="provider_error 500")
            if n == 3:
                clock.now += 0.3  # our limit (0.3 s here) ends the wait while the request is still out
                time.sleep(0.6)
                return HelperAnswer(data=WebFinds(books=[]))
            if n == 4:
                clock.now += 19.0
                watch.meter(MODEL, _usage(output=8192, searches=2))
                watch.note_stop("max_tokens", thinking_blocks=1)
                return HelperAnswer(problem="cut_off", detail="max_tokens")
            clock.now += 2.0
            watch.meter(MODEL, _usage(input_tokens=500, output=20, searches=0))
            watch.note_stop("refusal", thinking_blocks=0)
            return HelperAnswer(problem="refused", detail="refusal cyber")

        return run

    return make_run


def _scripted_report() -> tuple[list, object]:
    clock = FakeClock()
    money = _money()
    rows = trial.run_trial(
        trial.plan_requests(0.3, TODAY),
        together=1,
        money=money,
        make_run=_scripted(clock),
        out=lambda line: None,
        clock=clock,
        grace=0.0,
    )
    return rows, money


def test_the_table_and_summary_from_scripted_answers(applied: object) -> None:
    rows, money = _scripted_report()
    table = trial.table(rows, money)
    lines = table.splitlines()
    summary = trial.summary(rows, money)
    limit = f"{LIMITS.web:g} s"

    assert len(rows) == 6  # a failed, a cut-off and a refused request stop nothing
    assert lines[0].startswith(f"| # | Idea | Seconds | In time at {limit} | State |")
    body = lines[2:]
    assert len(body) == 6
    assert "| 4.2 | yes | data |" in body[0] and "| 3 |" in body[0]
    assert f"| 12.6 | {'yes' if LIMITS.web >= 12.6 else 'no'} | data |" in body[1]
    assert "| 0.8 | no | failed (provider_error 500) |" in body[2]  # a fast failure is never in time
    assert "failed (TimeoutError)" in body[3]
    assert "cut_off (max_tokens)" in body[4]
    assert "refused (refusal cyber)" in body[5]
    assert all("| yes |" not in line for line in body[2:])
    assert "end_turn" in body[0] and "max_tokens" in body[4] and "refusal" in body[5]
    assert "Made-up Book" not in table and "Made-up Book" not in summary  # counts only: pasteable into a public issue

    # Timing over the two that answered only (4.2 and 12.6 s); 0.8, 2.0 and 19.0 s are failures, not answers.
    assert "Answered with data: 2 of 6 sent" in summary
    assert "median 8.4 s" in summary
    assert "slowest 12.6 s" in summary
    assert f"within {limit}: {1 if LIMITS.web < 12.6 else 2} of 2 answered" in summary
    assert "within 8 s: 1 of 2 answered" in summary
    assert "within 12 s: 1 of 2 answered" in summary
    assert "within 20 s: 2 of 2 answered" in summary
    assert "Cut off by our limit: 1 of 6, each at least 0.3 s (cut off)" in summary
    assert "cut_off (max_tokens): 1; failed (provider_error 500): 1; refused (refusal cyber): 1" in summary
    assert "19.0" not in summary and "0.8" not in summary
    measured = sum(money.measured(row.watch) for row in rows)
    assert f"measured ${measured:.4f}" in summary
    assert "ledger" in summary


@pytest.mark.parametrize(
    ("web", "bands", "late_one"),
    [(8.0, [8, 12, 20], "no"), (15.0, [8, 12, 15, 20], "yes")],
    ids=["before-ADR-147", "after-ADR-147"],
)
def test_the_report_judges_against_the_cycles_limit_whatever_it_is(
    applied: object, monkeypatch: pytest.MonkeyPatch, web: float, bands: list[int], late_one: str
) -> None:
    """The cycle's limit was 8 s when the trial ran and is 15 s after ADR-147: the header, the "in time" column and the
    bands follow it, in ascending order and each once, whichever change lands first."""
    monkeypatch.setattr(trial, "LIMITS", replace(LIMITS, web=web))
    rows, money = _scripted_report()
    table = trial.table(rows, money)
    summary = trial.summary(rows, money)

    assert table.splitlines()[0].startswith(f"| # | Idea | Seconds | In time at {web:g} s | State |")
    assert "| 4.2 | yes | data |" in table and f"| 12.6 | {late_one} | data |" in table
    assert trial.bands() == tuple(float(band) for band in bands)
    said = [float(part.split(" s:")[0]) for part in summary.split("within ")[1:]]
    assert said == sorted(set(said)) == [float(band) for band in bands]


def test_a_failed_or_refused_request_is_charged_its_ceiling(applied: object) -> None:
    clock = FakeClock()
    money = _money()
    rows = trial.run_trial(
        trial.plan_requests(0.3, TODAY),
        together=1,
        money=money,
        make_run=_scripted(clock),
        out=lambda line: None,
        clock=clock,
        grace=0.0,
    )

    assert money.charged(rows[0]) == pytest.approx(money.measured(rows[0].watch))
    for row in rows[2:]:
        assert money.charged(row) == pytest.approx(money.ceiling)


# --- the key, and the run on the wire ----------------------------------------------------------------------------------


def _http_pair(handler) -> tuple[httpx2.AsyncClient, httpx2.Client]:
    transport = httpx2.MockTransport(handler)
    return httpx2.AsyncClient(transport=transport, trust_env=False), httpx2.Client(transport=transport, trust_env=False)


class WebWire:
    """A fake Claude API for the six web requests, answering by the idea's kind of book."""

    def __init__(self) -> None:
        self.sent: list[tuple[dict, dict]] = []
        self.lock = threading.Lock()

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content.decode("utf-8"))
        with self.lock:
            self.sent.append((dict(request.headers), body))
        kind = next(line for line in body["messages"][0]["content"].splitlines() if line.startswith("Kind of book: "))
        if "sea adventure" in kind:  # in the last round, so that the stop on a key failure leaves the six whole
            return httpx2.Response(
                401, json={"type": "error", "error": {"type": "authentication_error", "message": "x"}}
            )
        if "cozy village" in kind:
            return httpx2.Response(500, json={"type": "error", "error": {"type": "api_error", "message": "x"}})
        books = {"books": [_book(1).model_dump(), _book(2).model_dump()]}
        stop = "refusal" if "nature writing" in kind else "end_turn"
        served = {
            "id": "msg_offline",
            "type": "message",
            "role": "assistant",
            "model": body["model"],
            "stop_sequence": None,
            "stop_reason": stop,
            "content": [cw.thinking_block("", "sig"), cw.text_block(json.dumps(books))],
            "usage": {
                **cw.usage(1500, 400, cache_read=0, cache_write=2600),
                "server_tool_use": {"web_search_requests": 2},
            },
        }
        return httpx2.Response(200, json=served, headers={"request-id": "req_offline"})


def test_a_run_on_the_wire_keeps_the_key_out_of_every_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, caplog: pytest.LogCaptureFixture
) -> None:
    wire = WebWire()
    monkeypatch.setenv(trial.KEY_SETTING, cw.FAKE_KEY)
    monkeypatch.setattr(trial, "HTTP_CLIENTS", lambda: _http_pair(wire.handle))
    caplog.set_level(logging.DEBUG)

    code = trial.main(["--seconds", "10", "--together", "3"])
    out, err = capsys.readouterr()

    assert code == 0
    assert cw.FAKE_KEY not in out + err + caplog.text
    for record in caplog.records:
        assert cw.FAKE_KEY not in str(record.args) and cw.FAKE_KEY not in record.getMessage()
    # The key went where it should, and the requests were the cycle's.
    assert len(wire.sent) == 7  # six, and one more try of the 500
    for headers, body in wire.sent:
        assert headers["authorization"] == f"Bearer {cw.FAKE_KEY}"
        assert body["model"] == MODEL
        assert body["tools"] == [
            {"type": "web_search_20260209", "name": "web_search", "max_uses": 2, "allowed_callers": ["direct"]}
        ]
        assert body["thinking"] == {"type": "adaptive"}
        assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "failed (key_invalid 401)" in out
    assert "failed (provider_error 500)" in out
    assert "refused (refusal)" in out
    assert out.count("| data |") == 3
    assert "Made-up Book" not in out


def test_an_error_on_the_way_never_prints_its_message(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv(trial.KEY_SETTING, cw.FAKE_KEY)

    def broken() -> tuple:
        raise RuntimeError(f"transport could not start with {cw.FAKE_KEY}")

    monkeypatch.setattr(trial, "HTTP_CLIENTS", broken)

    code = trial.main(["--together", "3"])
    out, err = capsys.readouterr()

    assert code == 1
    assert "RuntimeError" in out + err
    assert cw.FAKE_KEY not in out + err


def test_it_refuses_without_the_key(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(trial, "HTTP_CLIENTS", _refuse_to_build)

    code = trial.main([])
    out, err = capsys.readouterr()

    assert code == 1
    assert trial.KEY_SETTING in out + err
    assert "Nothing was sent" in out + err


def test_it_refuses_while_anthropic_log_is_set(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv(trial.KEY_SETTING, cw.FAKE_KEY)
    monkeypatch.setenv("ANTHROPIC_LOG", "debug")
    monkeypatch.setattr(trial, "HTTP_CLIENTS", _refuse_to_build)

    code = trial.main([])
    out, err = capsys.readouterr()

    assert code == 1
    assert "ANTHROPIC_LOG" in out + err
    assert cw.FAKE_KEY not in out + err


def _refuse_to_build() -> tuple:
    raise AssertionError("a client was built")


def test_a_dry_run_sends_nothing_and_prints_the_plan(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(trial, "HTTP_CLIENTS", _refuse_to_build)
    monkeypatch.setattr(claude_chat, "turn_clients", _refuse_to_build)

    code = trial.main(["--dry-run", "--together", "3"])
    out, _err = capsys.readouterr()

    assert code == 0
    assert out.count("| close |") + out.count("| stretch |") == 6
    assert "2 rounds of 3" in out
    assert "worst case $0.4187" in out
    assert "estimated worst case of $0.0698 a request" in out
    assert "assumes that no response reads more than 100,000 input tokens" in out
    assert "nothing enforces that" in out
    assert "the cost can pass the cap by one round's cost" in out
    assert "that round's cost is not bounded by this script if its responses read far more than 100,000 tokens" in out
    assert "one round at most" not in out
    assert "hard" not in out.lower()
    assert "estimate $0.1306" in out  # 6 x (3,000 x $0.125 + 2,800 x $0.50) / 1e6 + 6 x 2 x $0.01 = $0.13065
    assert "Nothing was sent" in out


def test_a_run_prints_each_round_as_it_ends_and_a_summary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setenv(trial.KEY_SETTING, cw.FAKE_KEY)
    monkeypatch.setattr(trial, "HTTP_CLIENTS", lambda: _http_pair(WebWire().handle))

    assert trial.main(["--seconds", "10", "--together", "3"]) == 0
    out = capsys.readouterr().out

    assert out.index("Round 1:") < out.index("Round 2:") < out.index("Summary of the 6 requests measured:")


def test_an_error_after_round_one_keeps_its_lines_and_a_summary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    wire = WebWire()
    monkeypatch.setenv(trial.KEY_SETTING, cw.FAKE_KEY)
    monkeypatch.setattr(trial, "HTTP_CLIENTS", lambda: _http_pair(wire.handle))
    checks = iter([True])

    def room_for(self: object, rows: list, requests: int) -> bool:
        try:
            return next(checks)
        except StopIteration:
            raise RuntimeError("something broke between the rounds") from None

    monkeypatch.setattr(trial.Money, "room_for", room_for)

    code = trial.main(["--seconds", "10", "--together", "3"])
    out = capsys.readouterr().out

    assert code == 1
    assert len(wire.sent) == 4  # round 1 alone: three, and one more try of the 500
    assert "Round 1:" in out and "Round 2:" not in out
    round_one = out[out.index("Round 1:") : out.index("Summary of the")]
    assert sum(1 for line in round_one.splitlines() if line.startswith(("| 1 |", "| 2 |", "| 3 |"))) == 3
    assert "Summary of the 3 requests measured:" in out
    assert out.index("Summary of the 3") < out.index("Stopped: RuntimeError")


def test_an_interrupt_sends_no_further_round(applied: object) -> None:
    stop = threading.Event()
    sent: list[str] = []
    said: list[str] = []

    def make_run(watch: object):
        def run(request: HelperRequest) -> HelperAnswer:
            sent.append(request.text)
            stop.set()  # Ctrl-C while round 1 is out
            return HelperAnswer(data=WebFinds(books=[]))

        return run

    rows = trial.run_trial(
        trial.plan_requests(30.0, TODAY), together=3, money=_money(), make_run=make_run, out=said.append, stop=stop
    )

    assert len(rows) == 3 and len(sent) == 3
    assert any("Round 2 not sent: interrupted" in line for line in said)


def test_the_first_ctrl_c_sets_the_stop_even_under_asyncio_run() -> None:
    import asyncio
    import signal

    stop = threading.Event()
    said: list[str] = []

    async def inside() -> object:
        return signal.getsignal(signal.SIGINT)

    before = signal.getsignal(signal.SIGINT)
    with trial.interrupts_stop(stop, said.append):
        handler = asyncio.run(inside())  # asyncio.run must leave our handler in place, not put its cancel there
        handler(signal.SIGINT, None)
        assert stop.is_set()
        assert signal.getsignal(signal.SIGINT) is signal.default_int_handler  # a second Ctrl-C raises as usual
    assert signal.getsignal(signal.SIGINT) is before
    assert said and "no further round" in said[0]


def test_a_key_failure_sends_no_further_round(applied: object) -> None:
    said: list[str] = []
    sent: list[str] = []

    def make_run(watch: object):
        def run(request: HelperRequest) -> HelperAnswer:
            sent.append(request.text)
            return HelperAnswer(problem="failed", detail="no_credit 400")

        return run

    rows = trial.run_trial(
        trial.plan_requests(30.0, TODAY), together=3, money=_money(cap=5.0), make_run=make_run, out=said.append
    )

    assert len(rows) == 3 and len(sent) == 3
    assert any("Round 2 not sent: failed (no_credit 400)" in line for line in said)


def test_a_second_ctrl_c_keeps_every_dispatched_request_in_the_rows(applied: object, monkeypatch) -> None:
    """The review of #445: a second Ctrl-C while a round runs left the round out of the summary, though its requests
    were sent and billed. Those that answered keep their usage; those still out are charged their worst case."""
    released = threading.Event()
    first = threading.Lock()

    entered: list[int] = []

    def make_run(watch: object):
        def run(request: HelperRequest) -> HelperAnswer:
            entered.append(1)
            if not first.acquire(blocking=False):  # one answers at once; the others are still out at the Ctrl-C
                released.wait(10)
            watch.meter(MODEL, _usage(output=500))
            return HelperAnswer(data=WebFinds(books=[]))

        return run

    def interrupted(futures):
        # All three were sent, and the first has answered, when the second Ctrl-C comes.
        deadline = time.monotonic() + 5
        while (len(entered) < 3 or not any(f.done() for f in futures)) and time.monotonic() < deadline:
            time.sleep(0.01)
        raise KeyboardInterrupt

    monkeypatch.setattr(trial, "wait_all", interrupted)
    money = _money()
    rows: list = []
    said: list[str] = []
    planned = trial.plan_requests(30.0, TODAY)[:3]
    try:
        with pytest.raises(KeyboardInterrupt):
            trial.run_trial(planned, together=3, money=money, make_run=make_run, out=said.append, rows=rows)
    finally:
        released.set()

    assert len(rows) == 3
    answered = [row for row in rows if row.answered]
    assert len(answered) == 1 and answered[0].watch.total().output_tokens == 500
    out = [row for row in rows if not row.answered]
    assert {row.state for row in out} == {"failed (interrupted)"}
    assert money.charged_total(rows) == pytest.approx(money.measured(answered[0].watch) + 2 * money.ceiling)
    assert "Answered with data: 1 of 3 sent" in trial.summary(rows, money)
    assert any("interrupted" in line for line in said)


def test_a_request_ask_never_sent_is_not_waited_for_nor_charged(applied: object, monkeypatch) -> None:
    """The review of #445: when `ask` returns before handing the request to the helper (its time already up), the count
    stayed busy, the trial waited out its grace and printed "still out ... charged its worst case" for nothing sent."""
    sent: list[str] = []

    def make_run(watch: object):
        return lambda request: sent.append(request.text) or HelperAnswer(data=WebFinds(books=[]))

    def gives_up_at_once(request, *, seconds, provider, run):
        return HelperAnswer(problem="failed", detail="TimeoutError")

    planned = trial.plan_requests(30.0, TODAY)[:1]  # built by the real `ask_the_web`, before it is replaced
    money = _money()
    monkeypatch.setattr(trial.web, "ask_the_web", gives_up_at_once)
    said: list[str] = []
    started = time.monotonic()

    rows = trial.run_trial(planned, together=1, money=money, make_run=make_run, out=said.append, grace=2.0)

    assert time.monotonic() - started < 1.5  # the 2 s grace was not waited out
    assert sent == [] and len(rows) == 1
    (row,) = rows
    assert row.state == "failed (not sent)" and not row.cut_off and not row.watch.sent
    assert money.charged(row) == 0.0
    assert not any("still out" in line for line in said)


def test_a_late_run_after_ask_gave_up_before_it_began_sends_nothing(applied: object) -> None:
    """When `ask` gave up before its worker thread entered the run, the run that starts afterwards sends nothing: the
    count was settled already, and an answer nobody waits for would only be paid for."""
    watch = trial.Watch()
    sent: list[str] = []
    run = watch.working(lambda request: sent.append("sent") or HelperAnswer(data=WebFinds(books=[])))
    watch.begin()
    assert watch.settle_unsent() is True
    answer = run(trial.plan_requests(30.0, TODAY)[0].request)
    assert sent == [] and answer.detail == "not sent" and watch.wait_idle(0.1)


def test_the_grace_wait_covers_late_metering(applied: object) -> None:
    """A request our limit stopped waiting for is metered later: the next cap check must see that usage."""
    released = threading.Event()

    def make_run(watch: object):
        def run(request: HelperRequest) -> HelperAnswer:
            time.sleep(0.4)  # past the 0.2 s limit: `ask` has given up on it
            released.wait(5)
            time.sleep(0.2)  # the response is back; the helper meters it a moment later
            watch.meter(MODEL, _usage(output=600))
            return HelperAnswer(data=WebFinds(books=[]))

        return run

    planned = trial.plan_requests(0.2, TODAY)[:1]
    threading.Timer(0.5, released.set).start()
    rows = trial.run_trial(planned, together=1, money=_money(), make_run=make_run, out=lambda line: None, grace=3.0)

    assert rows[0].state == "failed (TimeoutError)"
    assert rows[0].watch.usages, "the trial went on before the late usage was metered"
