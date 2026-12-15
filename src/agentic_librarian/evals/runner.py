"""Run eval cases through the Librarian chat path and record what each step did.

``run_case`` plays one case as a fresh copy of its reader: each message goes through
``chat.turn`` (the web chat's own turn driver) and each button press through the app's own
handler. ``run_suite`` runs a case set once per repeat, each repeat in its own throwaway
copy of the eval template, as one MLflow evaluation run with one trace per case.

Import order matters: ``tracing.configure_tracing`` refuses once ADK has emitted a span, so
this module imports neither ``google.adk`` nor the ``agentic_librarian.agents`` package at
import time; ``run_suite`` configures tracing before anything imports them.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import logging
import os
import subprocess
import threading
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from agentic_librarian.db.models import User
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.evals.cases import Case, Step, case_set_hash
from agentic_librarian.evals.config import (
    MODEL_SETTINGS,
    EvalConfig,
    Prices,
    RunCost,
    SpendLedger,
    apply_config,
    check_budget,
    estimate_usd,
    load_prices,
    run_cost,
)
from agentic_librarian.evals.guard import assert_eval_database
from agentic_librarian.evals.personas import template_email
from agentic_librarian.evals.readers import clone_reader, read_seeded_on
from agentic_librarian.evals.records import (
    TURN_SPAN,
    CaseRecord,
    Pick,
    ReaderState,
    StepRecord,
    calls_from_trace,
    picks_for_turn,
    reader_state,
    refusals_from_calls,
)
from agentic_librarian.evals.snapshot import RUN_PREFIX, create_run_database, drop_run_database, read_manifest
from agentic_librarian.evals.tracing import configure_tracing, record_model_facts

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PRICES = _REPO_ROOT / "evals" / "prices.toml"

# Every module holding a module-level DatabaseManager with a set_db_manager seam (the same
# fan-out as api/main.py's lifespan); a unit test pins this list against the source.
DB_MANAGER_MODULES = (
    "agentic_librarian.api.analysis",
    "agentic_librarian.api.auth",
    "agentic_librarian.api.availability",
    "agentic_librarian.api.imports",
    "agentic_librarian.api.libraries",
    "agentic_librarian.api.main",
    "agentic_librarian.api.pitches",
    "agentic_librarian.api.to_read",
    "agentic_librarian.chat.transcript",
    "agentic_librarian.core.budgets",
    "agentic_librarian.core.usage",
    "agentic_librarian.enrichment.two_phase",
    "agentic_librarian.imports.worker",
    "agentic_librarian.mcp.server",
)
_ENQUEUE_MODULES = ("agentic_librarian.mcp.server", "agentic_librarian.api.to_read")

_EMPTY: frozenset[str] = frozenset()
EMPTY_STATE = ReaderState(_EMPTY, _EMPTY, _EMPTY, _EMPTY, _EMPTY, _EMPTY)

Opener = Callable[..., Awaitable[Any]]


class MissingTemplateReaderError(LookupError):
    """A case names a reader the eval template has no template user for."""


class UnmeasuredCallsError(RuntimeError):
    """Turns ran but their trace showed no model call: tracing is not capturing the calls."""


# --- the mesh ---------------------------------------------------------------------------------


def attach_model_facts(root: Any) -> list[Any]:
    """Register ``tracing.record_model_facts`` FIRST on every agent of a mesh.

    ADK runs an agent's after-model callbacks in order and stops at the first that returns a
    response. ``record_model_facts`` never returns one, so placed first it always runs and
    never keeps the agent's own callbacks (the Explorer's search logger) from running.
    Agents are found from the root through its ``AgentTool`` tools.

    Args:
        root: The mesh's root agent (the Librarian).

    Returns:
        Every agent reached, root first.
    """
    from google.adk.tools.agent_tool import AgentTool

    reached: list[Any] = []
    pending = [root]
    while pending:
        agent = pending.pop(0)
        if any(agent is seen for seen in reached):
            continue
        reached.append(agent)
        callbacks = list(agent.canonical_after_model_callbacks)
        if record_model_facts not in callbacks:
            agent.after_model_callback = [record_model_facts, *callbacks]
        pending.extend(tool.agent for tool in getattr(agent, "tools", []) if isinstance(tool, AgentTool))
    return reached


async def open_eval_conversation(*, user_id: str, session_id: str, history: list[dict], on_event: Any) -> Any:
    """The web chat's opener (``api.main._open_conversation``) plus the model-facts callback.

    Like the endpoint it builds a fresh metered runner for every turn
    (``runtime.build_runner``) and opens the conversation with ``runtime.astart_conversation``;
    the only difference is ``attach_model_facts`` on the built mesh.
    """
    from agentic_librarian.agents import runtime

    runner = runtime.build_runner()
    attach_model_facts(runner.agent)
    return await runtime.astart_conversation(
        user_id=user_id, runner=runner, session_id=session_id, history=history, on_event=on_event
    )


# --- one case ---------------------------------------------------------------------------------


@contextmanager
def _session() -> Iterator[Session]:
    # Read at call time: run_database swaps the manager for the run's.
    from agentic_librarian.mcp import server

    with server.db_manager.get_session() as session:
        yield session


def _in_trace() -> bool:
    import mlflow

    return mlflow.get_current_active_span() is not None


@contextmanager
def _turn_span(number: int, text: str) -> Iterator[None]:
    """A ``turn`` span under the case's trace; nothing when no trace is active (a direct call)."""
    if not _in_trace():
        yield
        return
    import mlflow

    with mlflow.start_span(name=TURN_SPAN, span_type="AGENT") as span:
        span.set_inputs({"step": number, "message": text})
        yield


