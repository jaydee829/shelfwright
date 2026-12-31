"""``librarian-eval``: the one command an operator runs the eval suite with.

Commands, in the order a first-time setup uses them: ``db snapshot`` (read prod's catalog),
``db restore`` (build the ``eval_base_<date>`` template from it), ``readers copy`` (the two
consenting real readers), ``readers seed`` (the synthetic personas), ``readers holdout``
(the hold-out variants, local only), ``readers preflight`` (a free look at one made-up reader
before a paid run, ``evals/preflight.py``), ``cases check``, ``run``, ``report``, ``judge`` (the
judge pass over stored runs, ``evals/judging.py``), ``compare`` (two sets of runs side by
side, ``evals/compare.py``) and ``pairs`` (the owner compares what the two sides suggested, on a
page on this machine, ``evals/pairs.py``). ``db series`` is a free look at a template's series links before a
run about the order of series (``evals/series_data.py``). ``db clone``
and ``db drop`` make and remove scratch copies. The ``db`` and ``readers`` commands, the
settings, the engines and ``describe_error`` live in ``cli_db.py``.

Settings come from the environment, never from arguments, so no secret reaches shell
history or a process list: ``EVAL_PROD_URL`` (only ``db snapshot`` and ``readers copy``),
``EVAL_READER_A_EMAIL`` / ``EVAL_READER_B_EMAIL``, ``EVAL_ADMIN_URL`` (else the app's
``POSTGRES_*`` settings on the ``postgres`` database) and ``MLFLOW_TRACKING_URI``. Nothing
printed carries a URL, a password, an address or a real reader's data; a failure prints the
exception's type, and its message only when that is written to carry no data (the suite's
own error classes, ``EvalInputError`` included; see ``describe_error``).

Import order matters (see ``suite.py``): this module imports neither ``google.adk``, the
``agentic_librarian.agents`` package nor MLflow at import time.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import math
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO
from urllib.parse import urlparse

from agentic_librarian.evals import money, review
from agentic_librarian.evals.cases import Case, case_set_hash, default_cases, load_cases, read_case_file
from agentic_librarian.evals.cli_db import (
    RefusedError,
    admin_url,
    cmd_db_clone,
    cmd_db_drop,
    cmd_db_restore,
    cmd_db_series,
    cmd_db_snapshot,
    cmd_readers_copy,
    cmd_readers_holdout,
    cmd_readers_preflight,
    cmd_readers_seed,
    describe_error,
    require_env,
    resolve_template,
)
from agentic_librarian.evals.config import (
    COMPARISON_CAP_USD,
    MONTH_CAP_USD,
    SpendLedger,
    estimate_usd,
    load_config,
    load_prices,
    refuse_stray_switches,
    require_claude_key,
    require_scout_access,
    text_sha256,
)
from agentic_librarian.evals.constants import DEFAULT_CASES, DEFAULT_PERSONAS, DEFAULT_PRICES, EVALS_DIR, REAL_READERS
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.personas import load_personas
from agentic_librarian.evals.snapshot import DEFAULT_SNAPSHOT_ROOT
from agentic_librarian.evals.terminal import TERMINAL_LOGGER

if TYPE_CHECKING:
    from agentic_librarian.evals.verdicts import JudgeContext

TRACKING_URI_ENV = "MLFLOW_TRACKING_URI"
DEFAULT_EXPERIMENT = "librarian-eval"
# The spike's recommendation turn, the heaviest turn it saw, made 12 model calls (config.py's
# RECOMMEND_TURN_TOKENS come from the same turn). A planning figure, not the bound: what bounds
# a turn is the configuration's ADK_MAX_LLM_CALLS (per ADK invocation, so per sub-agent call
# too) and turn_timeout_seconds.
MODEL_CALLS_PER_STEP = 12
LOG_DIR = Path.home() / ".shelfwright-eval" / "logs"
INTERRUPTED_EXIT = 130  # the shell convention: 128 + SIGINT

PERSONAS_DIR = DEFAULT_PERSONAS
CASES_DIR = DEFAULT_CASES
PRICES_FILE = DEFAULT_PRICES
RUBRICS_DIR = EVALS_DIR / "rubrics"
PAIRS_DIR = Path.home() / ".shelfwright-eval" / "pairs"
JUDGE_PROGRESS_EVERY = 10


# --- cases, run, report -----------------------------------------------------------------------


def _load_cases(personas_dir: Path, cases_dir: Path) -> list[Case]:
    return load_cases(cases_dir, [*load_personas(personas_dir), *REAL_READERS])


def _message_steps(cases: Sequence[Case]) -> int:
    return sum(1 for case in cases for step in case.steps if step.say is not None)


def cmd_cases_check(args: argparse.Namespace) -> int:
    """Validate the personas and cases and count the cases by tag and by reader."""
    cases = _load_cases(args.personas_dir, args.cases_dir)
    print(f"{len(cases)} cases, {_message_steps(cases)} message steps. Case-set hash: {case_set_hash(cases)}")
    default = default_cases(cases)
    print(
        f"A run without --cases: {len(default)} cases, {_message_steps(default)} message steps. Case-set hash:"
        f" {case_set_hash(default)}"
    )
    for heading, counts in (
        ("By tag", Counter(tag for case in cases for tag in case.tags)),
        ("By reader", Counter(case.reader for case in cases)),
    ):
        print(f"{heading}:")
        for name, count in sorted(counts.items()):
            print(f"  {name}: {count}")
    return 0


def select_cases(cases: list[Case], selector: str | None, personas_dir: Path) -> list[Case]:
    """The cases ``--cases`` names: every case but those of ``cases.APART_TAGS`` (named only by their tag), those carrying a tag, those carrying any of several tags written with
    commas between them ("new_release,precise,scouts"), each once and in the order of the files, or those in one file.

    Raises:
        RefusedError: If nothing matches, or one of several tags matches no case (a typo would leave its cases out).
    """
    if selector is None:
        selected = default_cases(cases)
    elif Path(selector).is_file():
        path = Path(selector)
        # Read through the loader's own check, so a malformed file is the same CaseFileError.
        ids = {str(raw.get("id")) for raw in read_case_file(path)}
        selected = [case for case in _load_cases(personas_dir, path.parent) if case.id in ids]
    else:
        tags = [tag.strip() for tag in selector.split(",")]
        unmatched = [tag for tag in tags if not any(tag in case.tags for case in cases)]
        if len(tags) > 1 and unmatched:
            raise RefusedError(f"no case carries the tag {', '.join(map(repr, unmatched))} of --cases {selector!r}")
        selected = [case for case in cases if set(tags) & set(case.tags)]
    if not selected:
        raise RefusedError(f"no case matches --cases {selector!r} (a tag, or a case file)")
    return selected


def cmd_run(args: argparse.Namespace) -> int:
    """Print the plan and its cost, then run the cases with every code scorer.

    Refuses first, before any estimate or charge, a chat switch set in the environment that the
    configuration does not set (``config.refuse_stray_switches``), and a run of the finding scouts without
    Hardcover's key or Open Library's contact (``config.require_scout_access``).

    The model-call count is a planning figure: every message step at ``MODEL_CALLS_PER_STEP``
    (12) calls, the heaviest turn seen in the spike. It is not the limit: a turn is bounded by
    the configuration's ``ADK_MAX_LLM_CALLS`` setting (counted per ADK invocation, so each
    sub-agent call has its own) and by ``turn_timeout_seconds``.
    While the suite runs, everything it prints or logs goes to a file under ``LOG_DIR``, and
    only ``evals.terminal``'s lines reach the terminal (see ``run_logging``).
    """
    if args.comparison is not None:
        review.check_comparison(args.comparison)
    config = load_config(args.config)
    refuse_stray_switches(config)
    require_scout_access(config)
    require_claude_key(config)
    role = args.role or ("base" if config.name == "baseline" else "candidate")
    repeats = 1 if args.smoke else args.repeats
    if repeats is not None:
        config = config.model_copy(update={"repeats": repeats})
    cases = select_cases(
        _load_cases(args.personas_dir, args.cases_dir), "smoke" if args.smoke else args.cases, args.personas_dir
    )
    tracking_uri = require_env(os.environ, TRACKING_URI_ENV)
    admin = admin_url()
    template = resolve_template(admin, args.template)

    ledger = SpendLedger()
    today = date.today()
    estimate = estimate_usd(cases, config, load_prices(args.prices))
    spent = ledger.month_total(today)
    cap = min(config.max_usd, COMPARISON_CAP_USD)
    steps = _message_steps(cases)
    print(f"Plan: {len(cases)} cases, {steps} message steps per repeat, {config.repeats} repeats.")
    print(
        f"Estimate: {money.usd(estimate)} (this run's cap {money.usd(cap)}; {money.usd(cap - estimate)} left under it)."
    )
    print(
        f"Spent this month: {money.usd(spent)} of {money.usd(MONTH_CAP_USD)}; {money.usd(MONTH_CAP_USD - spent - estimate)} left"
        " after this estimate."
    )
    pending = ledger.pending(today)
    if pending:
        print(
            f"Of that, {money.usd(sum(float(e['usd']) for e in pending))} is {len(pending)} pending entr"
            f"{'y' if len(pending) == 1 else 'ies'} from today at the estimate: a run under way, or one that"
            " was killed before it was charged."
        )
    print(
        f"Model calls: about {steps * config.repeats * MODEL_CALLS_PER_STEP} model calls at {MODEL_CALLS_PER_STEP}"
        " per message step, the heaviest turn seen in the spike; a planning figure, not a limit."
    )
    if urlparse(tracking_uri).scheme not in ("http", "https"):
        print(
            "MLFLOW_TRACKING_URI is not an MLflow server: run artifacts (the prompt files) go to the experiment's"
            f" artifact location, for a new experiment {Path.cwd() / 'mlruns'}"
        )
    sys.stdout.flush()

    from agentic_librarian.evals import suite
    from agentic_librarian.evals.scorers import mlflow_scorers

    in_flight = suite.InFlight()
    experiments: dict[str, str] = {}
    kept: list[str] = []
    with run_logging(args.experiment, held=in_flight) as log:
        print(f"Log file: {log.path}", file=log.terminal, flush=True)
        run_ids = suite.run_suite(
            config,
            cases,
            admin_url=admin,
            template=template,
            tracking_uri=tracking_uri,
            experiment=args.experiment,
            keep_database=args.keep_database,
            scorers=mlflow_scorers(),
            prices_path=args.prices,
            ledger=ledger,
            personas_dir=args.personas_dir,
            in_flight=in_flight,
            comparison=args.comparison,
            role=role,
            experiment_ids=experiments,
            kept_databases=kept,
        )
    print(f"MLflow runs: {' '.join(run_ids)}")
    if kept:
        # Names only: the row-by-row usage check reads them (GH #190).
        print(f"Kept run databases: {' '.join(kept)}")
        print(f"Check their usage rows: librarian-eval usage-rows {' '.join(run_ids)}")
    for run_id in run_ids:
        link = review.run_link(tracking_uri, experiments[run_id], run_id) if run_id in experiments else None
        if link is not None:
            print(f"Run link: {link}")
    print(f"Next: librarian-eval report {' '.join(run_ids)}")
    return 0


class _TerminalOnly(logging.Filter):
    """Admits records from ``evals.terminal``'s logger, which writes only safe-by-construction lines."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.name == TERMINAL_LOGGER


