"""Operator trial (paid: Gemini; operator-run, never CI) for GH #193: how long does the cycle's web request per idea take
on a Gemini model, given up to 60 seconds?

The comparison of 1 Jan 2027 put `gemini-helium` into the web request per idea (`ideas/web.py`, `ask_the_web`), and
Google answered `504 Gateway Timeout` to almost every request within the cycle's limit for it (`ideas/cycle.py`,
`LIMITS.web`, 15 s; 145 timed out, 9 answered), so how long the model really needs is not known. This sends the cycle's
request for six made-up ideas, unchanged but for its limit (`--seconds`, default 60), and records how long each took and
how it ended.

What is the cycle's, and how: the configuration is the eval's (`evals/configs/models-web.toml`), with `--model` in the
place of its one `EXPLORER_IDEAS_MODEL`, put in the environment as the eval puts it (`evals.config.apply_config`); each
request is built by `ask_the_web` itself, with the instructions, the request text, the search tool and the answer's
format it gives every idea, and sent by the helper the cycle hands it on Gemini (`agents.gemini_helper.run`, with its
one more try within the time left). Two things are swapped for the trial, neither in what is sent: the helper's usage
meter (`record_llm_call`) sums in memory and writes no usage row (no database is opened), and its client is wrapped so
that each try's time, its HTTP outcome and its grounding record's count of searches are noted; the request goes through
the SDK client's own `models.generate_content`. No reader's data: every idea is invented.

    python scripts/gemini_web_timing_trial.py --model gemini-helium --dry-run           # the plan and price; sends nothing
    PYTHONPATH=src python scripts/gemini_web_timing_trial.py --model gemini-helium --thinking-level minimal --rounds 1 --run --cap 0.31
    PYTHONPATH=src python scripts/gemini_web_timing_trial.py --model gemini-helium --run --out helium-web.json

Without `--run` nothing is sent (as `scripts/critic_trial.py`). The key is found as the helper finds it
(`core.api_keys.gemini_api_key`): `GEMINI_API_KEY`, else the deprecated `GOOGLE_SEARCH_API_KEY` of an old local `.env`.
`.env` is loaded first, as `librarian-eval` does (python-dotenv's `load_dotenv()`, which never replaces a variable
already set): it looks in this script's folder, then in each folder above it, and takes the first `.env` it finds, so
from a worktree under `.claude/worktrees` it reaches the main checkout's unless a folder on the way has its own. The key
is never printed; an error is printed by its kind and HTTP status alone, never its message, which can quote the
request. The trial refuses to start with a chat switch or a
helper model setting in the environment that the configuration does not set (`evals.config.refuse_stray_switches`),
with a model that `evals/prices.toml` does not price, or with `--seconds` under the cycle's own limit.

**The cap** (`--cap`, dollars, default 0.15) is held against a worst-case estimate before each round and against what
was metered after it: before a round, what was charged so far plus the estimated worst case of every request of the
round must fit, or the run ends there. The worst case of one try is priced by the eval's own rule
(`evals.config.price_call`): `ASSUMED_INPUT_TOKENS` input tokens at the full input rate (none cached), the request's
output limit (`HelperRequest.max_output_tokens`, 8,192, thinking included by the helper's own reading of Google's limit),
and `SEARCHES_PER_GROUNDED_REQUEST` searches at Google Search grounding's price (`search_per_1000_usd`, the file's one
Gemini search price; the monthly free searches are ignored, as the eval ignores them). After a round, each request
counts what its response was metered at, plus the worst case of every try that brought no response: a 504 from Google,
another error status, a dropped connection, or a try still out when our limit ended the wait. Whether Google bills a
request it ends with 504 is not known, so it is counted at its worst case; a request without any answer is counted at
least one worst case.

What the estimate cannot bound:
(a) The input. It includes what the search returns (`tool_use_prompt_token_count`), and nothing limits that. After each
    round, a response metered above `ASSUMED_INPUT_TOKENS` ends the run before the next one; the round itself is not
    bounded by this script.
(b) The searches. Gemini's grounding takes no limit, and the grounding record shows only the searches the answer cites,
    so the count is a lower bound. A record above the assumption ends the run before the next round; uncited searches
    are never seen.
(c) The helper's second try. After an error that may pass (429, a 5xx such as 504, a time-out, a dropped connection)
    with at least 3.5 s of the limit left, `gemini_helper._send` sends the request once more, so a request can cost
    twice its checked worst case within the round. After the round every try without a response is charged its worst
    case, so the next check sees it.
(d) A try still out after the grace (`--seconds` more after the round): its later usage is never seen; it stays charged
    its worst case. The SDK's limit is one for each read, so such a try can run on.
(e) The output. It is bounded by the request's output limit whatever the thinking level, so the worst case stands at
    every level. At `--thinking-level minimal` the real output is expected far below it, but nothing enforces that.
(f) Cache writes on Gemini 4 models cost 1.25 times the input rate from 12 Jan 2027 (`evals/prices.toml`); neither the
    estimate nor the measured cost counts them.
So the cost can pass the cap by up to one round's cost, twice over with every second try. The run also ends after a
whole round without any answer. What is measured is not added to the eval's monthly ledger (`scripts/critic_trial.py`
adds nothing to it either).

Every request that was sent is in the summary and the report, whatever happens after: a Ctrl-C while a round is out
keeps the requests that came back with their figures and those still out as not answered, each try they started at its
worst case, and the summary says how many were still out; a worker that raised is a failed request at its worst case.
A response without usage metadata is priced at the worst case for its tokens, with its own searches.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import statistics
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_all
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from agentic_librarian.agents import gemini_helper
from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest, Run
from agentic_librarian.core import ideas_models
from agentic_librarian.core.api_keys import GEMINI_KEY_ENV, gemini_api_key
from agentic_librarian.core.provider_errors import status_code_of
from agentic_librarian.core.search_log import response_model_version
from agentic_librarian.evals.config import (
    EXPLORER_AGENT_NAME,
    HELPER_TOKENS,
    SEARCHES_PER_GROUNDED_REQUEST,
    WEB_MODEL_SETTING,
    EvalConfig,
    MissingPriceError,
    apply_config,
    load_config,
    load_prices,
    price_call,
    refuse_stray_switches,
)
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.records import ModelCall
from agentic_librarian.ideas import web
from agentic_librarian.ideas.answer import Idea
from agentic_librarian.ideas.cycle import LIMITS
from agentic_librarian.ideas.web import WebFinds, WebRequest
from agentic_librarian.scouts.grounded_llm import _extract_grounding, gemini_token_counts

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "evals" / "configs" / "models-web.toml"
PRICES = ROOT / "evals" / "prices.toml"
SECONDS = 60.0
CAP_USD = 0.15
TOGETHER = 3  # the cycle asks the web for its three ideas side by side
ROUNDS = 2
# The input one try is assumed to read at most: the request itself is about 2,000 tokens and the eval estimates 3,000
# for a whole web request (`HELPER_TOKENS`); the rest is room for what the search returns. Nothing enforces it (see (a)).
ASSUMED_INPUT_TOKENS = 8_000
ASSUMED_SEARCHES = SEARCHES_PER_GROUNDED_REQUEST
INTERRUPTED = "interrupted"  # the detail of a request still out when the run was interrupted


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


# The six invented ideas of the Claude trial (`scripts/claude_web_timing_trial.py`), so that the two trials time the same
# requests: two searches of the cycle, three close and three stretch ideas, one wish with a kind of book asked for and
# one with a refusal. Every word is invented; no reader's data.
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


# --- the configuration and the requests --------------------------------------------------------------------------------


def trial_config(overrides: Mapping[str, str], path: Path = CONFIG) -> EvalConfig:
    """The eval's configuration with `overrides` in its `[settings]`, validated as the eval validates a file.

    Every setting the trial changes goes through here, so that the configuration records it, the eval's own checks see
    it, and `refuse_stray_switches` still decides what the environment may add.

    Args:
        overrides: Settings to set, e.g. ``{"EXPLORER_IDEAS_MODEL": "gemini-helium"}``.
        path: The configuration file.

    Returns:
        The configuration the trial runs with.
    """
    config = load_config(path)
    data = config.model_dump(mode="python")
    data["settings"] = {**config.settings, **overrides}
    return EvalConfig.model_validate(data)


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


@dataclass(frozen=True)
class Planned:
    """One web request of the trial: the cycle's `WebRequest`, and the `HelperRequest` that `ask_the_web` makes of it."""

    label: str
    web: WebRequest
    request: HelperRequest[WebFinds]


