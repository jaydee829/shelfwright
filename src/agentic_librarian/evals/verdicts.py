"""Which feedback on a trace is a judge's verdict that counts, and which is the owner's label.

A case trace can carry several ``judge.<rubric>`` feedbacks (a re-run, an edited rubric file,
another judge model: MLflow keeps every one) and the owner's own feedback of the same names.
The report, the agreement measure and the labelling sample all read them through here, so
they agree on one rule:

* A verdict COUNTS for a rubric when it is ``LLM_JUDGE`` feedback named ``judge.<rubric>``,
  without an error, from the judge model in the current settings (source id
  ``claude:<model>``), carrying the rubric's current ``rubric_version`` and ``rubric_sha256``
  and the current ``prompt_format`` (``rubrics.PROMPT_FORMAT_VERSION``: how the prompt around
  the rubric was assembled). A verdict without ``prompt_format`` does not count. Of several
  that count, the latest by ``judged_at`` wins (the assessment's creation time when
  ``judged_at`` is missing or unreadable); a tie is broken by creation time, then id. The
  judge pass asks the same rule (``counts_as_verdict``) whether a pair is already judged.
* An error feedback is a scorer error only when it is the current judge's at the current
  rubric AND no verdict counts for that rubric on the trace.
* Anything else from the judge (another version, file or model; a rubric no file defines)
  is "uncounted": it stays on the trace and is never shown as a score.
* Feedback of a RETIRED name (``RETIRED``) stays on its trace. Nothing asks for more of it, no
  score or agreement reads it, and whoever finds some says that it is retired.
* The owner's feedback is ``HUMAN`` feedback; the latest per name is the label. It is never
  a score. A label is STALE, and never compared with a verdict, when it was created before the
  ``judged_at`` of the EARLIEST counting verdict of that rubric on that trace: the owner then
  answered the question of an older rubric version or file (the schema name ``judge.<rubric>``
  does not change with the version). Residual: a label made after a re-judge at the same
  version, answering from memory of an older rationale, cannot be told apart.

Imports MLflow only inside the functions that need it, like ``report.py``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from agentic_librarian.evals.rubrics import PROMPT_FORMAT_VERSION, Rubric

FEEDBACK_PREFIX = "judge."
SOURCE_PREFIX = "claude:"
YES = "yes"
NO = "no"
CANNOT_TELL = "cannot tell"
LABEL_OPTIONS = (YES, NO, CANNOT_TELL)

# Feedback names the suite asked for once, and since when and why it does not. Older traces carry them.
RETIRED: Mapping[str, str] = {
    "judge.customized": (
        "retired on 2026-12-28 (GH #193): it said yes when the books were like the reader's earlier ones, which"
        " pulls against docs/purpose.md"
    ),
    "owner.preference": "retired on 2026-12-28 (GH #193): it never showed the two answers side by side",
}


@dataclass(frozen=True)
class JudgeContext:
    """What makes a verdict current: the rubric files as loaded now and the judge model in the settings.

    Attributes:
        rubrics: The current rubrics by name.
        model: The pinned judge model (``JudgeSettings.model``).
    """

    rubrics: Mapping[str, Rubric]
    model: str


@dataclass(frozen=True)
class JudgeReading:
    """One trace's judge feedback, sorted by the trust rule.

    Attributes:
        verdicts: The counting verdict per feedback name (``judge.<rubric>``).
        errors: Feedback names whose only current judge feedback is an error.
        uncounted: Feedback names with judge feedback that counts for nothing.
        first_judged: Per name, when its earliest counting verdict was judged.
    """

    verdicts: Mapping[str, Any]
    errors: frozenset[str]
    uncounted: frozenset[str]
    first_judged: Mapping[str, datetime] = field(default_factory=dict)


def _source_type(assessment: Any) -> str:
    source = assessment.source
    return "" if source is None else str(source.source_type)


def _is_current(assessment: Any, rubric: Rubric, model: str) -> bool:
    metadata = assessment.metadata or {}
    return (
        assessment.source.source_id == SOURCE_PREFIX + model
        and metadata.get("rubric_version") == str(rubric.version)
        and metadata.get("rubric_sha256") == rubric.sha256
        and metadata.get("prompt_format") == str(PROMPT_FORMAT_VERSION)
    )


def counts_as_verdict(assessment: Any, rubric: Rubric, model: str) -> bool:
    """Whether one feedback is a verdict that counts for ``rubric`` (the rule in the module docstring).

    Args:
        assessment: A feedback assessment of the trace (any name, any source).
        rubric: The rubric as loaded now.
        model: The pinned judge model.

    Returns:
        True for error-free ``LLM_JUDGE`` feedback named ``judge.<rubric>`` at the current
        rubric version, rubric file, judge model and prompt format.
    """
    return (
        _source_type(assessment) == "LLM_JUDGE"
        and assessment.name == FEEDBACK_PREFIX + rubric.name
        and assessment.feedback.error is None
        and _is_current(assessment, rubric, model)
    )


def has_counting_verdict(assessments: Iterable[Any], rubric: Rubric, model: str) -> bool:
    """Whether any of a trace's feedback is a verdict that counts for ``rubric``: the judge pass's "already judged".

    Args:
        assessments: The trace's feedback assessments.
        rubric: The rubric as loaded now.
        model: The pinned judge model.

    Returns:
        True when one of them passes ``counts_as_verdict``.
    """
    return any(counts_as_verdict(assessment, rubric, model) for assessment in assessments)


def _when(assessment: Any) -> datetime:
    stamp = (assessment.metadata or {}).get("judged_at")
    if stamp:
        try:
            parsed = datetime.fromisoformat(stamp)
        except ValueError:
            parsed = None
        if parsed is not None:
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return datetime.fromtimestamp((assessment.create_time_ms or 0) / 1000, UTC)


def _order(assessment: Any) -> tuple[datetime, int, str]:
    return _when(assessment), assessment.create_time_ms or 0, assessment.assessment_id or ""


def label_is_stale(label: Any, first_judged: datetime | None) -> bool:
    """Whether an owner's label was made before the earliest counting verdict it would be compared with.

    Args:
        label: The owner's (HUMAN) assessment.
        first_judged: ``JudgeReading.first_judged`` for its name; None when no verdict counts.

    Returns:
        True when the label's creation time precedes ``first_judged``.
    """
    if first_judged is None:
        return False
    return datetime.fromtimestamp((label.create_time_ms or 0) / 1000, UTC) < first_judged


def read_judge_feedback(assessments: Iterable[Any], context: JudgeContext | None) -> JudgeReading:
    """Sort a trace's ``LLM_JUDGE`` feedback by the trust rule.

    Args:
        assessments: The trace's feedback assessments (any sources; others are ignored).
        context: The current rubrics and judge model; None when the rubric files could not
            be loaded, when every judge feedback is uncounted rather than guessed at.

    Returns:
        The counting verdicts, the names that are scorer errors and the names left uncounted.
    """
    current: dict[str, list[Any]] = {}
    current_errors: set[str] = set()
    uncounted: set[str] = set()
    for assessment in assessments:
        if _source_type(assessment) != "LLM_JUDGE":
            continue
        if not assessment.name.startswith(FEEDBACK_PREFIX):
            uncounted.add(assessment.name)  # judge feedback under a name no rubric can have
            continue
        rubric = None if context is None else context.rubrics.get(assessment.name[len(FEEDBACK_PREFIX) :])
        if rubric is None or context is None or not _is_current(assessment, rubric, context.model):
            uncounted.add(assessment.name)
        elif assessment.feedback.error is not None:
            current_errors.add(assessment.name)
        else:
            current.setdefault(assessment.name, []).append(assessment)
    verdicts = {name: max(found, key=_order) for name, found in current.items()}
    first = {name: min(_when(a) for a in found) for name, found in current.items()}
    # A name with a counting verdict is shown by it; the older uncounted ones need no warning
    # beside a verdict that is there, but they stay uncounted when nothing counts.
    return JudgeReading(
        verdicts=verdicts,
        errors=frozenset(current_errors - set(verdicts)),
        uncounted=frozenset(uncounted - set(verdicts) - current_errors),
        first_judged=first,
    )


_BOOK_VALUES: Mapping[str, bool | None] = {"yes": True, "no": False, "cannot_tell": None}


def book_verdicts(raw: Any) -> dict[str, bool | None] | None:
    """Each book's verdict from a book-by-book verdict's ``books`` metadata (``judging.format_books``).

    Args:
        raw: The metadata value, e.g. ``"1.1=yes;1.2=cannot_tell"``.

    Returns:
        Book id to True (yes), False (no) or None (cannot tell); None when there is no such value or it cannot be
        read whole (an empty one, a book twice, a word that is not a verdict), so that no book is counted from it.
    """
    if not isinstance(raw, str) or not raw:
        return None
    books: dict[str, bool | None] = {}
    for entry in raw.split(";"):
        book, equals, word = entry.partition("=")
        if not equals or not book or book in books or word not in _BOOK_VALUES:
            return None
        books[book] = _BOOK_VALUES[word]
    return books


def label_value(raw: Any) -> bool | str | None:
    """The owner's answer as a value: yes True, no False, cannot tell None; other text as written.

    Args:
        raw: The HUMAN feedback's value (what the review UI stored: the chosen option).

    Returns:
        The value; a string that is not a yes / no / cannot tell option is returned unchanged
        (stripped), so a preference such as "same" survives.
    """
    if raw is None or isinstance(raw, bool):
        return raw
    text = " ".join(str(raw).split())
    lowered = text.lower()
    if lowered == YES:
        return True
    if lowered == NO:
        return False
    if lowered == CANNOT_TELL:
        return None
    return text


def latest_human(assessments: Iterable[Any]) -> dict[str, Any]:
    """The latest HUMAN feedback per name.

    Args:
        assessments: The trace's feedback assessments.

    Returns:
        Name to the owner's latest assessment (latest by last update, then creation); feedback
        carrying an error is skipped.
    """
    latest: dict[str, Any] = {}
    for assessment in assessments:
        if _source_type(assessment) != "HUMAN" or assessment.feedback.error is not None:
            continue
        stamp = (assessment.last_update_time_ms or 0, assessment.create_time_ms or 0)
        held = latest.get(assessment.name)
        if held is None or stamp >= (held.last_update_time_ms or 0, held.create_time_ms or 0):
            latest[assessment.name] = assessment
    return latest
