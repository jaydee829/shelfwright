"""``librarian-eval``: the one command an operator runs the eval suite with.

Commands, in the order a first-time setup uses them: ``db snapshot`` (read prod's catalog),
``db restore`` (build the ``eval_base_<date>`` template from it), ``readers copy`` (the two
consenting real readers), ``readers seed`` (the synthetic personas), ``cases check``,
``run`` and ``report``. ``db clone`` and ``db drop`` make and remove scratch copies.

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
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from agentic_librarian.db.models import User
from agentic_librarian.evals.cases import Case, case_set_hash, load_cases
from agentic_librarian.evals.config import (
    COMPARISON_CAP_USD,
    MONTH_CAP_USD,
    SpendLedger,
    estimate_usd,
    load_config,
    load_prices,
)
from agentic_librarian.evals.guard import assert_eval_database, assert_not_cloud_sql
from agentic_librarian.evals.personas import load_personas, template_email
from agentic_librarian.evals.snapshot import (
    DEFAULT_SNAPSHOT_ROOT,
    MANIFEST_FILE,
    RUN_PREFIX,
    TEMPLATE_PREFIX,
    clone_database,
    drop_run_database,
    load_manifest_file,
    restore_template,
    snapshot_directory,
    take_snapshot,
)

PROD_URL_ENV = "EVAL_PROD_URL"
ADMIN_URL_ENV = "EVAL_ADMIN_URL"
TRACKING_URI_ENV = "MLFLOW_TRACKING_URI"
DEFAULT_EXPERIMENT = "librarian-eval"
# evals.readers' READER_EMAIL_ENV keys (a test keeps them equal). Not imported from there: it
# loads the enrichment stack, which brings MLflow in with it.
REAL_READERS = ("reader_a", "reader_b")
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
_TEMPLATE_NAME = re.compile(r"eval_base_[a-z0-9_]+")
_CLONE_NAME = re.compile(r"eval_[a-z0-9_]+")
_MAX_IDENTIFIER = 63
_READ_ONLY_SESSION = "-c default_transaction_read_only=on"


class SettingError(RuntimeError):
    """A required environment variable is unset; the message names it, never a value."""


class RefusedError(RuntimeError):
    """The command will not do what was asked; the message says why."""


# --- settings, engines and errors -------------------------------------------------------------


def _require(environ: Mapping[str, str], name: str) -> str:
    value = environ.get(name, "").strip()
    if not value:
        raise SettingError(f"{name} is not set")
    return value


def admin_url(environ: Mapping[str, str] | None = None) -> str:
    """The local maintenance-database URL eval databases are created and dropped through.

    ``EVAL_ADMIN_URL`` when set; otherwise built from the app's own ``POSTGRES_USER``,
    ``POSTGRES_PASSWORD``, ``POSTGRES_HOST`` and ``POSTGRES_PORT`` with the app's defaults
    (``db/session.py``: localhost, 5432), on the ``postgres`` database. ``DATABASE_URL`` and
    ``POSTGRES_DB`` are ignored: they name the app's database, not the maintenance one.

    Args:
        environ: Where to look; defaults to ``os.environ``.

    Returns:
        The URL (it carries a password; never print it).

    Raises:
        SettingError: If neither form is complete.
    """
    environ = os.environ if environ is None else environ
    if environ.get(ADMIN_URL_ENV, "").strip():
        return environ[ADMIN_URL_ENV].strip()
    url = URL.create(
        "postgresql",
        username=_require(environ, "POSTGRES_USER"),
        password=_require(environ, "POSTGRES_PASSWORD"),
        host=environ.get("POSTGRES_HOST", "localhost"),
        port=int(environ.get("POSTGRES_PORT", "5432")),
        database="postgres",
    )
    return url.render_as_string(hide_password=False)


def make_engine(url: str, **kwargs: Any) -> Engine:
    """Every engine this command creates: bound parameters stay out of errors and logs.

    Args:
        url: The database URL.
        **kwargs: Further ``create_engine`` options.

    Returns:
        An engine with ``hide_parameters`` on, no echo and no pool kept between uses.
    """
    return create_engine(url, hide_parameters=True, echo=False, poolclass=NullPool, **kwargs)


def prod_engine(url: str) -> Engine:
    """An engine on prod whose sessions are read-only at the server, under the copy's own guard."""
    return make_engine(url, connect_args={"options": _READ_ONLY_SESSION})


