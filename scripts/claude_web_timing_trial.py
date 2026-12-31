"""Operator trial (paid: Claude; operator-run, never CI) for GH #190: how long does Claude's web request per idea take?

The new cycle asks the web once per idea (`ideas/web.py`, `ask_the_web`), within the cycle's limit for it
(`ideas/cycle.py`, `LIMITS.web`; 8 s when the trial ran on 31 Dec 2026). On Gemini 8 s fit. On Claude Haiku 5.5 the
smoke run of 31 Dec had 5 of 6 such requests late at 8 s, 4 of them ended by our own client at about 9 seconds, so how
long the request really took was not known. This sends the cycle's
request for six made-up ideas, unchanged but for its limit (`--seconds`, default 30), and prints how long each took.

What is the cycle's, and how: the configuration is the eval's Claude one (`evals/configs/claude-ideas-critic.toml`), put
in the environment as the eval puts it (`evals.config.apply_config`); each request is built by `ask_the_web` itself, with
the instructions, the request text, the model (`web.MODELS["claude"]`), the search limit (`web.CLAUDE_SEARCHES`) and the
answer's format it gives every idea; the helper is the one the eval's Claude turn hands `find_books`
(`claude_chat.search_helper`: thinking, caching, continuations), on the turn's pinned clients (`claude_chat.turn_clients`,
one pair, closed at the end). Two things are swapped, neither in what is sent: the helper's meter sums the usage in
memory instead of writing a usage row (this needs no database and writes none), and its client is wrapped so that each
response's stop reason and its number of thinking blocks are noted (never their text); the request goes through the
pinned client's own `messages.create`. No Gemini model is asked.

    python scripts/claude_web_timing_trial.py --dry-run --together 3     # the requests and the price; sends nothing
    python scripts/claude_web_timing_trial.py --together 3               # the approved trial: two rounds of three

`--together` is 1 by default (one request at a time). The trial the owner approved runs `--together 3`, three side by
side, as the cycle sends them: the smoke's requests ran three at once, which may itself slow them.

The key is read from `CLAUDE_CHAT_API_KEY`, where the eval's Claude route reads it (`.env` is loaded first, as
`librarian-eval` does), and is never printed: an error on the way is printed by its kind alone. The trial refuses to
start without the key, while `ANTHROPIC_LOG` is set, or with a chat switch or Claude setting in the environment that the
configuration does not set (`evals.config.refuse_stray_switches`).

**The cap** (`--cap`, dollars, default 0.50) is held against an estimate before each round and against what was
metered after it. Before a round, what was metered so far (a request without an answer at its estimated worst case)
plus the estimated worst case of every request of the round must fit. The estimate assumes that no response reads more
than the pricing breakpoint (`long_over_input_tokens`: 100,000 input tokens on Haiku 5.5) at the rates below it, with
the limits the helper does enforce: three responses (a call and two continuations), its output limit each, and its
searches. Nothing enforces that assumption: the input includes what the web search returns, and no setting bounds it
short of the model's context window. So the trial checks it: when any response's metered input passes the breakpoint,
no further round is sent, whatever is left of the cap; it sees only usage that arrived within the grace after a round
(`GRACE_SECONDS`), so a response still out then is charged its estimated worst case but its input is never checked. The
check runs only between rounds: the cost can pass the cap by one round's cost, and that round's cost is not bounded by
this script if its responses read far more than 100,000 tokens, at the dearer rates above it; the first round can
overshoot so too. What the estimate also does not cover: (a) an error response (a 5xx, a 429) is assumed not billed;
(b) a connection that drops after the server finished can be billed and then tried once more (`ClaudeHelper._send`), so
a request can have up to 6 billed responses (a call and two continuations, each tried twice) where the estimate counts
3; (c) the estimate counts 2 searches, the request's limit, as the API counts them across a paused turn; if it did not,
the helper could run 3 (it sends a continuation only while fewer than 2 have run), and a billed response lost to a
dropped connection carries searches of its own. A request without a usable answer after its helper call began is
charged the larger of what was metered and the estimated worst case. What is measured is not added to the eval's monthly ledger: `scripts/critic_trial.py` adds nothing to it
either.

What is printed holds counts and times only, no title from an answer, so that it can be pasted into a public issue:
the plan, then each round's lines as soon as the round has ended, then a summary of what was measured, which is printed
also after an error or Ctrl-C. Timing figures are over the requests that answered; one our limit cut off is counted
apart as "at least" the limit, and failures apart by kind. The first Ctrl-C sends no further round; a second stops
waiting, and the round's requests are in the summary all the same, those still out charged their estimated worst case
(a further Ctrl-C while the interrupted round is being collected can still drop it from the summary). A key
failure (an invalid key, no permission, no credit, a spend limit) sends no further round either. A request that `ask`
gave up on before handing it to the helper (its time already up) was never sent: it shows as "not sent" and costs
nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import signal
import statistics
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_all
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any

from agentic_librarian.agents import claude_chat
from agentic_librarian.agents.claude_client import LOG_SETTING
from agentic_librarian.agents.claude_helper import ClaudeHelper, ClaudeUsage
from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest, Run
from agentic_librarian.evals.config import (
    CLAUDE_KEY_SETTING,
    CLAUDE_THINKING_OUTPUT_FACTOR,
    EXPLORER_AGENT_NAME,
    HELPER_TOKENS,
    EvalConfig,
    apply_config,
    load_config,
    load_prices,
    price_call,
    refuse_stray_switches,
    require_claude_key,
)
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.records import ModelCall
from agentic_librarian.ideas import web
from agentic_librarian.ideas.answer import Idea
from agentic_librarian.ideas.cycle import LIMITS
from agentic_librarian.ideas.web import WebFinds, WebRequest

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "evals" / "configs" / "claude-ideas-critic.toml"
PRICES = ROOT / "evals" / "prices.toml"
KEY_SETTING = CLAUDE_KEY_SETTING
SECONDS = 30.0
CAP_USD = 0.50
# The times the summary counts answers within, besides the cycle's share (`bands`): the share when the trial ran, and two
# longer ones a decision might pick.
FIXED_BANDS = (8.0, 12.0, 20.0)
# After a round, how long to wait for a request our limit stopped waiting for: the helper's own deadline is the limit,
# with at least a second for its last read (`ClaudeHelper._send`), so its usage arrives within about a second more.
GRACE_SECONDS = 2.0
# The failure kinds after which every further request would fail the same way, and could still cost (`claude_client`).
KEY_FAILURES = frozenset({"key_invalid", "key_no_permission", "no_credit", "spend_limit"})
# Builds the turn's two HTTP clients (`claude_chat.HttpClients`); None is the SDK's own. Only tests set it.
HTTP_CLIENTS: claude_chat.HttpClients | None = None


NOTES = """before a run:
  - start it from this checkout with its src first, so that the reviewed code is what runs:
      PYTHONPATH=src python scripts/claude_web_timing_trial.py --together 3
    (the plan prints "Code: this checkout's src" when it is).
  - ANTHROPIC_LOG must not be set (the trial refuses: the SDK would log the requests).
  - the key is read from CLAUDE_CHAT_API_KEY; .env is loaded first by python-dotenv, which looks in this script's
    folder and then in each folder above it and takes the first .env it finds (from a worktree under
    .claude/worktrees, the main checkout's, unless the worktree has its own). A variable already set is kept.

what else is printed during a run:
  - on stdout, one JSON line per response from the app's search log (core.search_log.log_grounded_search,
    "grounded_search"): the model asked and the model that answered, the number of searches, whether results came,
    and the caller (helper.explorer). No key, no request text, no reader data.
  - on stderr, a warning line per request without a usable answer (helpers.ask): the kind of problem only.
