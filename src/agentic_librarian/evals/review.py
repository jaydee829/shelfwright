"""What makes a run readable afterwards: tags, a one-line description, a conversation preview, links.

Pure functions over run and case data. Nothing here touches MLflow or a database, so the
suite decides where each result is written. ``case_preview`` carries conversation text and
book titles, so it belongs only on a trace in the local MLflow store, never on a terminal,
in a log or in a run-level tag, parameter or description.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from agentic_librarian.chat.thread_note import NOTE_FOOTER, NOTE_HEADER
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.config import EvalConfig
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.records import CaseRecord

# MLflow shows the trace list's response column from this many characters; past it a long
# conversation would only slow the page down.
PREVIEW_CHARS = 8000
_COMPARISON = re.compile(r"[a-z0-9_-]+")
_NOTE_BLOCK = re.compile(re.escape(NOTE_HEADER) + r".*?" + re.escape(NOTE_FOOTER), re.DOTALL)


def check_comparison(name: str) -> str:
    """Refuse a comparison name that is not lower-case letters, digits, ``_`` and ``-``.

    Args:
        name: The ``--comparison`` value.

    Returns:
        The name, unchanged.

    Raises:
        EvalInputError: If it does not match ``[a-z0-9_-]+``.
    """
    if not _COMPARISON.fullmatch(name):
        raise EvalInputError(f"--comparison must be lower-case letters, digits, _ and -; got {name!r}")
    return name


def run_tags(
    config: EvalConfig, comparison: str | None, role: str, case_set_hash: str, revision: str
) -> dict[str, str]:
    """The tags that group and filter runs in MLflow's run list.

    Names only: no reader text, no email.

    Args:
        config: The configuration the run used.
        comparison: The comparison the run belongs to, if given.
        role: ``base`` or ``candidate``.
        case_set_hash: ``cases.case_set_hash`` of the cases run.
        revision: The git commit the code was at.

    Returns:
        ``eval.config``, ``eval.comparison`` (only when given), ``eval.role``, ``eval.case_set``
        (first 12 of the hash) and ``eval.git`` (first 10 of the revision).
    """
    tags = {"eval.config": config.name}
    if comparison:
        tags["eval.comparison"] = comparison
    tags.update({"eval.role": role, "eval.case_set": case_set_hash[:12], "eval.git": revision[:10]})
    return tags


def run_description(config: EvalConfig, repeat: int) -> str:
    """One line for the run's description (``mlflow.note.content``).

    Args:
        config: The configuration the run used.
        repeat: This run's repeat number, from 1.

    Returns:
        The configuration's name and repeat, its models and its settings.
    """
    models = ", ".join(f"{agent} {model}" for agent, model in config.models.items())
    line = f"{config.name}, repeat {repeat} of {config.repeats}: {models}"
    if config.settings:
        line += "; settings " + ", ".join(f"{key}={value}" for key, value in sorted(config.settings.items()))
    return line


def _without_note(text: str) -> str:
    """``text`` with the app note removed.

    The note is recognised the way the ``no_note_leak`` scorer does (``APP NOTE`` or the
    note's header). A whole note is cut out; a stray marker costs its line.
    """
    from agentic_librarian.evals.scorers import _NOTE_LEAKS

    text = _NOTE_BLOCK.sub("", text)
    return "\n".join(line for line in text.splitlines() if not any(marker in line for marker in _NOTE_LEAKS)).strip()


def case_preview(record: CaseRecord, case: Case) -> str:
    """The conversation as the owner reads it, for the trace's response column.

    Each step is ``Reader: ...``, ``Librarian: ...`` and then its picks as
    ``1. Title by Author: reason``, with a blank line between steps. The app note never
    appears. Cut to ``PREVIEW_CHARS`` with a closing ``…``.

    Args:
        record: What the case did.
        case: The case, for how many steps it had.

    Returns:
        The preview. Local only: it holds conversation text and titles.
    """
    blocks = []
    for step in record.steps:
        lines = [
            f"Reader: {_without_note(step.text)}".rstrip(),
            f"Librarian: {_without_note(step.reply or '')}".rstrip(),
        ]
        for number, pick in enumerate(step.picks, start=1):
            line = f"{number}. {pick.title}"
            if pick.authors:
                line += f" by {', '.join(pick.authors)}"
            if pick.justification:
                line += f": {_without_note(pick.justification)}"
            lines.append(line)
        blocks.append("\n".join(lines))
    skipped = len(case.steps) - len(record.steps)
    if skipped > 0:
        blocks.append(f"({skipped} later step{'s' if skipped != 1 else ''} not run)")
    preview = "\n\n".join(blocks)
    return preview if len(preview) <= PREVIEW_CHARS else preview[: PREVIEW_CHARS - 1] + "…"


def _server(tracking_uri: str) -> str | None:
    parsed = urlparse(tracking_uri)
    return tracking_uri.rstrip("/") if parsed.scheme in ("http", "https") else None


def run_link(tracking_uri: str, experiment_id: str, run_id: str) -> str | None:
    """The MLflow UI page of a run, or None when the tracking URI is not an HTTP server.

    Args:
        tracking_uri: ``MLFLOW_TRACKING_URI``.
        experiment_id: The experiment's id.
        run_id: The run's id.

    Returns:
        ``<server>/#/experiments/<id>/runs/<run>``, or None.
    """
    server = _server(tracking_uri)
    return None if server is None else f"{server}/#/experiments/{experiment_id}/runs/{run_id}"


def trace_link(tracking_uri: str, experiment_id: str, trace_id: str) -> str | None:
    """The MLflow UI page of a trace, or None when the tracking URI is not an HTTP server.

    The route (``/#/experiments/<id>/traces?selectedEvaluationId=<trace>``) is NOT verified for
    MLflow 3.18.1; it is checked in a browser by the operator and corrected here if it is wrong.

    Args:
        tracking_uri: ``MLFLOW_TRACKING_URI``.
        experiment_id: The experiment's id.
        trace_id: The trace's id.

    Returns:
        The link, or None.
    """
    server = _server(tracking_uri)
    return None if server is None else f"{server}/#/experiments/{experiment_id}/traces?selectedEvaluationId={trace_id}"