def _tag_trace(tags: Mapping[str, str]) -> None:
    if _in_trace():
        import mlflow

        mlflow.update_current_trace(tags=dict(tags))


def _calls_by_turn() -> list[tuple[list, list]] | None:
    """The tool and model calls of each finished turn span of the active trace, or None.

    The trace is still open (its root is the running case span), so it is read from MLflow's
    in-memory trace manager, an internal API; ``records.calls_from_trace`` reads the copy.
    """
    if not _in_trace():
        return None
    import mlflow
    from mlflow.tracing.trace_manager import InMemoryTraceManager

    with InMemoryTraceManager.get_instance().get_trace(mlflow.get_active_trace_id()) as trace:
        if trace is None:
            return None
        return calls_from_trace(trace.to_mlflow_trace())


def _step_record(case: Case, index: int, **fields: Any) -> StepRecord:
    step = case.steps[index]
    values: dict[str, Any] = {
        "index": index + 1,
        "kind": "message" if step.say is not None else "press",
        "turn_id": None,
        "text": step.say if step.say is not None else _press_text(case, index),
        "reply": None,
        "tool_calls": (),
        "model_calls": (),
        "picks": (),
        "refusals": (),
        "state_before": EMPTY_STATE,
        "state_after": EMPTY_STATE,
        "seconds": 0.0,
        "error": None,
        "applicable": True,
    }
    values.update(fields)
    return StepRecord(**values)


def _errored_step(case: Case, error: str) -> StepRecord:
    """A case that could not start: its first step, carrying the error."""
    return _step_record(case, 0, error=error)


def _press_text(case: Case, index: int) -> str:
    step = case.steps[index]
    return f"press {step.press} on pick {step.pick} of step {case.press_target(index)}"


def _describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


def _press(step: Step, pick: Pick, user_id: UUID) -> None:
    """Press a button through the app's own handler, as the signed-in reader."""
    from agentic_librarian.api import pitches as pitches_api
    from agentic_librarian.api import to_read as to_read_api
    from agentic_librarian.api.auth import AuthenticatedUser
    from agentic_librarian.core.user_context import as_user

    user = AuthenticatedUser(id=user_id, email="")
    with as_user(user_id):
        if step.press == "save":
            to_read_api.add_to_read(to_read_api.AddToReadRequest(pitch_id=UUID(pick.pitch_id)), user)
        else:
            pitches_api.dismiss(UUID(pick.pitch_id), user)


