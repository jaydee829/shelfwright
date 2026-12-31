"""Run a case set: one MLflow evaluation run per repeat, each in its own run database.

``run_suite`` runs every case (``runner.run_case``) once per repeat, each repeat in its own
throwaway copy of the eval template, as one MLflow evaluation run with one trace per case,
and holds the process-wide state a run needs: the app's database managers, the enrichment
queue stand-in, the configuration's environment, the budget and the ledger.

Import order matters: ``tracing.configure_tracing`` refuses once ADK has emitted a span, so
this module imports neither ``google.adk`` nor the ``agentic_librarian.agents`` package at
import time; ``run_suite`` configures tracing before anything imports them.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import subprocess
import threading
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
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

from agentic_librarian.db.models import User, Work
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.evals import evidence, money, review, series_data, terminal
from agentic_librarian.evals.cases import SERIES_ORDER_TAG, Case, case_set_hash
from agentic_librarian.evals.config import (
    COMPARISON_CAP_USD,
    MODEL_SETTINGS,
    MONTH_CAP_USD,
    SCOUT_ACCESS,
    SERIES_ORDER_SWITCH,
    EvalConfig,
    OverBudgetError,
    Prices,
    RunCost,
    SpendLedger,
    apply_config,
    check_budget,
    claude_route,
    crlf_to_lf,
    estimate_usd,
    load_prices,
    run_cost,
    step_estimate_usd,
    switched_on,
    text_sha256,
)
from agentic_librarian.evals.constants import AMBIENT_SETTINGS as _AMBIENT_SETTINGS
from agentic_librarian.evals.constants import DEFAULT_PERSONAS, DEFAULT_PRICES, REPO_ROOT
from agentic_librarian.evals.errors import CasesStillRunningError, EvalInputError
from agentic_librarian.evals.guard import assert_eval_database
from agentic_librarian.evals.helper_calls import recording_helper_calls
from agentic_librarian.evals.holdout import HOLDOUT_COMMAND, HOLDOUT_SUFFIX, template_key
from agentic_librarian.evals.personas import template_email
from agentic_librarian.evals.readers import read_seeded_on
from agentic_librarian.evals.records import MESSAGE_ERROR_KINDS, CaseRecord
from agentic_librarian.evals.rubrics import (
    DEFAULT_RUBRICS,
    JUDGE_SETTINGS_FILE,
    Rubric,
    load_judge_settings,
    load_rubrics,
)
from agentic_librarian.evals.runner import not_run_steps, run_case
from agentic_librarian.evals.snapshot import (
    RUN_PREFIX,
    create_run_database,
    drop_run_database,
    migrate_run_database,
    read_manifest,
)
from agentic_librarian.evals.tracing import configure_tracing
from agentic_librarian.evals.usage_check import (
    TOLERANCE,
    claude_rows_cost,
    compare_usage,
    read_claude_rows,
    read_usage,
)
from agentic_librarian.evals.usage_rows import KEPT_DATABASE_PARAM

logger = logging.getLogger(__name__)

_REPO_ROOT = REPO_ROOT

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
# GH #304: the one seam through which those same tools and handlers queue an edition's fill.
_COMPLETION_ENQUEUE_MODULE = "agentic_librarian.enrichment.edition_fill"
# GH #300: the one through which a new book's series queues its order question.
_SERIES_ENQUEUE_MODULE = "agentic_librarian.enrichment.new_series_order"


class MissingTemplateReaderError(LookupError):
    """A case names a reader the eval template has no template user for."""


class MissingHoldoutVariantError(MissingTemplateReaderError):
    """A hold-out case's reader has no hold-out variant in the template (``librarian-eval readers holdout``)."""


class UnmeasuredCallsError(RuntimeError):
    """Turns ran but their trace showed no model call: tracing is not capturing the calls."""


class TooManyErroredStepsError(RuntimeError):
    """More than ``ERRORED_STOP_SHARE`` of a repeat's message steps errored; the run stops after it."""


# A repeat in which more than this share of the scripted message steps errored (any kind,
# including steps that never ran) stops the run, and the command exits non-zero.
ERRORED_STOP_SHARE = 0.2


def _nothing_held() -> bool:
    """The default for a restore's ``held``: no case is in flight."""
    return False


# --- process-wide state for a run -------------------------------------------------------------


