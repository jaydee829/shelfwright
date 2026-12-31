"""The only log lines ``librarian-eval run`` shows on the terminal.

During a run every log record goes to the run's log file; the terminal shows records from
one logger, ``TERMINAL_LOGGER``, and nothing else (``cli.run_logging``). This module is the
only code that writes to it, and each helper here takes only what is safe by construction:
case ids (authored in the case files), step numbers, MLflow run ids, counts, dollar amounts,
and an exception's TYPE name. An exception's message, a traceback or a tool argument can
quote a real reader's book, so they go to the calling module's own logger, which reaches the
log file only. A test walks this module's syntax tree to hold that rule.

Outside ``run`` the terminal logger is an ordinary child of ``agentic_librarian.evals``.
"""

from __future__ import annotations

import logging

from agentic_librarian.evals.money import usd

TERMINAL_LOGGER = "agentic_librarian.evals.terminal"
_terminal = logging.getLogger(TERMINAL_LOGGER)

CASE_STEP_FAILED = "case %s step %d failed (%s); details are in the run log"
CASE_CLONE_FAILED = "case %s: could not copy the reader (%s); details are in the run log"
PROMPTS_NOT_ATTACHED = "could not attach the prompt texts to run %s (%s); stopping"
SPEND_UNKNOWN = "could not work out the spend of run %s (%s); record it by hand"
LEDGER_WRITE_FAILED = "could not record %s of spend for run %s in the ledger (%s); add it by hand"
METRICS_NOT_LOGGED = "%s of spend for run %s is in the ledger, but logging it to MLflow failed (%s)"
UNMEASURED_STEPS = (
    "%d message steps ran with no model call in the trace (cases: %s); %d failed before their first"
    " model call (cases: %s); charged at the estimate"
)
CASES_STILL_RUNNING = (
    "%d case(s) still running after the wait; left in place: the run database %s (the app still points at"
    " it), its pending ledger entry (counted at the estimate), and this terminal's redirection to the run"
    " log. This process waits for them before it exits; then drop the database with"
    " `librarian-eval db drop %s`"
)
STOPPING = (
    "stopping: waiting for %d case(s) still under way to finish their current step, at most %d s;"
    " do not press Ctrl-C again"
)
REPEAT_CHARGED = "repeat %d: MLflow run %s, %s charged"
TRACE_UNREADABLE = "%d message steps whose trace could not be read (cases: %s); charged at the estimate"
USAGE_OVER_TRACED = (
    "%d model(s) show more tokens in the app's usage table than in the traces (largest gap %.0f%%; -1 when"
    " none were traced): paid calls the traces missed; see the run's usage_table_* metrics"
)
USAGE_UNDER_TRACED = (
    "%d model(s) show fewer tokens in the app's usage table than in the records (largest gap %.0f%%; -1 when"
    " the table has none): a call was counted twice, or its row was not written; see the run's usage_table_* metrics"
)
CLAUDE_ROWS_DISAGREE = (
    "this Claude repeat costs $%.4f by the app's usage rows and $%.4f by its traces: $%.4f, the higher, is charged;"
    " a call is missing from one of them"
)
CLAUDE_ROWS_UNREPORTED = (
    "%d Claude usage row(s) report no cache counts: their input is priced as if every token were written to the cache,"
    " the dearest an input token can be"
)
CLAUDE_ROWS_UNPRICED = "the Claude usage rows of this repeat could not be priced (%s): its estimate %s is charged"
DATABASE_KEPT = (
    "repeat %d: run database %s kept for MLflow run %s; check its usage rows with `librarian-eval usage-rows %s`"
)
DATABASE_KEPT_NO_RUN = "repeat %d: run database %s kept; no MLflow run was started, so it has no traces to check"
PENDING_ENTRIES = (
    "the ledger holds %d pending entries from today (%s at their estimates): another run is under way, or"
    " one was killed before it was charged; they count as spent"
)
MESSAGES = (
    CASE_STEP_FAILED,
    CASE_CLONE_FAILED,
    PROMPTS_NOT_ATTACHED,
    SPEND_UNKNOWN,
    LEDGER_WRITE_FAILED,
    METRICS_NOT_LOGGED,
    UNMEASURED_STEPS,
    CASES_STILL_RUNNING,
    STOPPING,
    REPEAT_CHARGED,
    TRACE_UNREADABLE,
    USAGE_OVER_TRACED,
    USAGE_UNDER_TRACED,
    CLAUDE_ROWS_DISAGREE,
    CLAUDE_ROWS_UNPRICED,
    CLAUDE_ROWS_UNREPORTED,
    PENDING_ENTRIES,
    DATABASE_KEPT,
    DATABASE_KEPT_NO_RUN,
)