def run_case(
    case: Case,
    *,
    template_users: dict[str, UUID],
    shift_days: int,
    today: date,
    open_conversation: Opener | None = None,
) -> CaseRecord:
    """Play one case as a fresh copy of its reader and record every step it attempted.

    Records: one ``StepRecord`` per attempted step, in case order, ``index`` counting from 1
    as ``of_step`` and ``pick`` do. A step that fails (a turn, a press, a state read) is
    recorded with ``error`` set and ends the case, so the record is a prefix of the case. A
    press on a pick the target turn did not present is recorded with ``applicable=False``
    and calls nothing. When the reader cannot be copied, the record holds one synthetic
    step, the case's first, with the error and empty states. Nothing here raises for a
    failing case: the suite goes on.

    Tool and model calls come from the active MLflow trace (one ``turn`` span per message
    step); called outside a trace they are empty.

    Args:
        case: The case.
        template_users: Template user id per reader key.
        shift_days: Days to move the copied reader's dates forward.
        today: The day reader state is judged on.
        open_conversation: Opens the mesh conversation (``chat.turn.run_turn``'s seam);
            defaults to ``open_eval_conversation``.

    Returns:
        The case record.
    """
    from agentic_librarian.chat import turn

    opener = open_conversation or open_eval_conversation
    try:
        with _session() as session:
            user_id = clone_reader(session, template_users[case.reader], shift_days=shift_days, label=case.id[:100])
    except Exception as error:  # noqa: BLE001 - recorded on the case, the suite goes on
        if isinstance(error, KeyError):
            error = LookupError(f"no template user for reader {case.reader!r}")
        logger.warning("case %s: could not copy the reader: %s", case.id, error)
        return CaseRecord(case_id=case.id, reader=case.reader, steps=(_errored_step(case, _describe(error)),))

    steps: list[StepRecord] = []
    message_steps: list[int] = []
    for index, step in enumerate(case.steps):
        started = time.perf_counter()
        fields: dict[str, Any] = {}
        try:
            with _session() as session:
                fields["state_before"] = reader_state(session, user_id, today=today)
            if step.say is not None:
                message_steps.append(len(steps))
                with _turn_span(index + 1, step.say):
                    plan = turn.plan_turn(user_id)
                    # Set before the send: a turn that fails still ran, and is charged.
                    fields["turn_id"] = str(plan.turn_id)
                    _tag_trace({"case_id": case.id, "conversation_id": str(plan.ctx.conversation_id)})
                    result = asyncio.run(turn.run_turn(plan, step.say, user_id, open_conversation=opener))
                fields["reply"] = result.reply
                with _session() as session:
                    fields["picks"] = picks_for_turn(session, user_id, result.turn_id)
            else:
                target = steps[case.press_target(index) - 1].picks
                if step.pick > len(target):
                    fields["applicable"] = False
                else:
                    _press(step, target[step.pick - 1], user_id)
            with _session() as session:
                fields["state_after"] = reader_state(session, user_id, today=today)
        except Exception as error:  # noqa: BLE001 - recorded on the step, the case ends here
            logger.warning("case %s step %d failed: %s", case.id, index + 1, error)
            fields.update(error=_describe(error), reply=None, picks=())
            fields.setdefault("state_after", fields.get("state_before", EMPTY_STATE))
        steps.append(_step_record(case, index, seconds=time.perf_counter() - started, **fields))
        if steps[-1].error is not None:
            break

    return CaseRecord(case_id=case.id, reader=case.reader, steps=tuple(_with_calls(case.id, steps, message_steps)))


def _with_calls(case_id: str, steps: list[StepRecord], message_steps: list[int]) -> list[StepRecord]:
    """Fill each message step's tool and model calls from the trace's turn spans, in order."""
    try:
        turns = _calls_by_turn()
    except Exception as error:  # noqa: BLE001 - calls unknown, said on every message step
        turns, reason = None, f"could not read the trace: {_describe(error)}"
    else:
        reason = None
        if turns is not None and len(turns) != len(message_steps):
            reason = f"the trace has {len(turns)} turn spans for {len(message_steps)} message steps"
            turns = None
    if reason is not None:
        logger.warning("case %s: %s", case_id, reason)
        # Unknown calls must not read as "no calls": the scorers skip errored steps.
        return [replace(s, error=s.error or reason) if i in message_steps else s for i, s in enumerate(steps)]
    if turns is None:
        return steps
    for position, (tools, models) in zip(message_steps, turns, strict=True):
        steps[position] = replace(
            steps[position],
            tool_calls=tuple(tools),
            model_calls=tuple(models),
            refusals=refusals_from_calls(tools),
        )
    return steps


# --- process-wide state for a run -------------------------------------------------------------