def ideas() -> list[tuple[str, WebRequest]]:
    """The six made-up ideas as the cycle's web requests, labelled A1 to B3 (today's date is set when planned)."""
    return [
        (f"{wish.name}{number}", WebRequest(idea=idea, asked_for=wish.asked_for, avoid=wish.avoid, recent=False))
        for wish in WISHES
        for number, idea in enumerate(wish.ideas, start=1)
    ]


def plan_requests(seconds: float, today: date, count: int = TOGETHER * ROUNDS) -> list[Planned]:
    """`count` requests over the six ideas in turn, each built by `ask_the_web` itself (a recording `Run` answers).

    Call it with the configuration in the environment (`applied`): the model is the one `web.MODELS` reads there.
    """
    made = ideas()
    planned = []
    for n in range(count):
        label, one = made[n % len(made)]
        asked = WebRequest(idea=one.idea, asked_for=one.asked_for, avoid=one.avoid, recent=one.recent, today=today)
        seen: list[HelperRequest[Any]] = []

        def recording(request: HelperRequest[Any], seen: list[HelperRequest[Any]] = seen) -> HelperAnswer[Any]:
            seen.append(request)
            return HelperAnswer(data=WebFinds(books=[]))

        answer = web.ask_the_web(asked, seconds=seconds, provider="gemini", run=recording)
        if not seen:
            raise RefusedError(f"the web request was not built ({answer.problem}: {answer.detail})")
        suffix = "" if n < len(made) else f"-{n // len(made) + 1}"
        planned.append(Planned(f"{label}{suffix}", asked, seen[0]))
    return planned