@dataclass(frozen=True)
class RunLog:
    """Where a run's output goes.

    Attributes:
        path: The run's log file.
        terminal: The real standard output, for the command's own messages during the run.
    """

    path: Path
    terminal: TextIO


def _private_log_file(experiment: str) -> Path:
    """A new log file under ``LOG_DIR``: directory 0o700, file 0o600 where the platform honours modes."""
    LOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(LOG_DIR, 0o700)  # mkdir leaves an existing directory's mode alone
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", experiment)
    path = LOG_DIR / f"{safe_name}-{datetime.now():%Y%m%d-%H%M%S}.log"
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))
    return path


@contextmanager
def run_logging(experiment: str, held: Callable[[], bool] = lambda: False) -> Iterator[RunLog]:
    """Send everything a run prints or logs to a private log file; the terminal is default-deny.

    For the duration: ``sys.stdout`` and ``sys.stderr`` are the log file, so whatever the app
    or a library prints (``core.search_log``'s JSON lines, which can carry a book title;
    MLflow's progress bars and its logger, whose handler writes to whatever ``sys.stderr`` is
    at the time; tracebacks) lands there, from any thread. The root logger writes every record
    to the file and, through a handler on the real stderr, shows only ``evals.terminal``'s
    records. A handler built earlier that holds the real stdout or stderr is pointed at the
    file. The ``agentic_librarian`` logger is cleared and propagates. Everything is restored
    afterwards, error or not; an exception leaves the block after the streams are back, so
    ``main`` prints it on the real terminal.

    Except when ``held()`` says a case is still in flight at the moment of leaving, whatever
    the exception: then nothing is restored, so the case's output keeps reaching the file;
    only the terminal logger's lines (which say so) reach the terminal.

    Covered: Python-level writes to ``sys.stdout`` / ``sys.stderr`` and logging. Not covered:
    a native library writing to the process's file descriptors 1 and 2 directly (none is known
    in the eval path). Cases run in parallel threads, so their lines can interleave in the file.

    Args:
        experiment: The MLflow experiment, used in the file's name.

    Yields:
        The log file and the real standard output.
    """
    path = _private_log_file(experiment)
    real_out, real_err = sys.stdout, sys.stderr
    terminal_streams = {id(stream) for stream in (real_out, real_err, sys.__stdout__, sys.__stderr__) if stream}
    root, app = logging.getLogger(), logging.getLogger("agentic_librarian")
    saved = (root.handlers[:], root.level, app.handlers[:], app.level, app.propagate)
    log_stream = path.open("a", encoding="utf-8", buffering=1)
    to_file = logging.StreamHandler(log_stream)
    to_file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    to_terminal = logging.StreamHandler(real_err)
    to_terminal.addFilter(_TerminalOnly())
    to_terminal.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    pointed: list[tuple[logging.StreamHandler, Any]] = []
    try:
        for logger in [logging.getLogger(name) for name in list(logging.root.manager.loggerDict)]:
            for handler in logger.handlers if isinstance(logger, logging.Logger) else []:
                if isinstance(handler, logging.StreamHandler) and id(handler.stream) in terminal_streams:
                    pointed.append((handler, handler.setStream(log_stream)))
        root.handlers = [to_file, to_terminal]
        root.setLevel(logging.INFO)
        app.handlers, app.propagate = [], True
        app.setLevel(logging.NOTSET)
        sys.stdout = sys.stderr = log_stream
        yield RunLog(path=path, terminal=real_out)
    finally:
        # Cases still mid-turn keep writing: their lines must keep landing in the log file.
        if not held():
            sys.stdout, sys.stderr = real_out, real_err
            for handler, stream in pointed:
                handler.setStream(stream)
            root.handlers, app.handlers = saved[0], saved[2]
            root.setLevel(saved[1])
            app.setLevel(saved[3])
            app.propagate = saved[4]
            log_stream.close()


