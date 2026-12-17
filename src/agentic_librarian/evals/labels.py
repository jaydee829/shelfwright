"""The owner's labels: label schemas and a review queue in MLflow, and how far the judges agree with them.

A judge's score is trusted only once it has been checked against the owner's own answers
(design, section 5: "A rubric is trusted only after it agrees with the owner's labels on a
labelled sample"). This module sets that up and measures it.

What MLflow provides (verified in the installed 3.18.1, not only in its documentation):
``mlflow.genai.label_schemas`` and ``mlflow.genai.review_queues`` are experimental since 3.14.
Off Databricks they are managed in the tracking store itself (``TracingClient`` calls into
``SqlAlchemyStore``; the same calls exist on the REST server), so a sqlite store, Postgres and
the open-source server all take them. A label schema named ``judge.<rubric>`` is the key under
which the review UI writes the owner's answer: a ``HUMAN`` feedback of that name whose value is
the chosen option string, with the owner's optional comment as its rationale. A review queue
holds trace ids; the UI shows every question of the queue on each trace.

The feedback rules (which verdict counts, which label is the latest, which label is stale)
live in ``verdicts``. Answer in the queue, not by overriding the judge's feedback in the trace
view: an override of a JUDGE assessment marks the judge's feedback invalid, so the judge pass
would judge that trace again and the report would count the label as having no verdict.
Privacy: nothing here prints or logs a rationale, a comment, a title or a case id. The owner's
comments and the judge's reasons stay on the traces in MLflow; counts are all that leave.

Like ``report.py`` this module imports MLflow only inside the functions that use it.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from agentic_librarian.evals import review
from agentic_librarian.evals.constants import REAL_READERS
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.rubrics import Rubric
from agentic_librarian.evals.verdicts import FEEDBACK_PREFIX, LABEL_OPTIONS, JudgeContext

if TYPE_CHECKING:
    from agentic_librarian.evals.report import CaseResult

# Where the design leaves the numbers open (it says only "a labelled sample" and "the agreement
# rate is reported beside every judge score, with the sample size", with a first pass of about
# 40 cases), the plan's Global Constraints fix them: a judge is "checked" at 10 comparable
# labels and 80% agreement. The 80% is the plan's own call, for the owner to change here.
TRUST_MIN_LABELS = 10
TRUST_MIN_AGREEMENT = 0.8

QUEUE_PREFIX = "label-"
PREFERENCE_NAME = "owner.preference"
PREFERENCE_OPTIONS = ("candidate better", "same", "base better")
# MLflow's limit on a label schema's instruction (label_schemas.validation.INSTRUCTION_MAX_LENGTH).
INSTRUCTION_MAX = 1000
_ALREADY_EXISTS = "RESOURCE_ALREADY_EXISTS"
_VERDICT_ORDER: tuple[bool | None, ...] = (True, False, None)


# --- label schemas ----------------------------------------------------------------------------


def _instruction(text: str) -> str:
    return text if len(text) <= INSTRUCTION_MAX else text[: INSTRUCTION_MAX - 1] + "…"


def _ensure_schema(experiment_id: str, name: str, options: Sequence[str], instruction: str) -> str:
    from mlflow.genai.label_schemas import (
        InputCategorical,
        create_label_schema,
        list_label_schemas,
        update_label_schema,
    )

    wanted = InputCategorical(options=list(options))
    instruction = _instruction(instruction)
    token: str | None = None
    while True:
        page = list_label_schemas(experiment_id, page_token=token)
        for schema in page:
            if schema.name == name:
                if schema.instruction != instruction or schema.input != wanted or not schema.enable_comment:
                    update_label_schema(schema.schema_id, instruction=instruction, enable_comment=True, input=wanted)
                return str(schema.schema_id)
        token = page.token
        if not token:
            break
    created = create_label_schema(
        name, type="feedback", input=wanted, instruction=instruction, enable_comment=True, experiment_id=experiment_id
    )
    return str(created.schema_id)


def ensure_label_schemas(rubrics: Mapping[str, Rubric], experiment_id: str) -> dict[str, str]:
    """One feedback label schema per rubric, named exactly as the judge's feedback.

    A schema that already exists is reused, and brought up to the rubric's current question.
    The input is a single choice of yes, no or cannot tell, with a comment box. The review UI
    writes the owner's answer as HUMAN feedback of the schema's name, which is how the answer
    lands beside ``judge.<rubric>`` on the trace.

    Args:
        rubrics: The rubrics by name.
        experiment_id: The experiment the traces are in (schemas are scoped to it).

    Returns:
        Each schema's name (``judge.<rubric>``) to its MLflow schema id.
    """
    return {
        FEEDBACK_PREFIX + name: _ensure_schema(experiment_id, FEEDBACK_PREFIX + name, LABEL_OPTIONS, rubric.question)
        for name, rubric in rubrics.items()
    }


def ensure_preference_schema(experiment_id: str, comparison: str) -> str:
    """The ``owner.preference`` schema: which of two runs' answers to a case the owner prefers.

    Args:
        experiment_id: The experiment.
        comparison: The comparison's name, written into the question so the owner sees it.

    Returns:
        The schema id.
    """
    instruction = (
        f"Comparison {comparison}: set this on the CANDIDATE run's trace while reading it beside its base run's"
        " trace of the same case."
    )
    return _ensure_schema(experiment_id, PREFERENCE_NAME, PREFERENCE_OPTIONS, instruction)


# --- the sample -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """One judged (trace, rubric) pair the owner could label.

    Attributes:
        trace_id: The case's trace.
        rubric: The rubric's name.
        verdict: The judge's counting verdict: True yes, False no, None cannot tell.
        reader: The case's reader (a persona, or ``reader_a`` / ``reader_b``).
    """

    trace_id: str
    rubric: str
    verdict: bool | None
    reader: str


def choose_sample(candidates: Iterable[Candidate], n: int, seed: int = 0) -> list[str]:
    """The traces to label: spread over rubrics, over the judge's verdicts and over readers.

    The rule, exactly. Candidates are sorted by (rubric, trace id) and each rubric's candidates
    are split by verdict (yes, no, cannot tell) and shuffled with ``random.Random(seed)``, so
    the result depends on the seed and the set of candidates, not on the order they came in.
    Then, until ``n`` distinct traces are chosen or no candidate is left: take the rubrics in
    name order, one turn each; on its turn a rubric takes the next verdict group in the
    rotation yes, no, cannot tell (an empty group is skipped) and from it the first not yet
    chosen trace whose reader has the fewest chosen traces so far. A trace judged on several
    rubrics is chosen once and serves each of them. When fewer than ``n`` traces carry a
    candidate, all of them are chosen.

    Args:
        candidates: Judged (trace, rubric) pairs, each with a counting verdict.
        n: How many traces to choose at most.
        seed: The shuffle seed.

    Returns:
        The chosen trace ids, in the order chosen.
    """
    rng = random.Random(seed)
    groups: dict[str, dict[bool | None, list[Candidate]]] = {}
    for candidate in sorted(candidates, key=lambda c: (c.rubric, c.trace_id)):
        groups.setdefault(candidate.rubric, {v: [] for v in _VERDICT_ORDER})[candidate.verdict].append(candidate)
    for by_verdict in groups.values():
        for group in by_verdict.values():
            rng.shuffle(group)
    turn = dict.fromkeys(groups, 0)
    chosen: list[str] = []
    readers: Counter[str] = Counter()
    progressed = True
    while len(chosen) < n and progressed:
        progressed = False
        for rubric in sorted(groups):
            if len(chosen) >= n:
                break
            for step in range(len(_VERDICT_ORDER)):
                verdict = _VERDICT_ORDER[(turn[rubric] + step) % len(_VERDICT_ORDER)]
                group = [c for c in groups[rubric][verdict] if c.trace_id not in chosen]
                groups[rubric][verdict] = group
                if group:
                    pick = min(group, key=lambda c: readers[c.reader])  # min keeps the shuffled order on ties
                    chosen.append(pick.trace_id)
                    readers[pick.reader] += 1
                    turn[rubric] = (turn[rubric] + step + 1) % len(_VERDICT_ORDER)
                    progressed = True
                    break
    return chosen


@dataclass(frozen=True)
class LabelQueue:
    """A review queue the owner labels in.

    Attributes:
        name: The queue's name, ``label-<date>``.
        queue_id: MLflow's id of the queue.
        experiment_id: The experiment it belongs to.
        requested: How many traces were asked for.
        queued: How many traces this call chose (fewer than requested when fewer were judged).
        by_rubric: Per rubric, how many of the chosen traces carry a counting verdict of it.
        link: The queue's page in the MLflow UI; None when the tracking store has no UI.
        schema_names: The questions the queue asks (label schema names).
        trace_ids: The chosen traces. Local use only; commands print counts, not these.
    """

    name: str
    queue_id: str
    experiment_id: str
    requested: int
    queued: int
    by_rubric: dict[str, int]
    link: str | None
    schema_names: tuple[str, ...] = ()
    trace_ids: tuple[str, ...] = field(default=(), repr=False)


def queue_name(today: date, comparison: str | None = None) -> str:
    """The queue's name: ``label-<date>``, with ``-<comparison>`` when one is given.

    MLflow fixes a queue's questions once it holds items, so a comparison's queue (which also
    asks ``owner.preference``) must not be the day's plain queue.
    """
    base = f"{QUEUE_PREFIX}{today.isoformat()}"
    return base if comparison is None else f"{base}-{comparison}"


def _experiment_of(run_ids: Sequence[str]) -> str:
    import mlflow

    experiments = {mlflow.get_run(run_id).info.experiment_id for run_id in run_ids}
    if len(experiments) != 1:
        raise EvalInputError("the runs must all be in one experiment: labels and the queue are scoped to it")
    return experiments.pop()


def _already_labelled(result: CaseResult, rubric: str) -> bool:
    name = FEEDBACK_PREFIX + rubric
    # A stale label answered an older verdict's question, so its trace may be asked again.
    return name in result.labels and name not in result.stale_labels


def _candidates(run_ids: Sequence[str], rubrics: Mapping[str, Rubric], model: str) -> list[tuple[Candidate, str]]:
    from agentic_librarian.evals import report

    context = JudgeContext(rubrics=rubrics, model=model)
    found = []
    for run_id in run_ids:
        for result in report.read_repeat(run_id, context).cases:
            for name in rubrics:
                feedback_name = FEEDBACK_PREFIX + name
                if feedback_name not in result.scores or feedback_name in result.errors:
                    continue
                if _already_labelled(result, name):
                    continue
                verdict = result.scores[feedback_name]
                if verdict is not None and not isinstance(verdict, bool):
                    continue
                found.append((Candidate(result.trace_id, name, verdict, result.case.reader), name))
    return found


def queue_for_labelling(
    run_ids: Sequence[str],
    rubrics: Mapping[str, Rubric],
    n: int = 40,
    seed: int = 0,
    *,
    model: str,
    comparison: str | None = None,
    today: date | None = None,
) -> LabelQueue:
    """Put a sample of judged traces into a review queue for the owner to label.

    Which traces: those carrying a COUNTING judge verdict (``verdicts``: the current rubric
    version and file, the pinned model, error-free) for a rubric the owner has not yet labelled
    on that trace; a trace without one is never queued, a real reader's trace included. They
    are chosen by ``choose_sample`` (spread over rubrics, over yes / no / cannot tell and over
    readers). When fewer than ``n`` traces qualify all are queued and ``queued`` says how many.
    A label made before the earliest counting verdict of its rubric on the trace is stale
    (``verdicts``) and does not exclude the trace. The queue is ``label-<date>`` (with
    ``-<comparison>`` when one is given); it is reused, and added to, when it exists with
    exactly the wanted questions. It carries every judge schema, and ``owner.preference`` too
    when ``comparison`` is given. MLflow fixes a queue's questions once it has items, so an
    existing queue with other questions is refused before anything is added. The
    UI asks every question of the queue on each trace; an answer on a rubric the judge did
    not judge there is simply not compared.

    Args:
        run_ids: The judged runs.
        rubrics: The rubrics by name.
        n: How many traces at most.
        seed: The sampling seed.
        model: The pinned judge model (``JudgeSettings.model``).
        comparison: A comparison name; adds the ``owner.preference`` schema.
        today: The date in the queue's name; today (UTC) when None.

    Returns:
        The queue and what went into it.

    Raises:
        EvalInputError: If the runs are not all in one experiment, or the day's queue exists
            with other questions than the wanted ones.
    """
    import mlflow
    from mlflow.exceptions import MlflowException
    from mlflow.genai.review_queues import add_items_to_review_queue, create_review_queue, get_review_queue

    experiment_id = _experiment_of(run_ids)
    pairs = _candidates(run_ids, rubrics, model)
    chosen = choose_sample([candidate for candidate, _ in pairs], n, seed)
    wanted = ensure_label_schemas(rubrics, experiment_id)
    if comparison is not None:
        wanted[PREFERENCE_NAME] = ensure_preference_schema(experiment_id, comparison)
    schema_ids = list(wanted.values())
    name = queue_name(today or datetime.now(UTC).date(), comparison)
    try:
        queue = create_review_queue(name, queue_type="custom", schema_ids=schema_ids, experiment_id=experiment_id)
    except MlflowException as error:
        if error.error_code != _ALREADY_EXISTS:
            raise
        queue = get_review_queue(name=name, experiment_id=experiment_id)
        have = set(queue.schema_ids)
        if have != set(schema_ids):
            missing = [question for question, schema_id in wanted.items() if schema_id not in have]
            extra = len(have - set(schema_ids))
            raise EvalInputError(
                f"review queue {name} already exists and its questions are fixed once it holds items; it lacks"
                f" {', '.join(missing) or 'none of the wanted ones'}"
                + (f" and asks {extra} question(s) not wanted now" if extra else "")
                + ". Use a different --comparison name, or label on another day."
            ) from None
    if chosen:
        add_items_to_review_queue(queue.queue_id, item_ids=chosen)
    picked = set(chosen)
    by_rubric = Counter(rubric for candidate, rubric in pairs if candidate.trace_id in picked)
    return LabelQueue(
        name=name,
        queue_id=queue.queue_id,
        experiment_id=experiment_id,
        requested=n,
        queued=len(chosen),
        by_rubric=dict(sorted(by_rubric.items())),
        link=review.queue_link(mlflow.get_tracking_uri(), experiment_id, queue.queue_id),
        schema_names=tuple(wanted),
        trace_ids=tuple(chosen),
    )


# --- agreement --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Agreement:
    """How far one judge agrees with the owner's labels.

    Attributes:
        rubric: The rubric's name (or its feedback name when read from a report).
        labelled: Labels set against a counting verdict: comparable ones plus cannot-tell ones.
        agreed: Comparable pairs where the owner and the judge gave the same answer.
        cannot_tell: Pairs where the owner or the judge said cannot tell; in neither the
            numerator nor the denominator of the rate.
        confusion: Comparable pairs counted by (the owner's label, the judge's verdict).
        no_verdict: Labels on traces with no counting verdict for the rubric; not compared.
        unreadable: Labels whose value is not yes, no or cannot tell; not compared.
        real_reader_labels: Of ``labelled``, those on a real reader's case: a count only.
        stale: Labels made before the earliest counting verdict they would be compared with
            (they answered an older question); never compared.
    """

    rubric: str
    labelled: int = 0
    agreed: int = 0
    cannot_tell: int = 0
    confusion: dict[tuple[bool, bool], int] = field(default_factory=dict)
    no_verdict: int = 0
    unreadable: int = 0
    real_reader_labels: int = 0
    stale: int = 0

    @property
    def comparable(self) -> int:
        """Labels where both sides said yes or no."""
        return self.labelled - self.cannot_tell

    @property
    def rate(self) -> float | None:
        """Agreed over comparable; None when no pair is comparable."""
        return self.agreed / self.comparable if self.comparable else None

    @property
    def trusted(self) -> bool:
        """At least ``TRUST_MIN_LABELS`` comparable labels at ``TRUST_MIN_AGREEMENT`` or more.

        Cannot-tell pairs do not count toward the sample: ten labels of which eight are cannot
        tell check nothing.
        """
        return self.rate is not None and self.comparable >= TRUST_MIN_LABELS and self.rate >= TRUST_MIN_AGREEMENT

    def describe(self, where: str = "") -> str:
        """One line for the run report: the rate and sample size, or why the judge is unchecked.

        Args:
            where: Text after the label count saying what was counted, e.g. " in this experiment".
        """
        count = self.comparable
        noun = ("label" if count == 1 else "labels") + where
        extra = f" ({self.cannot_tell} cannot tell)" if self.cannot_tell else ""
        if self.trusted:
            return f"agreement {self.rate:.0%} on {count} {noun} (checked){extra}"
        if self.rate is not None and count >= TRUST_MIN_LABELS:
            return f"unchecked: agreement {self.rate:.0%} on {count} {noun}, below {TRUST_MIN_AGREEMENT:.0%}{extra}"
        return f"unchecked: {count} {noun}{extra}"


def _tally(name: str, results: Iterable[CaseResult], rubric: str) -> Agreement:
    feedback_name = FEEDBACK_PREFIX + name
    labelled = agreed = cannot_tell = no_verdict = unreadable = real = stale = 0
    confusion: Counter[tuple[bool, bool]] = Counter()
    for result in results:
        if feedback_name not in result.labels:
            continue
        if feedback_name in result.stale_labels:
            stale += 1
            continue
        label = result.labels[feedback_name]
        if label is not None and not isinstance(label, bool):
            unreadable += 1
            continue
        if feedback_name not in result.scores or feedback_name in result.errors:
            no_verdict += 1
            continue
        labelled += 1
        real += result.case.reader in REAL_READERS
        verdict = result.scores[feedback_name]
        if label is None or verdict is None:
            cannot_tell += 1
            continue
        confusion[(label, bool(verdict))] += 1
        agreed += label == bool(verdict)
    return Agreement(
        rubric=rubric,
        labelled=labelled,
        agreed=agreed,
        cannot_tell=cannot_tell,
        confusion=dict(confusion),
        no_verdict=no_verdict,
        unreadable=unreadable,
        real_reader_labels=real,
        stale=stale,
    )


def agreement_from_results(
    results: Iterable[CaseResult], rubrics: Mapping[str, Rubric]
) -> tuple[dict[str, Agreement], list[str]]:
    """Agreement per rubric over cases read back, and the label names that match no rubric.

    Args:
        results: Case results read with the judge context (so ``scores`` hold counting
            verdicts only) and their labels.
        rubrics: The rubrics by name.

    Returns:
        Agreement by rubric name (a rubric with no label gets an empty one), and the sorted
        HUMAN feedback names that are neither ``judge.<rubric>`` of a rubric nor
        ``owner.preference``.
    """
    held = list(results)
    known = {FEEDBACK_PREFIX + name for name in rubrics} | {PREFERENCE_NAME}
    unmatched = sorted({name for result in held for name in result.labels} - known)
    return {name: _tally(name, held, name) for name in rubrics}, unmatched


def agreement_by_name(results: Iterable[CaseResult]) -> dict[str, Agreement]:
    """Agreement per judge feedback name found in the results (for the run report).

    Args:
        results: Case results read with the judge context.

    Returns:
        ``judge.<rubric>`` to its agreement, for every judge name seen as a score or a label.
    """
    held = list(results)
    names = {
        name[len(FEEDBACK_PREFIX) :]
        for result in held
        for name in (*result.scores, *result.labels)
        if name.startswith(FEEDBACK_PREFIX)
    }
    return {FEEDBACK_PREFIX + name: _tally(name, held, FEEDBACK_PREFIX + name) for name in sorted(names)}


def measure_agreement(
    run_ids: Sequence[str], rubrics: Mapping[str, Rubric], *, model: str, these_runs_only: bool = False
) -> tuple[dict[str, Agreement], list[str], int]:
    """``agreement`` and how many experiment traces were skipped as unreadable.

    Args:
        run_ids: The judged runs; their experiment(s) are read unless ``these_runs_only``.
        rubrics: The rubrics by name.
        model: The pinned judge model; only verdicts that count are compared.
        these_runs_only: Count only the traces of the given runs (read strictly, none skipped).

    Returns:
        Agreement by rubric name, the unmatched label names, and the skipped-trace count.
    """
    from agentic_librarian.evals import report

    context = JudgeContext(rubrics=rubrics, model=model)
    skipped = 0
    if these_runs_only:
        results = [result for run_id in run_ids for result in report.read_repeat(run_id, context).cases]
    else:
        import mlflow

        results = []
        for experiment in sorted({mlflow.get_run(run_id).info.experiment_id for run_id in run_ids}):
            found, count = report.read_experiment(experiment, context)
            results += found
            skipped += count
    return (*agreement_from_results(results, rubrics), skipped)


def agreement(
    run_ids: Sequence[str], rubrics: Mapping[str, Rubric], *, model: str, these_runs_only: bool = False
) -> tuple[dict[str, Agreement], list[str]]:
    """Measure how far each judge agrees with the owner.

    Trust is a property of the rubric, so by default every trace of the runs' experiment
    counts that carries a comparable label (not stale) and a counting verdict (``verdicts``).
    Traces of the experiment that cannot be read are skipped; ``measure_agreement`` says how many.

    Args:
        run_ids: The judged runs; their experiment(s) are read unless ``these_runs_only``.
        rubrics: The rubrics by name.
        model: The pinned judge model; only verdicts that count are compared.
        these_runs_only: Count only the traces of the given runs.

    Returns:
        Agreement by rubric name, and the HUMAN feedback names that match no rubric.
    """
    found, unmatched, _ = measure_agreement(run_ids, rubrics, model=model, these_runs_only=these_runs_only)
    return found, unmatched


def preferences(run_ids: Sequence[str]) -> Counter[str]:
    """How often the owner chose each answer on ``owner.preference``.

    Args:
        run_ids: The runs whose traces carry the preferences (normally the candidate's).

    Returns:
        Counts per option; an answer that is not one of ``PREFERENCE_OPTIONS`` is not counted.
    """
    from agentic_librarian.evals import report

    return count_preferences(result for run_id in run_ids for result in report.read_repeat(run_id).cases)


def count_preferences(results: Iterable[CaseResult]) -> Counter[str]:
    """``preferences`` over case results already read back.

    Args:
        results: The case results (their ``labels``).

    Returns:
        Counts per option; an answer that is not one of ``PREFERENCE_OPTIONS`` is not counted.
    """
    counts: Counter[str] = Counter()
    for result in results:
        choice = result.labels.get(PREFERENCE_NAME)
        if isinstance(choice, str) and choice in PREFERENCE_OPTIONS:
            counts[choice] += 1
    return counts


def format_table(found: Mapping[str, Agreement], unmatched: Sequence[str]) -> str:
    """The agreement per judge as text: counts and names of rubrics and labels only.

    Args:
        found: Agreement by rubric name.
        unmatched: Label names that match no rubric.

    Returns:
        A block per judge, then the unmatched label names; no case, reason or comment appears,
        and the real readers' cases are only a count.
    """

    def plural(count: int, noun: str) -> str:
        return f"{count} {noun}{'' if count == 1 else 's'}"

    lines = []
    for name, row in found.items():
        rate = "n/a" if row.rate is None else f"{row.rate:.1%}"
        confusion = ", ".join(
            f"owner {'yes' if owner else 'no'} / judge {'yes' if judge else 'no'}: {row.confusion.get((owner, judge), 0)}"
            for owner in (True, False)
            for judge in (True, False)
        )
        lines += [
            f"{FEEDBACK_PREFIX}{name}: {row.describe()}",
            f"  {plural(row.comparable, 'label')} compared, {row.agreed} agreed (rate {rate});"
            f" {row.cannot_tell} cannot tell (in neither count); {row.no_verdict} without a counting judge verdict;"
            f" {row.unreadable} unreadable; {row.stale} stale (made before the verdict they would be compared with)",
            f"  of the labelled cases, real readers' cases: {row.real_reader_labels}",
            f"  {confusion}",
        ]
    lines += ["", f"Checked means at least {TRUST_MIN_LABELS} compared labels at {TRUST_MIN_AGREEMENT:.0%} or more."]
    lines += ["", "Labels whose name matches no rubric:"]
    lines += [f"- {name}" for name in unmatched] or ["- none"]
    return "\n".join(lines)


__all__ = [
    "PREFERENCE_NAME",
    "PREFERENCE_OPTIONS",
    "TRUST_MIN_AGREEMENT",
    "TRUST_MIN_LABELS",
    "Agreement",
    "Candidate",
    "LabelQueue",
    "agreement",
    "agreement_by_name",
    "agreement_from_results",
    "choose_sample",
    "count_preferences",
    "ensure_label_schemas",
    "ensure_preference_schema",
    "format_table",
    "preferences",
    "queue_for_labelling",
    "queue_name",
]