def _type(error: BaseException) -> str:
    return type(error).__name__


def _ids(ids: tuple[str, ...]) -> str:
    return ", ".join(ids)


def _usd(amount: float) -> str:
    return usd(amount)


def case_step_failed(case_id: str, step: int, error: BaseException) -> None:
    """A case's step failed; the case ends there."""
    _terminal.warning(CASE_STEP_FAILED, case_id, step, _type(error))


def case_clone_failed(case_id: str, error: BaseException) -> None:
    """A case's reader could not be copied; the case did not run."""
    _terminal.warning(CASE_CLONE_FAILED, case_id, _type(error))


def prompts_not_attached(run_id: str, error: BaseException) -> None:
    """The prompt files could not be attached to a run, which stops the suite."""
    _terminal.error(PROMPTS_NOT_ATTACHED, run_id, _type(error))


def spend_unknown(run_id: str, error: BaseException) -> None:
    """A repeat's spend could not be worked out."""
    _terminal.error(SPEND_UNKNOWN, run_id, _type(error))


def ledger_write_failed(run_id: str, usd: float, error: BaseException) -> None:
    """A repeat's spend is known but could not be written to the ledger."""
    _terminal.error(LEDGER_WRITE_FAILED, _usd(usd), run_id, _type(error))


def metrics_not_logged(run_id: str, usd: float, error: BaseException) -> None:
    """A repeat's spend reached the ledger but not its MLflow run."""
    _terminal.error(METRICS_NOT_LOGGED, _usd(usd), run_id, _type(error))


def unmeasured_steps(
    untraced: int, untraced_ids: tuple[str, ...], failed_early: int, failed_early_ids: tuple[str, ...]
) -> None:
    """Message steps with no model call in the trace, by kind, with case ids."""
    _terminal.warning(UNMEASURED_STEPS, untraced, _ids(untraced_ids), failed_early, _ids(failed_early_ids))


def cases_still_running(count: int, database: str) -> None:
    """A stopped repeat's cases did not finish in time, so its database is kept."""
    _terminal.error(CASES_STILL_RUNNING, count, database, database)


def stopping(count: int, max_seconds: int) -> None:
    """A repeat was stopped with cases under way; it now waits for them."""
    _terminal.warning(STOPPING, count, max_seconds)


def repeat_charged(repeat: int, run_id: str, usd: float) -> None:
    """A repeat's cost reached the ledger: its MLflow run id, so a stopped run still names it."""
    _terminal.info(REPEAT_CHARGED, repeat, run_id, _usd(usd))


def trace_unreadable(count: int, case_ids: tuple[str, ...]) -> None:
    """Message steps whose case trace could not be read back, with case ids."""
    _terminal.warning(TRACE_UNREADABLE, count, _ids(case_ids))


def usage_over_traced(models: int, largest_percent: float) -> None:
    """The usage table shows more tokens than the traces for some models (counts and a percentage only)."""
    _terminal.warning(USAGE_OVER_TRACED, models, largest_percent)


def usage_under_traced(models: int, largest_percent: float) -> None:
    """The usage table shows fewer tokens than the records for some models (counts and a percentage only)."""
    _terminal.warning(USAGE_UNDER_TRACED, models, largest_percent)


def claude_rows_disagree(rows_usd: float, traced_usd: float, charged_usd: float) -> None:
    """A Claude repeat's usage rows and its traces price it differently: the higher is charged (GH #190)."""
    _terminal.warning(CLAUDE_ROWS_DISAGREE, rows_usd, traced_usd, charged_usd)


def claude_rows_unreported(rows: int) -> None:
    """Claude usage rows with NULL cache counts, priced high and counted (GH #190)."""
    _terminal.warning(CLAUDE_ROWS_UNREPORTED, rows)


def claude_rows_unpriced(estimate_usd: float, error: BaseException) -> None:
    """A Claude repeat's usage rows could not be read or priced: the repeat's estimate stands in their place."""
    _terminal.warning(CLAUDE_ROWS_UNPRICED, _type(error), _usd(estimate_usd))


def pending_entries(count: int, usd: float) -> None:
    """Pending ledger entries from today exist when a run starts."""
    _terminal.warning(PENDING_ENTRIES, count, _usd(usd))


def database_kept(repeat: int, database: str, run_id: str) -> None:
    """A repeat's run database was kept (``--keep-database``): its name, never its URL, and the MLflow run id that
    ``librarian-eval usage-rows`` takes (GH #190); ``run_id`` empty when no run was started."""
    if run_id:
        _terminal.info(DATABASE_KEPT, repeat, database, run_id, run_id)
    else:
        _terminal.info(DATABASE_KEPT_NO_RUN, repeat, database)