def cmd_usage_rows(args: argparse.Namespace) -> int:
    """Hold each traced model call of the runs against the usage rows of each run's kept database (GH #190).

    Reads only: the tracking store, and each run's own kept database (its ``kept_database`` parameter, which must
    name an ``eval_run_...`` database) in sessions that are read-only at the server. Prints one table per run and
    exits 1 when any run shows a difference. Calls no model.
    """
    tracking_uri = require_env(os.environ, TRACKING_URI_ENV)
    import mlflow
    from mlflow.exceptions import MlflowException

    from agentic_librarian.evals import report, usage_rows

    mlflow.set_tracking_uri(tracking_uri)
    admin = admin_url()
    differences = 0
    for run_id in args.run_ids:
        try:
            repeat = report.read_repeat(run_id, None)
        except MlflowException:
            raise RefusedError(
                f"MLflow could not read run {run_id!r}: check the run id and MLFLOW_TRACKING_URI"
            ) from None
        database = usage_rows.kept_database(repeat.params)
        calls, assumed = usage_rows.traced_calls(result.record for result in repeat.cases)
        with usage_rows.kept_session(admin, database) as session:
            rows = usage_rows.read_rows(session)
        check = usage_rows.compare(calls, rows)
        differences += check.differences
        print(*usage_rows.markdown(run_id, database, check, assumed=assumed), sep="\n")
        print()
    return 1 if differences else 0


def cmd_report(args: argparse.Namespace) -> int:
    """Print the markdown summary of one or more runs, refusing a run MLflow cannot read or that holds no case.

    Exits 1, after printing the summary, when any run had more than ``report.ERROR_FAIL_SHARE``
    of its message steps errored. ``--prices`` should be the file the runs were run with; a
    different file is warned about (each run records ``prices_sha256``).
    """
    tracking_uri = require_env(os.environ, TRACKING_URI_ENV)
    import mlflow
    from mlflow.exceptions import MlflowException

    from agentic_librarian.evals import report

    mlflow.set_tracking_uri(tracking_uri)
    judge = _judge_context(args.rubrics_dir)
    repeats = []
    for run_id in args.run_ids:
        try:
            repeats.append(report.read_repeat(run_id, judge))
        except MlflowException:
            raise RefusedError(
                f"MLflow could not read run {run_id!r}: check the run id and MLFLOW_TRACKING_URI"
            ) from None
    try:
        wide = report.experiment_agreement(repeats, judge)
    except MlflowException:
        raise RefusedError("MLflow could not read the experiment's traces: check MLFLOW_TRACKING_URI") from None
    summary = report.summarise_repeats(
        repeats,
        load_prices(args.prices),
        prices_sha256=text_sha256(Path(args.prices)),
        experiment_agreement=wide[0] if wide else None,
        skipped_traces=wide[1] if wide else 0,
    )
    for warning in summary.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    print(report.to_markdown(summary))
    print(f"Next: librarian-eval judge {' '.join(args.run_ids)}")
    if summary.too_many_errors:
        print(f"error: a run had more than {report.ERROR_FAIL_SHARE:.0%} of its message steps errored", file=sys.stderr)
        return 1
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    """Print the comparison of a base and a candidate set of runs as markdown.

    The runs are given as ``--base ... --candidate ...`` or found by ``--comparison`` (the
    ``eval.comparison`` tag, sides by ``eval.role``; ``--candidate-config`` picks the candidate
    configuration by ``eval.config`` when several ran under the name). Refuses sides that are not like for like
    (``compare.SideMismatch``, naming each parameter). Exits 1, after printing, when either side
    had a repeat with more than ``report.ERROR_FAIL_SHARE`` of its message steps errored.
    """
    tracking_uri = require_env(os.environ, TRACKING_URI_ENV)
    import mlflow
    from mlflow.exceptions import MlflowException

    from agentic_librarian.evals import compare, report

    mlflow.set_tracking_uri(tracking_uri)
    if args.comparison is not None:
        try:
            base, candidate = compare.find_comparison_runs(
                review.check_comparison(args.comparison), candidate_config=args.candidate_config
            )
        except MlflowException as error:
            raise _mlflow_refused(error) from None
    else:
        base, candidate = args.base, args.candidate
    comparison = compare.compare_sides(base, candidate, judge=_judge_context(args.rubrics_dir), prices_path=args.prices)
    for warning in comparison.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    print(compare.comparison_markdown(comparison, tracking_uri))
    if comparison.too_many_errors:
        sides = " and ".join(comparison.unreliable_sides)
        print(
            f"error: the {sides} side had a run with more than {report.ERROR_FAIL_SHARE:.0%} of its message steps"
            " errored",
            file=sys.stderr,
        )
        return 1
    return 0