# --- what each request did ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Response:
    """What one response reported: the model that answered, its tokens (None without usage metadata), its searches.

    One record for each response, so that no count is matched to another response's by position.
    """

    answered_by: str | None
    tokens: tuple[int, int] | None  # (input, output) as the helper's meter counts them (`gemini_token_counts`)
    queries: int  # the searches its grounding record shows (cited ones only)


@dataclass
class Attempt:
    """One try the helper sent: how long it took and how it ended (None while it is still out)."""

    seconds: float = 0.0
    outcome: str | None = None


class Watch:
    """What one request did, from the helper's meter and the watching client. Counts, times and statuses only."""

    def __init__(self) -> None:
        self._lock = threading.Condition()
        self.attempts: list[Attempt] = []
        self.responses: list[Response] = []
        self.metered = 0  # usage rows the helper's meter would have written
        self._busy = 0

    def meter(self, **_usage: Any) -> None:
        """In the place of `core.usage.record_llm_call`: counts in memory, writes no usage row. The figures are read
        from each response itself (`_WatchedModels`), by the same counting rule, so that none is lost or mismatched."""
        with self._lock:
            self.metered += 1

    def begin_try(self) -> Attempt:
        attempt = Attempt()
        with self._lock:
            self.attempts.append(attempt)
        return attempt

    def end_try(self, attempt: Attempt, seconds: float, outcome: str, response: Response | None = None) -> None:
        with self._lock:
            attempt.seconds, attempt.outcome = seconds, outcome
            if response is not None:
                self.responses.append(response)

    def working(self, run: Run) -> Run:
        """`run`, counted as busy until the helper's whole call has returned, metering included."""

        def counted(request: HelperRequest[Any]) -> HelperAnswer[Any]:
            with self._lock:
                self._busy += 1
            try:
                return run(request)
            finally:
                with self._lock:
                    self._busy -= 1
                    self._lock.notify_all()

        return counted

    def wait_idle(self, seconds: float) -> bool:
        with self._lock:
            return self._lock.wait_for(lambda: self._busy <= 0, timeout=seconds)

    @property
    def tries_without_response(self) -> int:
        """Tries that brought no response: an error status, a dropped connection, or still out."""
        with self._lock:
            return sum(1 for attempt in self.attempts if attempt.outcome != "response")

    def tokens(self) -> tuple[int, int]:
        """The tokens of the responses that reported them."""
        with self._lock:
            known = [r.tokens for r in self.responses if r.tokens is not None]
        return sum(t[0] for t in known), sum(t[1] for t in known)

    @property
    def responses_without_usage(self) -> int:
        with self._lock:
            return sum(1 for r in self.responses if r.tokens is None)

    def largest_input(self) -> int:
        with self._lock:
            return max((r.tokens[0] for r in self.responses if r.tokens is not None), default=0)

    def most_searches(self) -> int:
        with self._lock:
            return max((r.queries for r in self.responses), default=0)

    def searches(self) -> int:
        with self._lock:
            return sum(r.queries for r in self.responses)


_CURRENT = threading.local()


def _current_watch() -> Watch | None:
    return getattr(_CURRENT, "watch", None)