@contextmanager
def eval_session(url: str) -> Iterator[Session]:
    """A session on a local eval database, its engine disposed afterwards."""
    engine = make_engine(url)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


@contextmanager
def prod_session(url: str) -> Iterator[Session]:
    """A session on prod with no transaction begun, its engine disposed afterwards."""
    engine = prod_engine(url)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def describe_error(error: BaseException) -> str:
    """An exception as it may be printed: its type, and its message only when that is safe.

    The suite's own errors and ``ValueError`` carry messages written without data; any other
    message (a driver error quoting bound parameters, say) is withheld.
    """
    name = type(error).__name__
    if isinstance(error, ValueError) or type(error).__module__.startswith("agentic_librarian.evals"):
        return f"{name}: {error}"
    return f"{name} (message withheld: it may carry data)"


def present_users(session: Session, emails: Sequence[str]) -> set[str]:
    """Which of these template-user emails exist in the database."""
    return set(session.execute(select(User.email).where(User.email.in_(list(emails)))).scalars())


def _database_url(admin: str, name: str) -> str:
    return make_url(admin).set(database=name).render_as_string(hide_password=False)


def list_templates(admin: str) -> list[str]:
    """The local ``eval_base_*`` databases, sorted by name (which sorts them by date)."""
    assert_eval_database(_database_url(admin, f"{TEMPLATE_PREFIX}probe"), connect=False)
    engine = make_engine(admin)
    try:
        with engine.connect() as conn:
            assert_not_cloud_sql(conn)
            rows = conn.execute(
                text(r"SELECT datname FROM pg_database WHERE datname LIKE 'eval\_base\_%' ORDER BY datname")
            )
            return [str(name) for (name,) in rows]
    finally:
        engine.dispose()


def resolve_template(admin: str, name: str | None) -> str:
    """The template a command works on: the one named, else the newest local one (announced).

    Raises:
        RefusedError: If the name is not a template's, or there is no template.
    """
    if name is not None:
        if not _TEMPLATE_NAME.fullmatch(name):
            raise RefusedError(f"refusing template {name!r}: a template is named eval_base_<id>")
        return name
    templates = list_templates(admin)
    if not templates:
        raise RefusedError("there is no eval_base_* database: run `librarian-eval db restore` first")
    print(f"Using template {templates[-1]} (the newest eval_base_* database).")
    return templates[-1]


def _template_url(admin: str, name: str | None) -> str:
    url = _database_url(admin, resolve_template(admin, name))
    assert_eval_database(url)
    return url


# --- db ---------------------------------------------------------------------------------------


def cmd_db_snapshot(args: argparse.Namespace) -> int:
    """Read prod's catalog: always the dry run's summary, then the copy when ``--yes``."""
    if not args.dry_run and not args.yes:
        raise RefusedError(
            "db snapshot reads prod: run it with --dry-run, or with --yes once the owner has approved this snapshot"
        )
    prod = _require(os.environ, PROD_URL_ENV)
    if not args.dry_run:
        # Checked before prod is read: take_snapshot would only refuse after the dry run.
        today = snapshot_directory(args.snapshot_root, datetime.now(UTC).strftime("%Y%m%d"))
        if today.exists():
            raise RefusedError(f"today's snapshot already exists at {today}; move it aside to take another")
    take_snapshot(prod, args.snapshot_root, dry_run=True)
    if args.dry_run:
        return 0
    manifest = take_snapshot(prod, args.snapshot_root, dry_run=False)
    print(f"Snapshot {manifest.snapshot_id} written. Next: librarian-eval db restore")
    return 0


def _snapshot_dir(root: Path, snapshot_id: str | None) -> Path:
    if snapshot_id is not None:
        return Path(root) / snapshot_id
    complete = sorted(
        d for d in Path(root).glob("*") if re.fullmatch(r"[0-9]{8}", d.name) and (d / MANIFEST_FILE).is_file()
    )
    if not complete:
        raise RefusedError("no complete snapshot under the snapshot root: run `librarian-eval db snapshot` first")
    return complete[-1]


def cmd_db_restore(args: argparse.Namespace) -> int:
    """Build the template database from a snapshot (the newest unless one is named)."""
    directory = _snapshot_dir(args.snapshot_root, args.snapshot)
    template = restore_template(directory, admin_url())
    manifest = load_manifest_file(directory)
    print(f"Restored snapshot {manifest.snapshot_id} into {template} (Alembic head).")
    for table in manifest.tables:
        print(f"  {table:<32} {manifest.catalog_row_counts[table]:>10} rows")
    print("Next: librarian-eval readers copy --yes, then librarian-eval readers seed")
    return 0