def cmd_pairs(args: argparse.Namespace) -> int:
    """Show the owner two sets of suggestions for one request at a time, or print what he chose.

    Without ``--result``: read the two sides of a comparison, choose the pairs (``pairs.choose_pairs``), write the
    key beside the answers' file, and serve the page on this machine until Ctrl-C. Nothing printed says which set is
    which. The same command opens the same pairs again, with the answers given so far. With ``--result``:
    read the answers with the key and print the counts, and the choice for each made-up reader's case. No model is
    called, and real readers' cases are never chosen.
    """
    from agentic_librarian.evals import pairs

    name = review.check_comparison(args.name or args.comparison)
    answers_path, key_path = pairs.paths(name, args.pairs_dir)
    if args.result:
        print("\n".join(pairs.result_lines(pairs.result(answers_path, key_path))))
        return 0
    tracking_uri = require_env(os.environ, TRACKING_URI_ENV)
    import mlflow
    from mlflow.exceptions import MlflowException

    from agentic_librarian.evals import compare

    mlflow.set_tracking_uri(tracking_uri)
    try:
        run_ids = compare.find_comparison_runs(
            review.check_comparison(args.comparison), candidate_config=args.candidate_config
        )
    except MlflowException as error:
        raise _mlflow_refused(error) from None
    base, candidate = ([compare._read(run_id, None) for run_id in side] for side in run_ids)
    compare.check_like_for_like(base, candidate)
    from agentic_librarian.evals.suite import _files_sha256

    recorded = base[0].params.get("personas_sha256") if base else None
    if recorded != _files_sha256(list(Path(args.personas_dir).glob("*.toml"))) and not args.allow_changed_personas:
        # The portraits come from today's files; the books were chosen for the files of the run.
        raise EvalInputError(
            "the persona files changed since these runs, so a portrait would not be the reader the books were chosen"
            " for. Check out the commit the runs name, or pass --allow-changed-personas if the change does not matter"
        )
    chosen = pairs.choose_pairs(base, candidate, load_personas(args.personas_dir), n=args.n, seed=args.seed)
    without = {"base": pairs.answers_without_books(base), "candidate": pairs.answers_without_books(candidate)}
    about = {
        "comparison": args.comparison,
        "base": run_ids[0],
        "candidate": run_ids[1],
        "seed": args.seed,
        "answers_without_books": without,
    }
    key = pairs.write_key(key_path, chosen, about)
    server, address = pairs.serve(chosen, pairs.Answers(answers_path, len(chosen), key), port=args.port)
    none, of = (sum(counts) for counts in zip(*without.values(), strict=True))
    # Which side they were on is for afterwards: he should not know that one fails more often while he chooses.
    print(f"{none} of {of} answers had no book and are in no pair; --result says how many on each side.")
    print(f"{len(chosen)} pairs. Open this page on this computer:\n\n  {address}\n")
    print(
        f"Each answer is saved at once in {answers_path}. Press Ctrl-C here when done; the same command goes on later."
    )
    print(f"Next: librarian-eval pairs --comparison {args.comparison} --result")
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("closed")
    finally:
        server.server_close()
    return 0


def _judge_context(rubrics_dir: Path) -> JudgeContext | None:
    """The current rubrics and judge model, or None (said on stderr, no detail of any case) when unreadable."""
    from agentic_librarian.evals.rubrics import JUDGE_SETTINGS_FILE, load_judge_settings, load_rubrics
    from agentic_librarian.evals.verdicts import JudgeContext

    try:
        rubrics = load_rubrics(rubrics_dir)
        if not rubrics:
            raise EvalInputError(f"no rubric files found in {rubrics_dir}")
        return JudgeContext(rubrics, load_judge_settings(rubrics_dir / JUDGE_SETTINGS_FILE).model)
    except (EvalInputError, OSError) as error:
        print(
            f"Warning: the rubric files could not be loaded ({describe_error(error)}); judge verdicts are not read",
            file=sys.stderr,
        )
        return None


def _labelling_inputs(args: argparse.Namespace) -> tuple[Any, str]:
    """The rubrics and judge model for ``label`` and ``agreement``; refuses when they cannot be loaded."""
    from agentic_librarian.evals.rubrics import JUDGE_SETTINGS_FILE, load_judge_settings, load_rubrics

    rubrics = load_rubrics(args.rubrics_dir)
    if not rubrics:
        raise RefusedError(f"no rubric files found in {args.rubrics_dir}")
    return rubrics, load_judge_settings(args.rubrics_dir / JUDGE_SETTINGS_FILE).model


def _mlflow_refused(error: Exception) -> RefusedError:
    """A curated refusal for an MLflow error: its type and code, never its message (it can echo trace data)."""
    return RefusedError(f"MLflow refused the request ({type(error).__name__}, {getattr(error, 'error_code', '')})")


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


# Where the owner finds a trace's review view: MLflow 3.18.1's review pane shows the trace's
# previews and never its tags, and the trace view that shows the tags also shows the judge's
# feedback (labels.py's module docstring has the evidence). Walked in a browser on 2026-12-30
# (GH #418): the tags sit behind a small "N tags" label in that view, in a pop-up card that does
# not scroll, with long keys shortened, Markdown shown raw and no copying on click.
REVIEW_VIEW_WHERE = (
    "In the queues whose names end in -tag (other than a question asked book by book, which has reading pages), the"
    " custom view does not hold what the judge was shown (the trace ran before the evidence was saved, or its saved"
    " evidence differs from the judge's input rebuilt now). It is in the trace tag eval.review.<rubric>. MLflow's"
    " review pane does not show trace tags; they are only behind 'View full trace', under the small 'N tags' label at"
    " the top of the trace view, in a pop-up card that shows Markdown raw and does not scroll, so a long view cannot"
    " be read whole there. That trace view also shows the judge's verdicts and reasons, so this route is not blind."
)
PAGES_WHERE = (
    "    To label it: open the index page below in a browser, read a case's page (the question, the case, every step"
    " and each book's block, the marked book highlighted with its description under it), then answer in MLflow's"
    " review pane through the page's 'Answer in MLflow' link. Before answering, do not open 'View full trace', 'Assess'"
    " or the Traces list: they show the judge's verdict. Label on a desktop browser: MLflow's review pane does not fit"
    " a phone."
)
CUSTOM_VIEW_WHERE = (
    "In the queues whose names do not end in -tag, switch the display above the trace from the default view to"
    " the custom view '{name}': it shows the questions asked, the reader's profile and the conversation with"
    " every book's stored genres, tropes and style tags and the case notes, exactly as the judge is given them,"
    " and no verdict. Answer from it; do not click 'View full trace' before answering (that view shows the"
    " judge's verdicts)."
)


def _print_review_views(views: Any) -> None:
    from agentic_librarian.evals.evidence import CUSTOM_VIEW_NAME

    if views.in_evidence:
        total = sum(views.in_evidence.values())
        print(
            f"Evidence in the review pane (custom view '{CUSTOM_VIEW_NAME}') for {_plural(total, 'trace-question pair')}:"
        )
        for name, count in views.in_evidence.items():
            print(f"  judge.{name}: {count}")
    if views.evidence_differs:
        print(
            f"{_plural(views.evidence_differs, 'trace-question pair')}: the evidence saved when the case ran differs"
            " from the judge's input rebuilt now (a rubric file, the judge settings or a real reader's template"
            " changed since the run, or the persona files with --allow-changed-personas), and which of the two the"
            " judge had cannot be told from here. The rebuilt evidence is written as the eval.review tag, and these"
            " pairs go to the -tag queues, never to a queue the custom view serves."
        )
    if views.traces or not views.in_evidence:
        print(f"Review views written on {_plural(views.traces, 'trace')} (trace tags eval.review.<rubric>):")
        for name, count in views.written.items():
            print(f"  judge.{name}: {count}")
    if views.cut:
        print(
            f"{_plural(views.cut, 'view')} longer than MLflow serves of a trace tag"
            f" ({review.conversation_tag_limit()} characters) end in a note saying where the rest was cut."
        )


def _print_where(views: Any) -> None:
    from agentic_librarian.evals.evidence import CUSTOM_VIEW_NAME

    if views.in_evidence:
        print(CUSTOM_VIEW_WHERE.format(name=CUSTOM_VIEW_NAME))
    asked_by_book = {name for _, name in getattr(views, "book_views", {})}
    if any(name not in asked_by_book for name in views.tag_traces):
        print(REVIEW_VIEW_WHERE)