class _WatchedModels:
    def __init__(self, models: Any) -> None:
        self._models = models

    def generate_content(self, **params: Any) -> Any:
        watch = _current_watch()
        attempt = watch.begin_try() if watch is not None else None
        started = time.monotonic()
        try:
            response = self._models.generate_content(**params)
        except BaseException as error:
            if watch is not None and attempt is not None:
                watch.end_try(attempt, time.monotonic() - started, outcome_of_error(error))
            raise
        if watch is not None and attempt is not None:
            watch.end_try(attempt, time.monotonic() - started, "response", response_record(response))
        return response


class _WatchedClient:
    """The SDK client, its `models.generate_content` called unchanged, each try noted on the thread's `Watch`.

    It holds the client, and so the key: it has no repr of its content, and nothing logs it.
    """

    def __init__(self, client: Any) -> None:
        self._client = client
        self.models = _WatchedModels(client.models)

    def __repr__(self) -> str:
        return "<watched Gemini client>"


def response_record(response: Any) -> Response:
    """One response's figures, counted as the helper's meter counts them (`gemini_helper._meter`)."""
    queries, _uris = _extract_grounding(response)
    usage = getattr(response, "usage_metadata", None)
    return Response(
        answered_by=response_model_version(response),
        tokens=gemini_token_counts(usage) if usage is not None else None,
        queries=len(queries),
    )


def outcome_of_error(error: BaseException) -> str:
    """A failed try in a word and a status: never its message, which can quote the request or the key."""
    status = status_code_of(error)
    return str(status) if status is not None else f"error {type(error).__name__}"


def _meter_of_thread(**usage: Any) -> None:
    watch = _current_watch()
    if watch is not None:
        watch.meter(**usage)


@contextlib.contextmanager
def watching(client: Callable[[], Any] | None = None) -> Iterator[None]:
    """The cycle's Gemini helper with the in-memory meter and the watching client, restored after.

    Args:
        client: Makes the SDK client; None is the helper's own (`gemini_helper._client`, the key from the environment).
    """
    original_client, original_meter = gemini_helper._client, gemini_helper.record_llm_call
    make = client or original_client
    gemini_helper._client = lambda: _WatchedClient(make())
    gemini_helper.record_llm_call = _meter_of_thread
    try:
        yield
    finally:
        gemini_helper._client, gemini_helper.record_llm_call = original_client, original_meter


def helper_run(watch: Watch) -> Run:
    """The helper the cycle hands `ask` on Gemini (`gemini_helper.run`), its tries noted on `watch`."""

    def run(request: HelperRequest[Any]) -> HelperAnswer[Any]:
        _CURRENT.watch = watch
        try:
            return gemini_helper.run(request)
        finally:
            _CURRENT.watch = None

    return run


# --- the rows and the money ----------------------------------------------------------------------------------------------


@dataclass
class Row:
    """One request as it went."""

    label: str
    round: int
    seconds: float
    answer: HelperAnswer[WebFinds]
    watch: Watch = field(repr=False)

    @property
    def answered(self) -> bool:
        return self.answer.data is not None

    @property
    def titles(self) -> list[str]:
        return [book.title for book in self.answer.data.books] if self.answer.data is not None else []

    @property
    def outcome(self) -> str:
        """answered; 504; status N; our time-out; unusable answer (problem); error Kind."""
        if self.answered:
            return "answered"
        detail = self.answer.detail
        if detail == INTERRUPTED:
            return "interrupted (still out)"
        if detail == "TimeoutError":  # `helpers.ask` stopped waiting at our limit
            return "our time-out"
        parts = detail.split()
        if len(parts) > 1 and parts[-1].isdigit():
            return "504" if parts[-1] == "504" else f"status {parts[-1]}"
        if self.answer.problem in ("refused", "cut_off", "wrong_format"):
            return f"unusable answer ({self.answer.problem}: {detail})"
        if "Timeout" in detail:  # the SDK's own read limit, which is our limit too
            return "our time-out"
        return f"error {detail}"