"""


class RefusedError(Exception):
    """The trial will not start; the message says why, and never holds a value of a setting."""


def _idea(reach: str, kind: str, book_like: str, why: str, *tropes: str) -> Idea:
    return Idea(reach=reach, kind=kind, book_like=book_like, why=why, tropes=list(tropes))


@dataclass(frozen=True)
class Wish:
    """A made-up reader's wish, read as the ideas Analyst reads one (`ideas.answer.Brainstorm`), and its three ideas."""

    name: str
    asked_for: tuple[str, ...]
    avoid: tuple[str, ...]
    ideas: tuple[Idea, ...]


# Two wishes of three ideas each, as two searches of the cycle: three close and three stretch ideas, one wish with a
# kind of book asked for and one with a refusal. Every word is invented here; no reader's data.
WISHES = (
    Wish(
        "A",
        asked_for=("a mystery",),
        avoid=(),
        ideas=(
            _idea("close", "cozy village mystery", "An amateur sleuth in a small community solves a crime through gossip,"
                  " tea and close attention.", "They rated several gentle mysteries highly.",
                  "Amateur Sleuth", "Small Town", "Closed Circle"),
            _idea("close", "historical detective novel", "A detective works a case in an earlier century, where the"
                  " customs of the time shape the clues.", "They often return to historical settings.",
                  "Historical Setting", "Police Procedural", "Red Herrings"),
            _idea("stretch", "literary puzzle novel", "A story built like a puzzle, where the way it is told hides the"
                  " answer.", "They enjoy working things out, and this asks a little more of them.",
                  "Unreliable Narrator", "Story within a Story", "Twist Ending"),
        ),
    ),
    Wish(
        "B",
        asked_for=(),
        avoid=("graphic violence",),
        ideas=(
            _idea("close", "sea adventure novel", "A crew on a long voyage faces weather, scarcity and each other.",
                  "They liked the survival stories they read.", "Ship Voyage", "Found Family", "Survival"),
            _idea("stretch", "nature writing", "A true account of a journey through wild country, told with close"
                  " attention to the land.", "Underneath the adventure they like quiet attention.",
                  "Journey", "Man against Nature", "Sense of Place"),
            _idea("stretch", "cozy fantasy", "A gentle fantasy where the stakes are small and the community matters more"
                  " than battles.", "They asked for adventure without gore.", "Found Family", "Low Stakes",
                  "Small Town"),
        ),
    ),
)  # fmt: skip


