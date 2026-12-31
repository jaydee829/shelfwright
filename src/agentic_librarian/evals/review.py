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

# Used only when MLflow's own limits cannot be read (see the two functions below).
PREVIEW_CHARS = 1000
CONVERSATION_CHARS = 4096
_COMPARISON = re.compile(r"[a-z0-9_-]+")
_NOTE_BLOCK = re.compile(re.escape(NOTE_HEADER) + r".*?" + re.escape(NOTE_FOOTER), re.DOTALL)


def response_preview_limit() -> int:
    """The longest ``response_preview`` the tracking store accepts.

    MLflow 3.18.1 declares ``trace_info.response_preview`` as ``String(1000)`` and its OSS cap
    as ``TRACE_REQUEST_RESPONSE_PREVIEW_MAX_LENGTH_OSS = 1000``; ``update_current_trace`` does
    not truncate, and Postgres rejects a longer value. The smaller of the two is used, and
    ``PREVIEW_CHARS`` when MLflow cannot be read.
    """
    try:
        from mlflow.store.tracking.dbmodels.models import SqlTraceInfo
        from mlflow.tracing.constant import TRACE_REQUEST_RESPONSE_PREVIEW_MAX_LENGTH_OSS

        return min(SqlTraceInfo.response_preview.type.length, TRACE_REQUEST_RESPONSE_PREVIEW_MAX_LENGTH_OSS)
    except (ImportError, AttributeError, TypeError):
        return PREVIEW_CHARS


def conversation_tag_limit() -> int:
    """The most characters of a trace tag value that MLflow gives back whole.

    MLflow 3.18.1 stores up to 8,000 (``trace_tags.value`` is ``String(8000)``, and
    ``MAX_TRACE_TAG_VAL_LENGTH = 8000``), but every trace it serves passes through
    ``TraceInfo.to_proto``, which cuts each tag value to ``MAX_CHARS_IN_TRACE_INFO_TAGS_VALUE``
    (4,096): the UI, ``get_trace`` and ``search_traces`` over the REST server all see the cut
    value. GH #418 found six review views stored whole and shown cut at exactly 4,096. The
    smallest of the three is used; ``CONVERSATION_CHARS`` when MLflow cannot be read.
    """
    try:
        from mlflow.store.tracking.dbmodels.models import SqlTraceTag
        from mlflow.tracing.constant import MAX_CHARS_IN_TRACE_INFO_TAGS_VALUE
        from mlflow.utils.validation import MAX_TRACE_TAG_VAL_LENGTH

        return min(SqlTraceTag.value.type.length, MAX_TRACE_TAG_VAL_LENGTH, MAX_CHARS_IN_TRACE_INFO_TAGS_VALUE)
    except (ImportError, AttributeError, TypeError):
        return CONVERSATION_CHARS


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


def request_preview_limit() -> int:
    """The longest ``request_preview`` the tracking store accepts (as ``response_preview_limit``)."""
    try:
        from mlflow.store.tracking.dbmodels.models import SqlTraceInfo
        from mlflow.tracing.constant import TRACE_REQUEST_RESPONSE_PREVIEW_MAX_LENGTH_OSS

        return min(SqlTraceInfo.request_preview.type.length, TRACE_REQUEST_RESPONSE_PREVIEW_MAX_LENGTH_OSS)
    except (ImportError, AttributeError, TypeError):
        return PREVIEW_CHARS


def _clip(text: str, cap: int | None) -> str:
    one = " ".join(text.split())
    return one if cap is None or len(one) <= cap else one[: cap - 1].rstrip() + "…"


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


_PRESSED = {"save": "Save", "not_for_me": "Not for me"}
# Each field's most characters, and whether the picks keep their reasons, tried in turn until
# the preview fits: every step stays visible, shortened, before anything is cut off.
_PREVIEW_LEVELS: tuple[tuple[int | None, bool], ...] = (
    (None, True),
    (300, True),
    (150, True),
    (150, False),
    (80, False),
    (40, False),
)


def _pressed(case: Case, number: int, fallback: str) -> str:
    scripted = case.steps[number - 1] if number <= len(case.steps) else None
    if scripted is None or scripted.press is None:
        return f"_({_clip(fallback, 120)})_"
    return f'_(pressed "{_PRESSED[scripted.press]}" on book {scripted.pick} of step {case.press_target(number - 1)})_'


