"""The judge pass: read stored case traces, ask a Claude judge each rubric's question, write the verdicts back.

``judge_runs`` reads every ``case`` trace of the given MLflow runs: the case from the trace's
``case`` expectation and the record from its root span's outputs, as ``report.read_repeat``
does, so an old run is judged on the case as it was run, not on today's case files. For each
case and rubric it builds the prompt (``rubrics.judge_input`` and ``rubrics.build_prompt``),
asks the judge one call at a time, and writes the answer onto the same trace as MLflow feedback
named ``judge.<rubric>``, beside the code scorers' feedback.

What each feedback holds: the value (True for yes, False for no, None for cannot tell), the
judge's reason as the rationale (cut to ``RATIONALE_MAX_CHARS``), the source
``LLM_JUDGE`` / ``claude:<model>``, and metadata ``rubric_version``, ``rubric_sha256``,
``judge_model``, ``prompt_format`` (``rubrics.PROMPT_FORMAT_VERSION``), ``steps`` (the judged
step numbers), ``judged_at`` (UTC, ISO 8601) and, when the persona files changed since the run
and the operator allowed it, ``personas_changed``. A rubric asked book by book (``found_for``) is still
one call per case; its verdict also carries ``books``, each book id asked about with its own verdict
(``2.1=yes;2.2=no;3.1=cannot_tell``), which the report counts book by book (``verdicts.book_verdicts``). A pair whose judge call kept failing (an
attempt past ``call_timeout_seconds`` is cancelled and is a failed attempt), or whose answer
held no readable verdict, after ``max_attempts`` gets a feedback with an ``error`` (the
exception's type and a fixed message, with the SDK's status word, or ``timeout``, when there is
one) and no value: never a pass, never a cannot tell.

When the pass stops early: it stops at once, writing nothing for the pair in hand or any pair
after it, when the judge reports a status that retrying cannot fix (``STOP_STATUSES``: a rate
or usage limit, a failed sign-in, a billing problem; read from the SDK's fixed status fields,
never from message text); and it stops after writing the error feedback of the
``MAX_CONSECUTIVE_ERRORS``-th pair in a row that ended in an error. Either way, or when writing
to MLflow fails, ``judge_runs`` raises ``JudgePassStopped`` with the reason and the calls made;
running the same command again judges what is still missing.

Which feedback to trust is ``verdicts``' rule, the one the report reads: error-free feedback
from the judge model compared, at the rubric file's current ``rubric_version`` and
``rubric_sha256`` and the current ``prompt_format``; if several match (``--rerun``), the
latest ``judged_at``. Feedback from an older version, file or prompt format stays on the trace
and is not that rubric's current verdict.

Already judged: a case and rubric with a feedback that counts (``verdicts.counts_as_verdict``)
is skipped unless ``rerun`` (error feedbacks, and verdicts that no longer count, are judged
again).

Profiles: a rubric that needs ``reader_profile`` is not applied to a hold-out case (it ran
against a variant without the held-out favourites, and the hold-out grader grades it), nor
to a case whose reader's profile is empty (``rubrics.profile_is_empty``: a reader whose
profile lists no rated read, about whom the judge could only answer cannot tell); both count as not
applicable, the second also as ``empty_profile``, and no reader is named. A
persona's profile comes from today's persona files, so a run whose ``personas_sha256``
parameter differs from them (or lacks it) is refused before any call unless the operator
allows it. A real reader's profile comes from the run's template; profiles are cached per
(template, reader), so two runs on different templates load a real reader once each.

Privacy (the plan's decision 1 and Global Constraints): under ``real_readers = "none"`` a real
reader's case is refused by ``judge_input`` before its record is fetched or its profile looked
up (planning lists traces without their spans; a trace's spans are fetched only when a pair on
it is to be judged). Under ``"send"`` their cases go to the judge like any other. Where the
prompt and the answer then exist, outside the call itself:

- the local MLflow store, as feedback: the verdict and its rationale;
- the Claude CLI's session transcript, ``~/.claude/projects/<cwd slug>/<session>.jsonl``,
  which by default holds the whole prompt (conversation, profile) and the answer. The client
  asks the CLI not to write it (``--no-session-persistence``); the CLI's help says that flag
  "only works with --print", and whether the SDK's streaming mode honours it is NOT proven by
  any unit test here (they prove only that the flag reaches the command line). The operator-run
  live test (``test_evals_judging_live.py``) checks it: it compares the ``*.jsonl`` file names
  in that directory before and after one real call. Until that test has passed on the
  installed CLI, a transcript per call must be assumed.

Nothing here prints or logs, the summary holds counts only, and an error written as feedback
never carries the exception's text (an SDK error can echo the prompt) or the judge's answer.
The command runs the pass under ``cli.run_logging``, so a library's log line (the SDK logs a
CLI output line it cannot parse) goes to the private log file, not the terminal.

Like ``report.py`` this module imports MLflow only inside the functions that use it, and
``claude_agent_sdk`` (the optional ``claude`` extra) only inside ``ClaudeSubscriptionJudge.ask``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import func, literal_column, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

from agentic_librarian.db.models import Author, Edition, ReadingHistory, User, Work, WorkContributor
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.constants import DEFAULT_PERSONAS, READ_ONLY_SESSION, REAL_READERS
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.records import CaseRecord
from agentic_librarian.evals.report import CASE_EXPECTATION
from agentic_librarian.evals.rubrics import (
    PROFILE_READS,
    PROMPT_FORMAT_VERSION,
    JudgeInput,
    JudgeSettings,
    NothingToJudge,
    RealReaderRefused,
    Rubric,
    UnreadableVerdict,
    Verdict,
    asked_books,
    build_prompt,
    judge_input,
    parse_verdict,
    persona_profile,
    prepare_judge_call,
    reads_section,
)
from agentic_librarian.evals.verdicts import FEEDBACK_PREFIX, SOURCE_PREFIX, has_counting_verdict

FIRST_RETRY_WAIT_SECONDS = 30.0
MAX_CONSECUTIVE_ERRORS = 3
# MLflow's assessments table: name and source_id are String(250) there (a unit test reads them
# from MLflow's model). The rationale column is unbounded Text in 3.18.1; the cut is ours, so
# a runaway answer cannot fill the store, and it is checked against MLflow's column too.
NAME_MAX_CHARS = 250
SOURCE_ID_MAX_CHARS = 250
RATIONALE_MAX_CHARS = 2000
# Each routes the Claude CLI away from the owner's subscription (an API key or token, another
# endpoint, or a cloud provider), so the pass refuses to start while any is set.
ROUTING_ENV: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
)
# Refused by prefix: the bundled CLI (2.1.337) reads several CLAUDE_CODE_USE_* provider switches
# (Bedrock, Vertex, Foundry, a gateway, ...), and a later CLI can add one.
ROUTING_PREFIXES: tuple[str, ...] = ("CLAUDE_CODE_USE_",)
# The CLI's own API retries, kept low: the pass retries a failed attempt itself (after 30 s,
# 60 s, ...), and a long CLI-side retry would run into call_timeout_seconds unseen.
CLI_MAX_RETRIES = 1
# One measured judge call took about 24 s, the CLI's start included (2026-12-16); a planning
# figure for the printed estimate, not a bound.
SECONDS_PER_CALL_ESTIMATE = 24.0
TIMEOUT_STATUS = "timeout"
CLAUDE_EXTRA_COMMAND = "uv sync --locked --extra dev --extra claude"
TEMPLATE_PARAM = "template"
PERSONAS_PARAM = "personas_sha256"
AUTHOR_ROLE = "Author"

# Status words, all fixed by the SDK (claude_agent_sdk 0.2.190): AssistantMessage.error is the
# Literal AssistantMessageError; ResultMessage.subtype the CLI's result subtypes;
# RateLimitInfo.status "rejected"; HTTP statuses as http_<code>. Nothing else is ever stored.
_ASSISTANT_ERRORS = frozenset(
    {"authentication_failed", "billing_error", "rate_limit", "invalid_request", "server_error", "unknown"}
)
_RESULT_SUBTYPES = frozenset(
    {
        "success",
        "error_max_turns",
        "error_during_execution",
        "error_max_budget_usd",
        "error_max_structured_output_retries",
    }
)
RATE_LIMIT_REJECTED = "rate_limit_rejected"
_STOP_HTTP = frozenset({401, 403, 429})
STOP_STATUSES = frozenset(
    {"rate_limit", "authentication_failed", "billing_error", RATE_LIMIT_REJECTED}
    | {f"http_{code}" for code in _STOP_HTTP}
)

_REAL_READERS = frozenset(REAL_READERS)
_CALL_FAILED = "the judge call failed on every attempt"
_UNREADABLE = "the judge's answer held no readable verdict on any attempt"


class ApiKeySetError(EvalInputError):
    """A variable is set that would route the judge away from the subscription; it is named, its value never read."""


class JudgeCallError(Exception):
    """A judge call ended without an answer.

    Attributes:
        status: A fixed status word from the SDK (see the module's status words), or "unknown".
    """

    def __init__(self, status: str) -> None:
        super().__init__(f"the judge call failed ({status})")
        self.status = status


class JudgeLimitError(JudgeCallError):
    """The judge reported a status in ``STOP_STATUSES``: no retry of any pair will succeed now."""


class JudgePassStopped(RuntimeError):  # noqa: N818 - reads as what happened; it is not a fault of the caller
    """The pass stopped before its last pair; what was written stays.

    Attributes:
        reason: Why, in fixed words (a status word, a count, an exception type).
        calls: Judge calls made, retries included.
        summary: The counts up to the stop.
    """

    def __init__(self, reason: str, calls: int, summary: JudgePassSummary) -> None:
        super().__init__(f"the judge pass stopped: {reason}")
        self.reason = reason
        self.calls = calls
        self.summary = summary


class JudgeClient(Protocol):
    """Asks the judge one prompt and returns its whole answer."""

    async def ask(self, prompt: str) -> str:
        """One call: the prompt in, the judge's answer text out."""
        ...


def refuse_api_key() -> None:
    """Refuse to judge while a routing variable is in the environment (values are never read).

    A routing variable is one of ``ROUTING_ENV`` or any name starting with one of
    ``ROUTING_PREFIXES``. The Claude CLI the SDK starts inherits the environment; with one of
    these set it bills a key, another endpoint or a cloud account, not the owner's subscription.

    Raises:
        ApiKeySetError: Naming the first variable set (in name order), even to an empty value.
    """
    for name in sorted(os.environ):
        if name in ROUTING_ENV or name.startswith(ROUTING_PREFIXES):
            raise ApiKeySetError(
                f"{name} is set: the judge runs on the Claude subscription, and with that variable set the"
                f" call would go elsewhere. Unset it (and remove it from .env) and run again"
            )


def require_claude_extra() -> None:
    """Refuse when the optional ``claude`` extra is not installed.

    Raises:
        EvalInputError: Naming the command that installs it.
    """
    try:
        import claude_agent_sdk  # noqa: F401
    except ImportError:
        raise EvalInputError(
            f"the judge needs the optional claude extra (claude-agent-sdk): run `{CLAUDE_EXTRA_COMMAND}`"
        ) from None


def _discard(line: str) -> None:
    """Takes the Claude CLI's stderr lines so they never reach the terminal."""


def _http_error(api_status: int | None, subtype: str | None) -> JudgeCallError:
    """The error for a failed result: a limit when its HTTP status is one retrying cannot fix."""
    if isinstance(api_status, int) and api_status in _STOP_HTTP:
        return JudgeLimitError(f"http_{api_status}")
    if isinstance(api_status, int):
        return JudgeCallError(f"http_{api_status}")
    return JudgeCallError(subtype if subtype in _RESULT_SUBTYPES else "unknown")


class ClaudeSubscriptionJudge:
    """The judge on the owner's Claude subscription, through ``claude_agent_sdk``.

    Each call is a fresh, tool-less, one-turn session that loads no settings file, no MCP
    server and no tool (about 565 tokens of context in the spike, instead of 61k with the
    defaults). The CLI's stderr is taken and dropped. The CLI is asked not to save the session
    (``--no-session-persistence``; see the module docstring for what is and is not proven) and
    to retry an API call at most ``CLI_MAX_RETRIES`` times itself.
    """

    def __init__(self, model: str) -> None:
        """Pin the judge model.

        Args:
            model: The exact model id (``JudgeSettings.model``).

        Raises:
            ApiKeySetError: If a ``ROUTING_ENV`` variable is set.
        """
        refuse_api_key()
        self.model = model

    def options(self) -> Any:
        """The ``ClaudeAgentOptions`` of every call.

        ``extra_args`` puts the bare flag ``--no-session-persistence`` on the CLI's command line
        (claude_agent_sdk 0.2.190 sends a None value as a flag without a value; the bundled CLI
        2.1.337's help lists that flag). Its effect under the SDK's streaming mode is unproven
        until the live test has passed. ``env`` is added to the CLI's inherited environment
        only; this process's own environment is not touched.
        """
        from claude_agent_sdk import ClaudeAgentOptions

        return ClaudeAgentOptions(
            model=self.model,
            tools=[],
            allowed_tools=[],
            max_turns=1,
            setting_sources=[],
            strict_mcp_config=True,
            mcp_servers={},
            stderr=_discard,
            extra_args={"no-session-persistence": None},
            env={"CLAUDE_CODE_MAX_RETRIES": str(CLI_MAX_RETRIES)},
        )

    async def ask(self, prompt: str) -> str:
        """Make one call and return the text of the final assistant message.

        Raises:
            ApiKeySetError: If a ``ROUTING_ENV`` variable was set since the judge was made.
            JudgeLimitError: If the SDK reported a rate or usage limit, a failed sign-in or a
                billing problem (``STOP_STATUSES``).
            JudgeCallError: If the session ended in another error or with no assistant text.
        """
        refuse_api_key()
        from claude_agent_sdk import (
            AssistantMessage,
            RateLimitEvent,
            ResultError,
            ResultMessage,
            TextBlock,
            query,
        )

        options = self.options()
        final: str | None = None
        try:
            # aclosing: an error raised mid-stream, or the cancellation of a timed-out attempt,
            # closes the generator; the SDK's generator then closes its query and the CLI process.
            async with contextlib.aclosing(query(prompt=prompt, options=options)) as messages:
                async for message in messages:
                    if isinstance(message, RateLimitEvent) and message.rate_limit_info.status == "rejected":
                        raise JudgeLimitError(RATE_LIMIT_REJECTED)
                    if isinstance(message, AssistantMessage) and message.parent_tool_use_id is None:
                        if message.error is not None:
                            status = message.error if message.error in _ASSISTANT_ERRORS else "unknown"
                            raise (JudgeLimitError if status in STOP_STATUSES else JudgeCallError)(status)
                        text = "".join(block.text for block in message.content if isinstance(block, TextBlock))
                        if text:
                            final = text
                    elif isinstance(message, ResultMessage) and message.is_error:
                        raise _http_error(message.api_error_status, message.subtype)
        except ResultError as error:
            # Its text quotes the CLI's output; only the structured fields are kept.
            raise _http_error(error.api_error_status, error.subtype) from None
        if final is None:
            raise JudgeCallError("unknown")
        return final


# --- the real readers' profile ----------------------------------------------------------------


def real_reader_profile_statement(user_id: UUID) -> Select[Any]:
    """A template reader's ``PROFILE_READS`` most recent rated reads: title, author and rating only.

    One row per rated read (a re-read is a second row, as a persona's history lists it), most
    recently finished first, the read's id breaking ties. ``author`` is the work's credited
    authors in name order, joined with ", "; None for a work with none credited.

    Args:
        user_id: The template user.

    Returns:
        A select of ``(title, author, rating)``.
    """
    authors = (
        select(func.string_agg(Author.name, aggregate_order_by(literal_column("', '"), Author.name)))
        .join(WorkContributor, WorkContributor.author_id == Author.id)
        .where(WorkContributor.work_id == Work.id, WorkContributor.role == AUTHOR_ROLE)
        .scalar_subquery()
    )
    return (
        select(Work.title.label("title"), authors.label("author"), ReadingHistory.user_rating.label("rating"))
        .join(Edition, Edition.id == ReadingHistory.edition_id)
        .join(Work, Work.id == Edition.work_id)
        .where(ReadingHistory.user_id == user_id, ReadingHistory.user_rating.is_not(None))
        .order_by(ReadingHistory.date_completed.desc(), ReadingHistory.id.desc())
        .limit(PROFILE_READS)
    )


def real_reader_profile(session: Session, user_id: UUID) -> str:
    """A real reader's profile as the judge reads it: the reads section a persona's profile has.

    A real reader has no description, likes or dislikes; their notes, dates and ids are never
    read (``real_reader_profile_statement`` selects title, author and rating only).

    Args:
        session: A read-only session on the eval template (``template_session``).
        user_id: The template user.

    Returns:
        ``rubrics.reads_section`` of their most recent rated reads.
    """
    rows = session.execute(real_reader_profile_statement(user_id)).all()
    return reads_section([(title, author or "an uncredited author", rating) for title, author, rating in rows])


@contextmanager
def template_session(template: str, admin_url: str | None = None) -> Iterator[Session]:
    """A read-only session on an eval template, opened only after the eval-database guard.

    ``cli_db._template_url`` refuses a name that is not ``eval_base_<id>`` before connecting,
    then runs ``guard.assert_eval_database`` (local host, ``eval_`` name, not Cloud SQL); only
    then is the session's engine made, with every transaction read-only at the server
    (``default_transaction_read_only``). The admin URL comes from the environment
    (``cli_db.admin_url``).

    Args:
        template: The template's name (a run's ``template`` parameter).
        admin_url: The maintenance URL; the environment's (``cli_db.admin_url``) when None.

    Yields:
        The session; its engine is disposed afterwards.
    """
    from agentic_librarian.evals import cli_db

    url = cli_db._template_url(admin_url or cli_db.admin_url(), template)
    engine = cli_db.make_engine(url, connect_args={"options": READ_ONLY_SESSION})
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def template_profile_loader(admin_url: str | None = None) -> Callable[[str, str], str]:
    """The real readers' profile source of a pass: ``(template, reader key) -> profile``.

    Each call opens ``template_session`` on the named template, finds the reader's template
    user and reads the profile. Settings are read at the call, so a pass that needs no profile
    needs no database setting. A run's review evidence uses the same loader with the run's own
    maintenance URL (``admin_url``).
    """

    def load(template: str, key: str) -> str:
        from agentic_librarian.evals.personas import template_email

        with template_session(template, admin_url) as session:
            user_id = session.execute(select(User.id).where(User.email == template_email(key))).scalar()
            if user_id is None:
                raise EvalInputError(f"template {template} has no reader {key!r}")
            return real_reader_profile(session, user_id)

    return load


class _ProfileSource:
    """Reader profiles for one pass: personas from their files, real readers from the run's template.

    Each profile is built at most once per pass (per template, for a real reader, so two runs
    on different templates load a real reader once each), and only when ``judge_input`` asks
    for it: for a rubric that needs one, on a case it applies to.
    """

    def __init__(self, personas_dir: Path, real_profile: Callable[[str, str], str]) -> None:
        self._personas_dir = personas_dir
        self._real_profile = real_profile
        self._personas: dict[str, Any] | None = None
        self._cache: dict[tuple[str | None, str], str] = {}
        self._personas_sha256: str | None = None

    def for_run(self, template: str | None) -> Mapping[str, str]:
        return _RunProfiles(self, template)

    def personas_sha256(self) -> str:
        """The digest ``suite.run_suite`` logs as ``personas_sha256``, of today's persona files."""
        if self._personas_sha256 is None:
            from agentic_librarian.evals.suite import _files_sha256

            self._personas_sha256 = _files_sha256(list(Path(self._personas_dir).glob("*.toml")))
        return self._personas_sha256

    def get(self, template: str | None, key: str) -> str | None:
        if key in _REAL_READERS:
            if template is None:
                raise EvalInputError(
                    f"the run records no {TEMPLATE_PARAM!r} parameter; a real reader's profile needs it"
                )
            cache_key: tuple[str | None, str] = (template, key)
            if cache_key not in self._cache:
                self._cache[cache_key] = self._real_profile(template, key)
            return self._cache[cache_key]
        if self._personas is None:
            from agentic_librarian.evals.personas import load_personas

            self._personas = load_personas(self._personas_dir)
        persona = self._personas.get(key)
        if persona is None:
            return None
        if (None, key) not in self._cache:
            self._cache[(None, key)] = persona_profile(persona)
        return self._cache[(None, key)]


class _RunProfiles(Mapping[str, str]):
    """The profiles ``judge_input`` reads, built on first ``get``."""

    def __init__(self, source: _ProfileSource, template: str | None) -> None:
        self._source = source
        self._template = template

    def __getitem__(self, key: str) -> str:
        value = self._source.get(self._template, key)
        if value is None:
            raise KeyError(key)
        return value

    def get(self, key: str, default: Any = None) -> Any:
        value = self._source.get(self._template, key)
        return default if value is None else value

    def __iter__(self) -> Iterator[str]:
        return iter(())

    def __len__(self) -> int:
        return 0


# --- the summary ------------------------------------------------------------------------------


@dataclass
class RubricCounts:
    """One rubric's results in a pass.

    Attributes:
        judged: Verdicts written (yes, no and cannot tell).
        yes: Yes verdicts.
        no: No verdicts.
        cannot_tell: Cannot-tell verdicts (never a pass).
        errors: Error feedbacks written (calls that kept failing, answers never readable).
        skipped: Already judged with this rubric version and file by this model.
        refused: Real readers' cases not sent (``real_readers = "none"``).
        not_applicable: Cases with no step the rubric applies to, and, for a rubric that needs
            the reader's profile, hold-out cases and cases whose profile is empty.
        not_checkable: Cases whose applicable steps all errored or never ran (no call made), and, for a rubric
            asked book by book, cases none of whose books a search of their step handed over.
        empty_profile: Of ``not_applicable``, the cases whose reader's profile holds nothing
            to judge against (``rubrics.profile_is_empty``).
        book_yes: For a rubric asked book by book, the books judged yes.
        book_no: The books judged no.
        book_cannot_tell: The books judged cannot tell.
    """

    judged: int = 0
    yes: int = 0
    no: int = 0
    cannot_tell: int = 0
    errors: int = 0
    skipped: int = 0
    refused: int = 0
    not_applicable: int = 0
    not_checkable: int = 0
    empty_profile: int = 0
    book_yes: int = 0
    book_no: int = 0
    book_cannot_tell: int = 0

    def line(self, name: str) -> str:
        """The rubric's counts on one line: counts only, safe to print (no reader is named)."""
        empty = (
            f" ({self.empty_profile} of them: the reader's profile holds nothing to judge against)"
            if self.empty_profile
            else ""
        )
        return (
            f"{name}: judged {self.judged} (yes {self.yes}, no {self.no}, cannot tell {self.cannot_tell}),"
            f" errors {self.errors}, already judged {self.skipped}, refused as real reader {self.refused},"
            f" not applicable {self.not_applicable}{empty}, not checkable {self.not_checkable}"
            + (
                f"; books: yes {self.book_yes}, no {self.book_no}, cannot tell {self.book_cannot_tell}"
                if self.book_yes or self.book_no or self.book_cannot_tell
                else ""
            )
        )


@dataclass
class JudgePassSummary:
    """What a pass did: counts per rubric and the calls made (retries included); no case named."""

    model: str
    rubrics: dict[str, RubricCounts]
    calls: int = 0


@dataclass(frozen=True)
class JudgePlan:
    """What a pass is about to do, known before its first call.

    Attributes:
        model: The judge model.
        cases: Case traces read (after ``cases`` selection).
        calls: Case-and-rubric pairs to be judged, one call each before retries.
        max_attempts: Calls per pair at most.
        estimated_seconds: How long the pass may take with no retry: each call at
            ``SECONDS_PER_CALL_ESTIMATE`` or the spacing, whichever is longer. An estimate
            from one measured call, not a bound.
    """

    model: str
    cases: int
    calls: int
    max_attempts: int
    estimated_seconds: float = 0.0


@dataclass
class JudgeProgress:
    """Calls made so far; the caller keeps it to say how many after an interrupt."""

    calls: int = 0
    done: int = 0


@dataclass(frozen=True)
class _Job:
    trace_id: str
    rubric: Rubric
    prompt: str
    steps: tuple[int, ...]
    personas_changed: bool = False
    # The book ids a rubric asked book by book answers for; None for any other rubric.
    books: tuple[str, ...] | None = None


@dataclass
class _Plan:
    jobs: list[_Job] = field(default_factory=list)
    cases: int = 0
    changed_persona_runs: list[str] = field(default_factory=list)


class _Stop(Exception):  # noqa: N818 - internal signal, turned into JudgePassStopped
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# --- reading the runs -------------------------------------------------------------------------


def _source_id(model: str) -> str:
    return SOURCE_PREFIX + model


def _stored_case(trace: Any) -> Case:
    expectation = trace.search_assessments(CASE_EXPECTATION, type="expectation")
    if not expectation:
        raise EvalInputError(f"trace {trace.info.trace_id} has no {CASE_EXPECTATION!r} expectation")
    return Case.model_validate(expectation[0].expectation.value)


def _stored_record(trace_id: str, case: Case) -> CaseRecord:
    """The record on the trace, fetched with its spans; an empty one (every step "not run") when the case left none."""
    import mlflow

    trace = mlflow.get_trace(trace_id)
    root = next((span for span in trace.data.spans if span.parent_id is None), None) if trace else None
    outputs = root.outputs if root is not None else None
    if isinstance(outputs, Mapping):
        return CaseRecord.from_dict(outputs)
    return CaseRecord(case_id=case.id, reader=case.reader, steps=())


@dataclass(frozen=True)
class _RunContext:
    profiles: Mapping[str, str]
    personas_changed: bool


def _plan_trace(
    trace: Any,
    case: Case,
    rubrics: Sequence[Rubric],
    settings: JudgeSettings,
    run: _RunContext,
    counts: dict[str, RubricCounts],
    plan: _Plan,
    rerun: bool,
) -> bool:
    """Plan one trace's pairs; returns whether a job used a persona profile from changed files."""
    record: CaseRecord | None = None
    used_changed_persona = False
    for rubric in rubrics:
        tally = counts[rubric.name]
        if settings.real_readers == "none" and case.reader in _REAL_READERS:
            # judge_input owns the refusal; it raises before it reads anything of the record,
            # so the stand-in keeps the real record unfetched.
            stand_in = CaseRecord(case_id=case.id, reader=case.reader, steps=())
            try:
                judge_input(stand_in, case, rubric, {}, settings.real_readers)
            except RealReaderRefused:
                tally.refused += 1
                continue
            raise AssertionError("judge_input did not refuse a real reader under 'none'")  # pragma: no cover
        needs_profile = "reader_profile" in rubric.needs
        if needs_profile and case.holdout:
            tally.not_applicable += 1
            continue
        if not rerun and has_counting_verdict(
            trace.search_assessments(FEEDBACK_PREFIX + rubric.name, type="feedback"), rubric, settings.model
        ):
            tally.skipped += 1
            continue
        if record is None:
            record = _stored_record(trace.info.trace_id, case)
        # The same rule writes the review evidence at run time (``evidence``).
        prepared = prepare_judge_call(record, case, rubric, run.profiles, settings.real_readers)
        if prepared.outcome == "refused":
            # Only a record whose reader is real under a case whose reader is not: a corrupt trace.
            tally.refused += 1
            continue
        if prepared.outcome in ("not_applicable", "holdout"):
            tally.not_applicable += 1
            continue
        if prepared.outcome == "empty_profile":
            # The judge could only answer cannot tell; a call would spend a limit to say so.
            tally.not_applicable += 1
            tally.empty_profile += 1
            continue
        data: JudgeInput | None = prepared.data
        if prepared.outcome == "not_checkable" or data is None:
            tally.not_checkable += 1
            continue
        try:
            prompt = build_prompt(rubric, data)
        except NothingToJudge:
            tally.not_checkable += 1
            continue
        changed = needs_profile and case.reader not in _REAL_READERS and run.personas_changed
        used_changed_persona |= changed
        plan.jobs.append(
            _Job(
                trace.info.trace_id,
                rubric,
                prompt,
                tuple(step.number for step in data.judged),
                changed,
                books=asked_books(data) if "found_for" in rubric.needs else None,
            )
        )
    return used_changed_persona


def _plan(
    run_ids: Sequence[str],
    rubrics: Sequence[Rubric],
    settings: JudgeSettings,
    profiles: _ProfileSource,
    counts: dict[str, RubricCounts],
    cases: str | None,
    rerun: bool,
) -> _Plan:
    import mlflow

    plan = _Plan()
    for run_id in run_ids:
        run = mlflow.get_run(run_id)
        # Without spans: a trace's record is fetched only when one of its pairs is to be judged.
        traces = mlflow.search_traces(
            run_id=run_id, locations=[run.info.experiment_id], return_type="list", include_spans=False
        )
        if not traces:
            raise EvalInputError(f"run {run_id} has no case traces: check the run id and MLFLOW_TRACKING_URI")
        params = run.data.params
        context = _RunContext(
            profiles=profiles.for_run(params.get(TEMPLATE_PARAM)),
            personas_changed=params.get(PERSONAS_PARAM) != profiles.personas_sha256()
            if any("reader_profile" in r.needs for r in rubrics)
            else False,
        )
        stored = sorted(((_stored_case(trace), trace) for trace in traces), key=lambda pair: pair[0].id)
        changed_here = False
        for case, trace in stored:
            if cases is not None and cases not in case.tags:
                continue
            plan.cases += 1
            try:
                changed_here |= _plan_trace(trace, case, rubrics, settings, context, counts, plan, rerun)
            except EvalInputError as error:
                if case.reader in _REAL_READERS:
                    # judge_input's messages name the case id, which stays out of output for them.
                    raise EvalInputError(
                        f"run {run_id}: a real reader's case could not be prepared for the judge"
                        f" ({type(error).__name__})"
                    ) from None
                raise
        if changed_here:
            plan.changed_persona_runs.append(run_id)
    if cases is not None and plan.cases == 0:
        raise EvalInputError(f"no stored case carries the tag {cases!r} in the runs given")
    return plan


# --- asking and writing -----------------------------------------------------------------------


def cut_rationale(text: str) -> str:
    """The judge's reason as stored: at most ``RATIONALE_MAX_CHARS``, closed with "…" when cut."""
    if len(text) <= RATIONALE_MAX_CHARS:
        return text
    return text[: RATIONALE_MAX_CHARS - 1] + "…"


def _metadata(job: _Job, model: str, verdict: Verdict | None = None) -> dict[str, str]:
    metadata = {
        "rubric_version": str(job.rubric.version),
        "rubric_sha256": job.rubric.sha256,
        "judge_model": model,
        "prompt_format": str(PROMPT_FORMAT_VERSION),
        "steps": ",".join(str(number) for number in job.steps),
        "judged_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    if job.personas_changed:
        metadata["personas_changed"] = "true"
    if verdict is not None and verdict.books is not None:
        metadata["books"] = format_books(verdict.books)
    return metadata


_BOOK_WORDS = {True: "yes", False: "no", None: "cannot_tell"}


def format_books(books: Sequence[tuple[str, bool | None]]) -> str:
    """Each book id with its verdict as the feedback's ``books`` metadata holds them: ``1.1=yes;1.2=cannot_tell``."""
    return ";".join(f"{book}={_BOOK_WORDS[value]}" for book, value in books)


def _write(job: _Job, model: str, verdict: Verdict | None, failure: BaseException | None) -> None:
    import mlflow
    from mlflow.entities import AssessmentError, AssessmentSource, AssessmentSourceType

    source = AssessmentSource(source_type=AssessmentSourceType.LLM_JUDGE, source_id=_source_id(model))
    name = FEEDBACK_PREFIX + job.rubric.name
    if verdict is not None:
        mlflow.log_feedback(
            trace_id=job.trace_id,
            name=name,
            value=verdict.value,
            rationale=cut_rationale(verdict.reason),
            source=source,
            metadata=_metadata(job, model, verdict),
        )
        return
    assert failure is not None
    # An AssessmentError built here, never the exception itself: MLflow would store str(exc)
    # and its stack trace, and either can quote the prompt or the answer. A JudgeCallError's
    # status is one of the SDK's fixed words.
    if isinstance(failure, UnreadableVerdict):
        message = _UNREADABLE
    elif isinstance(failure, JudgeCallError):
        message = f"{_CALL_FAILED} (status: {failure.status})"
    else:
        message = _CALL_FAILED
    mlflow.log_feedback(
        trace_id=job.trace_id,
        name=name,
        error=AssessmentError(error_code=type(failure).__name__, error_message=message),
        source=source,
        metadata=_metadata(job, model),
    )


async def _real_sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


async def _judge(
    jobs: Sequence[_Job],
    settings: JudgeSettings,
    client: JudgeClient,
    counts: dict[str, RubricCounts],
    progress: JudgeProgress,
    sleep: Callable[[float], Awaitable[None]],
    clock: Callable[[], float],
    on_progress: Callable[[int, int], None] | None,
) -> None:
    last_call: float | None = None
    errors_in_a_row = 0
    for job in jobs:
        verdict: Verdict | None = None
        failure: BaseException | None = None
        for attempt in range(1, settings.max_attempts + 1):
            if attempt > 1:
                await sleep(FIRST_RETRY_WAIT_SECONDS * 2 ** (attempt - 2))
            if last_call is not None:
                wait = settings.min_interval_seconds - (clock() - last_call)
                if wait > 0:
                    await sleep(wait)
            last_call = clock()
            progress.calls += 1
            # Exception, not BaseException: a Ctrl-C or a cancellation stops the pass.
            try:
                # On timeout wait_for cancels the attempt, which closes the client's stream.
                answer = await asyncio.wait_for(client.ask(job.prompt), timeout=settings.call_timeout_seconds)
            except TimeoutError:
                failure = JudgeCallError(TIMEOUT_STATUS)
                continue
            except EvalInputError:
                raise  # a refusal (a routing variable set mid-pass) is not a failed call
            except JudgeLimitError as error:
                # Nothing is written for this pair, so a re-run judges it.
                raise _Stop(f"the judge reported {error.status}") from None
            except Exception as error:  # noqa: BLE001 - recorded by type only, see _write
                failure = error
                continue
            try:
                verdict = parse_verdict(answer, books=job.books)
            except UnreadableVerdict as error:
                failure = error
                continue
            break
        try:
            _write(job, settings.model, verdict, failure)
        except Exception as error:  # noqa: BLE001 - its text can quote the request; the type is enough
            raise _Stop(f"writing a verdict to MLflow failed ({type(error).__name__})") from None
        tally = counts[job.rubric.name]
        if verdict is None:
            tally.errors += 1
            errors_in_a_row += 1
        else:
            errors_in_a_row = 0
            tally.judged += 1
            if verdict.value is True:
                tally.yes += 1
            elif verdict.value is False:
                tally.no += 1
            else:
                tally.cannot_tell += 1
            for _book, value in verdict.books or ():
                tally.book_yes += value is True
                tally.book_no += value is False
                tally.book_cannot_tell += value is None
        progress.done += 1
        if on_progress is not None:
            on_progress(progress.done, len(jobs))
        if errors_in_a_row >= MAX_CONSECUTIVE_ERRORS and progress.done < len(jobs):
            raise _Stop(f"{MAX_CONSECUTIVE_ERRORS} cases in a row failed")


def judge_runs(
    run_ids: list[str],
    rubrics: list[Rubric],
    settings: JudgeSettings,
    client: JudgeClient,
    *,
    cases: str | None = None,
    rerun: bool = False,
    allow_changed_personas: bool = False,
    personas_dir: Path = DEFAULT_PERSONAS,
    real_profile: Callable[[str, str], str] | None = None,
    announce: Callable[[JudgePlan], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    progress: JudgeProgress | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> JudgePassSummary:
    """Judge every stored case of the runs with every rubric, writing verdicts back as feedback.

    The current MLflow tracking store is used (the caller sets it). Every prompt is built
    before the first call, so ``announce`` hears how many calls the pass will make. Calls run
    one at a time, at least ``min_interval_seconds`` apart (start to start); a call that raises,
    one still running after ``call_timeout_seconds`` (cancelled, with the CLI process), or an
    answer ``parse_verdict`` cannot read is tried again after 30 s, 60 s, ... up to
    ``max_attempts`` calls, then written as an error feedback. The pass stops early (see the
    module docstring) on a status in ``STOP_STATUSES``, after ``MAX_CONSECUTIVE_ERRORS`` pairs
    in a row end in an error, or when writing to MLflow fails. A ``KeyboardInterrupt`` or a
    cancellation stops it at once and propagates; what was written stays, and
    ``progress.calls`` says how many calls were made.

    Args:
        run_ids: MLflow runs of ``librarian-eval run``.
        rubrics: The rubrics to judge.
        settings: The judge's settings (``rubrics.load_judge_settings``).
        client: The judge.
        cases: Only cases whose stored case carries this tag.
        rerun: Judge again cases already judged with this rubric version, file and model.
        allow_changed_personas: Judge persona cases with today's persona profiles even when
            the persona files differ from the run's; each such feedback says so.
        personas_dir: Where the persona files are, for persona profiles.
        real_profile: ``(template, reader key) -> profile`` for the real readers; the template
            is the run's ``template`` parameter. Defaults to ``template_profile_loader()``.
        announce: Told the plan before the first call.
        on_progress: Told ``(done, total)`` after each case-and-rubric pair.
        progress: Kept up to date with the calls made, for the caller to read after an interrupt.
        sleep: Awaited for every wait (tests pass a fake clock's).
        clock: Seconds, for the spacing of calls.

    Returns:
        The counts per rubric and the calls made.

    Raises:
        EvalInputError: Before any call, if the judge model's source id or a rubric's feedback
            name is too long for MLflow's columns, a run has no case trace, ``cases`` matches no
            stored case, a case cannot be prepared (a real reader's named by run only), or a
            profile rubric would judge persona cases of runs whose persona files changed (or
            are unrecorded) without ``allow_changed_personas``; during the pass, if the client
            refuses (``ApiKeySetError``).
        JudgePassStopped: If the pass stopped early.
    """
    if len(_source_id(settings.model)) > SOURCE_ID_MAX_CHARS:
        raise EvalInputError(
            f"the judge model id is too long for MLflow's source id ({SOURCE_ID_MAX_CHARS} characters)"
        )
    for rubric in rubrics:
        if len(FEEDBACK_PREFIX + rubric.name) > NAME_MAX_CHARS:
            raise EvalInputError(f"rubric {rubric.name!r}: name too long for MLflow's feedback name")
    counts = {rubric.name: RubricCounts() for rubric in rubrics}
    profiles = _ProfileSource(personas_dir, real_profile or template_profile_loader())
    plan = _plan(run_ids, rubrics, settings, profiles, counts, cases, rerun)
    if plan.changed_persona_runs and not allow_changed_personas:
        raise EvalInputError(
            f"the persona files differ from those of run(s) {', '.join(plan.changed_persona_runs)} (or the run"
            " recorded none), and a rubric that needs the reader's profile would judge their persona cases with"
            " today's profiles; pass --allow-changed-personas to judge them anyway (each verdict is marked)"
        )
    if announce is not None:
        announce(
            JudgePlan(
                settings.model,
                plan.cases,
                len(plan.jobs),
                settings.max_attempts,
                estimated_seconds=len(plan.jobs) * max(SECONDS_PER_CALL_ESTIMATE, settings.min_interval_seconds),
            )
        )
    progress = progress if progress is not None else JudgeProgress()
    summary = JudgePassSummary(model=settings.model, rubrics=counts)
    try:
        asyncio.run(_judge(plan.jobs, settings, client, counts, progress, sleep or _real_sleep, clock, on_progress))
    except _Stop as stop:
        summary.calls = progress.calls
        raise JudgePassStopped(stop.reason, progress.calls, summary) from None
    summary.calls = progress.calls
    return summary