@dataclass(frozen=True)
class Planned:
    """One web request of the trial: the cycle's `WebRequest`, and the `HelperRequest` that `ask_the_web` makes of it."""

    label: str
    web: WebRequest
    request: HelperRequest[WebFinds]


def plan_requests(seconds: float, today: date) -> list[Planned]:
    """The six requests, each built by `ask_the_web` itself (nothing is sent: a recording `Run` answers).

    Call it with the configuration in the environment (`applied`): the model is the one `web.MODELS` reads there.
    """
    planned = []
    for wish in WISHES:
        for number, idea in enumerate(wish.ideas, start=1):
            asked = WebRequest(idea=idea, asked_for=wish.asked_for, avoid=wish.avoid, recent=False, today=today)
            seen: list[HelperRequest[Any]] = []

            def recording(request: HelperRequest[Any], seen: list[HelperRequest[Any]] = seen) -> HelperAnswer[Any]:
                seen.append(request)
                return HelperAnswer(data=WebFinds(books=[]))

            answer = web.ask_the_web(asked, seconds=seconds, provider="claude", run=recording)
            if not seen:
                raise RefusedError(f"the web request was not built ({answer.problem}: {answer.detail})")
            planned.append(Planned(f"{wish.name}{number}", asked, seen[0]))
    return planned


@contextlib.contextmanager
def applied(config: EvalConfig) -> Iterator[EvalConfig]:
    """The configuration's models and settings in the environment, as the eval runs with them; restored after."""
    before = dict(os.environ)
    apply_config(config)
    try:
        yield config
    finally:
        os.environ.clear()
        os.environ.update(before)


# --- what each request did ---------------------------------------------------------------------------------------------


class Watch:
    """What one request was billed for and how its responses ended, from the helper's meter and the watching client."""

    def __init__(self) -> None:
        self.usages: list[tuple[str, ClaudeUsage]] = []
        self.stops: list[str] = []
        self.thinking_blocks = 0
        self._busy = 0
        self._idle = threading.Condition()
        self._began = False  # the helper's call began: the request may have been sent
        self._settled = False  # `ask` returned without the helper's call having begun: nothing was or will be sent

    def meter(self, model: str, usage: ClaudeUsage) -> None:
        """The helper's `Meter`: in memory, in the place of a usage row."""
        with self._idle:
            self.usages.append((model, usage))

    def note_stop(self, reason: str | None, *, thinking_blocks: int) -> None:
        """One response's stop reason and its number of thinking blocks."""
        with self._idle:
            self.stops.append(str(reason))
            self.thinking_blocks += thinking_blocks

    def note(self, response: Any) -> None:
        """Note a Messages API response by its public fields; a thinking block's text is never read."""
        content = getattr(response, "content", None) or []
        thinking = sum(1 for block in content if getattr(block, "type", None) in ("thinking", "redacted_thinking"))
        self.note_stop(getattr(response, "stop_reason", None), thinking_blocks=thinking)

    def working(self, run: Run) -> Run:
        """`run`, counted from before it is handed to `ask` until the helper's whole call has returned.

        The whole call, not each HTTP request: the helper meters a response and may send a continuation after the
        request has come back, so a count around the request alone could read idle while late usage is still coming.
        `begin` is called by the trial before `ask`, so the count cannot be idle before the worker thread has started.
        """

        def counted(request: HelperRequest[Any]) -> HelperAnswer[Any]:
            with self._idle:
                if self._settled:  # `ask` has given up already: an answer nobody waits for would only be paid for
                    return HelperAnswer(problem="failed", detail="not sent")
                self._began = True
            try:
                return run(request)
            finally:
                self.end()

        return counted

    @property
    def sent(self) -> bool:
        """Whether the helper's call began, so that the request may have been sent and billed."""
        with self._idle:
            return self._began

    def settle_unsent(self) -> bool:
        """After `ask` returned: end the count for a call that never began, and keep it from beginning. Whether it did."""
        with self._idle:
            if self._began or self._settled:
                return False
            self._settled = True
            self._busy -= 1
            self._idle.notify_all()
            return True

    def begin(self) -> None:
        with self._idle:
            self._busy += 1

    def end(self) -> None:
        with self._idle:
            self._busy -= 1
            self._idle.notify_all()

    def wait_idle(self, seconds: float) -> bool:
        """Wait until the helper's call has returned, metering included, at most `seconds`; whether it has."""
        with self._idle:
            return self._idle.wait_for(lambda: self._busy <= 0, timeout=seconds)

    def largest_input(self) -> int:
        """The most input tokens one response of this request read, every kind counted; 0 before any."""
        with self._idle:
            return max((usage.all_input_tokens for _model, usage in self.usages), default=0)

    def total(self) -> ClaudeUsage:
        """Every response's usage added up."""
        with self._idle:
            usages = [usage for _model, usage in self.usages]
        return ClaudeUsage(
            input_tokens=sum(u.input_tokens for u in usages),
            output_tokens=sum(u.output_tokens for u in usages),
            cache_read_input_tokens=sum(u.cache_read_input_tokens for u in usages),
            cache_creation_input_tokens=sum(u.cache_creation_input_tokens for u in usages),
            web_search_requests=sum(u.web_search_requests for u in usages),
        )