class Money:
    """The worst case of one try, what each request cost, and whether a round may be sent."""

    def __init__(self, model: str, request: HelperRequest[Any], cap: float) -> None:
        prices = load_prices(PRICES)
        try:
            price = prices.price_of(model)
        except MissingPriceError:
            raise RefusedError(
                f"{model} has no price in {PRICES.name}, so no cap can be kept. Nothing was sent."
            ) from None
        if model.startswith("claude-") or price.search_per_1000_usd is not None:
            raise RefusedError(f"{model} is not a Gemini model; this trial asks Gemini. Nothing was sent.")
        self.model = model
        self.thinking_level = request.thinking_level  # as the request carries it; None is the model's default
        self.cap = cap
        self._prices = prices
        self._max_output = request.max_output_tokens
        self.ceiling = self._usd(ASSUMED_INPUT_TOKENS, request.max_output_tokens, ASSUMED_SEARCHES)
        self.estimate = self._usd(*HELPER_TOKENS[EXPLORER_AGENT_NAME], SEARCHES_PER_GROUNDED_REQUEST)

    def _usd(self, input_tokens: int, output_tokens: int, searches: int, answered_by: str | None = None) -> float:
        call = ModelCall(
            agent=EXPLORER_AGENT_NAME,
            model=self.model,
            model_version=answered_by or self.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            search_queries=searches,
        )
        cost = price_call(call, self._prices)
        return cost.usd + cost.search_usd

    def measured(self, watch: Watch) -> float:
        """What the responses cost, by the eval's pricing rule (searches: each one's record, at least the floor). A
        response without usage metadata is priced at the worst case for its tokens, with its own searches."""
        total = 0.0
        for response in list(watch.responses):
            tokens = response.tokens or (ASSUMED_INPUT_TOKENS, self._max_output)
            total += self._usd(*tokens, response.queries, response.answered_by)
        return total

    def charged(self, row: Row) -> float:
        """Its metered cost, plus the worst case of each try without a response; at least one worst case unanswered."""
        charged = self.measured(row.watch) + row.watch.tries_without_response * self.ceiling
        return charged if row.answered else max(charged, self.ceiling)

    def charged_total(self, rows: Sequence[Row]) -> float:
        return sum(self.charged(row) for row in rows)

    def room_for(self, rows: Sequence[Row], requests: int) -> bool:
        return self.charged_total(rows) + requests * self.ceiling <= self.cap


# --- the trial ---------------------------------------------------------------------------------------------------------


def run_trial(
    planned: Sequence[Planned],
    *,
    together: int,
    money: Money,
    make_run: Callable[[Watch], Run],
    out: Callable[[str], None] = print,
    clock: Callable[[], float] = time.monotonic,
    grace: float = SECONDS,
    rows: list[Row] | None = None,
) -> tuple[list[Row], str]:
    """Send the requests in rounds of `together`, each round only when the cap has room for its worst case.

    Returns:
        The rows, and why the run ended ("done" when every round was sent).
    """
    rows = [] if rows is None else rows
    rounds = [list(planned[start : start + together]) for start in range(0, len(planned), together)]
    for number, one_round in enumerate(rounds, start=1):
        if not money.room_for(rows, len(one_round)):
            return rows, (
                f"round {number} not sent: charged so far ${money.charged_total(rows):.4f}, plus its worst case"
                f" {len(one_round)} x ${money.ceiling:.4f}, could pass the cap of ${money.cap:.2f}"
            )
        watches = [Watch() for _ in one_round]
        started = clock()
        pool = ThreadPoolExecutor(max_workers=len(one_round))
        futures = [
            pool.submit(_send, one, number, make_run, clock, watch)
            for one, watch in zip(one_round, watches, strict=True)
        ]
        try:
            wait_all(futures)
        except KeyboardInterrupt:
            # What was sent is paid for: it goes into the rows, those still out at their worst case.
            pool.shutdown(wait=False, cancel_futures=True)
            sent = _collected(one_round, number, futures, watches, clock() - started)
            rows.extend(sent)
            out(f"\nRound {number} (interrupted):\n{table(sent, money)}")
            still = sum(1 for row in sent if row.answer.detail == INTERRUPTED)
            return rows, (
                f"interrupted in round {number}: {still} of {len(sent)} requests still out, each charged its worst case"
            )
        pool.shutdown(wait=True)
        sent = _collected(one_round, number, futures, watches, clock() - started)
        rows.extend(sent)
        for row in sent:
            if not row.watch.wait_idle(grace):
                out(f"{row.label}: still out {grace:g} s after the round; charged its worst case.")
        out(f"\nRound {number}:\n{table(sent, money)}")
        if number == len(rounds):
            break
        if not any(row.answered for row in sent):
            return rows, f"round {number + 1} not sent: no request of round {number} was answered"
        largest = max(row.watch.largest_input() for row in sent)
        if largest > ASSUMED_INPUT_TOKENS:
            return rows, (
                f"round {number + 1} not sent: a response read {largest:,} input tokens, more than the worst case"
                f" assumes ({ASSUMED_INPUT_TOKENS:,})"
            )
        most = max(row.watch.most_searches() for row in sent)
        if most > ASSUMED_SEARCHES:
            return rows, (
                f"round {number + 1} not sent: a grounding record shows {most} searches, more than the worst case"
                f" assumes ({ASSUMED_SEARCHES})"
            )
    return rows, "done"