def _markdown_conversation(record: CaseRecord, case: Case, cap: int | None, reasons: bool) -> str:
    blocks = []
    for number, step in enumerate(record.steps, start=1):
        if step.kind == "press":
            blocks.append(f"**Reader:** {_pressed(case, number, step.text)}")
            continue
        lines = [
            f"**Reader:** {_clip(_without_note(step.text), cap) or '(nothing)'}",
            "",
            f"**Librarian:** {_clip(_without_note(step.reply or ''), cap) or '(no reply)'}",
        ]
        if step.picks:
            lines.append("")
            for position, pick in enumerate(step.picks, start=1):
                line = f"{position}. **{_clip(pick.title, 120)}**"
                if pick.authors:
                    line += f" by {_clip(', '.join(pick.authors), 120)}"
                reason = _clip(_without_note(pick.justification), cap) if reasons and pick.justification else ""
                lines.append(f"{line}: {reason}" if reason else line)
        blocks.append("\n".join(lines))
    skipped = len(case.steps) - len(record.steps)
    if skipped > 0:
        blocks.append(f"_({skipped} later step{'s' if skipped != 1 else ''} not run)_")
    return "\n\n---\n\n".join(blocks)


def case_preview(record: CaseRecord, case: Case, limit: int | None = None) -> str:
    """The conversation as the owner reads it in the review pane and the trace list (``response_preview``).

    Markdown, which is how the pane renders it (a single newline is no line break there): each
    step is ``**Reader:** ...``, a blank line, ``**Librarian:** ...``, then its picks as a
    numbered list ``1. **Title** by Author: reason``; steps are parted by a rule. A button press
    reads as what the reader did. Each text is one paragraph. When it is longer than ``limit``,
    the texts are shortened (closing ``…``) and the reasons dropped, step by step down to a
    floor, so every step still shows; only then is the whole cut with a closing ``…``. The app
    note never appears. The full conversation is in the trace's ``review_evidence`` span.

    Args:
        record: What the case did.
        case: The case, for how many steps it had and what each press was.
        limit: The most characters; the tracking store's ``response_preview`` limit when None.

    Returns:
        The preview. Local only: it holds conversation text and titles.
    """
    limit = response_preview_limit() if limit is None else limit
    preview = ""
    for cap, reasons in _PREVIEW_LEVELS:
        preview = _markdown_conversation(record, case, cap, reasons)
        if len(preview) <= limit:
            return preview
    return _cut(preview, limit)


def case_request_preview(record: CaseRecord, case: Case, limit: int | None = None) -> str:
    """The trace's ``request_preview``: the case, its reader and step count, and the reader's first message.

    Args:
        record: What the case did (unused beyond its case; the first message comes from the case).
        case: The case.
        limit: The most characters; the tracking store's ``request_preview`` limit when None.

    Returns:
        Markdown: ``**Case** <id> · **reader** <key> · N steps``, a blank line, ``**Reader:** <first message>``.
    """
    limit = request_preview_limit() if limit is None else limit
    count = len(case.steps)
    head = f"**Case** {case.id} · **reader** {case.reader} · {count} step{'s' if count != 1 else ''}"
    first = next((step.say for step in case.steps if step.say is not None), None)
    if first is None:
        return _cut(head, limit)
    prefix = f"{head}\n\n**Reader:** "
    return _cut(prefix + _clip(first, max(limit - len(prefix), 1)), limit)


def case_conversation(record: CaseRecord, case: Case) -> str:
    """The conversation as plain lines, cut to what a trace tag can hold (``eval.conversation``).

    Each step is ``Reader: ...``, ``Librarian: ...`` and then its picks as
    ``1. Title by Author: reason``, with a blank line between steps. The app note never appears.
    Cut with a closing ``…``.
    """
    return _plain_conversation(record, case, conversation_tag_limit())


def _plain_conversation(record: CaseRecord, case: Case, limit: int) -> str:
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
    return _cut("\n\n".join(blocks), limit)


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

    The route (``/#/experiments/<id>/traces?selectedEvaluationId=<trace>``) was checked in a
    browser on MLflow 3.18.1 on 2026-12-16 (it opens the trace, as ``run_link``'s route opens the
    run); a different server version may route differently.

    Args:
        tracking_uri: ``MLFLOW_TRACKING_URI``.
        experiment_id: The experiment's id.
        trace_id: The trace's id.

    Returns:
        The link, or None.
    """
    server = _server(tracking_uri)
    return None if server is None else f"{server}/#/experiments/{experiment_id}/traces?selectedEvaluationId={trace_id}"


def queue_link(tracking_uri: str, experiment_id: str, queue_id: str) -> str | None:
    """The MLflow UI page of a review queue, or None when the tracking URI is not an HTTP server.

    The route (the experiment's ``review-queue`` tab with ``selectedQueueId``) is read from the
    UI bundle shipped with MLflow 3.18.1; a different server version may route differently.

    Args:
        tracking_uri: ``MLFLOW_TRACKING_URI``.
        experiment_id: The experiment's id.
        queue_id: The review queue's id.

    Returns:
        ``<server>/#/experiments/<id>/review-queue?selectedQueueId=<queue>``, or None.
    """
    server = _server(tracking_uri)
    return None if server is None else f"{server}/#/experiments/{experiment_id}/review-queue?selectedQueueId={queue_id}"