class _Watched:
    """The pinned client's `messages.create`, called unchanged, with each response noted on a `Watch`.

    It holds the pinned client, and so the key: it has no repr of its own content, and nothing logs it.
    """

    def __init__(self, client: Any, watch: Watch) -> None:
        self._client = client
        self._watch = watch

    def __repr__(self) -> str:
        return "<watched Claude client>"

    @property
    def messages(self) -> _Watched:
        return self

    def create(self, **params: Any) -> Any:
        response = self._client.messages.create(**params)
        self._watch.note(response)
        return response


def trial_helper(cycle: ClaudeHelper, client: Any, watch: Watch) -> ClaudeHelper:
    """The cycle's helper (`claude_chat.search_helper`) with the watching client and the in-memory meter."""
    return replace(cycle, client=_Watched(client, watch), meter=watch.meter)


# --- the money -------------------------------------------------------------------------------------------------------


@dataclass
class Row:
    """One request as it went."""

    label: str
    reach: str
    seconds: float
    answer: HelperAnswer[WebFinds]
    watch: Watch = field(repr=False)

    @property
    def state(self) -> str:
        if self.answer.problem is None:
            return "data"
        return f"{self.answer.problem} ({self.answer.detail})" if self.answer.detail else self.answer.problem

    @property
    def books(self) -> int:
        return len(self.answer.data.books) if self.answer.data is not None else 0

    @property
    def answered(self) -> bool:
        """Whether a usable answer came: only these enter the timing figures."""
        return self.answer.problem is None

    @property
    def cut_off(self) -> bool:
        """Whether the limit ended the wait (`ask`'s TimeoutError, or the helper's own deadline at the same moment)."""
        return self.answer.problem == "failed" and (
            self.answer.detail == "TimeoutError" or "deadline" in self.answer.detail
        )

    @property
    def key_failure(self) -> bool:
        """Whether it failed in a way no other request with the same key can pass (`chat.backend.ErrorKind`)."""
        return self.answer.problem == "failed" and self.answer.detail.split(" ", 1)[0] in KEY_FAILURES