def cmd_db_clone(args: argparse.Namespace) -> int:
    """Copy the template under a new ``eval_`` name, for inspection or a hand-run check."""
    name = args.as_name
    if not _CLONE_NAME.fullmatch(name) or len(name) > _MAX_IDENTIFIER or name.startswith(TEMPLATE_PREFIX):
        raise RefusedError(
            f"refusing database name {name!r}: it must be eval_<[a-z0-9_]>, at most {_MAX_IDENTIFIER} characters,"
            f" and not start {TEMPLATE_PREFIX}"
        )
    admin = admin_url()
    template = resolve_template(admin, args.template)
    clone_database(admin, template, name)
    print(f"Created {name} from {template}. Drop it with your Postgres tools when done.")
    return 0


def cmd_db_drop(args: argparse.Namespace) -> int:
    """Drop a run database; templates and anything not named ``eval_run_`` are refused."""
    name = args.name
    if name.startswith(TEMPLATE_PREFIX):
        raise RefusedError(f"refusing to drop {name}: it is a template")
    if not name.startswith(RUN_PREFIX):
        raise RefusedError(f"refusing to drop {name}: only {RUN_PREFIX}* databases are dropped here")
    drop_run_database(admin_url(), name)
    print(f"Dropped {name} (if it existed).")
    return 0


# --- readers ----------------------------------------------------------------------------------


def cmd_readers_seed(args: argparse.Namespace) -> int:
    """Seed every persona not yet in the template, on the template's recorded seed date."""
    from agentic_librarian.evals import readers

    personas = load_personas(args.personas_dir)
    reserved = sorted(set(personas) & set(REAL_READERS))
    if reserved:
        raise RefusedError(f"refusing: persona keys {', '.join(reserved)} belong to the real readers")
    url = _template_url(admin_url(), args.template)
    with eval_session(url) as session:
        recorded = readers.read_seeded_on(session)
        present = present_users(session, [template_email(key) for key in personas])
    seeded_on = recorded or date.today()
    print(f"Seeding on {seeded_on.isoformat()} ({'recorded in the template' if recorded else 'today'}).")
    failures = 0
    for key, persona in personas.items():
        if template_email(key) in present:
            print(f"{key}: already in the template, skipped")
            continue
        with eval_session(url) as session:
            try:
                report = readers.seed_template_reader(session, persona, seeded_on=seeded_on)
                session.commit()
            except Exception as error:
                session.rollback()
                failures += 1
                print(f"{key}: failed: {describe_error(error)}")
                continue
        print(f"{key}: {report.resolved} history books seeded, {len(report.unresolved)} not in the catalog")
        for title, author in report.unresolved:
            print(f"    not in the catalog: {title!r} by {author!r}")
        for title, author in report.ambiguous:
            print(f"    several works matched (the one with most tropes used): {title!r} by {author!r}")
    return 1 if failures else 0


def cmd_readers_copy(args: argparse.Namespace) -> int:
    """Copy whichever real reader is not yet in the template from prod, each in its own transaction."""
    if not args.yes:
        raise RefusedError("readers copy reads prod: pass --yes once the owner has approved this copy")
    from agentic_librarian.evals import readers

    prod = _require(os.environ, PROD_URL_ENV)
    url = _template_url(admin_url(), args.template)
    with eval_session(url) as session:
        present = present_users(session, [template_email(key) for key in REAL_READERS])
    todo = []
    for key in REAL_READERS:
        if template_email(key) in present:
            print(f"{key}: already in the template, skipped")
        else:
            todo.append(key)
    emails = {key: readers.real_reader_email(key) for key in todo}
    failures = 0
    for key in todo:
        with prod_session(prod) as source, eval_session(url) as session:
            try:
                report = readers.copy_real_reader(
                    source, session, prod_email=emails[key], key=key, copied_on=date.today()
                )
                session.commit()
            except Exception as error:
                session.rollback()
                failures += 1
                print(f"{key}: failed: {describe_error(error)}")
                continue
        print(
            f"{key}: {report.history} history, {report.to_read} To Read, {report.suggestions} pitches,"
            f" {report.skipped_missing_work} skipped (not in the snapshot)"
        )
    return 1 if failures else 0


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
    tracking_uri = _require(os.environ, TRACKING_URI_ENV)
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
    tracking_uri = _require(os.environ, TRACKING_URI_ENV)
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
