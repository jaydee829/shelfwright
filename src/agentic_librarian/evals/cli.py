"""``librarian-eval``: the one command an operator runs the eval suite with.

Commands, in the order a first-time setup uses them: ``db snapshot`` (read prod's catalog),
``db restore`` (build the ``eval_base_<date>`` template from it), ``readers copy`` (the two
consenting real readers), ``readers seed`` (the synthetic personas), ``cases check``,
``run`` and ``report``. ``db clone`` and ``db drop`` make and remove scratch copies. The
``db`` and ``readers`` commands, the settings, the engines and ``describe_error`` live in
``cli_db.py``.

Settings come from the environment, never from arguments, so no secret reaches shell
history or a process list: ``EVAL_PROD_URL`` (only ``db snapshot`` and ``readers copy``),
``EVAL_READER_A_EMAIL`` / ``EVAL_READER_B_EMAIL``, ``EVAL_ADMIN_URL`` (else the app's
``POSTGRES_*`` settings on the ``postgres`` database) and ``MLFLOW_TRACKING_URI``. Nothing
printed carries a URL, a password, an address or a real reader's data; a failure prints the
exception's type, and its message only for the suite's own errors and ``ValueError``, whose
messages are written to carry none.

Import order matters (see ``suite.py``): this module imports neither ``google.adk``, the
``agentic_librarian.agents`` package nor MLflow at import time.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import tomllib
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from agentic_librarian.evals.cases import Case, case_set_hash, load_cases
from agentic_librarian.evals.cli_db import (
    REAL_READERS,
    RefusedError,
    admin_url,
    cmd_db_clone,
    cmd_db_drop,
    cmd_db_restore,
    cmd_db_snapshot,
    cmd_readers_copy,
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
)
from agentic_librarian.evals.personas import load_personas
from agentic_librarian.evals.snapshot import DEFAULT_SNAPSHOT_ROOT

TRACKING_URI_ENV = "MLFLOW_TRACKING_URI"
DEFAULT_EXPERIMENT = "librarian-eval"
# The spike's recommendation turn, the heaviest turn it saw, made 12 model calls (config.py's
# RECOMMEND_TURN_TOKENS come from the same turn). Nothing in the app caps calls per turn, so
# this is a planning figure, not a bound.
MODEL_CALLS_PER_STEP = 12
LOG_DIR = Path.home() / ".shelfwright-eval" / "logs"
# The suite's own loggers write case ids, counts and amounts only; every other record (the
# app's, which can name a real reader's book) goes to the run's log file alone.
TERMINAL_LOGGER = "agentic_librarian.evals"

_REPO_ROOT = Path(__file__).resolve().parents[3]
PERSONAS_DIR = _REPO_ROOT / "evals" / "personas"
CASES_DIR = _REPO_ROOT / "evals" / "cases"
PRICES_FILE = _REPO_ROOT / "evals" / "prices.toml"


# --- cases, run, report -----------------------------------------------------------------------


def _load_cases(personas_dir: Path, cases_dir: Path) -> list[Case]:
    return load_cases(cases_dir, [*load_personas(personas_dir), *REAL_READERS])


def _message_steps(cases: Sequence[Case]) -> int:
    return sum(1 for case in cases for step in case.steps if step.say is not None)


def cmd_cases_check(args: argparse.Namespace) -> int:
    """Validate the personas and cases and count the cases by tag and by reader."""
    cases = _load_cases(args.personas_dir, args.cases_dir)
    print(f"{len(cases)} cases, {_message_steps(cases)} message steps. Case-set hash: {case_set_hash(cases)}")
    for heading, counts in (
        ("By tag", Counter(tag for case in cases for tag in case.tags)),
        ("By reader", Counter(case.reader for case in cases)),
    ):
        print(f"{heading}:")
        for name, count in sorted(counts.items()):
            print(f"  {name}: {count}")
    return 0


def select_cases(cases: list[Case], selector: str | None, personas_dir: Path) -> list[Case]:
    """The cases ``--cases`` names: every case, those carrying a tag, or those in one file.

    Raises:
        RefusedError: If nothing matches.
    """
    if selector is None:
        selected = cases
    elif Path(selector).is_file():
        path = Path(selector)
        with path.open("rb") as handle:
            ids = {str(raw.get("id")) for raw in tomllib.load(handle).get("case", [])}
        selected = [case for case in _load_cases(personas_dir, path.parent) if case.id in ids]
    else:
        selected = [case for case in cases if selector in case.tags]
    if not selected:
        raise RefusedError(f"no case matches --cases {selector!r} (a tag, or a case file)")
    return selected


def cmd_run(args: argparse.Namespace) -> int:
    """Print the plan and its cost, then run the cases with every code scorer.

    The model-call count is a planning figure: every message step at ``MODEL_CALLS_PER_STEP``
    (12) calls, the heaviest turn seen in the spike. It is not a limit; nothing caps a turn.
    While the suite runs, log records go to a file under ``LOG_DIR`` (see ``run_logging``).
    """
    config = load_config(args.config)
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
    print(f"Estimate: ${estimate:.2f} (this run's cap ${cap:.2f}; ${cap - estimate:.2f} left under it).")
    print(
        f"Spent this month: ${spent:.2f} of ${MONTH_CAP_USD:.2f}; ${MONTH_CAP_USD - spent - estimate:.2f} left"
        " after this estimate."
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

    with run_logging(args.experiment) as log_file:
        print(f"Log file: {log_file}")
        sys.stdout.flush()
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
        )
    print(f"MLflow runs: {' '.join(run_ids)}")
    print(f"Next: librarian-eval report {' '.join(run_ids)}")
    return 0


class _TerminalFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= logging.WARNING and (
            record.name == TERMINAL_LOGGER or record.name.startswith(TERMINAL_LOGGER + ".")
        )


@contextmanager
def run_logging(experiment: str) -> Iterator[Path]:
    """Route log records for a run: everything to a file, only the suite's own warnings to the terminal.

    The root logger's handlers and level, and the ``agentic_librarian`` logger's, are
    replaced for the duration and restored afterwards, error or not. Loggers that keep their
    own handlers and do not propagate (MLflow's) are left as they are.

    Args:
        experiment: The MLflow experiment, used in the file's name.

    Yields:
        The log file: ``LOG_DIR/<experiment>-<YYYYmmdd-HHMMSS>.log``.
    """
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", experiment)
    path = LOG_DIR / f"{safe_name}-{datetime.now():%Y%m%d-%H%M%S}.log"
    root, app = logging.getLogger(), logging.getLogger("agentic_librarian")
    saved = (root.handlers[:], root.level, app.handlers[:], app.level, app.propagate)
    file_handler = logging.FileHandler(path, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    terminal = logging.StreamHandler(sys.stderr)
    terminal.addFilter(_TerminalFilter())
    terminal.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    try:
        root.handlers = [file_handler, terminal]
        root.setLevel(logging.INFO)
        app.handlers, app.propagate = [], True
        app.setLevel(logging.NOTSET)
        yield path
    finally:
        root.handlers, app.handlers = saved[0], saved[2]
        root.setLevel(saved[1])
        app.setLevel(saved[3])
        app.propagate = saved[4]
        file_handler.close()


def cmd_report(args: argparse.Namespace) -> int:
    """Print the markdown summary of one or more runs, refusing a run MLflow cannot read or that holds no case."""
    tracking_uri = require_env(os.environ, TRACKING_URI_ENV)
    import mlflow
    from mlflow.exceptions import MlflowException

    from agentic_librarian.evals import report

    mlflow.set_tracking_uri(tracking_uri)
    repeats = []
    for run_id in args.run_ids:
        try:
            repeats.append(report.read_repeat(run_id))
        except MlflowException:
            raise RefusedError(
                f"MLflow could not read run {run_id!r}: check the run id and MLFLOW_TRACKING_URI"
            ) from None
    summary = report.summarise_repeats(repeats, load_prices(report.DEFAULT_PRICES))
    for warning in summary.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    print(report.to_markdown(summary))
    return 0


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
    sub = add(db, "clone", cmd_db_clone, "copy the template under a new eval_ name")
    sub.add_argument("--as", dest="as_name", required=True, help="the new database's name (eval_...)")
    template_option(sub)
    sub = add(db, "drop", cmd_db_drop, "drop an eval_run_ database")
    sub.add_argument("name")

    readers = commands.add_parser("readers", help="template readers").add_subparsers(dest="action", required=True)
    sub = add(readers, "seed", cmd_readers_seed, "seed the synthetic personas into the template")
    template_option(sub)
    sub.add_argument("--personas-dir", type=Path, default=PERSONAS_DIR)
    sub = add(readers, "copy", cmd_readers_copy, "copy the two consenting real readers from prod (reads prod)")
    sub.add_argument("--yes", action="store_true", help="the owner approved reading prod for this copy")
    template_option(sub)

    cases = commands.add_parser("cases", help="case files").add_subparsers(dest="action", required=True)
    data_options(add(cases, "check", cmd_cases_check, "validate personas and cases; count them"))

    sub = add(commands, "run", cmd_run, "run the suite (calls models; prints the cost first)")
    sub.add_argument("--config", type=Path, required=True)
    which = sub.add_mutually_exclusive_group()
    which.add_argument("--cases", help="a tag, or one case file (default: every case)")
    which.add_argument("--smoke", action="store_true", help="the cases tagged smoke, one repeat")
    sub.add_argument("--repeats", type=_positive, help="overrides the configuration's repeats")
    sub.add_argument("--keep-database", action="store_true")
    sub.add_argument("--experiment", default=DEFAULT_EXPERIMENT)
    sub.add_argument("--prices", type=Path, default=PRICES_FILE)
    template_option(sub)
    data_options(sub)

    sub = add(commands, "report", cmd_report, "summarise MLflow runs as markdown")
    sub.add_argument("run_ids", nargs="+", metavar="run_id")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run one command.

    Args:
        argv: The arguments; None means the process's own, and then ``.env`` is loaded first
            (as the app does), without overriding variables already set.

    Returns:
        The exit code: 0 on success, 1 on a refusal or failure (2 for bad arguments).
    """
    if argv is None:
        from dotenv import load_dotenv

        load_dotenv()
    args = build_parser().parse_args(argv)
    if getattr(args, "smoke", False) and args.repeats is not None:
        build_parser().error("--smoke runs one repeat; it takes no --repeats")
    try:
        return args.handler(args)
    except Exception as error:
        print(f"error: {describe_error(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