class Money:
    """The worst case of a request, what each one cost, and whether a round may be sent."""

    def __init__(
        self, *, model: str, cap: float, ceiling: float, estimate: float, prices: Any, assumed_input: int
    ) -> None:
        self.model = model
        self.cap = cap
        self.ceiling = ceiling  # the estimated worst case of a request: it assumes `assumed_input` (see the docstring)
        self.assumed_input = assumed_input
        self.estimate = estimate
        self._prices = prices

    @classmethod
    def for_model(cls, model: str, *, cap: float, request: HelperRequest[Any], responses: int | None = None) -> Money:
        """Prices from `evals/prices.toml`, by the eval's own pricing rule (`evals.config.price_call`).

        Args:
            model: The request's model.
            cap: The most the trial may cost, in dollars.
            request: One of the trial's requests: its output limit and its search limit.
            responses: The most responses one call may be billed for: the call and its continuations; None is the
                cycle's helper's (`ClaudeHelper.max_continuations` + 1).

        Raises:
            RefusedError: When the file gives the model no search price or no pricing breakpoint, so no estimate of
                its worst case can be made.
        """
        prices = load_prices(PRICES)
        price = prices.price_of(model)
        if price.search_per_1000_usd is None or price.long_over_input_tokens is None:
            raise RefusedError(
                f"{model} has no search price or no pricing breakpoint in {PRICES.name}: no estimate, no cap"
            )
        if responses is None:
            responses = 1 + cycle_helper().max_continuations
        searches = request.max_searches or 0
        search_usd = searches * price.search_per_1000_usd / 1000

        def tokens_usd(input_tokens: int, output_tokens: int) -> float:
            # Every input token at the dearer of the plain and the cache-write rates: any of them may be written.
            return max(
                _cost(prices, model, input_tokens, output_tokens),
                _cost(prices, model, input_tokens, output_tokens, written=input_tokens),
            )

        # An estimate, not a bound: it assumes no response reads more than the breakpoint (`run_trial` checks it).
        ceiling = responses * tokens_usd(price.long_over_input_tokens, request.max_output_tokens) + search_usd
        # As the eval estimates one web request (`evals.config._claude_search_usd`): its helper tokens, output times
        # the thinking allowance (a call with web search always thinks), every search it may run.
        tokens_in, tokens_out = HELPER_TOKENS[EXPLORER_AGENT_NAME]
        estimate = tokens_usd(tokens_in, round(tokens_out * CLAUDE_THINKING_OUTPUT_FACTOR)) + search_usd
        return cls(
            model=model,
            cap=cap,
            ceiling=ceiling,
            estimate=estimate,
            prices=prices,
            assumed_input=price.long_over_input_tokens,
        )

    def measured(self, watch: Watch) -> float:
        """What a request's responses cost, by the usage the API reported."""
        total = 0.0
        for answered_by, usage in list(watch.usages):
            call = ModelCall(
                agent=EXPLORER_AGENT_NAME,
                model=self.model,
                model_version=answered_by,
                input_tokens=usage.all_input_tokens,
                output_tokens=usage.output_tokens,
                search_queries=usage.web_search_requests,
                cached_input_tokens=usage.cache_read_input_tokens,
                cache_write_input_tokens=usage.cache_creation_input_tokens,
            )
            cost = price_call(call, self._prices)
            total += cost.usd + cost.search_usd
        return total

    def charged(self, row: Row) -> float:
        """What a request counts against the cap: what it cost, or, without a usable answer, its estimated worst case."""
        measured = self.measured(row.watch)
        if row.answer.problem is None or not row.watch.sent:
            return measured
        return max(measured, self.ceiling)

    def charged_total(self, rows: Sequence[Row]) -> float:
        return sum(self.charged(row) for row in rows)

    def room_for(self, rows: Sequence[Row], requests: int) -> bool:
        """Whether `requests` more can be sent even if each costs its worst case."""
        return self.charged_total(rows) + requests * self.ceiling <= self.cap


def _cost(prices: Any, model: str, input_tokens: int, output_tokens: int, *, written: int = 0) -> float:
    call = ModelCall(
        agent=EXPLORER_AGENT_NAME,
        model=model,
        model_version=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        search_queries=0,
        cache_write_input_tokens=written,
    )
    return price_call(call, prices).usd


def cycle_helper(clients: claude_chat.TurnClients | None = None) -> ClaudeHelper:
    """The helper the eval's Claude turn hands `find_books` (`claude_chat.search_helper`), by the settings in the
    environment; without clients it holds none (for the plan, which sends nothing)."""
    thinking = claude_chat.thinking_plan(claude_chat.models())
    return claude_chat.search_helper(
        clients or claude_chat.TurnClients(adk=None, helper=None),
        key_source="app",
        cache=claude_chat.caching_on(),
        thinking=thinking,
    )


# --- the trial -------------------------------------------------------------------------------------------------------