def _install_view(experiment_id: str) -> None:
    import mlflow

    from agentic_librarian.evals.evidence import CUSTOM_VIEW_NAME, VIEW_CHECKED_WITH_MLFLOW, install_custom_view

    outcome = install_custom_view(experiment_id)
    print(f"Custom view '{CUSTOM_VIEW_NAME}' on experiment {experiment_id}: {outcome}.")
    if mlflow.__version__ != VIEW_CHECKED_WITH_MLFLOW:
        # The view's format is undocumented: a newer UI can draw it empty, which would send the
        # owner to the tag route (not blind) with no tag written.
        print(
            f"Warning: the custom view '{CUSTOM_VIEW_NAME}' was checked with MLflow {VIEW_CHECKED_WITH_MLFLOW}, and"
            f" this is MLflow {mlflow.__version__}. Before labelling, open one queue item in the custom view and"
            " check that its cards show the questions, the profile and the conversation; if they are empty, stop."
        )


def _paged(call: Any, *args: Any, **kwargs: Any) -> list[Any]:
    found: list[Any] = []
    token = None
    while True:
        page = call(*args, page_token=token, **kwargs)
        found += list(page)
        token = page.token
        if not token:
            return found


def _runs_of(trace_ids: Any) -> list[str]:
    """The runs the traces were logged in, as their metadata names them (run ids only, never trace content)."""
    import mlflow
    from mlflow.tracing.constant import TraceMetadataKey

    runs = set()
    for trace_id in trace_ids:
        trace = mlflow.get_trace(trace_id)
        run = trace.info.request_metadata.get(TraceMetadataKey.SOURCE_RUN) if trace is not None else None
        runs.add(run or "a run not recorded on the trace")
    return sorted(runs)


def _queue_pages(
    queue_name: str,
    queue_id: str,
    experiment_id: str,
    rubric_name: str,
    args: argparse.Namespace,
    rubrics: Any,
    real_readers: str,
    tracking_uri: str,
) -> tuple[Any, int]:
    """Write the reading pages of every trace in a book-by-book queue; returns the index's path and the page count.

    The pages are built from the queue's own items, whatever this call added, in ``label_pages.page_order`` (by trace
    id: never the sample's order, which rotates over the judge's verdicts). A queued trace no view can be built for
    from the runs given would lose its page, so the queue is refused, before any page of it is written, naming the
    runs to add.
    """
    from mlflow.genai.review_queues import list_review_queue_items

    from agentic_librarian.evals import label_pages, labels

    items = label_pages.page_order(item.item_id for item in _paged(list_review_queue_items, queue_id))
    book_views = labels.build_book_views(
        args.run_ids,
        {rubric_name: rubrics[rubric_name]},
        real_readers=real_readers,
        personas_dir=args.personas_dir,
        only={rubric_name: set(items)},
        allow_changed_personas=args.allow_changed_personas,
    )
    missing = [t for t in items if (t, rubric_name) not in book_views]
    if missing:
        others = [run for run in _runs_of(missing) if run not in args.run_ids]
        where = (
            f"name the run(s) they came from too: {', '.join(others)}"
            if others
            else "no review view can be built for them from these runs (a real reader's case under real_readers"
            ' = "none")'
        )
        raise EvalInputError(
            f"review queue {queue_name}: {_plural(len(missing), 'queued trace')} would get no reading page; {where}."
            " No page of this queue was written or removed. Then run: librarian-eval label <all its run ids>"
            " --pages-only"
        )
    views = [book_views[(t, rubric_name)] for t in items]
    links = {v.trace_id: label_pages.answer_link(tracking_uri, experiment_id, queue_id, v.trace_id) for v in views}
    index = label_pages.write_pages(
        label_pages.queue_folder(queue_name, queue_id),
        views,
        labels.owner_question(rubric_name),
        queue_name=queue_name,
        links=links,
    )
    return index, len(views)


def _print_pages(index: Any, written: int) -> None:
    print(PAGES_WHERE)
    print(f"    Reading pages ({_plural(written, 'case')}): {index}")


def _pages_only(args: argparse.Namespace, rubrics: Any, real_readers: str, tracking_uri: str) -> int:
    """(Re)write the reading pages of the existing queues asked book by book; reads MLflow only, writes local files."""
    from mlflow.genai.label_schemas import list_label_schemas
    from mlflow.genai.review_queues import list_review_queues

    from agentic_librarian.evals import labels
    from agentic_librarian.evals.rubrics import BOOK_BY_BOOK
    from agentic_librarian.evals.verdicts import FEEDBACK_PREFIX

    experiment_id = labels._experiment_of(args.run_ids)
    names = {str(s.schema_id): s.name for s in _paged(list_label_schemas, experiment_id)}
    wanted = []
    for queue in _paged(list_review_queues, experiment_id=experiment_id):
        asked = [names.get(str(schema_id), "") for schema_id in queue.schema_ids]
        if len(asked) != 1 or not asked[0].startswith(FEEDBACK_PREFIX):
            continue
        rubric_name = asked[0].removeprefix(FEEDBACK_PREFIX)
        if rubric_name in BOOK_BY_BOOK and rubric_name in rubrics:
            wanted.append((queue, rubric_name))
    if not wanted:
        print("No review queue of the runs' experiment asks a question asked book by book: no pages written.")
        return 0
    for queue, rubric_name in wanted:
        print(f"  {queue.name} (judge.{rubric_name}):")
        _print_pages(
            *_queue_pages(
                queue.name, str(queue.queue_id), experiment_id, rubric_name, args, rubrics, real_readers, tracking_uri
            )
        )
    print("Nothing was written to MLflow: no queue, label or tag was changed.")
    return 0