class EnrichmentRecorder:
    """Stands in for the enrichment queue: records each request and reports it queued.

    The eval has no Cloud Tasks queue, and a real enqueue would reach prod's. Called from
    several case threads at once, so the list is guarded.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self._lock = threading.Lock()

    def __call__(self, work_id: str, user_id: str | None = None, schedule_time: Any = None) -> bool:
        with self._lock:
            self.calls.append((work_id, user_id))
        return True


@contextmanager
def recording_enrichment() -> Iterator[EnrichmentRecorder]:
    """Replace the enrichment queue in the chat tools and the To Read handlers for a run.

    Installed once per run, not per case: cases run in parallel threads and would
    otherwise restore each other's patch. Restored on exit, error or not.
    """
    recorder = EnrichmentRecorder()
    modules = [importlib.import_module(name) for name in _ENQUEUE_MODULES]
    originals = [m.enqueue_enrichment for m in modules]
    try:
        for module in modules:
            module.enqueue_enrichment = recorder
        yield recorder
    finally:
        for module, original in zip(modules, originals, strict=True):
            module.enqueue_enrichment = original


class _EvalDatabaseManager(DatabaseManager):
    """The app's DatabaseManager on a run database, with bound parameters kept out of logs."""

    def _initialize(self) -> None:
        if self._engine is not None:
            return
        # Pool sized for a few parallel cases, each running tools in threads.
        self._engine = create_engine(
            self._db_url, hide_parameters=True, pool_pre_ping=True, pool_size=5, max_overflow=5
        )
        self._SessionFactory = sessionmaker(bind=self._engine)


@contextmanager
def run_database(url: str) -> Iterator[DatabaseManager]:
    """Point the app at a run database: ``DATABASE_URL`` and every module-level manager.

    Restores the previous managers and ``DATABASE_URL`` on exit, error or not. Residual:
    managers built on demand from ``DATABASE_URL`` (``DatabaseManager()`` without a seam)
    reach the run database through the variable, but without ``hide_parameters``.
    """
    modules = [importlib.import_module(name) for name in DB_MANAGER_MODULES]
    previous = [m.db_manager for m in modules]
    previous_url = os.environ.get("DATABASE_URL")
    manager = _EvalDatabaseManager(url)
    # Built now, before any case thread can race to build (and leak) a second engine.
    engine = manager.engine
    try:
        os.environ["DATABASE_URL"] = url
        for module in modules:
            module.set_db_manager(manager)
        yield manager
    finally:
        for module, old in zip(modules, previous, strict=True):
            module.set_db_manager(old)
        if previous_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_url
        engine.dispose()


@contextmanager
def _environment_restored(names: Sequence[str]) -> Iterator[None]:
    saved = {name: os.environ.get(name) for name in names}
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


# --- run parameters ---------------------------------------------------------------------------


def prompt_fingerprints(prompts: Mapping[str, str]) -> dict[str, str]:
    """Run parameters naming each prompt by the sha256 of its exact text.

    Args:
        prompts: Prompt text by short name.

    Returns:
        ``{"prompt_sha256.<name>": <hex digest>}``.
    """
    return {f"prompt_sha256.{name}": hashlib.sha256(text.encode("utf-8")).hexdigest() for name, text in prompts.items()}


def chat_prompts() -> dict[str, str]:
    """The instructions the conversational mesh builds its agents with (imports the mesh)."""
    from agentic_librarian.agents import prompts
    from agentic_librarian.agents.services import ADK_LIBRARIAN_INSTRUCTION

    return {
        "librarian": ADK_LIBRARIAN_INSTRUCTION,
        "analyst": prompts.ANALYST_INSTRUCTION,
        "critic": prompts.CRITIC_INSTRUCTION,
        "explorer": prompts.EXPLORER_INSTRUCTION,
    }