class EnrichmentRecorder:
    """Stands in for the enrichment queue: records each request and reports it queued.

    The eval has no Cloud Tasks queue, and a real enqueue would reach prod's. Called from
    several case threads at once, so the lists are guarded.

    Attributes:
        calls: Deep-pass requests, as (work id, user id).
        completions: Edition-fill requests (GH #304), as (work id, format, user id).
        series: Order questions of new series (GH #300), as (series id, user id).
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.completions: list[tuple[str, str, str | None]] = []
        self.series: list[tuple[str, str | None]] = []
        self._lock = threading.Lock()

    def __call__(self, work_id: str, user_id: str | None = None, schedule_time: Any = None) -> bool:
        with self._lock:
            self.calls.append((work_id, user_id))
        return True

    def edition_completion(self, work_id: str, fmt: str, user_id: str | None = None, schedule_time: Any = None) -> bool:
        """Stands in for ``enqueue_edition_completion``: records the request, reports it queued."""
        with self._lock:
            self.completions.append((work_id, fmt, user_id))
        return True

    def series_order(self, series_id: str, schedule_time: Any, user_id: str | None = None) -> bool:
        """Stands in for ``enqueue_series_order``: records the request, reports it queued."""
        with self._lock:
            self.series.append((series_id, user_id))
        return True


@contextmanager
def recording_enrichment(held: Callable[[], bool] = _nothing_held) -> Iterator[EnrichmentRecorder]:
    """Replace the enrichment queue in the chat tools and the To Read handlers for a run:
    the deep-pass enqueue, the edition-fill enqueue a Start reading or a logged read in
    a new format makes (GH #304), and the order question of a new book's series (GH #300).

    Installed once per run, not per case: cases run in parallel threads and would
    otherwise restore each other's patch. Restored on exit, whatever the exit, unless
    ``held()`` says a case is still in flight at that moment: it would reach the real queue.
    """
    recorder = EnrichmentRecorder()
    modules = [importlib.import_module(name) for name in _ENQUEUE_MODULES]
    originals = [m.enqueue_enrichment for m in modules]
    fill = importlib.import_module(_COMPLETION_ENQUEUE_MODULE)
    original_completion = fill.enqueue_edition_completion
    new_series = importlib.import_module(_SERIES_ENQUEUE_MODULE)
    original_series = new_series.enqueue_series_order
    try:
        for module in modules:
            module.enqueue_enrichment = recorder
        fill.enqueue_edition_completion = recorder.edition_completion
        new_series.enqueue_series_order = recorder.series_order
        yield recorder
    finally:
        if not held():
            for module, original in zip(modules, originals, strict=True):
                module.enqueue_enrichment = original
            fill.enqueue_edition_completion = original_completion
            new_series.enqueue_series_order = original_series


# Sessions one case can hold at once: the runner's own (state reads, the reader copy), the
# turn's transcript write, a tool or two running in threads (ADK runs a response's parallel
# function calls together), and the metering plugin's usage row.
SESSIONS_PER_CASE = 4
MIN_POOL = 5


def pool_size(workers: int) -> int:
    """The run database's pool size (and its overflow) for ``workers`` cases at once."""
    return max(MIN_POOL, SESSIONS_PER_CASE * workers)


class _EvalDatabaseManager(DatabaseManager):
    """The app's DatabaseManager on a run database, with bound parameters kept out of logs."""

    def __init__(self, db_url: str, workers: int = 1) -> None:
        super().__init__(db_url)
        self._workers = workers

    def _initialize(self) -> None:
        if self._engine is not None:
            return
        size = pool_size(self._workers)
        self._engine = create_engine(
            self._db_url, hide_parameters=True, pool_pre_ping=True, pool_size=size, max_overflow=size
        )
        self._SessionFactory = sessionmaker(bind=self._engine)


@contextmanager
def run_database(url: str, workers: int = 1, held: Callable[[], bool] = _nothing_held) -> Iterator[DatabaseManager]:
    """Point the app at a run database: ``DATABASE_URL`` and every module-level manager.

    Restores the previous managers and ``DATABASE_URL`` on exit, whatever the exit, unless
    ``held()`` says a case is still in flight at that moment: it would land on the app's
    default database, so the run database stays the target. Residual: managers built
    on demand from ``DATABASE_URL`` (``DatabaseManager()`` without a seam) reach the run
    database through the variable, but without ``hide_parameters``.
    """
    modules = [importlib.import_module(name) for name in DB_MANAGER_MODULES]
    previous = [m.db_manager for m in modules]
    previous_url = os.environ.get("DATABASE_URL")
    manager = _EvalDatabaseManager(url, workers)
    # Built now, before any case thread can race to build (and leak) a second engine.
    engine = manager.engine
    try:
        os.environ["DATABASE_URL"] = url
        for module in modules:
            module.set_db_manager(manager)
        yield manager
    finally:
        if not held():
            for module, old in zip(modules, previous, strict=True):
                module.set_db_manager(old)
            if previous_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previous_url
            engine.dispose()


@contextmanager
def _environment_restored(names: Sequence[str], held: Callable[[], bool] = _nothing_held) -> Iterator[None]:
    # Not restored while a case is still in flight: its next turn would build the mesh on
    # the caller's models and settings.
    saved = {name: os.environ.get(name) for name in names}
    try:
        yield
    finally:
        for name, value in ({} if held() else saved).items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


# --- run parameters ---------------------------------------------------------------------------


PROMPT_ARTIFACT_DIR = "prompts"


def prompt_versions(vocabulary: Any, genre_tags: Sequence[str], names: Any) -> dict[str, Any]:
    """The chat prompts as the web chat renders them (``agents.prompts.chat_prompt_versions``), the three
    that ``CHAT_IDEAS`` brings: ``librarian_ideas``, ``analyst_ideas`` and ``explorer_ideas``, and the three of the
    Critic's step and the finding scouts (GH #360): ``librarian_ideas_critic``, ``critic_ideas`` and
    ``analyst_ideas_words``. All are recorded whichever switch is on, so two sides differ only in a text one changed.

    Imported here, not at module load, so it runs after ``configure_tracing``.

    Args:
        vocabulary: The style vocabulary the run's database holds. The Analyst's prompt lists
            its approved tags (GH #220), so the recorded text and digest are the ones the
            agents receive, not the seed's rendering.
        genre_tags: The genres the Analyst may name in that database (GH #334), listed in the
            text an Analyst has with genre search on. Recorded whether the switch is on or off,
            so the two sides of a comparison do not differ in a prompt neither changed.
        names: The names of the catalog in that database (``ideas.names.CatalogNames``), which are
            part of the instruction of the Analyst that thinks up ideas (GH #347).
    """
    from agentic_librarian.agents.prompts import CHAT_PROMPTS, PromptVersion, chat_prompt_versions, render_librarian
    from agentic_librarian.ideas import analyst, critic, web

    versions = chat_prompt_versions(vocabulary, genre_tags)
    texts = {
        "librarian_ideas": render_librarian("adk", ideas=True),
        analyst.PROMPT: analyst.instructions(names),
        web.PROMPT: CHAT_PROMPTS.load(web.PROMPT).render(),
        "librarian_ideas_critic": render_librarian("adk", ideas=True, cycle_critic=True),
        critic.PROMPT: CHAT_PROMPTS.load(critic.PROMPT).render(),
        analyst.PROMPT_WITH_WORDS: analyst.instructions(names, with_words=True),
    }
    for name, text in texts.items():
        versions[name] = PromptVersion(
            name=name,
            version=CHAT_PROMPTS.load(name).version,
            sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            text=text,
        )
    return versions


def _template_vocabulary(url: str) -> Any:
    """The style vocabulary of the template database; a run database is a copy of it.

    Raises when the database cannot give one (say, a snapshot from before the vocabulary
    table) or it holds no approved book tag: the web chat would fall back to the seed list,
    and a run must not record a prompt it did not use. The runner's opener loads the same
    way (``style_tags.load_strict``), so every turn gets the text recorded here.
    """
    from agentic_librarian.agents.style_tags import require_approved_book_tag
    from agentic_librarian.style_vocab.service import load_vocabulary

    engine = _engine(url)
    try:
        with Session(engine) as session:
            return require_approved_book_tag(load_vocabulary(session))
    finally:
        engine.dispose()


def _template_genres(url: str) -> tuple[str, ...]:
    """The genres the Analyst may name, as the template database gives them.

    Raises when the database cannot give one or no genre is on enough works, for the reason
    ``_template_vocabulary`` does: the seed list would be recorded as what the agents were given.
    The runner's opener loads the list of each run database, a copy of this one, the same way.
    """
    from agentic_librarian.agents.genre_list import read_genres, require_genres

    engine = _engine(url)
    try:
        with Session(engine) as session:
            return require_genres(read_genres(session))
    finally:
        engine.dispose()


def _template_names(url: str) -> Any:
    """The names of the catalog, as the template database gives them (``ideas.names``).

    Raises when it holds no approved trope, for the reason ``_template_vocabulary`` does. The runner's
    opener loads those of each run database, a copy of this one, the same way.
    """
    from agentic_librarian.ideas.names import read_names, require_tropes

    engine = _engine(url)
    try:
        with Session(engine) as session:
            return require_tropes(read_names(session))
    finally:
        engine.dispose()


def template_work_ids(url: str) -> frozenset[str]:
    """The ids of every work the template holds: what is "in our catalog" for a run (``Pick.held_before``)."""
    engine = _engine(url)
    try:
        with Session(engine) as session:
            return frozenset(str(work_id) for work_id in session.execute(select(Work.id)).scalars())
    finally:
        engine.dispose()


def prompt_params(versions: Mapping[str, Any]) -> dict[str, Any]:
    """Run parameters naming each prompt's version and the sha256 of its rendered text.

    Args:
        versions: ``PromptVersion`` by name.

    Returns:
        ``prompt.<name>.version`` (int) and ``prompt.<name>.sha256`` (the full 64-character
        digest) for every prompt.
    """
    params: dict[str, Any] = {}
    for name, prompt in versions.items():
        params[f"prompt.{name}.version"] = prompt.version
        params[f"prompt.{name}.sha256"] = prompt.sha256
    return params


def _attach_prompts(versions: Mapping[str, Any]) -> None:
    """Attach each prompt's rendered text to the active run as ``prompts/<name>.v<version>.md``.

    Written as bytes and uploaded with ``mlflow.log_artifacts``: ``mlflow.log_text`` writes
    in text mode, which on Windows would turn every newline into CRLF, and the artifact must
    be the text byte for byte (its sha256 is the logged one). Goes through the run's
    artifact repository, so it works for a local store and for a tracking server that
    serves artifacts itself (the compose service's ``--artifacts-destination``).
    """
    import tempfile

    import mlflow

    with tempfile.TemporaryDirectory() as directory:
        for name, prompt in versions.items():
            (Path(directory) / f"{name}.v{prompt.version}.md").write_bytes(prompt.text.encode("utf-8"))
        mlflow.log_artifacts(directory, artifact_path=PROMPT_ARTIFACT_DIR)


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


# Logged as env.<NAME> (or "(unset)") so two runs that differ in one of them can be told apart.
# Defined in constants.py (config.py checks configuration settings against it).
AMBIENT_SETTINGS = _AMBIENT_SETTINGS
# Where ADK and the scouts find the Gemini key, in the order they look (google-genai reads
# GOOGLE_API_KEY first; agents/runtime.py fills it from the others when both are unset).
GEMINI_KEY_SOURCES = ("GOOGLE_API_KEY", "GEMINI_API_KEY", "GOOGLE_SEARCH_API_KEY")
UNSET = "(unset)"


def _files_sha256(paths: Sequence[Path]) -> str:
    """One digest over files' names and bytes (CRLF read as LF, ``config.crlf_to_lf``), in name order."""
    digest = hashlib.sha256()
    for path in sorted(paths, key=lambda p: p.name):
        digest.update(path.name.encode("utf-8") + b"\0" + crlf_to_lf(path.read_bytes()) + b"\0")
    return digest.hexdigest()


def ambient_params(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """``env.<NAME>`` for every ``AMBIENT_SETTINGS`` entry, a fingerprint of the Gemini key, and whether what the
    finding scouts need is there.

    The key itself is never logged: ``gemini_key.sha256_8`` is the first 8 hex characters of
    its sha256, and ``gemini_key.source`` the variable it came from (``(none)`` without one).
    ``scout_access.<NAME>`` is ``set`` or ``(unset)`` for each of ``config.SCOUT_ACCESS``, never a value.
    """
    environ = os.environ if environ is None else environ
    params = {f"env.{name}": environ.get(name, UNSET) for name in AMBIENT_SETTINGS}
    params |= {f"scout_access.{name}": "set" if environ.get(name, "").strip() else UNSET for name in SCOUT_ACCESS}
    source = next((name for name in GEMINI_KEY_SOURCES if environ.get(name)), None)
    params["gemini_key.source"] = source or "(none)"
    params["gemini_key.sha256_8"] = hashlib.sha256(environ[source].encode()).hexdigest()[:8] if source else "(none)"
    return params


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


def _template_reader_counts(url: str, users: Mapping[str, UUID]) -> dict[str, tuple[int, int, int]]:
    """Per reader key: its template user's history, To Read and pitch row counts."""
    from sqlalchemy import func

    from agentic_librarian.db.models import ReadingHistory, Suggestions, ToRead

    engine = _engine(url)
    try:
        with Session(engine) as session:
            return {
                key: tuple(
                    int(
                        session.execute(
                            select(func.count()).select_from(model).where(model.user_id == user)
                        ).scalar_one()
                    )
                    for model in (ReadingHistory, ToRead, Suggestions)
                )
                for key, user in sorted(users.items())
            }
    finally:
        engine.dispose()


def _template_readers(url: str, readers: Sequence[str]) -> tuple[dict[str, UUID], date]:
    """The template user id of every template key, and the template's seed date.

    ``readers`` are template keys (``holdout.template_key``): a reader's own key, or its
    hold-out variant's for a hold-out case.

    Raises:
        MissingHoldoutVariantError: Naming every reader whose hold-out variant is missing,
            and the command that makes it, when nothing else is missing.
        MissingTemplateReaderError: Naming every reader with no template user (and any
            missing variant), or when the template was never seeded.
    """
    emails = {key: template_email(key) for key in readers}
    found = _template_reader_ids(url, list(emails.values()))
    missing = sorted(key for key, email in emails.items() if email not in found)
    plain = [key for key in missing if not key.endswith(HOLDOUT_SUFFIX)]
    variants = [key.removesuffix(HOLDOUT_SUFFIX) for key in missing if key.endswith(HOLDOUT_SUFFIX)]
    problems = [f"the template has no template user for: {', '.join(plain)}"] if plain else []
    if variants:
        problems.append(
            f"the template has no hold-out variant for: {', '.join(variants)}; make it with"
            f" `{HOLDOUT_COMMAND} --readers {','.join(variants)}`"
        )
    if problems:
        error = MissingTemplateReaderError if plain else MissingHoldoutVariantError
        raise error("; ".join(problems))
    seeded_on = _seeded_on(url)
    if seeded_on is None:
        raise MissingTemplateReaderError("the template has no seeded_on date: seed its readers first")
    return {key: found[email] for key, email in emails.items()}, seeded_on


def template_series_data(url: str) -> tuple[int, int]:
    """``series_data.template_counts`` of a template."""
    engine = _engine(url)
    try:
        with Session(engine) as session:
            return series_data.template_counts(session)
    finally:
        engine.dispose()


def _require_series_data(url: str, template: str, config: EvalConfig, cases: Sequence[Case]) -> None:
    """Refuse a run about the order of series on a template that cannot tell a later volume from another.

    That is a run with ``CHAT_SERIES_ORDER`` on, and one of nothing but the cases tagged ``series_order``, so
    that the base side is not paid for first. Without links the rule never fires; without decisions every
    series counts as read in order, which refuses books production does not.

    Raises:
        EvalInputError: Naming the template and what to do.
    """
    if not switched_on(config.settings, SERIES_ORDER_SWITCH) and not all(SERIES_ORDER_TAG in c.tags for c in cases):
        return
    links, decided = template_series_data(url)
    if not links or not decided:
        raise EvalInputError(
            f"the template {template} holds {links} books linked to a series and {decided} series whose order was"
            " decided: this run would measure nothing. Take a new catalog snapshot (`librarian-eval db snapshot`,"
            " which reads prod), build a template from it (`db restore`) and seed its readers (`readers seed`)"
        )


# --- the suite --------------------------------------------------------------------------------


STOPPED_REASON = "the run was stopped"
OVER_BUDGET_REASON = "over budget"
# How long a stopped repeat waits for its cases beyond one turn's timeout: after the stop
# each case finishes at most the turn it is in, plus a state read or two.
STOP_MARGIN_SECONDS = 60.0


def _stop_wait_seconds(config: EvalConfig) -> float:
    """How long a stopped repeat waits for the cases still under way."""
    return config.turn_timeout_seconds + STOP_MARGIN_SECONDS


class _RunControl:
    """One repeat's stop switch, its count of cases under way, and its running spend.

    ``predict_fn`` runs in MLflow's worker threads, and MLflow abandons them when
    ``evaluate`` raises (``pool.shutdown(wait=False)``), so the repeat itself must know
    which cases are still running before it takes their database away. A case is admitted
    (``enter``) only while the switch is off and the repeat is within budget; once
    admitted it is counted until ``leave``. Calling the object gives the reason a case must
    stop before its next step (``runner.run_case``'s ``stop``), or None.

    Args:
        budget_usd: What this repeat may still spend; once its measured spend passes it,
            no further case is admitted.
    """

    def __init__(self, budget_usd: float) -> None:
        self.budget_usd = budget_usd
        self.stopped = threading.Event()
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._in_flight = 0
        self.admitted = 0
        self.spent_usd = 0.0
        self.over_budget = False

    @property
    def in_flight(self) -> int:
        """Cases admitted and not yet done, now."""
        with self._lock:
            return self._in_flight

    def __call__(self) -> str | None:
        return STOPPED_REASON if self.stopped.is_set() else None

    def enter(self) -> str | None:
        """Admit one case: None when admitted, else why it may not start."""
        with self._lock:
            if self.stopped.is_set():
                return STOPPED_REASON
            if self.over_budget:
                return OVER_BUDGET_REASON
            self._in_flight += 1
            self.admitted += 1
            return None

    def leave(self, usd: float) -> None:
        """An admitted case is done; ``usd`` is what it cost."""
        with self._lock:
            self._in_flight -= 1
            self.spent_usd += usd
            if self.spent_usd > self.budget_usd:
                self.over_budget = True
            self._idle.notify_all()

    def stop_and_wait(self, timeout: float) -> int:
        """Stop admitting cases, ask the running ones to stop, and wait for them.

        Returns:
            How many cases are still running when the wait ends (0 when all finished).
        """
        self.stopped.set()
        with self._idle:
            self._idle.wait_for(lambda: self._in_flight == 0, timeout)
            return self._in_flight


class InFlight:
    """Whether any case of the run's current repeat is still under way, asked at the moment.

    Every restoration a run makes on its way out (the database managers and
    ``DATABASE_URL``, the enrichment stand-in, the run's settings, the run log's
    redirection) and the drop of its database ask this first, whatever exception is
    leaving: while a case is in flight, nothing it uses is taken away. ``cli.cmd_run``
    makes one and hands it to both ``run_logging`` and ``run_suite``.
    """

    def __init__(self) -> None:
        self.control: _RunControl | None = None

    def __call__(self) -> bool:
        control = self.control
        return control is not None and control.in_flight > 0


def _record_usd(record: CaseRecord, cases: Mapping[str, Case], config: EvalConfig, prices: Prices) -> float:
    """What one case cost (``config.run_cost``); its estimate when that cannot be worked out."""
    try:
        return run_cost([record], cases, config, prices).usd
    except Exception:  # noqa: BLE001 - the running total must not lose a case over a pricing fault
        logger.warning("could not work out the cost of case %s; counting its estimate", record.case_id, exc_info=True)
        return sum(step_estimate_usd(step, config, prices) for step in cases[record.case_id].steps)


def _set_preview(record: CaseRecord, case: Case) -> None:
    """Put the readable conversation on the active trace; a failure costs the preview only."""
    import mlflow

    try:
        mlflow.update_current_trace(
            request_preview=review.case_request_preview(record, case),
            response_preview=review.case_preview(record, case),
            # Trace-level only (never a run tag): it holds the conversation text.
            tags={"eval.conversation": review.case_conversation(record, case)},
        )
    except Exception:  # noqa: BLE001 - the case was paid for; the record still reaches the trace's outputs
        # No exc_info: the traceback could quote the conversation text.
        logger.warning("could not set the preview of case %s", case.id)


class EvidenceContext:
    """What a run's review evidence is built from: the rubrics, the profiles and ``real_readers``.

    Read once before any case runs (``evidence.run_profiles``), so the cases' threads only read it.
    """

    def __init__(self, rubrics: Mapping[str, Rubric], profiles: Mapping[str, str], real_readers: str) -> None:
        self.rubrics = rubrics
        self.profiles = profiles
        self.real_readers = real_readers


def _write_evidence(record: CaseRecord, case: Case, context: EvidenceContext | None) -> None:
    """Write the case's ``review_evidence`` span; a failure costs the span only (the case was paid for)."""
    if context is None:
        return
    try:
        # The record as the judge reads it back from the root span's outputs.
        stored = CaseRecord.from_dict(record.to_dict())
        evidence.write_evidence_span(
            evidence.build_evidence(stored, case, context.rubrics, context.profiles, context.real_readers)
        )
    except Exception as error:  # noqa: BLE001 - the record still reaches the trace's outputs
        # The type only: a message or traceback could quote the conversation.
        logger.warning("could not write the review evidence of case %s (%s)", case.id, type(error).__name__)


def _predict_fn(
    cases: Mapping[str, Case],
    template_users: dict[str, UUID],
    shift_days: int,
    today: date,
    control: _RunControl,
    config: EvalConfig,
    prices: Prices,
    repeat: int = 1,
    comparison: str | None = None,
    evidence_context: EvidenceContext | None = None,
    catalog: Collection[str] | None = None,
) -> tuple[Callable[[str], dict], list[CaseRecord]]:
    """evaluate's ``predict_fn`` (one ``case`` trace per call) and the list it fills.

    A case the control does not admit (the repeat was stopped, or is over budget) runs no
    step: its record holds every step as not run, with the reason.
    """
    import mlflow

    records: list[CaseRecord] = []
    lock = threading.Lock()  # cases run in evaluate's worker threads

    @mlflow.trace(name="case", span_type="CHAIN")
    def predict_fn(case_id: str) -> dict:
        case = cases[case_id]
        trace_tags = {"reader": case.reader, "config": config.name, "repeat": str(repeat)}
        if comparison:
            trace_tags["comparison"] = comparison
        mlflow.update_current_trace(tags=trace_tags)
        refused = control.enter()
        if refused is not None:
            record = CaseRecord(case_id=case.id, reader=case.reader, steps=tuple(not_run_steps(case, 0, refused)))
            with lock:
                records.append(record)
            _set_preview(record, case)
            _write_evidence(record, case, evidence_context)
            return record.to_dict()
        usd = 0.0
        try:
            record = run_case(
                case,
                template_users=template_users,
                shift_days=shift_days,
                today=today,
                catalog=catalog,
                stop=control,
                turn_timeout=config.turn_timeout_seconds,
            )
            usd = _record_usd(record, cases, config, prices)
            with lock:
                records.append(record)
        finally:
            control.leave(usd)
        _set_preview(record, case)
        _write_evidence(record, case, evidence_context)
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
    personas_dir: Path = DEFAULT_PERSONAS,
    in_flight: InFlight | None = None,
    comparison: str | None = None,
    role: str = "candidate",
    experiment_ids: dict[str, str] | None = None,
    rubrics_dir: Path = DEFAULT_RUBRICS,
    real_profile: Callable[[str, str], str] | None = None,
    kept_databases: list[str] | None = None,
) -> list[str]:
    """Run every case ``config.repeats`` times, one MLflow evaluation run per repeat.

    Order: the template is checked (a local eval database, every case's reader present,
    seeded, and series data for a run about the order of series) → the estimate is checked against the budget → tracing is configured → the
    configuration and the enrichment recorder are installed → per repeat: a run database is
    copied from the template and checked, a pending ledger entry is written at the repeat's
    estimate, the app is pointed at the database, ``mlflow.genai.evaluate`` runs the cases
    (``config.workers`` at once), the cases still under way are stopped and waited for, the
    pending entry is settled at the repeat's cost (``config.run_cost``: measured, and never
    $0 for a turn that ran) and the cost logged, and the database is dropped unless
    ``keep_database``. Before each later repeat the budget is checked again with what the
    run has spent.

    Stop rules, each after the repeat is charged (its run id and cost are on the terminal):
    a turn ran with no model call in its trace (``UnmeasuredCallsError``: tracing is
    broken); the repeat's running measured total passed what the run had left under its
    caps, after which no new case started (``OverBudgetError``); more than
    ``ERRORED_STOP_SHARE`` of its message steps errored (``TooManyErroredStepsError``).
    Steps that failed before their first model call, or whose trace could not be read, are
    charged their estimate and counted, and stop the run only through the last rule.

    When ``evaluate`` raises (Ctrl-C included), cases still running are asked to stop
    before their next step and waited for, up to one turn timeout plus
    ``STOP_MARGIN_SECONDS``, before anything is restored, charged or dropped. Every
    restoration and the drop then ask ``in_flight`` (``InFlight``) at that moment: while a
    case is in flight none of them happens, whatever exception is leaving, and when the wait
    ends with cases in flight the run raises ``CasesStillRunningError`` unless a later fault
    replaces it.

    Each run database is migrated to this tree's Alembic head right after it is copied
    (``snapshot.migrate_run_database``; the revision is the parameter ``alembic_head``); a
    template at a revision this tree does not know stops the repeat before any case runs and
    before anything is charged. Every run is tagged ``eval.config``, ``eval.comparison`` (when
    given), ``eval.role``, ``eval.case_set`` and ``eval.git`` and described in one line
    (``review.run_tags``, ``review.run_description``); every case trace is tagged ``reader``,
    ``config``, ``repeat`` and ``comparison`` (when given) and carries the readable
    conversation as its response preview, the case and first message as its request preview,
    and a ``review_evidence`` child span holding, per rubric of ``rubrics_dir``, what the judge
    pass will be given (``evidence.build_evidence``; local store only: all of it holds the
    reader's text). The profiles for that span are read before the first run database is copied
    (the persona files, and a real reader's rows in the template through ``real_profile``).

    Run parameters (names are stable; reports read them): ``config.name``,
    ``config.backend``, ``config.repeats``, ``config.workers``, ``config.max_usd``,
    ``config.turn_timeout_seconds``, ``models.<agent>``, ``settings.<key>``,
    ``git_revision``, ``git_dirty``, ``snapshot_id``, ``case_set_hash``, ``today``,
    ``seeded_on``, ``template``, ``alembic_head``, ``personas_sha256`` (the persona files),
    ``template_readers_sha256`` (each case reader's template row counts), ``kept_database`` (only with
    ``keep_database``: the run database's name), ``prices_sha256``
    (the prices file's bytes; both file digests read CRLF as LF, ``config.crlf_to_lf``), ``env.<NAME>`` for each ``AMBIENT_SETTINGS`` entry,
    ``gemini_key.source`` and ``gemini_key.sha256_8`` (never the key), and for
    each chat prompt (every one ``prompt_versions`` lists, whichever the
    switches give the agents) ``prompt.<name>.version`` and ``prompt.<name>.sha256``. Each prompt's
    rendered text is attached as the artifact ``prompts/<name>.v<version>.md`` before any
    case runs; a failure to attach stops the repeat there. Metrics: ``measured_usd``,
    ``steps_calls_not_traced``, ``steps_failed_before_model_call``,
    ``steps_trace_unreadable``, ``message_steps`` and ``steps_errored_<kind>`` for every
    ``records.MESSAGE_ERROR_KINDS`` (message steps only; a failed press is not counted
    there). The environment, the database managers and the enrichment queue are restored
    afterwards, whatever the exit, unless a case is still in flight (``InFlight``).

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
        personas_dir: The persona files, whose digest is a run parameter.
        in_flight: Says whether a case is in flight; pass the one the caller's own
            restorations ask (``cli.run_logging``). A new one when None.
        comparison: Names the comparison the runs belong to (``review.check_comparison``);
            becomes the run tag ``eval.comparison`` and the trace tag ``comparison``.
        role: ``base`` or ``candidate``: the run tag ``eval.role``.
        experiment_ids: Filled with each finished run's experiment id, by run id, so the caller
            can link to the runs without asking the tracking server again.
        rubrics_dir: The rubric files and ``judge.toml`` the review evidence is built with.
        real_profile: ``(template, reader key) -> profile`` for the real readers' evidence;
            the judge pass's own loader on ``admin_url`` when None.
        kept_databases: Filled with the name of each run database kept by ``keep_database``, in repeat order (also
            the run parameter ``KEPT_DATABASE_PARAM`` and a terminal line), so a later check can find its usage rows.

    Returns:
        The MLflow run ids, one per repeat.

    Raises:
        NotAnEvalDatabaseError: If the template or a run database is not a local eval one.
        MissingTemplateReaderError: If a case's reader has no template user
            (``MissingHoldoutVariantError`` when a hold-out case's reader has no hold-out
            variant), before any case runs or anything is charged.
        EvalInputError: If the run is about the order of series and the template has no data for it.
        OverBudgetError: If the estimate (or, between repeats, the spend so far plus the rest's
            estimate) passes a cap, or a repeat's measured spend did.
        UnmeasuredCallsError: If a turn ran with no model call in its trace.
        TooManyErroredStepsError: If too many of a repeat's message steps errored.
        CasesStillRunningError: If stopped cases did not finish in time.
        ValueError: If there are no cases.
        LedgerError: If the spend cannot be recorded (unless the evaluation failed first:
            then its own error is raised and the ledger failure is logged).
    """
    if not cases:
        raise EvalInputError("no cases to run")
    template_url = make_url(admin_url).set(database=template).render_as_string(hide_password=False)
    assert_eval_database(template_url, connect=True)
    # Before the budget check and before tracing: a missing variant spends nothing.
    template_users, seeded_on = _template_readers(template_url, sorted({template_key(c) for c in cases}))
    _require_series_data(template_url, template, config, cases)
    snapshot_id = read_manifest(template_url).snapshot_id
    # Before the first run database is copied from the template: a real reader's profile is read there.
    evidence_context = _evidence_context(cases, rubrics_dir, personas_dir, admin_url, template, real_profile)

    today = date.today()
    ledger = ledger or SpendLedger()
    prices = load_prices(prices_path)
    estimate = estimate_usd(cases, config, prices)
    check_budget(estimate, config, ledger, today)
    pending = ledger.pending(today)
    if pending:
        # Another run under way, or one that was killed: either way it counts as spent.
        terminal.pending_entries(len(pending), sum(float(e["usd"]) for e in pending))

    configure_tracing(tracking_uri, experiment)
    import mlflow

    revision, dirty = _git_state()
    versions = prompt_versions(
        _template_vocabulary(template_url), _template_genres(template_url), _template_names(template_url)
    )
    catalog = template_work_ids(template_url)
    params = {
        "config.name": config.name,
        "config.backend": config.backend,
        "config.repeats": config.repeats,
        "config.workers": config.workers,
        "config.max_usd": config.max_usd,
        "config.turn_timeout_seconds": config.turn_timeout_seconds,
        **{f"models.{agent}": model for agent, model in config.models.items()},
        **{f"settings.{key}": value for key, value in config.settings.items()},
        "git_revision": revision,
        "git_dirty": dirty,
        "snapshot_id": snapshot_id,
        "case_set_hash": case_set_hash(cases),
        "today": today.isoformat(),
        "seeded_on": seeded_on.isoformat(),
        "template": template,
        "personas_sha256": _files_sha256(list(Path(personas_dir).glob("*.toml"))),
        "template_readers_sha256": hashlib.sha256(
            json.dumps(_template_reader_counts(template_url, template_users), sort_keys=True).encode()
        ).hexdigest(),
        "prices_sha256": text_sha256(Path(prices_path)),
        **prompt_params(versions),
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
    cap = min(config.max_usd, COMPARISON_CAP_USD)
    repeat_estimate = estimate / config.repeats
    hold = in_flight if in_flight is not None else InFlight()
    with _environment_restored(touched, hold), recording_enrichment(hold), recording_helper_calls(hold):
        apply_config(config)
        os.environ["MLFLOW_GENAI_EVAL_MAX_WORKERS"] = str(config.workers)
        # Read once the configuration is applied: what the cases will actually run with.
        params.update(ambient_params())
        for repeat in range(1, config.repeats + 1):
            if repeat > 1:
                # An overrun stops between repeats: what was spent, plus the rest's estimate.
                remaining = estimate * (config.repeats - repeat + 1) / config.repeats
                check_budget(remaining, config, ledger, today, spent_in_run=spent_in_run)
            run_key = f"{today:%Y%m%d}_{uuid4().hex[:8]}_{repeat}"
            database = f"{RUN_PREFIX}{run_key}"
            control = _RunControl(min(cap - spent_in_run, MONTH_CAP_USD - ledger.month_total(today)))
            hold.control = control
            pending: str | None = None
            charged = False
            # Set once MLflow has started the repeat's run: a kept database is announced with it.
            started_run = ""
            run_url = create_run_database(admin_url, template, run_key)
            try:
                # Before the guard's connection and before any case: the cases run on the models' schema.
                alembic_head = migrate_run_database(run_url)
                assert_eval_database(run_url, connect=True)
                # Before any case can spend: a process killed mid-repeat leaves this estimate behind.
                pending = ledger.add_pending(repeat_estimate, database, today)
                predict_fn, records = _predict_fn(
                    by_id,
                    template_users,
                    shift_days,
                    today,
                    control,
                    config,
                    prices,
                    repeat,
                    comparison,
                    evidence_context,
                    catalog,
                )
                with (
                    run_database(run_url, config.workers, hold) as manager,
                    mlflow.start_run(run_name=f"{config.name}-{repeat}") as run,
                ):
                    started_run = run.info.run_id
                    kept = {KEPT_DATABASE_PARAM: database} if keep_database else {}
                    mlflow.log_params({**params, "alembic_head": alembic_head, **kept})
                    mlflow.set_tags(
                        {
                            **review.run_tags(config, comparison, role, params["case_set_hash"], revision),
                            "mlflow.note.content": review.run_description(config, repeat),
                        }
                    )
                    try:
                        _attach_prompts(versions)
                    except Exception as error:
                        # Before evaluate: no case has run, so nothing has been spent.
                        logger.error(
                            "could not attach the prompt texts to run %s; stopping", run.info.run_id, exc_info=True
                        )
                        terminal.prompts_not_attached(run.info.run_id, error)
                        raise
                    failed = True
                    try:
                        mlflow.genai.evaluate(data=rows, scorers=list(scorers), predict_fn=predict_fn)
                        failed = False
                    finally:
                        # Nothing below may run while a case is still mid-turn on this database.
                        _wait_for_cases(control, config, records, by_id, prices, ledger, pending, database, today)
                        charged = True
                        rows_usd = _claude_rows_cost(manager, config, prices, repeat_estimate)
                        # Whatever ran was paid for, finished or not.
                        cost = _charge(
                            records,
                            by_id,
                            config,
                            prices,
                            ledger,
                            run.info.run_id,
                            today,
                            failed=failed,
                            pending=pending,
                            estimate=repeat_estimate,
                            repeat=repeat,
                            rows_usd=rows_usd,
                        )
                        _check_usage(manager, records)
                run_ids.append(run.info.run_id)
                if experiment_ids is not None:
                    experiment_ids[run.info.run_id] = run.info.experiment_id
            except BaseException:
                if pending is not None and not charged and control.admitted == 0:
                    # Nothing ran (the tracking server refused the run, say): nothing was spent.
                    _best_effort_discard(ledger, pending)
                raise
            finally:
                if not keep_database and not hold():
                    drop_run_database(admin_url, database)
                elif keep_database:
                    terminal.database_kept(repeat, database, started_run)
                    if kept_databases is not None:
                        kept_databases.append(database)
            spent_in_run += cost.usd
            if cost.untraced_steps:
                # Tracing itself is broken: every later repeat would be charged blind.
                raise UnmeasuredCallsError(
                    f"{_unmeasured_diagnosis(cost)}; they were charged at the estimate and the run stopped after"
                    f" repeat {repeat}"
                )
            if control.over_budget:
                raise OverBudgetError(
                    f"repeat {repeat} measured {money.usd(control.spent_usd)}, past the {money.usd(control.budget_usd)} the run"
                    " had left under its caps; the cases after that were not run and the run stopped"
                )
            if cost.errored_share > ERRORED_STOP_SHARE:
                errored = sum(cost.errored_steps.values())
                kinds = ", ".join(f"{kind} {count}" for kind, count in sorted(cost.errored_steps.items()))
                raise TooManyErroredStepsError(
                    f"{errored} of {cost.message_steps} message steps errored in repeat {repeat} ({kinds}), more"
                    f" than {ERRORED_STOP_SHARE:.0%}; the run stopped after it"
                )
    return run_ids


def _real_reader_profile_loader(admin_url: str) -> Callable[[str, str], str]:
    """The judge pass's own reader of the real readers' profiles, on this run's maintenance URL."""
    from agentic_librarian.evals import judging

    return judging.template_profile_loader(admin_url)


def _evidence_context(
    cases: Sequence[Case],
    rubrics_dir: Path,
    personas_dir: Path,
    admin_url: str,
    template: str,
    real_profile: Callable[[str, str], str] | None,
) -> EvidenceContext:
    """The rubrics, ``real_readers`` and profiles the judge pass would use now, for the review evidence.

    The profiles come from the judge pass's own source (``judging._ProfileSource``: the persona
    files, and the real readers' rows in this run's template), read before any case runs.

    Raises:
        EvalInputError: If a rubric file or the judge settings cannot be read (before anything is spent).
    """
    from agentic_librarian.evals import judging

    rubrics = load_rubrics(rubrics_dir)
    settings = load_judge_settings(Path(rubrics_dir) / JUDGE_SETTINGS_FILE)
    source = judging._ProfileSource(Path(personas_dir), real_profile or _real_reader_profile_loader(admin_url))
    profiles = evidence.run_profiles(cases, rubrics, settings.real_readers, lambda reader: source.get(template, reader))
    return EvidenceContext(rubrics, profiles, settings.real_readers)


def _unmeasured_diagnosis(cost: RunCost) -> str:
    """Which kinds of unmeasured step a repeat had, with case ids only."""
    parts = []
    if cost.untraced_steps:
        parts.append(
            f"{cost.untraced_steps} message steps ran with no model call in the trace (cases:"
            f" {', '.join(cost.untraced_case_ids)}), so tracing is not capturing the calls"
        )
    if cost.failed_early_steps:
        parts.append(
            f"{cost.failed_early_steps} message steps failed before their first model call (cases:"
            f" {', '.join(cost.failed_early_case_ids)})"
        )
    if cost.trace_unreadable_steps:
        parts.append(
            f"{cost.trace_unreadable_steps} message steps whose trace could not be read (cases:"
            f" {', '.join(cost.trace_unreadable_case_ids)})"
        )
    return "; ".join(parts)


def _claude_rows_cost(manager: DatabaseManager, config: EvalConfig, prices: Prices, estimate: float) -> float | None:
    """What a Claude repeat's own usage rows cost (GH #190); None on Gemini.

    The rows hold every count a Claude call is billed for, the Explorer's helper calls and the cache writes that ADK's
    spans leave out included. When they cannot be read or priced, the repeat's estimate stands in their place, so the
    charge never falls to a low figure. Never raises.
    """
    if not claude_route(config):
        return None
    try:
        with manager.get_session() as session:
            cost = claude_rows_cost(read_claude_rows(session), prices)
        if cost.unreported:
            logger.warning("%d Claude usage rows report no cache counts; priced as written", cost.unreported)
            terminal.claude_rows_unreported(cost.unreported)
        return cost.usd
    except Exception as error:  # noqa: BLE001 - the charge goes on, at the estimate
        logger.warning("could not price the Claude usage rows; charging the estimate", exc_info=True)
        terminal.claude_rows_unpriced(estimate, error)
        return estimate


def _charged_usd(traced_usd: float, rows_usd: float | None) -> float:
    """The repeat's charge: its traced cost, or on Claude the higher of that and its usage rows', said when they
    differ by more than ``usage_check.TOLERANCE``."""
    if rows_usd is None:
        return traced_usd
    charged = max(traced_usd, rows_usd)
    if abs(rows_usd - traced_usd) > TOLERANCE * max(traced_usd, rows_usd, 1e-9):
        logger.warning("Claude usage rows $%.4f against traces $%.4f; charging $%.4f", rows_usd, traced_usd, charged)
        terminal.claude_rows_disagree(rows_usd, traced_usd, charged)
    return charged


def _check_usage(manager: DatabaseManager, records: list[CaseRecord]) -> None:
    """Compare the run database's ``usage`` table with the traces (``usage_check``) and log both.

    Never raises: a failed check is logged, and the run goes on. Warns through the terminal
    logger, with counts and a percentage only, when any model's usage-table tokens exceed
    its recorded tokens by more than ``usage_check.TOLERANCE``: a paid call the record missed; and when
    the record exceeds the table by as much: a call counted twice, or one whose row was not written.
    """
    import mlflow

    try:
        with manager.get_session() as session:
            rows, searches = read_usage(session)
        comparison = compare_usage(rows, records, searches)
        mlflow.log_metrics(comparison.metrics)
    except Exception:  # noqa: BLE001 - a cross-check, not the charge: it must not stop the run
        logger.warning("could not compare the usage table with the traces", exc_info=True)
        return
    if comparison.over_traced:
        largest = max(comparison.over_traced.values())
        logger.warning("usage table above the traced tokens: %s", comparison.over_traced)
        terminal.usage_over_traced(len(comparison.over_traced), largest * 100 if largest != float("inf") else -1.0)
    if comparison.under_traced:
        logger.warning("usage table below the recorded tokens: %s", comparison.under_traced)
        most = max(comparison.under_traced.values())
        terminal.usage_under_traced(len(comparison.under_traced), most * 100 if most != float("inf") else -1.0)


def _best_effort_discard(ledger: SpendLedger, entry_id: str) -> None:
    """Remove a pending entry for a repeat in which no case started, never raising."""
    try:
        ledger.discard(entry_id)
    except Exception:  # noqa: BLE001 - the entry stays at its estimate, which counts as spent
        logger.error("could not remove pending ledger entry %s", entry_id, exc_info=True)


def _best_effort_settle(ledger: SpendLedger, entry_id: str, usd: float, run: str, *, pending: bool = False) -> None:
    """Settle a pending ledger entry without letting a ledger fault replace the error being raised."""
    try:
        ledger.settle(entry_id, usd, run, pending=pending)
    except Exception:  # noqa: BLE001 - the entry stays at its estimate, which counts as spent
        logger.error("could not update ledger entry %s to %s for %s", entry_id, money.usd(usd), run, exc_info=True)


def _wait_for_cases(
    control: _RunControl,
    config: EvalConfig,
    records: list[CaseRecord],
    cases: Mapping[str, Case],
    prices: Prices,
    ledger: SpendLedger,
    pending: str,
    database: str,
    today: date,
) -> None:
    """Stop the repeat's cases and wait for those under way, before anything is taken away.

    Says first, on the terminal, how many cases it waits for and for how long. Bounded by one
    turn's timeout plus ``STOP_MARGIN_SECONDS``. An interrupt during the wait ends it; the
    cases in flight at that moment decide what follows, so one arriving after every case
    finished changes nothing.

    Raises:
        CasesStillRunningError: When cases are still in flight after the wait, once the
            terminal has been told what is left in place. The repeat's pending ledger entry
            is left pending, at the higher of its estimate and what the finished cases
            measured plus the running cases' estimates, when the ledger can be written.
            Whatever exception leaves instead, ``InFlight`` keeps everything in place.
    """
    # First, before anything an interrupt could cut short: MLflow cancels only the futures no
    # worker has picked up, and a worker that has one but is not yet admitted must be refused.
    control.stopped.set()
    waited = _stop_wait_seconds(config)
    under_way = control.in_flight
    if under_way:
        terminal.stopping(under_way, int(waited))
    try:
        control.stop_and_wait(waited)
    except BaseException:  # noqa: BLE001 - a further Ctrl-C ends the wait; the count below decides
        logger.warning("the wait for the stopped cases was interrupted", exc_info=True)
    still = control.in_flight
    if not still:
        return
    # Told before any bookkeeping that could itself fail.
    logger.error("%d cases still running; leaving %s in place", still, database)
    terminal.cases_still_running(still, database)
    try:
        finished = {record.case_id for record in records}
        measured = sum(_record_usd(record, cases, config, prices) for record in list(records))
        running = sum(
            step_estimate_usd(step, config, prices)
            for case_id, case in cases.items()
            if case_id not in finished
            for step in case.steps
        )
        entry = next((e for e in ledger.pending(today) if e.get("id") == pending), None)
        held = float(entry["usd"]) if entry is not None else 0.0
        ledger.settle(pending, max(held, measured + running), database, pending=True)
    except BaseException:  # noqa: BLE001 - the entry stays pending at its estimate either way
        logger.error("could not update the pending ledger entry for %s", database, exc_info=True)
    raise CasesStillRunningError(
        f"{still} case(s) still running after the stop; the run database {database} was left in place"
    )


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
    pending: str,
    estimate: float,
    repeat: int = 0,
    rows_usd: float | None = None,
) -> RunCost | None:
    """Settle a repeat's pending ledger entry at its cost, then log the cost to its MLflow run.

    The ledger comes first: it is what the budget reads, so paid spend must reach it even
    when MLflow cannot be written. When the cost cannot be worked out, the repeat's
    ``estimate`` is recorded in its place. Every failure after the cost is known logs the
    amount at ERROR, so it can be added by hand; a ledger write that fails leaves the
    pending entry at the estimate. When the evaluation itself ``failed`` these failures are
    swallowed (its own error is the one raised); otherwise they are raised.

    Returns:
        The cost, or None when it could not be worked out (only when ``failed``).
    """
    import mlflow

    try:
        cost = run_cost(records, cases, config, prices)
    except Exception as error:
        logger.error(
            "could not work out the spend of run %s; its estimate %s is recorded instead",
            run_id,
            money.usd(estimate),
            exc_info=True,
        )
        terminal.spend_unknown(run_id, error)
        _best_effort_settle(ledger, pending, estimate, run_id)
        if failed:
            return None
        raise
    cost = replace(cost, usd=_charged_usd(cost.usd, rows_usd))
    if cost.unmeasured_steps:
        logger.warning("%s; charged at the estimate", _unmeasured_diagnosis(cost))
        if cost.untraced_steps or cost.failed_early_steps:
            terminal.unmeasured_steps(
                cost.untraced_steps, cost.untraced_case_ids, cost.failed_early_steps, cost.failed_early_case_ids
            )
        if cost.trace_unreadable_steps:
            terminal.trace_unreadable(cost.trace_unreadable_steps, cost.trace_unreadable_case_ids)
    try:
        ledger.settle(pending, cost.usd, run_id)
        terminal.repeat_charged(repeat, run_id, cost.usd)
    except Exception as error:
        terminal.ledger_write_failed(run_id, cost.usd, error)
        logger.error(
            "could not record %s of spend for run %s in the ledger (the ledger write failed); add it by hand",
            money.usd(cost.usd),
            run_id,
            exc_info=True,
        )
        if failed:
            return cost
        raise
    try:
        mlflow.log_metrics(
            {
                "measured_usd": cost.usd,
                "steps_calls_not_traced": cost.untraced_steps,
                "steps_failed_before_model_call": cost.failed_early_steps,
                "steps_trace_unreadable": cost.trace_unreadable_steps,
                "message_steps": cost.message_steps,
                **{f"steps_errored_{kind}": cost.errored_steps.get(kind, 0) for kind in MESSAGE_ERROR_KINDS},
            }
        )
    except Exception as error:
        terminal.metrics_not_logged(run_id, cost.usd, error)
        logger.error(
            "%s of spend for run %s is in the ledger, but logging it to MLflow failed",
            money.usd(cost.usd),
            run_id,
            exc_info=True,
        )
        if not failed:
            raise
    return cost