def _collected(
    one_round: Sequence[Planned], number: int, futures: Sequence[Future[Row]], watches: Sequence[Watch], seconds: float
) -> list[Row]:
    """Every request of a round that was sent: one that came back as it went; one whose worker raised as failed by the
    exception's kind (whether it sent is not known, so it is charged its worst case); one still out as interrupted,
    charged its worst case for each try it started. One that never started was not sent, and is left out."""
    rows = []
    for one, future, watch in zip(one_round, futures, watches, strict=True):
        if future.cancelled():
            continue
        if future.done():
            error = future.exception()
            if error is None:
                rows.append(future.result())
                continue
            answer: HelperAnswer[WebFinds] = HelperAnswer(problem="failed", detail=type(error).__name__)
        else:
            answer = HelperAnswer(problem="failed", detail=INTERRUPTED)
        rows.append(Row(one.label, number, seconds, answer, watch))
    return rows


def _send(one: Planned, number: int, make_run: Callable[[Watch], Run], clock: Callable[[], float], watch: Watch) -> Row:
    run = watch.working(make_run(watch))
    started = clock()
    answer = web.ask_the_web(one.web, seconds=one.request.timeout_seconds, provider="gemini", run=run)
    return Row(one.label, number, clock() - started, answer, watch)


# --- what is printed and written -------------------------------------------------------------------------------------