def _git_state() -> tuple[str, bool]:
    """(HEAD's commit, whether the tree has changes); ("unknown", True) without git."""
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=_REPO_ROOT, capture_output=True, text=True, check=True)
        status = subprocess.run(
            ["git", "status", "--porcelain"], cwd=_REPO_ROOT, capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown", True
    return head.stdout.strip(), bool(status.stdout.strip())


# --- the template -----------------------------------------------------------------------------


def _engine(url: str) -> Any:
    return create_engine(url, hide_parameters=True, poolclass=NullPool)


def _template_reader_ids(url: str, emails: Sequence[str]) -> dict[str, UUID]:
    engine = _engine(url)
    try:
        with Session(engine) as session:
            return dict(session.execute(select(User.email, User.id).where(User.email.in_(list(emails)))).all())
    finally:
        engine.dispose()


def _seeded_on(url: str) -> date | None:
    engine = _engine(url)
    try:
        with Session(engine) as session:
            return read_seeded_on(session)
    finally:
        engine.dispose()


def _template_readers(url: str, readers: Sequence[str]) -> tuple[dict[str, UUID], date]:
    """The template user id of every reader, and the template's seed date.

    Raises:
        MissingTemplateReaderError: Naming every reader with no template user, or when the
            template was never seeded.
    """
    emails = {key: template_email(key) for key in readers}
    found = _template_reader_ids(url, list(emails.values()))
    missing = sorted(key for key, email in emails.items() if email not in found)
    if missing:
        raise MissingTemplateReaderError(f"the template has no template user for: {', '.join(missing)}")
    seeded_on = _seeded_on(url)
    if seeded_on is None:
        raise MissingTemplateReaderError("the template has no seeded_on date: seed its readers first")
    return {key: found[email] for key, email in emails.items()}, seeded_on


# --- the suite --------------------------------------------------------------------------------


def _predict_fn(
    cases: Mapping[str, Case], template_users: dict[str, UUID], shift_days: int, today: date
) -> tuple[Callable[[str], dict], list[CaseRecord]]:
    """evaluate's ``predict_fn`` (one ``case`` trace per call) and the list it fills."""
    import mlflow

    records: list[CaseRecord] = []
    lock = threading.Lock()  # cases run in evaluate's worker threads

    @mlflow.trace(name="case", span_type="CHAIN")
    def predict_fn(case_id: str) -> dict:
        record = run_case(cases[case_id], template_users=template_users, shift_days=shift_days, today=today)
        with lock:
            records.append(record)
        return record.to_dict()

    return predict_fn, records


def run_suite(
    config: EvalConfig,
    cases: list[Case],
    *,
    admin_url: str,
    template: str,
    tracking_uri: str,
    experiment: str,
    keep_database: bool = False,
    scorers: Sequence[Any] = (),
    prices_path: Path = DEFAULT_PRICES,
    ledger: SpendLedger | None = None,
) -> list[str]:
    """Run every case ``config.repeats`` times, one MLflow evaluation run per repeat.

    Order: the template is checked (a local eval database, every case's reader present,
    seeded) → the estimate is checked against the budget → tracing is configured → the
    configuration and the enrichment recorder are installed → per repeat: a run database is
    copied from the template and checked, the app is pointed at it, ``mlflow.genai.evaluate``
    runs the cases (``config.workers`` at once), the run's parameters are logged, its cost
    (``config.run_cost``: measured, and never $0 for a turn that ran) is logged and added to
    the ledger, and the database is dropped unless ``keep_database``. Before each later
    repeat the budget is checked again with what the run has spent. The run stops after a
    repeat in which a turn ran with no model call in its trace. The environment, the
    database managers and the enrichment queue are restored afterwards, error or not.

    Args:
        config: The configuration.
        cases: The cases.
        admin_url: A local maintenance database URL with CREATEDB.
        template: The eval template's name (``eval_base_...``).
        tracking_uri: The MLflow tracking URI.
        experiment: The MLflow experiment.
        keep_database: Keep each run database for inspection.
        scorers: MLflow scorers for ``evaluate`` (none: records and traces only).
        prices_path: The prices file.
        ledger: The spend ledger (default: ``~/.shelfwright-eval/spend.json``).

    Returns:
        The MLflow run ids, one per repeat.

    Raises:
        NotAnEvalDatabaseError: If the template or a run database is not a local eval one.
        MissingTemplateReaderError: If a case's reader has no template user.
        OverBudgetError: If the estimate (or, between repeats, the spend so far plus the rest's
            estimate) passes a cap.
        UnmeasuredCallsError: If a turn ran with no model call in its trace.
        ValueError: If there are no cases.
        LedgerError: If the spend cannot be recorded (unless the evaluation failed first:
            then its own error is raised and the ledger failure is logged).
    """
    if not cases:
        raise ValueError("no cases to run")
    template_url = make_url(admin_url).set(database=template).render_as_string(hide_password=False)
    assert_eval_database(template_url, connect=True)
    template_users, seeded_on = _template_readers(template_url, sorted({c.reader for c in cases}))
    snapshot_id = read_manifest(template_url).snapshot_id

    today = date.today()
    ledger = ledger or SpendLedger()
    prices = load_prices(prices_path)
    estimate = estimate_usd(cases, config, prices)
    check_budget(estimate, config, ledger, today)

    configure_tracing(tracking_uri, experiment)
    import mlflow

    revision, dirty = _git_state()
    params = {
        "config.name": config.name,
        "config.backend": config.backend,
        "config.repeats": config.repeats,
        "config.workers": config.workers,
        "config.max_usd": config.max_usd,
        **{f"models.{agent}": model for agent, model in config.models.items()},
        **{f"settings.{key}": value for key, value in config.settings.items()},
        "git_revision": revision,
        "git_dirty": dirty,
        "snapshot_id": snapshot_id,
        "case_set_hash": case_set_hash(cases),
        "today": today.isoformat(),
        **prompt_fingerprints(chat_prompts()),
    }
    by_id = {case.id: case for case in cases}
    rows = [
        {
            "inputs": {"case_id": case.id},
            "expectations": {"case": case.model_dump(mode="json")},
            "tags": {"case_id": case.id, "reader": case.reader},
        }
        for case in cases
    ]
    shift_days = (today - seeded_on).days
    touched = [*MODEL_SETTINGS.values(), *config.settings, "MLFLOW_GENAI_EVAL_MAX_WORKERS"]

    run_ids: list[str] = []
    spent_in_run = 0.0
    with _environment_restored(touched), recording_enrichment():
        apply_config(config)
        os.environ["MLFLOW_GENAI_EVAL_MAX_WORKERS"] = str(config.workers)
        for repeat in range(1, config.repeats + 1):
            if repeat > 1:
                # An overrun stops between repeats: what was spent, plus the rest's estimate.
                remaining = estimate * (config.repeats - repeat + 1) / config.repeats
                check_budget(remaining, config, ledger, today, spent_in_run=spent_in_run)
            run_key = f"{today:%Y%m%d}_{uuid4().hex[:8]}_{repeat}"
            run_url = create_run_database(admin_url, template, run_key)
            try:
                assert_eval_database(run_url, connect=True)
                predict_fn, records = _predict_fn(by_id, template_users, shift_days, today)
                with run_database(run_url), mlflow.start_run(run_name=f"{config.name}-{repeat}") as run:
                    mlflow.log_params(params)
                    failed = True
                    try:
                        mlflow.genai.evaluate(data=rows, scorers=list(scorers), predict_fn=predict_fn)
                        failed = False
                    finally:
                        # Whatever ran was paid for, finished or not.
                        cost = _charge(records, by_id, config, prices, ledger, run.info.run_id, today, failed=failed)
                run_ids.append(run.info.run_id)
            finally:
                if not keep_database:
                    drop_run_database(admin_url, f"{RUN_PREFIX}{run_key}")
            spent_in_run += cost.usd
            if cost.unmeasured_steps:
                raise UnmeasuredCallsError(
                    f"{cost.unmeasured_steps} message steps (cases: {', '.join(cost.unmeasured_case_ids)}) ran with"
                    f" no model call in the trace, so tracing is not capturing the calls; they were charged at the"
                    f" estimate and the run stopped after repeat {repeat}"
                )
    return run_ids


def _charge(
    records: list[CaseRecord],
    cases: Mapping[str, Case],
    config: EvalConfig,
    prices: Prices,
    ledger: SpendLedger,
    run_id: str,
    today: date,
    *,
    failed: bool,
) -> RunCost | None:
    """Log a repeat's cost to its MLflow run and add it to the ledger.

    When the evaluation itself ``failed``, a failure here is logged and swallowed (None is
    returned) so the evaluation's own error is the one raised; otherwise it is raised.
    """
    import mlflow

    cost: RunCost | None = None
    try:
        cost = run_cost(records, cases, config, prices)
        if cost.unmeasured_steps:
            logger.warning(
                "%d message steps ran with no model call in the trace (cases: %s); charged at the estimate",
                cost.unmeasured_steps,
                ", ".join(cost.unmeasured_case_ids),
            )
        mlflow.log_metrics({"measured_usd": cost.usd, "unmeasured_message_steps": cost.unmeasured_steps})
        ledger.add(cost.usd, run_id, today)
        return cost
    except Exception:
        if not failed:
            raise
        amount = "an unknown amount" if cost is None else f"${cost.usd:.2f}"
        logger.error(
            "could not record %s of spend for run %s in the ledger; add it by hand. The evaluation's own error follows",
            amount,
            run_id,
            exc_info=True,
        )
        return None
