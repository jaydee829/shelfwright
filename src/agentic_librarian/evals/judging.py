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
``judge_model``, ``steps`` (the judged step numbers) and ``judged_at`` (UTC, ISO 8601). A case
whose judge call kept failing, or whose answer held no readable verdict, after
``max_attempts`` gets a feedback with an ``error`` (the exception's type and a fixed message)
and no value: never a pass, never a cannot tell.

Which feedback to trust: a case can carry several ``judge.<rubric>`` feedbacks (a re-run, an
edited rubric file: MLflow keeps every one). Trust the error-free one whose source id is the
judge model compared and whose ``rubric_version`` and ``rubric_sha256`` are the rubric file's
current ones; if several match (``--rerun``), the latest ``judged_at``. Feedback from an older
version or an older file at the same version stays on the trace and is not that rubric's
current verdict.

Already judged: a case and rubric with such a trusted feedback is skipped unless ``rerun``,
so a pass stopped by a subscription limit resumes where it stopped (error feedbacks are
judged again).

Privacy (the plan's decision 1 and Global Constraints): under ``real_readers = "none"`` a real
reader's case is refused by ``judge_input`` before its record is parsed or its profile looked
up. Under ``"send"`` their cases go to the judge like any other; their verdicts and
rationales are written only to the local MLflow store as feedback. Nothing here prints or
logs, the summary holds counts only, and an error written as feedback carries the
exception's type and a fixed message, never the exception's text (an SDK error can echo the
prompt) and never the judge's answer.

Like ``report.py`` this module imports MLflow only inside the functions that use it, and
``claude_agent_sdk`` (the optional ``claude`` extra) only inside ``ClaudeSubscriptionJudge.ask``.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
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
    JudgeInput,
    JudgeSettings,
    NothingToJudge,
    RealReaderRefused,
    Rubric,
    UnreadableVerdict,
    Verdict,
    build_prompt,
    judge_input,
    parse_verdict,
    persona_profile,
    reads_section,
)

FEEDBACK_PREFIX = "judge."
SOURCE_PREFIX = "claude:"
FIRST_RETRY_WAIT_SECONDS = 30.0
# MLflow's assessments table: name and source_id are String(250) there (a unit test reads them
# from MLflow's model). The rationale column is unbounded Text in 3.18.1; the cut is ours, so
# a runaway answer cannot fill the store, and it is checked against MLflow's column too.
NAME_MAX_CHARS = 250
SOURCE_ID_MAX_CHARS = 250
RATIONALE_MAX_CHARS = 2000
API_KEY_ENV = "ANTHROPIC_API_KEY"
CLAUDE_EXTRA_COMMAND = "uv sync --locked --extra dev --extra claude"
TEMPLATE_PARAM = "template"
AUTHOR_ROLE = "Author"

_REAL_READERS = frozenset(REAL_READERS)
_CALL_FAILED = "the judge call failed on every attempt"
_UNREADABLE = "the judge's answer held no readable verdict on any attempt"


class ApiKeySetError(EvalInputError):
    """``ANTHROPIC_API_KEY`` is set: the judge would bill that key instead of the subscription."""


class JudgeCallError(Exception):
    """A judge call ended without an answer; the message holds only the SDK's fixed status words."""


class JudgeClient(Protocol):
    """Asks the judge one prompt and returns its whole answer."""

    async def ask(self, prompt: str) -> str:
        """One call: the prompt in, the judge's answer text out."""
        ...


def refuse_api_key() -> None:
    """Refuse to judge while ``ANTHROPIC_API_KEY`` is in the environment (its value is never read).

    The Claude CLI the SDK starts inherits the environment, and with a key there it bills the
    key, not the owner's subscription.

    Raises:
        ApiKeySetError: If the variable is set, even to an empty value.
    """
    if API_KEY_ENV in os.environ:
        raise ApiKeySetError(
            f"{API_KEY_ENV} is set: the judge runs on the Claude subscription, and with that variable set the"
            f" call would bill the key instead. Unset it (and remove it from .env) and run again"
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


class ClaudeSubscriptionJudge:
    """The judge on the owner's Claude subscription, through ``claude_agent_sdk``.

    Each call is a fresh, tool-less, one-turn session that loads no settings file, no MCP
    server and no tool (about 565 tokens of context in the spike, instead of 61k with the
    defaults). The CLI's stderr is taken and dropped.
    """

    def __init__(self, model: str) -> None:
        """Pin the judge model.

        Args:
            model: The exact model id (``JudgeSettings.model``).

        Raises:
            ApiKeySetError: If ``ANTHROPIC_API_KEY`` is set.
        """
        refuse_api_key()
        self.model = model

    async def ask(self, prompt: str) -> str:
        """Make one call and return the text of the final assistant message.

        Raises:
            ApiKeySetError: If ``ANTHROPIC_API_KEY`` was set since the judge was made.
            JudgeCallError: If the session ended in an error or with no assistant text.
        """
        refuse_api_key()
        from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, TextBlock, query

        options = ClaudeAgentOptions(
            model=self.model,
            tools=[],
            allowed_tools=[],
            max_turns=1,
            setting_sources=[],
            strict_mcp_config=True,
            mcp_servers={},
            stderr=_discard,
        )
        final: str | None = None
        async for message in query(prompt=prompt, options=options):
            if isinstance(message, AssistantMessage) and message.parent_tool_use_id is None:
                if message.error is not None:
                    raise JudgeCallError(f"the judge's reply carried an error ({message.error})")
                text = "".join(block.text for block in message.content if isinstance(block, TextBlock))
                if text:
                    final = text
            elif isinstance(message, ResultMessage) and message.is_error:
                status = f", HTTP {message.api_error_status}" if message.api_error_status else ""
                raise JudgeCallError(f"the judge session ended in an error ({message.subtype}{status})")
        if final is None:
            raise JudgeCallError("the judge session ended with no assistant text")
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
        session: A read-only session on the eval template (see ``template_profile_loader``).
        user_id: The template user.

    Returns:
        ``rubrics.reads_section`` of their most recent rated reads.
    """
    rows = session.execute(real_reader_profile_statement(user_id)).all()
    return reads_section([(title, author or "an uncredited author", rating) for title, author, rating in rows])


def template_profile_loader() -> Callable[[str, str], str]:
    """The real readers' profile source of a pass: ``(template, reader key) -> profile``.

    Each call opens the named template read-only (``default_transaction_read_only``) after
    ``guard.assert_eval_database``, finds the reader's template user, and reads the profile.
    The admin URL is resolved at the first call, so a pass that needs no profile needs no
    database setting.
    """

    def load(template: str, key: str) -> str:
        from sqlalchemy.engine import make_url

        from agentic_librarian.evals.cli_db import admin_url, make_engine, resolve_template
        from agentic_librarian.evals.guard import assert_eval_database
        from agentic_librarian.evals.personas import template_email

        name = resolve_template(admin_url(), template)  # validates the name; connects to nothing
        url = make_url(admin_url()).set(database=name).render_as_string(hide_password=False)
        assert_eval_database(url)
        engine = make_engine(url, connect_args={"options": READ_ONLY_SESSION})
        try:
            with Session(engine) as session:
                user_id = session.execute(select(User.id).where(User.email == template_email(key))).scalar()
                if user_id is None:
                    raise EvalInputError(f"template {name} has no reader {key!r}")
                return real_reader_profile(session, user_id)
        finally:
            engine.dispose()

    return load


class _ProfileSource:
    """Reader profiles for one pass: personas from their files, real readers from the run's template.

    Each profile is built at most once per pass (per template, for a real reader), and only
    when ``judge_input`` asks for it: for a rubric that needs one, on a case it applies to.
    """

    def __init__(self, personas_dir: Path, real_profile: Callable[[str, str], str]) -> None:
        self._personas_dir = personas_dir
        self._real_profile = real_profile
        self._personas: dict[str, Any] | None = None
        self._cache: dict[tuple[str | None, str], str] = {}

    def for_run(self, template: str | None) -> Mapping[str, str]:
        return _RunProfiles(self, template)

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
        not_applicable: Cases with no step the rubric applies to.
        not_checkable: Cases whose applicable steps all errored or never ran (no call made).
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

    def line(self, name: str) -> str:
        """The rubric's counts on one line: counts only, safe to print."""
        return (
            f"{name}: judged {self.judged} (yes {self.yes}, no {self.no}, cannot tell {self.cannot_tell}),"
            f" errors {self.errors}, already judged {self.skipped}, refused as real reader {self.refused},"
            f" not applicable {self.not_applicable}, not checkable {self.not_checkable}"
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
    """

    model: str
    cases: int
    calls: int
    max_attempts: int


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


@dataclass
class _Plan:
    jobs: list[_Job] = field(default_factory=list)
    cases: int = 0


# --- reading the runs -------------------------------------------------------------------------


def _source_id(model: str) -> str:
    return SOURCE_PREFIX + model


def _already_judged(trace: Any, rubric: Rubric, model: str) -> bool:
    from mlflow.entities import AssessmentSourceType

    for feedback in trace.search_assessments(FEEDBACK_PREFIX + rubric.name, type="feedback"):
        metadata = feedback.metadata or {}
        if (
            feedback.feedback.error is None
            and feedback.source is not None
            and feedback.source.source_type == AssessmentSourceType.LLM_JUDGE
            and feedback.source.source_id == _source_id(model)
            and metadata.get("rubric_version") == str(rubric.version)
            and metadata.get("rubric_sha256") == rubric.sha256
        ):
            return True
    return False


def _stored_case(trace: Any) -> Case:
    expectation = trace.search_assessments(CASE_EXPECTATION, type="expectation")
    if not expectation:
        raise EvalInputError(f"trace {trace.info.trace_id} has no {CASE_EXPECTATION!r} expectation")
    return Case.model_validate(expectation[0].expectation.value)


def _stored_record(trace: Any, case: Case) -> CaseRecord:
    """The record on the trace; an empty one (every step "not run") when the case left none."""
    root = next((span for span in trace.data.spans if span.parent_id is None), None)
    outputs = root.outputs if root is not None else None
    if isinstance(outputs, Mapping):
        return CaseRecord.from_dict(outputs)
    return CaseRecord(case_id=case.id, reader=case.reader, steps=())


def _plan_trace(
    trace: Any,
    case: Case,
    rubrics: Sequence[Rubric],
    settings: JudgeSettings,
    profiles: Mapping[str, str],
    counts: dict[str, RubricCounts],
    plan: _Plan,
    rerun: bool,
) -> None:
    record: CaseRecord | None = None
    for rubric in rubrics:
        tally = counts[rubric.name]
        if settings.real_readers == "none" and case.reader in _REAL_READERS:
            # judge_input owns the refusal; it raises before it reads anything of the record,
            # so the stand-in keeps the real record unparsed.
            stand_in = CaseRecord(case_id=case.id, reader=case.reader, steps=())
            try:
                judge_input(stand_in, case, rubric, {}, settings.real_readers)
            except RealReaderRefused:
                tally.refused += 1
                continue
            raise AssertionError("judge_input did not refuse a real reader under 'none'")  # pragma: no cover
        if not rerun and _already_judged(trace, rubric, settings.model):
            tally.skipped += 1
            continue
        if record is None:
            record = _stored_record(trace, case)
        data: JudgeInput | None = judge_input(record, case, rubric, profiles, settings.real_readers)
        if data is None:
            tally.not_applicable += 1
            continue
        try:
            prompt = build_prompt(rubric, data)
        except NothingToJudge:
            tally.not_checkable += 1
            continue
        plan.jobs.append(_Job(trace.info.trace_id, rubric, prompt, tuple(step.number for step in data.judged)))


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
        traces = mlflow.search_traces(run_id=run_id, locations=[run.info.experiment_id], return_type="list")
        if not traces:
            raise EvalInputError(f"run {run_id} has no case traces: check the run id and MLFLOW_TRACKING_URI")
        run_profiles = profiles.for_run(run.data.params.get(TEMPLATE_PARAM))
        stored = sorted(((_stored_case(trace), trace) for trace in traces), key=lambda pair: pair[0].id)
        for case, trace in stored:
            if cases is not None and cases not in case.tags:
                continue
            plan.cases += 1
            try:
                _plan_trace(trace, case, rubrics, settings, run_profiles, counts, plan, rerun)
            except EvalInputError as error:
                if case.reader in _REAL_READERS:
                    # judge_input's messages name the case id, which stays out of output for them.
                    raise EvalInputError(
                        f"run {run_id}: a real reader's case could not be prepared for the judge"
                        f" ({type(error).__name__})"
                    ) from None
                raise
    if cases is not None and plan.cases == 0:
        raise EvalInputError(f"no stored case carries the tag {cases!r} in the runs given")
    return plan


# --- asking and writing -----------------------------------------------------------------------


def cut_rationale(text: str) -> str:
    """The judge's reason as stored: at most ``RATIONALE_MAX_CHARS``, closed with "…" when cut."""
    if len(text) <= RATIONALE_MAX_CHARS:
        return text
    return text[: RATIONALE_MAX_CHARS - 1] + "…"


def _metadata(job: _Job, model: str) -> dict[str, str]:
    return {
        "rubric_version": str(job.rubric.version),
        "rubric_sha256": job.rubric.sha256,
        "judge_model": model,
        "steps": ",".join(str(number) for number in job.steps),
        "judged_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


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
            metadata=_metadata(job, model),
        )
        return
    assert failure is not None
    # An AssessmentError built here, never the exception itself: MLflow would store str(exc)
    # and its stack trace, and either can quote the prompt or the answer.
    message = _UNREADABLE if isinstance(failure, UnreadableVerdict) else _CALL_FAILED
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
                answer = await client.ask(job.prompt)
            except Exception as error:  # noqa: BLE001 - recorded by type only, see _write
                failure = error
                continue
            try:
                verdict = parse_verdict(answer)
            except UnreadableVerdict as error:
                failure = error
                continue
            break
        _write(job, settings.model, verdict, failure)
        tally = counts[job.rubric.name]
        if verdict is None:
            tally.errors += 1
        else:
            tally.judged += 1
            if verdict.value is True:
                tally.yes += 1
            elif verdict.value is False:
                tally.no += 1
            else:
                tally.cannot_tell += 1
        progress.done += 1
        if on_progress is not None:
            on_progress(progress.done, len(jobs))


def judge_runs(
    run_ids: list[str],
    rubrics: list[Rubric],
    settings: JudgeSettings,
    client: JudgeClient,
    *,
    cases: str | None = None,
    rerun: bool = False,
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
    one at a time, at least ``min_interval_seconds`` apart (start to start); a call that raises
    or an answer ``parse_verdict`` cannot read is tried again after 30 s, 60 s, ... up to
    ``max_attempts`` calls, then written as an error feedback, and the pass goes on. A
    ``KeyboardInterrupt`` or a cancellation stops the pass at once: what was written stays,
    and ``progress.calls`` says how many calls were made.

    Args:
        run_ids: MLflow runs of ``librarian-eval run``.
        rubrics: The rubrics to judge.
        settings: The judge's settings (``rubrics.load_judge_settings``).
        client: The judge.
        cases: Only cases whose stored case carries this tag.
        rerun: Judge again cases already judged with this rubric version, file and model.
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
        EvalInputError: If the judge model's source id or a rubric's feedback name is too long
            for MLflow's columns, a run has no case trace, ``cases`` matches no stored case,
            or a case cannot be prepared (a real reader's named by run only).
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
    if announce is not None:
        announce(JudgePlan(settings.model, plan.cases, len(plan.jobs), settings.max_attempts))
    progress = progress if progress is not None else JudgeProgress()
    asyncio.run(_judge(plan.jobs, settings, client, counts, progress, sleep or _real_sleep, clock, on_progress))
    return JudgePassSummary(model=settings.model, rubrics=counts, calls=progress.calls)