def run_trial(
    planned: Sequence[Planned],
    *,
    together: int,
    money: Money,
    make_run: Callable[[Watch], Run],
    out: Callable[[str], None] = print,
    clock: Callable[[], float] = time.monotonic,
    grace: float = GRACE_SECONDS,
    rows: list[Row] | None = None,
    stop: threading.Event | None = None,
) -> list[Row]:
    """Send the requests in rounds of `together`, each round only when the cap has room for its worst case.

    A request without a usable answer stops nothing, but a key failure (`KEY_FAILURES`) stops further rounds, and so
    does `stop` (set by Ctrl-C). Each round's lines are printed as soon as it has ended, into `rows` too when given, so
    that what was paid for is kept whatever happens after. After each round the trial waits up to `grace` for the
    helper calls our limit stopped waiting for, so that their usage is counted before the next check of the cap.
    """
    rows = [] if rows is None else rows
    rounds = [list(planned[start : start + together]) for start in range(0, len(planned), together)]
    for number, one_round in enumerate(rounds, start=1):
        if stop is not None and stop.is_set():
            out(f"Round {number} not sent: interrupted.")
            break
        if not money.room_for(rows, len(one_round)):
            out(
                f"Round {number} not sent: charged so far ${money.charged_total(rows):.4f}, plus its estimated worst case"
                f" {len(one_round)} x ${money.ceiling:.4f}, could pass the cap of ${money.cap:.2f}."
            )
            break
        first = len(rows) + 1
        pool = ThreadPoolExecutor(max_workers=len(one_round))
        watches = [Watch() for _ in one_round]
        started = clock()
        futures = [
            pool.submit(_send, one, make_run, clock, watch) for one, watch in zip(one_round, watches, strict=True)
        ]
        try:
            wait_all(futures)
        except BaseException:
            # A second Ctrl-C: what was dispatched is paid for, so it goes into the rows and the summary all the same.
            pool.shutdown(wait=False, cancel_futures=True)
            sent = _collected(one_round, futures, watches, clock() - started)
            rows.extend(sent)
            out(f"\nRound {number} (interrupted):\n{table(sent, money, first=first)}")
            raise
        pool.shutdown(wait=True)
        sent = [future.result() for future in futures]
        rows.extend(sent)
        for row in sent:
            if not row.watch.wait_idle(grace):
                out(f"{row.label}: still out {grace:g} s after the round; charged its estimated worst case.")
        out(f"\nRound {number}:\n{table(sent, money, first=first)}")
        largest = max((row.watch.largest_input() for row in sent), default=0)
        if largest > money.assumed_input and number < len(rounds):
            out(
                f"Round {number + 1} not sent: a response read {largest:,} input tokens, more than the estimate assumes"
                f" ({money.assumed_input:,}); no further round is sent."
            )
            break
        failed = sorted({row.state for row in sent if row.key_failure})
        if failed and number < len(rounds):
            out(f"Round {number + 1} not sent: {', '.join(failed)}; every further request would fail the same way.")
            break
    return rows


def _send(one: Planned, make_run: Callable[[Watch], Run], clock: Callable[[], float], watch: Watch) -> Row:
    run = watch.working(make_run(watch))
    started = clock()
    watch.begin()
    try:
        answer = web.ask_the_web(one.web, seconds=one.request.timeout_seconds, provider="claude", run=run)
    finally:
        # `ask` may return before it hands the request to the helper (its time already up): nothing was sent then.
        unsent = watch.settle_unsent()
    if unsent:
        answer = HelperAnswer(problem="failed", detail="not sent")
    return Row(one.label, one.web.idea.reach, clock() - started, answer, watch)


def _collected(
    one_round: Sequence[Planned], futures: Sequence[Future[Row]], watches: Sequence[Watch], seconds: float
) -> list[Row]:
    """What a round dispatched, when it was interrupted: a finished request as it went, one still out as interrupted
    (charged its estimated worst case, with whatever usage it has metered); one that never started is left out."""
    rows = []
    for one, future, watch in zip(one_round, futures, watches, strict=True):
        if future.cancelled():
            continue
        if future.done() and future.exception() is None:
            rows.append(future.result())
            continue
        interrupted = HelperAnswer(problem="failed", detail="interrupted")
        rows.append(Row(one.label, one.web.idea.reach, seconds, interrupted, watch))
    return rows


# --- what is printed -------------------------------------------------------------------------------------------------


def plan_table(planned: Sequence[Planned]) -> str:
    """The requests' sizes, with nothing of their text."""
    lines = [
        "| # | Reach | Instructions (chars) | Request text (chars) | Model | Searches at most | Limit (s) |",
        "|---|---|---|---|---|---|---|",
    ]
    for one in planned:
        r = one.request
        lines.append(
            f"| {one.label} | {one.web.idea.reach} | {len(r.instructions)} | {len(r.text)} | {r.model}"
            f" | {r.max_searches} | {r.timeout_seconds:g} |"
        )
    return "\n".join(lines)


def bands() -> tuple[float, ...]:
    """The times the summary counts answers within: `FIXED_BANDS` and the cycle's limit, each once, shortest first."""
    return tuple(sorted({*FIXED_BANDS, float(LIMITS.web)}))