def cmd_label(args: argparse.Namespace) -> int:
    """Queue a sample of judged traces for the owner, one review queue per rubric; or refresh the review views.

    Without a flag: choose the sample (``labels.plan_labelling``), write each queued trace's
    review view for its rubric where its ``review_evidence`` span does not already hold exactly
    what the judge is given (``labels.write_review_views``, which refuses changed persona files
    as the judge pass does unless ``--allow-changed-personas``), save the custom view that shows
    the span on the runs' experiment (``evidence.install_custom_view``, idempotent), then make
    the queues (``labels.create_queues``: the pairs the custom view serves apart from the pairs
    whose evidence is in the tag), and print each queue's name, trace count and link. With
    ``--refresh-view``: the same views and custom view for every case trace of the runs the judge
    pass would judge, and no queue. With ``--install-view``: only the custom view. For a queue whose
    question is asked book by book (``rubrics.BOOK_BY_BOOK``) it also writes reading pages, one per
    case and an index, under ``label_pages.PAGES_DIR`` and prints the index's path. With
    ``--pages-only``: only those pages, for the queues that already exist; nothing is written to
    MLflow. Prints counts,
    queue names and links only; never a queue's members, a case id, a reason or anything of a
    review view. The owner labels in the UI; the labels' comments and the views stay in MLflow.
    """
    from agentic_librarian.evals import labels
    from agentic_librarian.evals.review import check_comparison
    from agentic_librarian.evals.rubrics import BOOK_BY_BOOK, JUDGE_SETTINGS_FILE, load_judge_settings

    tracking_uri = require_env(os.environ, TRACKING_URI_ENV)
    comparison = None if args.comparison is None else check_comparison(args.comparison)
    if args.pages_only and (comparison is not None or args.refresh_view or args.install_view):
        raise RefusedError(
            "--pages-only writes the reading pages of the existing queues only; it takes no --comparison,"
            " --refresh-view or --install-view"
        )
    if args.refresh_view and comparison is not None:
        raise RefusedError("--refresh-view writes the review views only; it takes no --comparison")
    if args.install_view and (comparison is not None or args.refresh_view):
        raise RefusedError("--install-view saves the custom view only; it takes no --comparison or --refresh-view")
    rubrics, model = _labelling_inputs(args)
    real_readers = load_judge_settings(args.rubrics_dir / JUDGE_SETTINGS_FILE).real_readers
    allow_changed = args.allow_changed_personas
    if args.install_view and allow_changed:
        raise RefusedError("--install-view saves the custom view only; it takes no --allow-changed-personas")
    import mlflow
    from mlflow.exceptions import MlflowException

    mlflow.set_tracking_uri(tracking_uri)
    runs = " ".join(args.run_ids)
    if args.install_view:
        try:
            _install_view(labels._experiment_of(args.run_ids))
        except MlflowException as error:
            raise _mlflow_refused(error) from None
        return 0
    if args.pages_only:
        try:
            return _pages_only(args, rubrics, real_readers, tracking_uri)
        except MlflowException as error:
            raise _mlflow_refused(error) from None
    if args.refresh_view:
        try:
            views = labels.write_review_views(
                args.run_ids,
                rubrics,
                real_readers=real_readers,
                personas_dir=args.personas_dir,
                allow_changed_personas=allow_changed,
            )
            _install_view(labels._experiment_of(args.run_ids))
        except MlflowException as error:
            raise _mlflow_refused(error) from None
        _print_review_views(views)
        _print_where(views)
        print(f"Next: librarian-eval label {runs}")
        return 0
    try:
        plan = labels.plan_labelling(args.run_ids, rubrics, n=args.n, seed=args.seed, model=model)
        for name in plan.by_rubric:
            labels.owner_question(name)  # refused before anything is written
        views = labels.write_review_views(
            args.run_ids,
            rubrics,
            real_readers=real_readers,
            personas_dir=args.personas_dir,
            only=plan.by_rubric,
            allow_changed_personas=allow_changed,
        )
        _install_view(plan.experiment_id)
        labelling = labels.create_queues(plan, rubrics, comparison=comparison, views=views)
    except MlflowException as error:
        raise _mlflow_refused(error) from None
    chosen = len(labelling.chosen)
    print(f"Queued {chosen} of {labelling.requested} requested traces.")
    if chosen < labelling.requested:
        print(f"Only {_plural(chosen, 'judged trace')} qualified; judge more runs for more.")
    print("Queues, one per question, each asking it only on the traces the judge answered it on:")
    for queue in labelling.queues:
        link = queue.link or "no link (the tracking store is not an HTTP server)"
        where = "; evidence in the trace tag, not blind" if queue.tag else ""
        print(f"  {queue.name} ({queue.question}, {_plural(queue.queued, 'trace')}{where}): {link}")
        rubric_name = queue.question.removeprefix("judge.")
        if rubric_name in BOOK_BY_BOOK:
            _print_pages(
                *_queue_pages(
                    queue.name,
                    queue.queue_id,
                    queue.experiment_id,
                    rubric_name,
                    args,
                    rubrics,
                    real_readers,
                    tracking_uri,
                )
            )
    if labelling.left_out:
        print(
            f"{_plural(labelling.left_out, 'trace-question pair')} of the sample went into no queue: the judge would"
            " not be asked them now, so what it was given cannot be shown."
        )
    _print_review_views(views)
    _print_where(views)
    print(f"Next (after labelling in the queues): librarian-eval agreement {runs}")
    return 0


def cmd_agreement(args: argparse.Namespace) -> int:
    """Print how far each judge agrees with the owner's labels, and the label names that match no rubric.

    Counts and names only: no case id, judge reason or owner comment is printed, and the real
    readers' cases appear as a count.
    """
    from agentic_librarian.evals import labels

    tracking_uri = require_env(os.environ, TRACKING_URI_ENV)
    rubrics, model = _labelling_inputs(args)
    import mlflow
    from mlflow.exceptions import MlflowException

    mlflow.set_tracking_uri(tracking_uri)
    try:
        found, unmatched, skipped = labels.measure_agreement(
            args.run_ids, rubrics, model=model, these_runs_only=args.these_runs_only
        )
    except MlflowException as error:
        raise _mlflow_refused(error) from None
    print(
        "Scope: the runs given only"
        if args.these_runs_only
        else "Scope: every trace in the experiment of the runs given (trust belongs to the rubric)"
    )
    if skipped:
        from agentic_librarian.evals.report import skipped_traces_line

        print(skipped_traces_line(skipped))
    print(labels.format_table(found, unmatched))
    print(
        f"Next: librarian-eval compare --base {' '.join(args.run_ids)} --candidate <candidate run ids>"
        " (or --comparison <name>, with --candidate-config <configuration> when it holds several)"
    )
    return 0