def table(rows: Sequence[Row], money: Money) -> str:
    """One markdown line per request: times, outcomes and counts, no title."""
    lines = [
        "| Idea | Round | Seconds | Outcome | Tries | Searches (record) | Titles | Input | Output | Cost (measured) |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        tokens_in, tokens_out = row.watch.tokens()
        tries = ", ".join(f"{a.outcome or 'still out'} {a.seconds:.1f}s" for a in row.watch.attempts) or "-"
        lines.append(
            f"| {row.label} | {row.round} | {row.seconds:.1f} | {row.outcome} | {tries} | {row.watch.searches()}"
            f" | {len(row.titles)} | {tokens_in} | {tokens_out} | ${money.measured(row.watch):.4f} |"
        )
    return "\n".join(lines)


def summary(rows: Sequence[Row], money: Money) -> dict[str, Any]:
    """The figures: over the answered requests only, and the cost."""
    answered = [row.seconds for row in rows if row.answered]
    return {
        "sent": len(rows),
        "answered": len(answered),
        "median_seconds": round(statistics.median(answered), 2) if answered else None,
        "longest_seconds": round(max(answered), 2) if answered else None,
        f"fit_{LIMITS.web:g}_s": sum(1 for s in answered if s <= LIMITS.web),
        f"fit_{LIMITS.web_at_least:g}_s": sum(1 for s in answered if s <= LIMITS.web_at_least),
        "outcomes": dict(sorted(Counter(row.outcome for row in rows).items())),
        "measured_usd": round(sum(money.measured(row.watch) for row in rows), 4),
        "charged_usd": round(money.charged_total(rows), 4),
        "cap_usd": money.cap,
        "thinking_level": money.thinking_level,
    }


def summary_text(figures: Mapping[str, Any]) -> str:
    level = figures["thinking_level"] or "not set (the model's default)"
    lines = [f"- Thinking level: {level}.", f"- Answered: {figures['answered']} of {figures['sent']} sent."]
    if figures["answered"]:
        lines.append(
            f"- Over the answered: median {figures['median_seconds']:.1f} s, longest {figures['longest_seconds']:.1f} s;"
            f" within the cycle's {LIMITS.web:g} s: {figures[f'fit_{LIMITS.web:g}_s']}, within"
            f" {LIMITS.web_at_least:g} s: {figures[f'fit_{LIMITS.web_at_least:g}_s']}."
        )
    kinds = "; ".join(f"{kind}: {count}" for kind, count in figures["outcomes"].items())
    lines.append(f"- Outcomes: {kinds or 'none'}.")
    lines.append(
        f"- Cost: measured ${figures['measured_usd']:.4f} by the metered usage and the eval's pricing rule; charged"
        f" against the cap ${figures['charged_usd']:.4f} of ${figures['cap_usd']:.2f} (each try without a response at"
        " its worst case). Not added to the eval's monthly ledger."
    )
    return "\n".join(lines)


def report(rows: Sequence[Row], money: Money, *, seconds: float, together: int, ended: str) -> dict[str, Any]:
    """The JSON report: per request its counts and the titles it named (invented ideas, public books), and the summary."""
    requests = []
    for row in rows:
        tokens_in, tokens_out = row.watch.tokens()
        requests.append(
            {
                "idea": row.label,
                "round": row.round,
                "answered": row.answered,
                "seconds": round(row.seconds, 2),
                "outcome": row.outcome,
                "tries": [
                    {"seconds": round(a.seconds, 2), "outcome": a.outcome or "still out"} for a in row.watch.attempts
                ],
                "search_queries": row.watch.searches(),
                "titles_named": len(row.titles),
                "titles": row.titles,
                "input_tokens": tokens_in,
                "output_tokens": tokens_out,
                "responses_without_usage": row.watch.responses_without_usage,
                "measured_usd": round(money.measured(row.watch), 6),
                "charged_usd": round(money.charged(row), 6),
            }
        )
    return {
        "model": money.model,
        "thinking_level": money.thinking_level,
        "seconds": seconds,
        "together": together,
        "worst_case_per_try_usd": round(money.ceiling, 6),
        "ended": ended,
        "requests": requests,
        "summary": summary(rows, money),
    }


def plan_lines(planned: Sequence[Planned], money: Money, together: int) -> list[str]:
    """The plan and its price, with nothing of the requests' text."""
    rounds = -(-len(planned) // together)
    first = planned[0].request
    worst_round = min(together, len(planned)) * money.ceiling
    lines = [
        f"Model: {first.model}. Requests: {len(planned)} ({', '.join(p.label for p in planned)}), {rounds} rounds of"
        f" {together}, limit {first.timeout_seconds:g} s each (the cycle's is {LIMITS.web:g} s).",
        f"Request: instructions {len(first.instructions)} chars, Google Search grounding on, answer format"
        f" {first.answer.__name__}, output limit {first.max_output_tokens} tokens, thinking level"
        f" {first.thinking_level or 'not set (the model' + chr(39) + 's default)'}.",
        f"Price: the eval's estimate ${money.estimate:.4f} a request, ${money.estimate * len(planned):.4f} for all;"
        f" worst case ${money.ceiling:.4f} a try ({ASSUMED_INPUT_TOKENS:,} input tokens, {first.max_output_tokens:,}"
        f" output, {ASSUMED_SEARCHES} searches), ${money.ceiling * len(planned):.4f} for all at one try each,"
        f" ${2 * money.ceiling * len(planned):.4f} with every second try.",
        f"Cap: ${money.cap:.2f}, held before each round against what was charged so far plus the round's worst case"
        f" (${worst_round:.4f} for a round of {min(together, len(planned))}). Input and searches are not bounded and a"
        " second try can double a request, so a round can pass it (the script's docstring says by how much).",
        f"Rounds the cap allows: round 1 needs a cap of at least ${worst_round:.4f}; each later round needs what the"
        f" rounds before it were charged plus its own worst case; every round even if each request costs its worst"
        f" case: ${money.ceiling * len(planned):.4f}.",
    ]
    charged = 0.0
    for number in range(1, rounds + 1):
        size = min(together, len(planned) - (number - 1) * together)
        worst = charged + size * money.ceiling
        before = f"${charged:.4f} charged before it at worst + " if number > 1 else ""
        verdict = "fits" if worst <= money.cap else "does not fit"
        lines.append(
            f"Round {number} at worst: {before}{size} x ${money.ceiling:.4f} = ${worst:.4f}, {verdict} the cap of"
            f" ${money.cap:.2f}" + (" (its check uses what was really charged)." if number > 1 else ".")
        )
        charged = worst
    if worst_round > money.cap:
        lines.append(f"NOTE: the cap of ${money.cap:.2f} is below one round's worst case: round 1 would not be sent.")
    return lines


# --- the command ---------------------------------------------------------------------------------------------------------


def _main(args: argparse.Namespace, client: Callable[[], Any] | None = None) -> int:
    if args.seconds < LIMITS.web:
        raise RefusedError(
            f"--seconds {args.seconds:g} is under the cycle's own limit ({LIMITS.web:g} s). Nothing was sent."
        )
    overrides = {WEB_MODEL_SETTING: args.model}
    if args.thinking_level is not None:
        overrides[ideas_models.WEB_THINKING_SETTING] = args.thinking_level
    config = trial_config(overrides, args.config)
    refuse_stray_switches(config)
    with applied(config):
        planned = plan_requests(args.seconds, date.today(), args.together * args.rounds)
        money = Money(planned[0].request.model, planned[0].request, args.cap)
        for line in plan_lines(planned, money, args.together):
            print(line)
        print(f"Code: {_code_origin()}.", flush=True)
        if args.dry_run or not args.run:
            print("Nothing was sent." + ("" if args.dry_run else " Add --run to send the requests."))
            return 0
        if not gemini_api_key():  # as the helper finds it: GEMINI_API_KEY, else the deprecated GOOGLE_SEARCH_API_KEY
            raise RefusedError(f"{GEMINI_KEY_ENV} is not set. Nothing was sent.")
        rows: list[Row] = []
        ended = "stopped by an error or an interrupt"
        try:
            with watching(client):
                _, ended = run_trial(
                    planned,
                    together=args.together,
                    money=money,
                    make_run=helper_run,
                    out=_flushed,
                    grace=args.seconds,
                    rows=rows,
                )
        finally:
            # Also after an error or Ctrl-C: the rounds already sent are paid for.
            _flushed(
                f"\nEnded: {ended}.\nSummary of the {len(rows)} requests measured:\n{summary_text(summary(rows, money))}"
            )
            if args.out is not None:
                made = report(rows, money, seconds=args.seconds, together=args.together, ended=ended)
                args.out.write_text(json.dumps(made, indent=2, ensure_ascii=False), encoding="utf-8")
                _flushed(f"Report: {args.out}")
    return 130 if ended.startswith(INTERRUPTED) else 0


def _flushed(line: str) -> None:
    print(line, flush=True)


def _code_origin() -> str:
    """Whether the package that runs is this checkout's `src`, the reviewed code, and not another install."""
    if Path(web.__file__).resolve().is_relative_to((ROOT / "src").resolve()):
        return "this checkout's src"
    return "NOT this checkout's src: start it with PYTHONPATH=src from this checkout"


def _positive(text: str) -> float:
    value = float(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be above 0")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--model", required=True, help="the Gemini model for the web request, e.g. gemini-helium")
    parser.add_argument(
        "--thinking-level",
        choices=ideas_models.THINKING_LEVELS,
        default=None,
        help="the web request's Gemini thinking level, set as EXPLORER_IDEAS_THINKING in the configuration; unset, the"
        " request carries none (the model's default), as in production",
    )
    parser.add_argument("--run", action="store_true", help="send the requests; without it only the plan is printed")
    parser.add_argument(
        "--dry-run", action="store_true", help="print the plan and price, send nothing (wins over --run)"
    )
    parser.add_argument(
        "--seconds", type=_positive, default=SECONDS, help=f"each request's limit in seconds (default {SECONDS:g})"
    )
    parser.add_argument(
        "--together",
        type=int,
        choices=range(1, 7),
        default=TOGETHER,
        metavar="N",
        help=f"requests sent side by side, 1 to 6 (default {TOGETHER}, as the cycle sends its three ideas)",
    )
    parser.add_argument("--rounds", type=int, choices=range(1, 5), default=ROUNDS, metavar="N", help="rounds, 1 to 4")
    parser.add_argument(
        "--cap",
        type=_positive,
        default=CAP_USD,
        help=f"the most the trial may cost, in dollars (default {CAP_USD:.2f}); see the cap in the docstring",
    )
    parser.add_argument("--out", type=Path, default=None, help="write the JSON report here")
    parser.add_argument("--config", type=Path, default=CONFIG, help="the eval's configuration (default models-web)")
    return parser


def main(argv: list[str] | None = None, *, client: Callable[[], Any] | None = None) -> int:
    """Run the trial, or without `--run` only print its plan.

    Args:
        argv: The arguments; None is the process's own, and then `.env` is loaded first, as `librarian-eval` does.
        client: Makes the SDK client in the place of the helper's own; only tests give one.

    Returns:
        0 when it ran (or planned), 1 when it refused or stopped, 130 on Ctrl-C.
    """
    if argv is None:
        from dotenv import load_dotenv  # noqa: PLC0415

        load_dotenv()
    args = build_parser().parse_args(argv)
    try:
        return _main(args, client)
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