def table(rows: Sequence[Row], money: Money, *, first: int = 1) -> str:
    """One markdown line per request, numbered from `first`: times, states and counts, no title.

    "In time at" the cycle's limit is yes only for a request that answered within it; a failure never is.
    """
    lines = [
        f"| # | Idea | Seconds | In time at {LIMITS.web:g} s | State | Books | Searches | Input | Output | Cache read"
        " | Cache write"
        " | Stop | Thinking blocks | Cost (measured) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for number, row in enumerate(rows, start=first):
        usage = row.watch.total()
        in_time = "yes" if row.answered and row.seconds <= LIMITS.web else "no"
        lines.append(
            f"| {number} | {row.label} {row.reach} | {row.seconds:.1f} | {in_time} | {row.state} | {row.books}"
            f" | {usage.web_search_requests} | {usage.input_tokens} | {usage.output_tokens}"
            f" | {usage.cache_read_input_tokens} | {usage.cache_creation_input_tokens}"
            f" | {','.join(row.watch.stops) or '-'} | {row.watch.thinking_blocks} | ${money.measured(row.watch):.4f} |"
        )
    return "\n".join(lines)


def summary(rows: Sequence[Row], money: Money) -> str:
    """The times in a few lines, and what the trial cost."""
    sent = len(rows)
    if not sent:
        return "Nothing was sent."
    answered = [row.seconds for row in rows if row.answered]
    cut_off = [row for row in rows if row.cut_off]
    others = Counter(row.state for row in rows if not row.answered and not row.cut_off)
    if answered:
        within = "; ".join(
            f"within {band:g} s: {sum(1 for s in answered if s <= band)} of {len(answered)} answered"
            for band in bands()
        )
        timing = (
            f"- Answered with data: {len(answered)} of {sent} sent. Over those: median"
            f" {statistics.median(answered):.1f} s, slowest {max(answered):.1f} s; {within}."
        )
    else:
        timing = f"- Answered with data: 0 of {sent} sent; no timing figures."
    limit = max((row.seconds for row in cut_off), default=0.0)
    lines = [timing]
    if cut_off:
        lines.append(f"- Cut off by our limit: {len(cut_off)} of {sent}, each at least {limit:.3g} s (cut off).")
    if others:
        kinds = "; ".join(f"{state}: {count}" for state, count in sorted(others.items()))
        lines.append(f"- Without a usable answer, by kind (not in the timing figures): {kinds}.")
    largest = max((row.watch.largest_input() for row in rows), default=0)
    lines.append(
        f"- Largest input one response read: {largest:,} tokens; the estimate assumes at most {money.assumed_input:,}."
    )
    measured = sum(money.measured(row.watch) for row in rows)
    return "\n".join(
        [
            *lines,
            f"- Cost: measured ${measured:.4f} by the API's usage and the eval's pricing rule; charged against the cap"
            f" ${money.charged_total(rows):.4f} of ${money.cap:.2f} (metered, and a request without an answer at its"
            " estimated worst case).",
            "- Ledger: not added to the eval's monthly ledger (scripts/critic_trial.py adds nothing to it either).",
        ]
    )


def _plan_lines(planned: Sequence[Planned], money: Money, together: int) -> list[str]:
    rounds = -(-len(planned) // together)
    lines = [
        plan_table(planned),
        "",
        f"Plan: {len(planned)} requests, {rounds} rounds of {together}, limit {planned[0].request.timeout_seconds:g} s"
        f" each (the cycle's is {LIMITS.web:g} s).",
        f"Price: estimate ${money.estimate * len(planned):.4f} (${money.estimate:.4f} a request, the eval's estimate"
        f" of a web request); estimated worst case ${money.ceiling * len(planned):.4f} (${money.ceiling:.4f} a request);"
        f" cap ${money.cap:.2f}.",
    ]
    lines.append(
        f"Cap: ${money.cap:.2f}, held before each round against the metered cost so far plus an estimated worst case of"
        f" ${money.ceiling:.4f} a request, which assumes that no response reads more than {money.assumed_input:,} input"
        " tokens (the price breakpoint); nothing enforces that, since the input includes what the web search returns."
        " A response that reads more stops the trial before the next round. So the cost can pass the cap by one round's"
        f" cost, and that round's cost is not bounded by this script if its responses read far more than"
        f" {money.assumed_input:,} tokens."
    )
    return lines


# --- the command -----------------------------------------------------------------------------------------------------


async def _on_claude(
    planned: Sequence[Planned],
    api_key: str,
    *,
    money: Money,
    together: int,
    out: Callable[[str], None],
    rows: list[Row],
    stop: threading.Event,
) -> list[Row]:
    async with claude_chat.turn_clients(api_key, http_clients=HTTP_CLIENTS) as clients:
        cycle = cycle_helper(clients)
        return run_trial(
            planned,
            together=together,
            money=money,
            make_run=lambda w: trial_helper(cycle, clients.helper, w),
            out=out,
            rows=rows,
            stop=stop,
        )


def _flushed(line: str) -> None:
    print(line, flush=True)


@contextlib.contextmanager
def interrupts_stop(stop: threading.Event, out: Callable[[str], None]) -> Iterator[None]:
    """The first Ctrl-C sets `stop`, so that no further round is sent; a second raises KeyboardInterrupt as usual.

    Installed before `asyncio.run`, which then leaves SIGINT alone: its own handler would only cancel the main task,
    and a cancel waits for the next `await`, which the blocking rounds never reach, so every round would still be sent.
    """

    def first(signum: int, frame: Any) -> None:
        stop.set()
        signal.signal(signal.SIGINT, signal.default_int_handler)
        out("Interrupted: no further round will be sent (Ctrl-C again to stop waiting for this one).")

    previous = signal.signal(signal.SIGINT, first)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def _main(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    refuse_stray_switches(config)
    with applied(config):
        planned = plan_requests(args.seconds, date.today())
        cycle = cycle_helper()
        money = Money.for_model(
            planned[0].request.model, cap=args.cap, request=planned[0].request, responses=1 + cycle.max_continuations
        )
        for line in _plan_lines(planned, money, args.together):
            print(line)
        print(f"Code: {_code_origin()}.", flush=True)
        if args.dry_run:
            print("Dry run: Nothing was sent.")
            return 0
        require_claude_key(config)
        if os.environ.get(LOG_SETTING):
            raise RefusedError(f"{LOG_SETTING} is set: the SDK would log the requests; unset it. Nothing was sent.")
        api_key = os.environ.get(KEY_SETTING) or ""
        rows: list[Row] = []
        stop = threading.Event()
        try:
            with interrupts_stop(stop, _flushed):
                asyncio.run(
                    _on_claude(
                        planned, api_key, money=money, together=args.together, out=_flushed, rows=rows, stop=stop
                    )
                )
        finally:
            # Also after an exception or an interrupt: the rounds already printed are paid for, and so is this.
            _flushed(f"\nSummary of the {len(rows)} requests measured:\n{summary(rows, money)}")
    return 0


def _code_origin() -> str:
    """Whether the package that runs is this checkout's `src`, the reviewed code, and not another install."""
    here = (ROOT / "src").resolve()
    if Path(web.__file__).resolve().is_relative_to(here):
        return "this checkout's src"
    return "NOT this checkout's src: start it with PYTHONPATH=src from this checkout"


def _positive(text: str) -> float:
    value = float(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be above 0")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0], epilog=NOTES, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="build the six requests, print sizes and price, send nothing"
    )
    parser.add_argument(
        "--seconds", type=_positive, default=SECONDS, help=f"each request's limit in seconds (default {SECONDS:g})"
    )
    parser.add_argument(
        "--together",
        type=int,
        choices=range(1, 7),
        default=1,
        metavar="N",
        help="how many requests are sent side by side, 1 to 6 (default 1: one at a time). The approved trial is"
        " --together 3: six requests in two rounds of three, as the cycle sends them",
    )
    parser.add_argument(
        "--cap",
        type=_positive,
        default=CAP_USD,
        help=f"the most the trial may cost, in dollars (default {CAP_USD:.2f}); held against an estimate before each"
        " round and what was metered after it; a round whose responses read more than the estimate assumes can pass it"
        " by a cost this script does not bound (see the cap in the script's docstring)",
    )
    parser.add_argument("--config", type=Path, default=CONFIG, help="the eval's Claude configuration")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the trial, or with `--dry-run` only print its plan.

    Args:
        argv: The arguments; None is the process's own, and then `.env` is loaded first, as `librarian-eval` does.

    Returns:
        0 when it ran (or planned), 1 when it refused or stopped.
    """
    if argv is None:
        from dotenv import load_dotenv  # noqa: PLC0415

        load_dotenv()
    args = build_parser().parse_args(argv)
    try:
        return _main(args)
    except (RefusedError, EvalInputError) as refused:
        print(f"Refused: {refused}")
        return 1
    except Exception as error:  # noqa: BLE001 - its message could quote a request or a client's settings
        print(f"Stopped: {type(error).__name__} (its message is not printed).")
        return 1
    except KeyboardInterrupt:
        print("Interrupted.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