def cmd_judge(args: argparse.Namespace) -> int:
    """Judge the stored cases of runs with Claude on the owner's subscription; print counts only.

    Refuses before anything else when the ``claude`` extra is missing or a variable that routes
    the call away from the subscription is set (``judging.refuse_api_key``). Prints the plan
    (calls and judge model) and an estimated duration before the first call, a progress line
    with the elapsed time every ``JUDGE_PROGRESS_EVERY`` pairs, and each rubric's counts at the
    end. While the pass runs, everything printed or logged goes to a private log file under
    ``LOG_DIR`` (``run_logging``): only this command's own lines and ``evals.terminal``'s reach
    the terminal, so a library's log line (the SDK quotes a CLI output line it cannot parse)
    does not. No line names a case, a rationale or a reply: verdicts and reasons live on the
    traces in MLflow. When the pass stops early (a subscription limit, failures in a row, MLflow
    unwritable) it prints why and how many calls were made and exits 1; on Ctrl-C the same
    line, exit 130. What was written stays, and the same command resumes.
    """
    from agentic_librarian.evals import judging
    from agentic_librarian.evals.rubrics import JUDGE_SETTINGS_FILE, load_judge_settings, load_rubrics

    judging.require_claude_extra()
    judging.refuse_api_key()
    tracking_uri = require_env(os.environ, TRACKING_URI_ENV)
    rubrics = load_rubrics(args.rubrics_dir)
    unknown = sorted(set(args.rubric or ()) - set(rubrics))
    if unknown:
        raise RefusedError(f"no rubric named {', '.join(unknown)}; the rubrics are {', '.join(rubrics)}")
    chosen = [rubrics[name] for name in dict.fromkeys(args.rubric)] if args.rubric else list(rubrics.values())
    settings = load_judge_settings(args.rubrics_dir / JUDGE_SETTINGS_FILE)
    client = judging.ClaudeSubscriptionJudge(settings.model)

    import mlflow

    mlflow.set_tracking_uri(tracking_uri)
    started = time.monotonic()
    terminal: list[TextIO] = [sys.stdout]

    def say(line: str) -> None:
        print(line, file=terminal[0], flush=True)

    def announce(plan: judging.JudgePlan) -> None:
        say(
            f"Plan: {plan.calls} judge call{'' if plan.calls == 1 else 's'} over {plan.cases} cases with"
            f" {plan.model} (up to {plan.max_attempts} attempts each); real readers: {settings.real_readers}."
            " No dollars against the caps; the calls draw on the subscription's limits."
        )
        minutes = math.ceil(plan.estimated_seconds / 60)
        say(
            f"Estimated duration: about {minutes} minute{'' if minutes == 1 else 's'} with no retry (an estimate:"
            f" {judging.SECONDS_PER_CALL_ESTIMATE:.0f} s a call, from one measured call that included the CLI's start)."
        )

    def on_progress(done: int, total: int) -> None:
        if done % JUDGE_PROGRESS_EVERY == 0 or done == total:
            say(f"progress: {done} of {total} pairs, {_elapsed(time.monotonic() - started)} elapsed")

    def calls_made(calls: int) -> str:
        return f"{calls} judge call{'' if calls == 1 else 's'} made"

    resume = "the verdicts written so far stay on their traces; run the same command again to resume"
    progress = judging.JudgeProgress()
    try:
        with run_logging("judge") as log:
            terminal[0] = log.terminal
            say(f"Log file: {log.path}")
            summary = judging.judge_runs(
                args.run_ids,
                chosen,
                settings,
                client,
                cases=args.cases,
                rerun=args.rerun,
                allow_changed_personas=args.allow_changed_personas,
                personas_dir=args.personas_dir,
                announce=announce,
                on_progress=on_progress,
                progress=progress,
            )
    except judging.JudgePassStopped as stopped:
        _print_judge_counts(stopped.summary, chosen)
        print(f"stopped: {stopped.reason}; {calls_made(stopped.calls)}; {resume}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, asyncio.CancelledError) as stop:
        print(f"stopped: interrupted; {calls_made(progress.calls)}; {resume}", file=sys.stderr)
        if isinstance(stop, KeyboardInterrupt):
            raise
        return INTERRUPTED_EXIT
    except judging.EvalInputError:
        # A refusal raised mid-pass (the client's routing check); main prints the refusal itself.
        # Planning refusals come before any call and need no count.
        if progress.calls:
            print(f"stopped: refused; {calls_made(progress.calls)}; {resume}", file=sys.stderr)
        raise
    print(f"Judge pass with {summary.model}: {calls_made(summary.calls)}.")
    _print_judge_counts(summary, chosen)
    if any(counts.errors for counts in summary.rubrics.values()):
        print("Errors are written as error feedback; run the same command again to judge them again.")
    print(f"Next: librarian-eval label {' '.join(args.run_ids)}")
    return 0


def _elapsed(seconds: float) -> str:
    """``m:ss``, or ``h:mm:ss`` from an hour on."""
    whole = int(seconds)
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"


def _print_judge_counts(summary: Any, chosen: Sequence[Any]) -> None:
    for name, counts in summary.rubrics.items():
        print(counts.line(name))
    if any("reader_profile" in rubric.needs for rubric in chosen):
        print(
            "Rubrics that need the reader's profile count hold-out cases as not applicable (the hold-out grader"
            " grades those), and cases whose reader's profile is empty (the judge could only answer cannot tell)."
        )


# --- parsing ----------------------------------------------------------------------------------


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def build_parser() -> argparse.ArgumentParser:
    """The argument parser; each command's namespace carries its ``handler``."""
    parser = argparse.ArgumentParser(
        prog="librarian-eval",
        description="Run the Librarian eval suite: snapshot, eval databases, readers, cases, runs and reports.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    def add(group: Any, name: str, handler: Any, help_text: str) -> argparse.ArgumentParser:
        sub = group.add_parser(name, help=help_text, description=help_text)
        sub.set_defaults(handler=handler)
        return sub

    def template_option(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--template", help="eval_base_<id> database (default: the newest)")

    def data_options(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--personas-dir", type=Path, default=PERSONAS_DIR)
        sub.add_argument("--cases-dir", type=Path, default=CASES_DIR)

    db = commands.add_parser("db", help="snapshots and eval databases").add_subparsers(dest="action", required=True)
    sub = add(db, "snapshot", cmd_db_snapshot, "copy prod's catalog tables (reads prod)")
    sub.add_argument("--dry-run", action="store_true", help="only count rows")
    sub.add_argument("--yes", action="store_true", help="the owner approved reading prod for this snapshot")
    sub.add_argument("--snapshot-root", type=Path, default=DEFAULT_SNAPSHOT_ROOT)
    sub = add(db, "restore", cmd_db_restore, "build the eval_base_<id> template from a snapshot")
    sub.add_argument("--snapshot", help="snapshot id (default: the newest)")
    sub.add_argument("--snapshot-root", type=Path, default=DEFAULT_SNAPSHOT_ROOT)
    sub = add(
        db,
        "series",
        cmd_db_series,
        "check a template's series links against the list made by hand (local, read-only, no model call)",
    )
    template_option(sub)
    sub = add(db, "clone", cmd_db_clone, "copy the template under a new eval_ name")
    sub.add_argument("--as", dest="as_name", required=True, help="the new database's name (eval_...)")
    template_option(sub)
    sub = add(db, "drop", cmd_db_drop, "drop a local eval_ database (a run's or a clone; never a template)")
    sub.add_argument("name")

    readers = commands.add_parser("readers", help="template readers").add_subparsers(dest="action", required=True)
    sub = add(readers, "seed", cmd_readers_seed, "seed the synthetic personas into the template")
    template_option(sub)
    sub.add_argument("--personas-dir", type=Path, default=PERSONAS_DIR)
    sub = add(readers, "copy", cmd_readers_copy, "copy the two consenting real readers from prod (reads prod)")
    sub.add_argument("--yes", action="store_true", help="the owner approved reading prod for this copy")
    template_option(sub)
    sub = add(readers, "holdout", cmd_readers_holdout, "make readers' hold-out variants in the template (local only)")
    sub.add_argument("--readers", help="comma-separated reader keys (default: every reader of a hold-out case)")
    template_option(sub)
    data_options(sub)

    sub = add(
        readers,
        "preflight",
        cmd_readers_preflight,
        "show a made-up reader's two taste-tool results and how their cases' picks checks sort their own books"
        " (local template, read-only, no model call)",
    )
    sub.add_argument("--reader", required=True, help="a persona key")
    template_option(sub)
    data_options(sub)

    cases = commands.add_parser("cases", help="case files").add_subparsers(dest="action", required=True)
    data_options(add(cases, "check", cmd_cases_check, "validate personas and cases; count them"))

    sub = add(commands, "run", cmd_run, "run the suite (calls models; prints the cost first)")
    sub.add_argument("--config", type=Path, required=True)
    which = sub.add_mutually_exclusive_group()
    which.add_argument("--cases", help="a tag, tags joined by commas, or one case file (default: every case)")
    which.add_argument("--smoke", action="store_true", help="the cases tagged smoke, one repeat")
    sub.add_argument("--repeats", type=_positive, help="overrides the configuration's repeats")
    sub.add_argument("--keep-database", action="store_true")
    sub.add_argument("--comparison", help="names the comparison the runs belong to ([a-z0-9_-]+)")
    sub.add_argument(
        "--role",
        choices=("base", "candidate"),
        help="default: base for the configuration named baseline, else candidate",
    )
    sub.add_argument("--experiment", default=DEFAULT_EXPERIMENT)
    sub.add_argument("--prices", type=Path, default=PRICES_FILE)
    template_option(sub)
    data_options(sub)

    sub = add(commands, "report", cmd_report, "summarise MLflow runs as markdown")
    sub.add_argument("run_ids", nargs="+", metavar="run_id")
    sub.add_argument("--prices", type=Path, default=PRICES_FILE, help="the prices file the runs were run with")
    sub.add_argument(
        "--rubrics-dir", type=Path, default=RUBRICS_DIR, help="the rubric files that decide which judge verdicts count"
    )

    sub = add(
        commands,
        "usage-rows",
        cmd_usage_rows,
        "hold each traced model call against the usage rows of the run's kept database (--keep-database; read-only,"
        " no model call)",
    )
    sub.add_argument("run_ids", nargs="+", metavar="run_id")

    sub = add(commands, "compare", cmd_compare, "compare a base and a candidate set of runs, case by case")
    sides = sub.add_mutually_exclusive_group(required=True)
    sides.add_argument("--comparison", help="the runs tagged eval.comparison=<name>, split by eval.role")
    sides.add_argument("--base", nargs="+", metavar="run_id", help="the base runs (one per repeat)")
    sub.add_argument("--candidate", nargs="+", metavar="run_id", help="the candidate runs (with --base)")
    sub.add_argument(
        "--candidate-config",
        help="with --comparison: the candidate configuration (its runs' eval.config tag), when several ran under the name",
    )
    sub.add_argument("--prices", type=Path, default=PRICES_FILE, help="the prices file the runs were run with")
    sub.add_argument(
        "--rubrics-dir", type=Path, default=RUBRICS_DIR, help="the rubric files that decide which judge verdicts count"
    )

    sub = add(
        commands,
        "pairs",
        cmd_pairs,
        "show two sets of suggestions side by side on a local page, without saying which is which (no model call)",
    )
    sub.add_argument("--comparison", required=True, help="the runs tagged eval.comparison=<name>, split by eval.role")
    sub.add_argument("--candidate-config", help="the candidate configuration, when several ran under the name")
    sub.add_argument("--n", type=_positive, default=10, help="how many pairs at most (default 10)")
    sub.add_argument("--seed", type=int, default=0, help="the seed of every draw")
    sub.add_argument("--name", help="names the files the answers go to (default: the comparison's name)")
    sub.add_argument("--port", type=int, default=0, help="the page's port on this machine (default: a free one)")
    sub.add_argument("--result", action="store_true", help="print what was chosen, and make no page")
    sub.add_argument(
        "--allow-changed-personas",
        action="store_true",
        help="make the page although the persona files changed since the runs (as for judge and label)",
    )
    sub.add_argument("--pairs-dir", type=Path, default=PAIRS_DIR)
    sub.add_argument("--personas-dir", type=Path, default=PERSONAS_DIR)

    sub = add(commands, "judge", cmd_judge, "judge stored runs with Claude on the subscription (verdicts to MLflow)")
    sub.add_argument("run_ids", nargs="+", metavar="run_id")
    sub.add_argument("--rubric", action="append", help="a rubric to judge (repeatable; default: every rubric)")
    sub.add_argument("--cases", help="only stored cases carrying this tag")
    sub.add_argument("--rerun", action="store_true", help="judge again cases already judged with this rubric")
    sub.add_argument(
        "--allow-changed-personas",
        action="store_true",
        help="judge persona cases with today's persona files even if they changed since the run (marked)",
    )
    sub.add_argument("--rubrics-dir", type=Path, default=RUBRICS_DIR)
    sub.add_argument("--personas-dir", type=Path, default=PERSONAS_DIR)

    sub = add(commands, "label", cmd_label, "put a sample of judged traces in MLflow review queues (one per rubric)")
    sub.add_argument("run_ids", nargs="+", metavar="run_id")
    sub.add_argument("--n", type=_positive, default=40, help="how many traces to queue (default 40)")
    sub.add_argument("--seed", type=int, default=0, help="the sampling seed")
    sub.add_argument("--comparison", help="a comparison name, for the queues' names")
    sub.add_argument(
        "--refresh-view",
        action="store_true",
        help="write the review views (eval.review.<rubric> trace tags) onto every case trace of the runs; queue nothing",
    )
    sub.add_argument(
        "--install-view",
        action="store_true",
        help="only save the custom view that shows a trace's review evidence on the runs' experiment (idempotent)",
    )
    sub.add_argument(
        "--pages-only",
        action="store_true",
        help="only (re)write the local reading pages of the existing queues asked book by book; reads MLflow, writes"
        " nothing to it",
    )
    sub.add_argument(
        "--allow-changed-personas",
        action="store_true",
        help="show persona profiles from today's persona files even if they changed since the run; only when the"
        " judge pass judged the runs with these same files (its --allow-changed-personas)",
    )
    sub.add_argument("--rubrics-dir", type=Path, default=RUBRICS_DIR)
    sub.add_argument("--personas-dir", type=Path, default=PERSONAS_DIR)

    sub = add(commands, "agreement", cmd_agreement, "how far the judges agree with the owner's labels")
    sub.add_argument("run_ids", nargs="+", metavar="run_id")
    sub.add_argument(
        "--these-runs-only", action="store_true", help="count only the given runs' traces, not the whole experiment"
    )
    sub.add_argument("--rubrics-dir", type=Path, default=RUBRICS_DIR)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run one command.

    Args:
        argv: The arguments; None means the process's own, and then ``.env`` is loaded first
            (as the app does), without overriding variables already set.

    Returns:
        The exit code: 0 on success, 1 on a refusal or failure (2 for bad arguments), ``INTERRUPTED_EXIT`` on Ctrl-C.
    """
    if argv is None:
        from dotenv import load_dotenv

        load_dotenv()
    args = build_parser().parse_args(argv)
    if getattr(args, "smoke", False) and args.repeats is not None:
        build_parser().error("--smoke runs one repeat; it takes no --repeats")
    if args.command == "compare" and (args.base is None) != (args.candidate is None):
        build_parser().error("compare takes --base with --candidate, or --comparison alone")
    if args.command == "compare" and args.candidate_config is not None and args.comparison is None:
        build_parser().error("--candidate-config goes with --comparison (with --base and --candidate, name the runs)")
    try:
        return args.handler(args)
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return INTERRUPTED_EXIT
    except Exception as error:
        print(f"error: {describe_error(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
