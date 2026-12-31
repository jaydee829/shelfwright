"""Summarise eval runs: pass rates per scorer and per tag, spread across repeats, cost and speed.

``summarise`` reads each MLflow run back (one run per repeat, as ``suite.run_suite`` logs
them): for every trace of the run, the case (the ``case`` expectation), the record (the
root span's outputs) and each scorer's feedback. ``summarise_repeats`` does the counting
on what was read, and ``to_markdown`` writes it down.

Counting rules: a scorer value of True passes and False fails; None is "not checkable"; a
feedback carrying an error is a "scorer error", never a pass or a fail; a number (a rate
scorer) is averaged. The pass rate is passes over checkable (passes plus fails) and is
None, shown as "n/a", when nothing was checkable. The spread is the lowest and highest
per-repeat pass rate.

Where the scores come from: code scorers' feedback, and a judge's feedback only when it
counts (``verdicts``: the current rubric version and file, the pinned judge model, the latest
of several). The owner's own feedback (``HUMAN``) is never a score; it is read as labels and
set against the judge's verdicts as an agreement measure (``labels``).

The real readers' cases count in every total, but the markdown names no title, author,
work id or case id of theirs.

Like ``suite.py`` this module imports MLflow only inside ``summarise``.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path
from typing import Any

from agentic_librarian.core import claude_models
from agentic_librarian.core.search_log import is_rerouted
from agentic_librarian.evals import constants, money
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.config import Prices, calls_usd, errored_message_steps, load_prices, text_sha256
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.evidence import EVIDENCE_SPAN
from agentic_librarian.evals.ideas_report import ideas_markdown
from agentic_librarian.evals.labels import Agreement, agreement_by_name
from agentic_librarian.evals.records import CaseRecord
from agentic_librarian.evals.rubrics import Rubric, applies_to_case, judge_input
from agentic_librarian.evals.scorers import (
    SCORER_FUNCTIONS,
    KindCounts,
    cost_and_speed,
    kind_steps,
    pick_count,
    pick_count_steps,
    wanted_kind_counts,
    wanted_kind_in_picks,
    wanted_kind_share,
)
from agentic_librarian.evals.timing import ReplyTimes, reply_time_lines, reply_times
from agentic_librarian.evals.verdicts import (
    FEEDBACK_PREFIX,
    RETIRED,
    JudgeContext,
    book_verdicts,
    label_is_stale,
    label_value,
    latest_human,
    read_judge_feedback,
)

REAL_READERS = frozenset(constants.REAL_READERS)
GENERIC_TAG = "generic"
CASE_EXPECTATION = "case"
# suite.run_suite logs prompt.<name>.version and prompt.<name>.sha256 for each chat prompt.
PROMPT_PARAM_PREFIX = "prompt."
PROMPT_DIGEST_WIDTH = 12
# On a Claude run (GH #190) the stored `models.explorer` is still GROUNDING_MODEL, the look-up scouts' Gemini model; the
# Explorer itself ran on Claude. The key stays as stored (old runs read the same); the row says what it holds, and a row
# beside it names the Claude Explorer's model, worked out from the settings by the route's own rule.
EXPLORER_PARAM = "models.explorer"
SCOUTS_MODEL_LABEL = "models.explorer (the look-up scouts' Gemini model, not the Explorer's on Claude)"
CLAUDE_EXPLORER_LABEL = "Claude Explorer model (from settings.CLAUDE_EXPLORER_MODEL / CLAUDE_DEFAULT_MODEL)"
NOT_ON_CLAUDE = "(not on Claude)"
DEFAULT_PRICES = constants.DEFAULT_PRICES
# Run metrics suite.run_suite logs per repeat; older runs lack them, which reads as zero.
CALLS_NOT_TRACED = "steps_calls_not_traced"
FAILED_BEFORE_CALL = "steps_failed_before_model_call"
# The root agent's name in the turn records (ModelCall.agent).
LIBRARIAN_AGENT = "Librarian"

# More than this share of a repeat's message steps errored: a warning in the summary...
ERROR_WARN_SHARE = 0.1
# ...and more than this share makes `librarian-eval report` exit non-zero.
ERROR_FAIL_SHARE = 0.2
NOT_RUN = "not_run"

# cost_and_speed's totals; every other measure it returns is a per-step average.
_TOTAL_MEASURES = (
    "message_steps",
    "explorer_calls_without_search_count",
    "unpriced_model_calls",
    "rerouted_model_calls",
)


@dataclass(frozen=True)
class CaseResult:
    """One case in one repeat, as read back.

    Attributes:
        case: The case.
        record: What it did; None when the case produced no record.
        scores: Each scorer's value (True, False, a rate, or None when not checkable).
        errors: Scorers that raised instead of scoring.
        rationales: Each scorer's rationale.
        labels: The owner's latest label per feedback name (HUMAN feedback): True for yes,
            False for no, None for cannot tell, any other text as written. Never a score.
        uncounted_judges: Judge feedback names whose feedback counts for nothing (another
            rubric version, rubric file or judge model, a name no rubric has, or the rubric
            files could not be loaded).
        stale_labels: Label names (in ``labels``) made before the earliest counting verdict
            they would be compared with: never compared (see ``verdicts``).
        trace_id: The case's trace.
        judge_applicable: Judge feedback names (``judge.<rubric>``) of the current rubrics
            that apply to this case (``rubrics.applies_to_case``); empty without the rubric
            files.
        judge_versions: The rubric version that each counting verdict answered, by feedback name.
        evidence: The outputs of the trace's ``review_evidence`` span (``evidence``), written
            when the case ran; None for a trace without one or one read without its spans.
        judge_books: For a rubric asked book by book, each book id's verdict in its counting verdict, by feedback
            name (``verdicts.book_verdicts``); a name is missing when no verdict counts or its list cannot be read.
    """

    # Out of the repr: these hold conversation text, a reader's profile or the judge's reasons,
    # and a stray %r or assertion message would carry them into output or a log.
    case: Case = field(repr=False)
    record: CaseRecord | None = field(repr=False)
    scores: Mapping[str, bool | float | None]
    errors: frozenset[str] = frozenset()
    rationales: Mapping[str, str] = field(default_factory=dict, repr=False)
    labels: Mapping[str, bool | str | None] = field(default_factory=dict)
    uncounted_judges: frozenset[str] = frozenset()
    trace_id: str = ""
    stale_labels: frozenset[str] = frozenset()
    judge_applicable: frozenset[str] = frozenset()
    judge_versions: Mapping[str, int] = field(default_factory=dict)
    evidence: Mapping[str, Any] | None = field(default=None, repr=False)
    judge_books: Mapping[str, Mapping[str, bool | None]] = field(default_factory=dict)

    def has_verdict(self, name: str) -> bool:
        """Whether a counting verdict of judge ``name`` is on this trace (cannot tell included; an error is none)."""
        return name in self.scores and name not in self.errors


@dataclass(frozen=True)
class RepeatResult:
    """One MLflow run: one repeat of every case.

    Attributes:
        run_id: The MLflow run id.
        params: The run's parameters (configuration, models, revision, snapshot, ...).
        metrics: The run's metrics (``measured_usd``).
        cases: Each case's result.
        judges_unavailable: Judge feedback was found but the rubric files were not given, so
            none of it was read.
        experiment_id: The run's experiment ("" when unknown).
    """

    run_id: str
    params: Mapping[str, str]
    metrics: Mapping[str, float]
    cases: tuple[CaseResult, ...]
    judges_unavailable: bool = False
    experiment_id: str = ""


@dataclass(frozen=True)
class Tally:
    """One scorer's results over a set of cases and repeats.

    Attributes:
        passed: Results that passed.
        failed: Results that failed.
        not_checkable: Results that could not be checked.
        scorer_errors: Results where the scorer raised.
        values: The values of a rate scorer.
        repeat_rates: The pass rate of each repeat (None when nothing was checkable in it).
    """

    passed: int = 0
    failed: int = 0
    not_checkable: int = 0
    scorer_errors: int = 0
    values: tuple[float, ...] = ()
    repeat_rates: tuple[float | None, ...] = ()

    @property
    def pass_rate(self) -> float | None:
        """Passes over checkable results; None when nothing was checkable."""
        checkable = self.passed + self.failed
        return self.passed / checkable if checkable else None

    @property
    def spread(self) -> tuple[float, float] | None:
        """The lowest and highest per-repeat pass rate; None when no repeat had one."""
        rates = [r for r in self.repeat_rates if r is not None]
        return (min(rates), max(rates)) if rates else None

    @property
    def mean(self) -> float | None:
        """The mean of a rate scorer's values; None when there are none."""
        return sum(self.values) / len(self.values) if self.values else None


@dataclass(frozen=True)
class Failure:
    """One failed scorer on one case in one repeat."""

    repeat: int
    case_id: str
    reader: str
    scorer: str
    rationale: str


@dataclass(frozen=True)
class RunSummary:
    """What a set of repeats measured.

    Attributes:
        run_ids: The MLflow runs, in the order given.
        params: Each run's parameters.
        scorers: Each scorer's tally over every case.
        by_tag: Per tag, each scorer's tally over the cases carrying the tag.
        measures: Cost and speed per message step over every record (``cost_and_speed``),
            weighted by message steps; ``message_steps`` and ``explorer_calls_without_search_count`` are totals.
        measured_usd: The runs' ``measured_usd`` metrics added up.
        steps_calls_not_traced: Message steps whose turn ran but whose model calls the trace
            did not capture, over every run (a missing metric counts as zero).
        steps_failed_before_model_call: Message steps whose turn failed before its first model
            request, over every run (a missing metric counts as zero).
        persona_overlap: Mean Jaccard overlap of presented work ids between cases of different
            personas sending the same messages, on cases tagged ``generic``, within a repeat;
            lower is more customized. None without such a pair.
        overlap_pairs: The pairs that mean is over.
        failures: Every failed result.
        cases_read: How many cases (traces) were read back from each run, in run order.
        warnings: Things that make the numbers suspect, e.g. repeats of one configuration
            that read different numbers of cases, many errored steps, a rerouted model call,
            or a prices file unlike the one the runs were priced with.
        errors: Each repeat's errored message steps.
        answering_models: Per agent, the distinct model versions that answered (the
            requested model where the response named none).
        rerouted_calls: Model calls answered by another model than the one requested.
        chained_librarian_turns: Per run, the turns whose first Librarian request continued
            the previous turn's interaction (``chained_librarian_turns``); all zero when the
            switch is off.
        model_calls_without_usage: Per run, model calls that recorded zero input tokens
            (``model_calls_without_usage``): usage missing, priced at $0.
        token_totals: Over the calls whose response gave a total token count: how many, their
            input plus output tokens, and the total as recorded by ADK (reported by the API, or
            on the Interactions path filled in by ADK as input plus output when the API omits it).
        librarian_token_totals: The same over the Librarian's calls only: the Interactions path
            is the Librarian's alone, and the specialists' calls would dilute a discrepancy.
        agreement: Per judge feedback name (``judge.<rubric>``), how far the judge agrees with
            the owner's labels.
        agreement_scope: ``"experiment"`` when ``agreement`` counts every labelled trace of the
            runs' experiment (trust is a property of the rubric, not of one run), else ``"runs"``.
        judge_coverage: Per judge feedback name, (case traces with a counting verdict, case
            traces it applies to), over the traces it applies to (``judge_coverage``).
        searches: The section on what the searches for books did (``ideas_report``), as lines; empty
            for a run without ``CHAT_IDEAS``.
        behind_tools: Model calls that code made behind a tool: how many, and their dollars.
        wanted_kind: The picks of the steps that state a wanted kind, by what could be said of them
            (``scorers.wanted_kind_counts``), over every repeat: how many could not be judged.
        wanted_kind_rule: The wanted-kind figures under the current rule, computed at report time, against the
            stored scores (``WantedKindRule``).
        book_fit: The books of the recommend steps, by what the judge said of each against what it was found for
            (``BookFit``).
        pick_count_rule: ``pick_count`` under the current rule and the earlier one, computed at report time, against
            the stored scores (``PickCountRule``).
        reply_times: Seconds per reply: mean, median, slowest, each run's first turn apart, and the
            pauses no span covers (``timing.reply_times``); None for summaries built without records.
    """

    run_ids: tuple[str, ...]
    params: tuple[Mapping[str, str], ...]
    scorers: dict[str, Tally]
    by_tag: dict[str, dict[str, Tally]]
    measures: dict[str, float]
    measured_usd: float
    steps_calls_not_traced: int
    steps_failed_before_model_call: int
    persona_overlap: float | None
    overlap_pairs: int
    failures: tuple[Failure, ...]
    cases_read: tuple[int, ...] = ()
    warnings: tuple[str, ...] = ()
    errors: tuple[RepeatErrors, ...] = ()
    answering_models: dict[str, tuple[str, ...]] = field(default_factory=dict)
    rerouted_calls: int = 0
    chained_librarian_turns: tuple[int, ...] = ()
    model_calls_without_usage: tuple[int, ...] = ()
    token_totals: tuple[int, int, int] = (0, 0, 0)
    librarian_token_totals: tuple[int, int, int] = (0, 0, 0)
    agreement: dict[str, Agreement] = field(default_factory=dict)
    agreement_scope: str = "runs"
    judge_coverage: dict[str, tuple[int, int]] = field(default_factory=dict)
    searches: tuple[str, ...] = ()
    behind_tools: tuple[int, float] = (0, 0.0)
    wanted_kind: KindCounts = field(default_factory=KindCounts)
    wanted_kind_rule: WantedKindRule = field(default_factory=lambda: WantedKindRule())
    reply_times: ReplyTimes | None = None
    book_fit: BookFit = field(default_factory=lambda: BookFit())
    pick_count_rule: PickCountRule = field(default_factory=lambda: PickCountRule())

    @property
    def too_many_errors(self) -> bool:
        """Whether any repeat had more than ``ERROR_FAIL_SHARE`` of its message steps errored."""
        return any(e.share > ERROR_FAIL_SHARE for e in self.errors)


@dataclass(frozen=True)
class RepeatErrors:
    """The errored message steps of one repeat, read from its records.

    Attributes:
        run_id: The MLflow run.
        message_steps: The message steps its cases script.
        by_kind: Errored message steps per ``records.error_kind_of`` kind; a scripted step
            missing from its record, or a case with no record, counts as ``not_run``.
        errored_cases: Cases with at least one errored message step.
    """

    run_id: str
    message_steps: int
    by_kind: dict[str, int]
    errored_cases: int

    @property
    def share(self) -> float:
        """Errored over scripted message steps; 0 when there are none."""
        return sum(self.by_kind.values()) / self.message_steps if self.message_steps else 0.0


class EmptyRunError(LookupError):
    """A run gave back no case: wrong run id, wrong tracking store, or traces not written."""


# --- counting ---------------------------------------------------------------------------------


@dataclass
class _Counts:
    passed: int = 0
    failed: int = 0
    not_checkable: int = 0
    scorer_errors: int = 0
    values: list[float] = field(default_factory=list)

    def add(self, value: bool | float | None, errored: bool) -> None:
        if errored:
            self.scorer_errors += 1
        elif value is None:
            self.not_checkable += 1
        elif isinstance(value, bool):
            if value:
                self.passed += 1
            else:
                self.failed += 1
        else:
            self.values.append(float(value))


def _scorer_names(results: Iterable[CaseResult]) -> list[str]:
    seen = {name for r in results for name in (*r.scores, *r.errors)}
    known = [name for name in SCORER_FUNCTIONS if name in seen]
    return known + sorted(seen - set(known))


def _tallies(repeats: Sequence[Sequence[CaseResult]]) -> dict[str, Tally]:
    names = _scorer_names(r for repeat in repeats for r in repeat)
    tallies: dict[str, Tally] = {}
    for name in names:
        per_repeat: list[_Counts] = []
        for repeat in repeats:
            counts = _Counts()
            for result in repeat:
                if name in result.scores or name in result.errors:
                    counts.add(result.scores.get(name), name in result.errors)
            per_repeat.append(counts)
        tallies[name] = Tally(
            passed=sum(c.passed for c in per_repeat),
            failed=sum(c.failed for c in per_repeat),
            not_checkable=sum(c.not_checkable for c in per_repeat),
            scorer_errors=sum(c.scorer_errors for c in per_repeat),
            values=tuple(v for c in per_repeat for v in c.values),
            repeat_rates=tuple(c.passed / (c.passed + c.failed) if c.passed + c.failed else None for c in per_repeat),
        )
    return tallies


def _presented(record: CaseRecord | None) -> frozenset[str]:
    if record is None:
        return frozenset()
    return frozenset(pick.work_id for step in record.steps for pick in step.picks)


def _overlaps(repeat: Sequence[CaseResult]) -> list[float]:
    """Jaccard overlaps of generic cases with the same messages and different readers."""
    groups: dict[tuple[str, ...], list[CaseResult]] = defaultdict(list)
    for result in repeat:
        if GENERIC_TAG in result.case.tags and result.record is not None:
            messages = tuple(step.say for step in result.case.steps if step.say is not None)
            groups[messages].append(result)
    overlaps: list[float] = []
    for group in groups.values():
        for one, other in combinations(group, 2):
            if one.case.reader == other.case.reader:
                continue
            a, b = _presented(one.record), _presented(other.record)
            if a | b:
                overlaps.append(len(a & b) / len(a | b))
    return overlaps


# Why an applicable trace can lack a verdict: "applicable" is read from the stored case alone,
# so some traces counted here can never be judged, and re-judging cannot fill them.
MISSING_VERDICT_REASONS = (
    "A trace can lack a verdict because the judge pass has not reached it (a pass stopped early, or run"
    " with --cases or on other runs), or because it can never get one: every step the rubric applies to"
    " errored, the reader's profile is empty for a rubric that needs it, or real readers are set to none."
    " When `librarian-eval judge` on these runs plans 0 judge calls, nothing more can be judged."
)


def judge_coverage(results: Iterable[CaseResult]) -> dict[str, tuple[int, int]]:
    """Per judge, how many of the case traces it applies to carry a counting verdict.

    A trace counts toward a judge when ``CaseResult.judge_applicable`` names it; a cannot-tell
    verdict is a verdict, an error feedback is not. A pass stopped early, run with ``--cases``
    or on some runs only leaves traces without one.

    Args:
        results: Case results read with the judge context.

    Returns:
        ``judge.<rubric>`` to (traces with a counting verdict, applicable traces), in name order.
    """
    found: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for result in results:
        for name in result.judge_applicable:
            found[name][1] += 1
            found[name][0] += result.has_verdict(name)
    return {name: (judged, applicable) for name, (judged, applicable) in sorted(found.items())}


# A measure that is a mean over model calls, not message steps: its whole-run figure is total over total calls
# (Codex on #431: weighted by steps, the paid smoke run read 4,442 cache-write tokens a call for a true 2,680).
_CALL_WEIGHTED_MEASURES = frozenset({"cache_write_tokens_per_model_call"})


def _measures(records: Iterable[CaseRecord], prices: Prices) -> dict[str, float]:
    sums: dict[str, float] = defaultdict(float)
    calls_behind: dict[str, float] = defaultdict(float)
    for record in records:
        measures = cost_and_speed(record, prices)
        steps = measures.get("message_steps", 0.0)
        calls = measures.get("model_calls_per_step", 0.0) * steps
        for key, value in measures.items():
            if key in _CALL_WEIGHTED_MEASURES:
                sums[key] += value * calls
                calls_behind[key] += calls
            else:
                sums[key] += value if key in _TOTAL_MEASURES else value * steps
    steps = sums.get("message_steps", 0.0)
    if not steps:
        return {}

    def whole(key: str, value: float) -> float:
        if key in _CALL_WEIGHTED_MEASURES:
            return value / calls_behind[key] if calls_behind[key] else 0.0
        return value if key in _TOTAL_MEASURES else value / steps

    return {key: whole(key, value) for key, value in sums.items()}


def _case_count_warnings(repeats: Sequence[RepeatResult]) -> tuple[str, ...]:
    """Repeats of one configuration and case set should read the same number of cases."""
    groups: dict[tuple[str, str], list[RepeatResult]] = defaultdict(list)
    for repeat in repeats:
        key = (str(repeat.params.get("config.name", "")), str(repeat.params.get("case_set_hash", "")))
        groups[key].append(repeat)
    warnings = []
    for (name, _hash), group in groups.items():
        if len({len(r.cases) for r in group}) > 1:
            counts = ", ".join(f"{r.run_id}: {len(r.cases)}" for r in group)
            warnings.append(
                f"repeats of configuration {name or '(unnamed)'} read different numbers of cases ({counts});"
                " compare their rates with care"
            )
    return tuple(warnings)


def _repeat_errors(repeat: RepeatResult) -> RepeatErrors:
    by_kind: Counter[str] = Counter()
    steps = errored = 0
    for result in repeat.cases:
        scripted = sum(1 for step in result.case.steps if step.say is not None)
        steps += scripted
        counts = errored_message_steps(result.record, result.case) if result.record else Counter({NOT_RUN: scripted})
        by_kind += counts
        errored += bool(counts)
    return RepeatErrors(repeat.run_id, steps, dict(by_kind), errored)


def _answering_models(records: Iterable[CaseRecord]) -> tuple[dict[str, tuple[str, ...]], int]:
    models: dict[str, set[str]] = defaultdict(set)
    rerouted = 0
    for record in records:
        for step in record.steps:
            for call in step.model_calls:
                agent = call.agent or "(unknown agent)"
                if call.behind is not None:
                    agent += f", behind {call.behind}"
                models[agent].add(call.model_version or call.model or "(unnamed)")
                rerouted += bool(call.model and call.model_version and is_rerouted(call.model, call.model_version))
    return {agent: tuple(sorted(names)) for agent, names in sorted(models.items())}, rerouted


def chained_librarian_turns(record: CaseRecord) -> int:
    """The case's Librarian turns whose first request continued the previous turn's interaction.

    Counted from the stored model calls only, so it also reads old records (0 there). A message
    step after the case's first counts when its FIRST Librarian model call carried a previous
    interaction id (``ModelCall.previous_interaction_id``, what the request was sent with)
    equal to the newest interaction id the Librarian's calls returned in the message step
    before it. Ids coming back alone prove nothing: with the switch on every response carries
    one, so a broken store or seeding would still return ids on every turn. A stale id (from an
    earlier turn) does not count either.

    Args:
        record: The case record.

    Returns:
        The number of chained turns.
    """
    chained = 0
    previous_newest: str | None = None
    for step in record.steps:
        if step.kind != "message":
            continue
        librarian = [call for call in step.model_calls if call.agent == LIBRARIAN_AGENT]
        if previous_newest is not None and librarian and librarian[0].previous_interaction_id == previous_newest:
            chained += 1
        returned = [call.interaction_id for call in librarian if call.interaction_id]
        previous_newest = returned[-1] if returned else None
    return chained


def model_calls_without_usage(record: CaseRecord) -> int:
    """The case's model calls that recorded zero input tokens.

    Every model call sends a prompt, so zero input tokens means the usage was missing from
    the response or the span, not a free call. Such a call is priced at $0 like any other
    (pricing is unchanged); this count is what tells a configuration that looks cheap from
    one whose usage was not recorded.

    Args:
        record: The case record.

    Returns:
        The number of such calls.
    """
    return sum(1 for step in record.steps for call in step.model_calls if call.input_tokens == 0)


def _token_totals(records: Iterable[CaseRecord], agent: str | None = None) -> tuple[int, int, int]:
    """Over the calls (of ``agent``, or every agent) whose response gave a total:
    (calls, input + output, the total as recorded).

    The recorded total is the API's, except that on the Interactions path ADK 2.14.1 fills it in
    as input plus output when the API omits it (``models/interactions_utils.py``
    ``_build_usage_metadata``), so a match there can be ADK's own sum.
    """
    calls = summed = total = 0
    for record in records:
        for step in record.steps:
            for call in step.model_calls:
                if call.total_tokens is not None and (agent is None or call.agent == agent):
                    calls += 1
                    summed += call.input_tokens + call.output_tokens
                    total += call.total_tokens
    return calls, summed, total


def _behind_tools(records: Iterable[CaseRecord], prices: Prices) -> tuple[int, float]:
    """The model calls that code made behind a tool (``ModelCall.behind``): how many, and what they cost."""
    calls = [call for r in records for step in r.steps for call in step.model_calls if call.behind is not None]
    return len(calls), calls_usd(calls, prices)


def _measured_warnings(
    errors: Sequence[RepeatErrors], rerouted: int, repeats: Sequence[RepeatResult], prices_sha256: str | None
) -> list[str]:
    warnings = [
        f"run {e.run_id}: {e.share:.1%} of its message steps errored ({sum(e.by_kind.values())} of"
        f" {e.message_steps}); its rates are over the rest"
        for e in errors
        if e.share > ERROR_WARN_SHARE
    ]
    if rerouted:
        warnings.append(
            f"{rerouted} model calls were rerouted to another model than the one requested (see the answering"
            " models); they were priced at the model that answered"
        )
    if prices_sha256 is not None:
        stale = [r.run_id for r in repeats if r.params.get("prices_sha256") not in (None, prices_sha256)]
        if stale:
            warnings.append(
                f"the prices file used here differs from the one run(s) {', '.join(stale)} were priced with;"
                " cost measures here and measured_usd there use different prices"
            )
    return warnings


def _judge_warnings(repeats: Sequence[RepeatResult]) -> list[str]:
    warnings = []
    unread = [r.run_id for r in repeats if r.judges_unavailable]
    if unread:
        warnings.append(
            f"run(s) {', '.join(unread)} carry judge verdicts, but the rubric files could not be loaded, so their"
            " version cannot be checked; the judge columns are left out"
        )
    uncounted = [name for r in repeats if not r.judges_unavailable for c in r.cases for name in c.uncounted_judges]
    retired = Counter(name for name in uncounted if name in RETIRED)
    warnings += [
        f"{count} verdicts of {name} are on these traces and are not shown: {RETIRED[name]}"
        for name, count in sorted(retired.items())
    ]
    counted = len(uncounted) - retired.total()
    if counted:
        warnings.append(
            f"{counted} judge feedbacks were not counted: written under another rubric version, rubric file or"
            " judge model than the current ones, under a name no rubric has, or by something other than the judge"
            " (they stay on their traces)"
        )
    return warnings


def skipped_traces_line(count: int) -> str:
    """What the report and ``agreement`` say about experiment traces ``read_experiment`` skipped."""
    return (
        f"{count} traces in this experiment could not be read as eval cases (any owner labels on them are not counted)"
    )


def summarise_repeats(
    repeats: Sequence[RepeatResult],
    prices: Prices,
    *,
    prices_sha256: str | None = None,
    experiment_agreement: Mapping[str, Agreement] | None = None,
    skipped_traces: int = 0,
) -> RunSummary:
    """Count what a set of repeats measured (the pure half of ``summarise``).

    Args:
        repeats: One result per MLflow run.
        prices: Token and search prices for the cost measures.
        prices_sha256: The sha256 of the prices file ``prices`` came from, to compare with
            each run's ``prices_sha256`` parameter; None to skip the comparison.
        experiment_agreement: Agreement over every labelled trace of the runs' experiment
            (``experiment_agreement()``); None counts the labels on these runs only.
        skipped_traces: Traces of that experiment the agreement read could not read (warned).

    Returns:
        The summary.

    Raises:
        EmptyRunError: If a run has no case, naming the first such run.
    """
    for repeat in repeats:
        if not repeat.cases:
            raise EmptyRunError(f"run {repeat.run_id} has no case traces: check the run id and MLFLOW_TRACKING_URI")
    cases = [repeat.cases for repeat in repeats]
    tags = sorted({tag for repeat in cases for result in repeat for tag in result.case.tags})
    by_tag = {tag: _tallies([[r for r in repeat if tag in r.case.tags] for repeat in cases]) for tag in tags}
    overlaps = [value for repeat in cases for value in _overlaps(repeat)]
    failures = tuple(
        Failure(number, result.case.id, result.case.reader, name, result.rationales.get(name, ""))
        for number, repeat in enumerate(cases, start=1)
        for result in repeat
        for name, value in result.scores.items()
        if value is False and name not in result.errors
    )
    errors = tuple(_repeat_errors(repeat) for repeat in repeats)
    records = [r.record for repeat in cases for r in repeat if r.record is not None]
    answering, rerouted = _answering_models(records)
    return RunSummary(
        run_ids=tuple(repeat.run_id for repeat in repeats),
        params=tuple(repeat.params for repeat in repeats),
        scorers=_tallies(cases),
        by_tag=by_tag,
        measures=_measures((r.record for repeat in cases for r in repeat if r.record is not None), prices),
        measured_usd=sum(float(repeat.metrics.get("measured_usd", 0.0)) for repeat in repeats),
        steps_calls_not_traced=sum(int(repeat.metrics.get(CALLS_NOT_TRACED, 0)) for repeat in repeats),
        steps_failed_before_model_call=sum(int(repeat.metrics.get(FAILED_BEFORE_CALL, 0)) for repeat in repeats),
        persona_overlap=sum(overlaps) / len(overlaps) if overlaps else None,
        overlap_pairs=len(overlaps),
        failures=failures,
        cases_read=tuple(len(repeat.cases) for repeat in repeats),
        warnings=(
            *_case_count_warnings(repeats),
            *_measured_warnings(errors, rerouted, repeats, prices_sha256),
            *_judge_warnings(repeats),
            *([skipped_traces_line(skipped_traces)] if skipped_traces else []),
        ),
        errors=errors,
        answering_models=answering,
        rerouted_calls=rerouted,
        chained_librarian_turns=tuple(
            sum(chained_librarian_turns(r.record) for r in repeat if r.record is not None) for repeat in cases
        ),
        model_calls_without_usage=tuple(
            sum(model_calls_without_usage(r.record) for r in repeat if r.record is not None) for repeat in cases
        ),
        token_totals=_token_totals(records),
        librarian_token_totals=_token_totals(records, LIBRARIAN_AGENT),
        agreement=dict(experiment_agreement)
        if experiment_agreement is not None
        else agreement_by_name([r for repeat in cases for r in repeat]),
        agreement_scope="runs" if experiment_agreement is None else "experiment",
        judge_coverage=judge_coverage(r for repeat in cases for r in repeat),
        searches=tuple(ideas_markdown(records, {r.case.id: r.case for repeat in cases for r in repeat})),
        behind_tools=_behind_tools(records, prices),
        wanted_kind=(rule := _wanted_kind_rule(repeats)).counts,
        wanted_kind_rule=rule,
        reply_times=reply_times(
            (repeat.run_id, [r.record for r in repeat.cases if r.record is not None]) for repeat in repeats
        ),
        book_fit=book_fit(repeats),
        pick_count_rule=_pick_count_rule(repeats),
    )


# --- reading MLflow ---------------------------------------------------------------------------


def _case_result(trace: Any, judge: JudgeContext | None = None) -> CaseResult:
    """One trace's case, record, scores, labels and judge feedback (see ``verdicts`` for what counts)."""
    expectation = trace.search_assessments(CASE_EXPECTATION, type="expectation")
    if not expectation:
        raise EvalInputError(f"trace {trace.info.trace_id} has no {CASE_EXPECTATION!r} expectation")
    case = Case.model_validate(expectation[0].expectation.value)
    root = next((span for span in trace.data.spans if span.parent_id is None), None)
    outputs = root.outputs if root is not None else None
    record = CaseRecord.from_dict(outputs) if isinstance(outputs, Mapping) else None
    evidence = next(
        (s.outputs for s in trace.data.spans if s.name == EVIDENCE_SPAN and isinstance(s.outputs, Mapping)), None
    )
    scores: dict[str, bool | float | None] = {}
    errors: set[str] = set()
    rationales: dict[str, str] = {}
    feedbacks = trace.search_assessments(type="feedback")
    misnamed: set[str] = set()
    for feedback in feedbacks:
        # HUMAN feedback is a label and LLM_JUDGE feedback goes through the trust rule: neither
        # may write a score here, whatever it is named.
        source_type = str(feedback.source.source_type)
        if source_type in ("HUMAN", "LLM_JUDGE"):
            continue
        if feedback.name.startswith(FEEDBACK_PREFIX):
            # Only the judge pass writes judge.<rubric>; another source must not bypass the trust rule.
            misnamed.add(feedback.name)
            continue
        if feedback.feedback.error is not None:
            errors.add(feedback.name)
        scores[feedback.name] = feedback.feedback.value
        rationales[feedback.name] = feedback.rationale or ""
    reading = read_judge_feedback(feedbacks, judge)
    judge_books: dict[str, dict[str, bool | None]] = {}
    for name, verdict in reading.verdicts.items():
        scores[name] = verdict.feedback.value
        rationales[name] = verdict.rationale or ""
        books = book_verdicts((verdict.metadata or {}).get("books"))
        if books is not None:
            judge_books[name] = books
    for name in reading.errors:
        scores[name] = None
        rationales[name] = ""
    errors |= reading.errors
    humans = latest_human(feedbacks)
    labels = {name: label_value(human.feedback.value) for name, human in humans.items()}
    stale = {name for name, human in humans.items() if label_is_stale(human, reading.first_judged.get(name))}
    applicable = (
        frozenset()
        if judge is None
        else frozenset(
            FEEDBACK_PREFIX + name for name, rubric in judge.rubrics.items() if applies_to_case(rubric, case)
        )
    )
    return CaseResult(
        case=case,
        record=record,
        scores=scores,
        errors=frozenset(errors),
        rationales=rationales,
        labels=labels,
        uncounted_judges=reading.uncounted | misnamed,
        judge_versions={name: judge.rubrics[name.removeprefix(FEEDBACK_PREFIX)].version for name in reading.verdicts}
        if judge is not None
        else {},
        trace_id=trace.info.trace_id,
        stale_labels=frozenset(stale),
        judge_applicable=applicable,
        evidence=evidence,
        judge_books=judge_books,
    )


def read_experiment(experiment_id: str, judge: JudgeContext | None) -> tuple[list[CaseResult], int]:
    """Every case trace of an experiment, read for its assessments only.

    The traces are listed without their spans (``include_spans=False``), as the judge pass
    plans: only the feedback and the ``case`` expectation are needed, so no record is read
    and ``CaseResult.record`` is None. Unlike the per-run read, this one is never fatal: an
    experiment keeps old traces, and a trace with no ``case`` expectation, or one that no longer
    validates as a ``Case`` (the suite changed since), is skipped and counted. It still parses
    the case, because ``CaseResult`` carries one; skipping is the price of that, and only what
    cannot be read is skipped.

    Args:
        experiment_id: The MLflow experiment id.
        judge: The current rubrics and judge model.

    Returns:
        One result per readable case trace, and how many traces were skipped.
    """
    import mlflow
    from pydantic import ValidationError

    traces = mlflow.search_traces(locations=[experiment_id], return_type="list", include_spans=False)
    results: list[CaseResult] = []
    skipped = 0
    for trace in traces:
        try:
            results.append(_case_result(trace, judge))
        except (EvalInputError, ValidationError):
            skipped += 1
    return results, skipped


def experiment_agreement(
    repeats: Sequence[RepeatResult], judge: JudgeContext | None
) -> tuple[dict[str, Agreement], int] | None:
    """Agreement of each judge with the owner over the whole experiment of the runs.

    A judge's trust belongs to the rubric, so labels made on an earlier run count for a later
    one in the same experiment. Reads nothing (returns None) when the runs hold no judge score,
    when the rubric files are unavailable or when no run's experiment is known; a judge-free
    report is therefore unchanged.

    Args:
        repeats: The runs read.
        judge: The current rubrics and judge model.

    Returns:
        ``judge.<rubric>`` to its agreement and the number of traces skipped as unreadable
        (``read_experiment``), or None.
    """
    judged = any(name.startswith(FEEDBACK_PREFIX) for r in repeats for c in r.cases for name in (*c.scores, *c.errors))
    experiments = sorted({r.experiment_id for r in repeats if r.experiment_id})
    if judge is None or not judged or not experiments:
        return None
    read = [read_experiment(experiment, judge) for experiment in experiments]
    return agreement_by_name([result for results, _ in read for result in results]), sum(n for _, n in read)


def read_repeat(run_id: str, judge: JudgeContext | None = None) -> RepeatResult:
    """Read one evaluation run back from the current MLflow tracking store.

    Args:
        run_id: The MLflow run id.
        judge: The current rubrics and judge model, which decide what judge feedback counts;
            None when the rubric files could not be loaded (judge feedback is then left out
            and the result says so).

    Returns:
        The run's parameters, metrics and per-case results.
    """
    import mlflow

    run = mlflow.get_run(run_id)
    traces = mlflow.search_traces(run_id=run_id, locations=[run.info.experiment_id], return_type="list")
    results = sorted((_case_result(trace, judge) for trace in traces), key=lambda r: r.case.id)
    return RepeatResult(
        run_id=run_id,
        params=dict(run.data.params),
        metrics=dict(run.data.metrics),
        cases=tuple(results),
        judges_unavailable=judge is None and any(r.uncounted_judges for r in results),
        experiment_id=str(run.info.experiment_id),
    )


def summarise(
    run_ids: list[str], *, prices_path: Path = DEFAULT_PRICES, judge: JudgeContext | None = None
) -> RunSummary:
    """Summarise one or more runs (one per repeat) from the current MLflow tracking store.

    Args:
        run_ids: The MLflow run ids, e.g. those ``librarian-eval run`` printed.
        prices_path: The prices file for the cost measures; warned about when it differs
            from the one a run was priced with.
        judge: The current rubrics and judge model (see ``read_repeat``).

    Returns:
        The summary.
    """
    repeats = [read_repeat(run_id, judge) for run_id in run_ids]
    wide = experiment_agreement(repeats, judge)
    return summarise_repeats(
        repeats,
        load_prices(prices_path),
        prices_sha256=text_sha256(Path(prices_path)),
        experiment_agreement=wide[0] if wide else None,
        skipped_traces=wide[1] if wide else 0,
    )


# --- markdown ---------------------------------------------------------------------------------


def _percent(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate:.1%}"


def _spread(tally: Tally) -> str:
    spread = tally.spread
    return "n/a" if spread is None else f"{spread[0]:.1%} to {spread[1]:.1%}"


def _scorer_table(tallies: Mapping[str, Tally]) -> list[str]:
    lines = [
        "| Scorer | Passed | Failed | Not checkable | Scorer errors | Pass rate | Spread across repeats |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, tally in tallies.items():
        if tally.values:
            rate = f"mean {tally.mean:.3f} (a rate)"
            spread = "n/a"
        else:
            rate, spread = _percent(tally.pass_rate), _spread(tally)
        lines.append(
            f"| {name} | {tally.passed} | {tally.failed} | {tally.not_checkable} | {tally.scorer_errors} | {rate} | {spread} |"
        )
    return lines


def _agreement_lines(summary: RunSummary) -> list[str]:
    """Under the scorer table: for each judge, whether the owner's labels have checked it."""
    judges = [name for name in summary.scorers if name.startswith(FEEDBACK_PREFIX)]
    if not judges:
        return []
    where = " in this experiment" if summary.agreement_scope == "experiment" else ""
    lines = ["", "Judge agreement with the owner's labels (comparable yes / no labels only):", ""]
    for name in judges:
        found = summary.agreement.get(name)
        lines.append(f"- {name}: {found.describe(where) if found else f'unchecked: 0 labels{where}'}")
    covered = [name for name in judges if name in summary.judge_coverage]
    if covered:
        lines += [
            "",
            "Judge coverage (case traces a rubric applies to, by their stored case, with or without a verdict at"
            f" the current rubric, model and prompt format). {MISSING_VERDICT_REASONS}",
            "",
        ]
        for name in covered:
            judged, applicable = summary.judge_coverage[name]
            lines.append(
                f"- {name}: {applicable - judged} of {applicable} applicable case traces have no counting verdict"
            )
    return lines


def _joined(params: Sequence[Mapping[str, str]], key: str, width: int | None = None) -> str:
    """One parameter across runs: its value, or the distinct values joined with " / "."""
    values = [str(p.get(key, "(missing)")) for p in params]
    return " / ".join(dict.fromkeys(v[:width] if width else v for v in values))


def on_claude(params: Mapping[str, str]) -> bool:
    """Whether a run ran every agent on Claude (its ``settings.CHAT_PROVIDER``)."""
    return str(params.get("settings.CHAT_PROVIDER", "")).strip().lower() == "claude"


def claude_explorer_model(params: Mapping[str, str]) -> str:
    """The model the Claude Explorer of a run called, by ``core.claude_models``' rule; ``NOT_ON_CLAUDE`` on Gemini."""
    if not on_claude(params):
        return NOT_ON_CLAUDE
    return (
        params.get(f"settings.{claude_models.EXPLORER_MODEL_SETTING}")
        or params.get(f"settings.{claude_models.DEFAULT_MODEL_SETTING}")
        or claude_models.DEFAULT_MODEL
    )


def parameter_label(key: str, params: Sequence[Mapping[str, str]]) -> str:
    """The label of a parameter's row: the key, except ``models.explorer`` when any of the runs was on Claude."""
    return SCOUTS_MODEL_LABEL if key == EXPLORER_PARAM and any(on_claude(p) for p in params) else key


def joined_claude_explorer(params: Sequence[Mapping[str, str]]) -> str:
    """The Claude Explorer's model across runs, as ``_joined`` joins a parameter."""
    return " / ".join(dict.fromkeys(claude_explorer_model(p) for p in params))


def _parameter_rows(params: Sequence[Mapping[str, str]]) -> list[str]:
    keys = sorted({key for p in params for key in p if not key.startswith(PROMPT_PARAM_PREFIX)})
    rows = ["| Parameter | Value |", "|---|---|"]
    rows += [f"| {parameter_label(key, params)} | {_joined(params, key)} |" for key in keys]
    if any(on_claude(p) for p in params):
        rows.append(f"| {CLAUDE_EXPLORER_LABEL} | {joined_claude_explorer(params)} |")
    prompts = sorted(
        {key.split(".")[1] for p in params for key in p if key.startswith(PROMPT_PARAM_PREFIX) and key.count(".") == 2}
    )
    if prompts:
        rows += ["", "| Prompt | Version | sha256 (first 12) |", "|---|---|---|"]
        rows += [
            f"| {name} | {_joined(params, f'prompt.{name}.version')} |"
            f" {_joined(params, f'prompt.{name}.sha256', PROMPT_DIGEST_WIDTH)} |"
            for name in prompts
        ]
    return rows


# The wanted-kind scorers, whose stored values the report sets against the current rule.
_KIND_VERDICT = "wanted_kind_in_picks"
_KIND_SHARE = "wanted_kind_share"
# How many picks that could not be judged are named under the wanted-kind line; the rest are counted.
UNJUDGED_LISTED = 10


@dataclass(frozen=True)
class UnjudgedPick:
    """A pick of a wanted-kind step whose genres cannot tell its kind (case id None for a real reader's case)."""

    run_id: str
    case_id: str | None
    step: int
    title: str
    genres: tuple[str, ...]


@dataclass(frozen=True)
class WantedKindRule:
    """The wanted-kind figures under the CURRENT rule, computed from the records at report time (GH #347).

    The scorer table shows what was stored on the traces when the run was made; for a run made before the
    shelf-label rule that is the earlier rule. ``stale`` says whether the stored scores differ from these.

    Attributes:
        counts: The picks, by what could be said of them.
        steps_passed: Steps with most picks of the kind.
        steps_judged: Steps with a verdict (pass or fail).
        cases_passed: Cases ``wanted_kind_in_picks`` passes under the current rule.
        cases_judged: Cases it passes or fails.
        stored_cases_passed: Cases whose stored ``wanted_kind_in_picks`` passed.
        stored_cases_judged: Cases with a stored pass or fail.
        stored_share: The mean of the stored ``wanted_kind_share`` values (the table's measure); None without any.
        case_share: The mean of the cases' current ``wanted_kind_share`` values, the same measure; None without any.
        stale: Some stored value differs from the current rule's.
        unjudged: The picks that could not be judged.
    """

    counts: KindCounts = field(default_factory=KindCounts)
    steps_passed: int = 0
    steps_judged: int = 0
    cases_passed: int = 0
    cases_judged: int = 0
    stored_cases_passed: int = 0
    stored_cases_judged: int = 0
    stored_share: float | None = None
    case_share: float | None = None
    stale: bool = False
    unjudged: tuple[UnjudgedPick, ...] = ()

    @property
    def share(self) -> float | None:
        """Of the picks that could be judged, pooled over every case, the share of the wanted kind."""
        judged = self.counts.wanted + self.counts.other
        return self.counts.wanted / judged if judged else None

    @property
    def pessimistic_share(self) -> float | None:
        """Pooled over picks, the share when every pick that could not be judged counts as not of the kind."""
        return self.counts.wanted / self.counts.picks if self.counts.picks else None


def _states_a_kind(case: Case) -> bool:
    return any(
        s.expect is not None and s.expect.picks is not None and s.expect.picks.must_have_genres for s in case.steps
    )


def _same_value(stored: Any, current: bool | float | None) -> bool:
    """Whether a stored score equals the current one: verdicts by identity, numbers within a tolerance (a share
    stored as the integer 1 is 1.0), None only with None."""
    if stored is None or current is None or isinstance(stored, bool) or isinstance(current, bool):
        return stored is current
    if isinstance(stored, (int, float)):
        return abs(float(stored) - float(current)) < 1e-9
    return False


def _wanted_kind_rule(repeats: Sequence[RepeatResult]) -> WantedKindRule:
    """The current rule's wanted-kind figures over the cases that state a kind; a record the case cannot read is
    skipped, as its scorers report it as a scorer error."""
    counts = KindCounts()
    steps_passed = steps_judged = cases_passed = cases_judged = 0
    stored_passed = stored_judged = 0
    stored_shares: list[float] = []
    case_shares: list[float] = []
    stale = False
    unjudged: list[UnjudgedPick] = []
    for repeat in repeats:
        for result in repeat.cases:
            if result.record is None or not _states_a_kind(result.case):
                continue
            try:
                found = wanted_kind_counts(result.record, result.case)
                steps = kind_steps(result.record, result.case)
                verdict = wanted_kind_in_picks(result.record, result.case).value
                share = wanted_kind_share(result.record, result.case).value
            except EvalInputError:
                continue
            counts += found
            steps_judged += sum(1 for _, _, v in steps if v is not None)
            steps_passed += sum(1 for _, _, v in steps if v is True)
            cases_judged += verdict is not None
            cases_passed += verdict is True
            if share is not None:
                case_shares.append(float(share))
            name = None if result.case.reader in REAL_READERS else result.case.id
            unjudged += [
                UnjudgedPick(repeat.run_id, name, step.index, pick.title, tuple(pick.genres))
                for step, kinds, _ in steps
                for pick, kind in zip(step.picks, kinds, strict=True)
                if kind is None
            ]
            for scorer, current in ((_KIND_VERDICT, verdict), (_KIND_SHARE, share)):
                if scorer not in result.scores or scorer in result.errors:
                    continue
                stored = result.scores[scorer]
                if scorer == _KIND_VERDICT and isinstance(stored, bool):
                    stored_judged += 1
                    stored_passed += stored
                if scorer == _KIND_SHARE and isinstance(stored, (int, float)) and not isinstance(stored, bool):
                    stored_shares.append(float(stored))
                stale = stale or not _same_value(stored, current)
    return WantedKindRule(
        counts=counts,
        steps_passed=steps_passed,
        steps_judged=steps_judged,
        cases_passed=cases_passed,
        cases_judged=cases_judged,
        stored_cases_passed=stored_passed,
        stored_cases_judged=stored_judged,
        stored_share=sum(stored_shares) / len(stored_shares) if stored_shares else None,
        case_share=sum(case_shares) / len(case_shares) if case_shares else None,
        stale=stale,
        unjudged=tuple(unjudged),
    )


def wanted_kind_lines(rule: WantedKindRule, side: str | None = None) -> list[str]:
    """Under the scorer table: the picks of the wanted-kind steps, the current rule's figures, and those not judged.

    True for every run, also one made before the current rule: the figures here are computed now from the records,
    and when the stored scores in the table differ, this says so and gives both. Nothing when no step stated a kind.
    ``side`` names a comparison's side.
    """
    counts = rule.counts
    if not counts.asked:
        return []
    where = f", the {side} side" if side else ""
    current = (
        f"current rule: steps passed {rule.steps_passed} of {rule.steps_judged} judged, cases passed"
        f" {rule.cases_passed} of {rule.cases_judged} judged, share {_percent(rule.case_share)} (mean of the cases'"
        f" shares, the table's measure), {_percent(rule.share)} pooled over picks (picks that could not be judged left"
        f" out), {_percent(rule.pessimistic_share)} pooled over picks when the picks that could not be judged count as"
        " not of the kind"
    )
    if rule.stale:
        stored = (
            f"stored: `{_KIND_VERDICT}` passed {rule.stored_cases_passed} of {rule.stored_cases_judged} cases judged,"
            f" `{_KIND_SHARE}` {_percent(rule.stored_share)} (mean of the cases' shares)"
        )
        rows = (
            f"The scorer table above shows the scores stored when the run was made, under an earlier rule ({stored});"
            f" computed now from the records under the {current}."
        )
    else:
        rows = f"`{_KIND_VERDICT}` and `{_KIND_SHARE}` in the table above follow the {current}."
    lines = [
        "",
        f"Picks of the steps that state a wanted kind{where}: {counts.picks} picks, {counts.wanted} of the kind,"
        f" {counts.other} not, {counts.not_checkable} could not be judged ({counts.no_genre} with no genre,"
        f" {counts.shelf_labels_only} with shelf labels alone such as 'Fiction'). A pick that could not be judged is"
        " not counted as right."
        + (
            f" Steps not counted (errored, not applicable or never run): {counts.skipped_steps}."
            if counts.skipped_steps
            else ""
        ),
        "",
        rows,
    ]
    named = [p for p in rule.unjudged if p.case_id is not None]
    withheld = len(rule.unjudged) - len(named)
    if rule.unjudged:
        lines += ["", "Picks that could not be judged:", ""]
        lines += [
            f"- run {p.run_id[:8]}, `{p.case_id}`, step {p.step}: {p.title!r}"
            f" (genres: {', '.join(p.genres) if p.genres else 'none'})"
            for p in named[:UNJUDGED_LISTED]
        ]
        if len(named) > UNJUDGED_LISTED:
            lines.append(f"- and {len(named) - UNJUDGED_LISTED} more")
        if withheld:
            lines.append(f"- {withheld} in the real readers' cases (not named)")
    return lines


_PICK_COUNT = "pick_count"


@dataclass(frozen=True)
class PickCountRule:
    """``pick_count`` under the CURRENT rule and the earlier one, computed from the records at report time (GH #418).

    The earlier rule held each recommend step to the case's count, else 3, exactly; the current one passes two to four
    books when the reader names no number. The table shows what was stored when the run was made.

    Attributes:
        steps_passed: Recommend steps that pass the current rule.
        steps_judged: Recommend steps that ran.
        earlier_steps_passed: Of those, steps that pass the earlier rule.
        cases_passed: Cases ``pick_count`` passes under the current rule.
        cases_judged: Cases it passes or fails.
        stored_cases_passed: Cases whose stored ``pick_count`` passed.
        stored_cases_judged: Cases with a stored pass or fail.
        stale: Some stored value differs from the current rule's and is the earlier rule's: the run was scored under
            the earlier rule. A stored value that neither rule gives now is not read as either.
    """

    steps_passed: int = 0
    steps_judged: int = 0
    earlier_steps_passed: int = 0
    cases_passed: int = 0
    cases_judged: int = 0
    stored_cases_passed: int = 0
    stored_cases_judged: int = 0
    stale: bool = False


def _pick_count_rule(repeats: Sequence[RepeatResult]) -> PickCountRule:
    """Both rules' figures over every case with a record; a record the case cannot read is skipped, as its scorers
    report it as a scorer error."""
    steps_passed = steps_judged = earlier = cases_passed = cases_judged = stored_passed = stored_judged = 0
    stale = False
    for repeat in repeats:
        for result in repeat.cases:
            if result.record is None:
                continue
            try:
                steps = pick_count_steps(result.record, result.case)
                verdict = pick_count(result.record, result.case).value
            except EvalInputError:
                continue
            steps_judged += len(steps)
            steps_passed += sum(now for _, now, _ in steps)
            earlier += sum(then for _, _, then in steps)
            cases_judged += verdict is not None
            cases_passed += verdict is True
            if _PICK_COUNT in result.scores and _PICK_COUNT not in result.errors:
                stored = result.scores[_PICK_COUNT]
                if isinstance(stored, bool):
                    stored_judged += 1
                    stored_passed += stored
                then = all(passed for _, _, passed in steps) if steps else None
                stale = stale or (not _same_value(stored, verdict) and _same_value(stored, then))
    return PickCountRule(
        steps_passed, steps_judged, earlier, cases_passed, cases_judged, stored_passed, stored_judged, stale
    )


def pick_count_lines(rule: PickCountRule, side: str | None = None) -> list[str]:
    """Under the scorer table, for runs scored under the earlier ``pick_count`` rule: its figure beside the current one.

    Nothing when the stored scores follow the current rule. ``side`` names a comparison's side.
    """
    if not rule.stale:
        return []
    where = f" (the {side} side)" if side else ""
    return [
        "",
        f"`{_PICK_COUNT}` in the table above{where} was scored when the run was made, under the earlier rule (the"
        f" number in the case, else exactly 3): passed {rule.stored_cases_passed} of {rule.stored_cases_judged} cases."
        f" Computed now from the records: under the current rule passed {rule.cases_passed} of {rule.cases_judged}"
        f" cases ({rule.steps_passed} of {rule.steps_judged} recommend steps; two to four books pass when the reader"
        " names no number, a number the reader names or a count the case sets other than 3 is held exactly), and"
        f" under the earlier rule {rule.earlier_steps_passed} of {rule.steps_judged} steps.",
    ]


# The rubric asked book by book whether a book fits what it was found for (GH #418).
BOOK_FIT_RUBRIC = "books_fit_idea"
# The linking rule the judge pass uses, applied here to count: a stand-in with the rubric's applies_to and needs, so
# the report asks ``rubrics.judge_input`` itself which books were asked about and why the others were not.
_BOOK_FIT_SHAPE = Rubric(
    name=BOOK_FIT_RUBRIC,
    version=1,
    question="(counting only)",
    instructions="(counting only)",
    applies_to=["recommend"],
    needs=["picks", "description", "found_for"],
    sha256="0" * 64,
)
_NOT_ASKED_ROWS = (
    ("earlier", "found by a search of an earlier step"),
    ("no_search", "from no search at all (an agent asked directly, such as the Explorer)"),
    ("no_elements", "from a search or idea that looked for no story element"),
)


@dataclass(frozen=True)
class BookFit:
    """The books presented at recommend steps, by what the judge said of each (``books_fit_idea``), over every repeat.

    Attributes:
        presented: Books presented at recommend steps that ran (errored, not applicable and unrun steps left out).
        at_judged_steps: Of them, books at steps with at least one book asked about.
        not_applicable: Books never asked about, by why (``rubrics.NOT_ASKED`` keys).
        not_judged: Books asked about whose case has no counting verdict (not judged yet, an error, another rubric
            version or judge model), or whose verdict does not name them.
        yes: Books judged to fit.
        no: Books judged not to fit.
        cannot_tell: Books the judge could not tell; never counted as fitting.
        by_elements: Books asked about, by how many story elements they were looked for with (1, 2, 3 for 3 or more).
        per_case: Per case id, one share of books that fit per repeat with a judged book, for a paired comparison.
    """

    presented: int = 0
    at_judged_steps: int = 0
    not_applicable: Mapping[str, int] = field(default_factory=dict)
    not_judged: int = 0
    yes: int = 0
    no: int = 0
    cannot_tell: int = 0
    by_elements: Mapping[int, int] = field(default_factory=dict)
    per_case: Mapping[str, tuple[float, ...]] = field(default_factory=dict)

    @property
    def judged(self) -> int:
        """Books with a verdict of their own."""
        return self.yes + self.no + self.cannot_tell

    @property
    def share(self) -> float | None:
        """Of the books judged, the share that fit; cannot tell counts as not fitting. None when none was judged."""
        return self.yes / self.judged if self.judged else None

    @property
    def share_decided(self) -> float | None:
        """Of the books the judge decided (yes or no), the share that fit; None when it decided none."""
        return self.yes / (self.yes + self.no) if self.yes + self.no else None

    @property
    def share_of_presented(self) -> float | None:
        """Of every book presented at a recommend step that ran, the share judged to fit; every other book counts as not
        fitting, those at steps where nothing was asked about (an all-Explorer step) included."""
        return self.yes / self.presented if self.presented else None

    @property
    def share_of_all(self) -> float | None:
        """Of every book at the steps asked about, the share judged to fit: books not asked about, not judged or
        cannot tell all count as not fitting."""
        return self.yes / self.at_judged_steps if self.at_judged_steps else None


def book_fit(repeats: Sequence[RepeatResult]) -> BookFit:
    """Count the books of every recommend step by the judge's verdict on each, as the stored verdicts hold them.

    Which books were asked about, and why the others were not, is read from the records by the judge pass's own rule
    (``rubrics.judge_input``); what the judge said, from the counting verdicts' ``books`` (``CaseResult.judge_books``).
    Nothing is judged here. A record that does not match its case is skipped, as its scorers report it.

    Args:
        repeats: The runs read.

    Returns:
        The counts.
    """
    name = FEEDBACK_PREFIX + BOOK_FIT_RUBRIC
    presented = at_judged = not_judged = yes = no = cannot_tell = 0
    not_applicable: Counter[str] = Counter()
    by_elements: Counter[int] = Counter()
    per_case: dict[str, list[float]] = defaultdict(list)
    for repeat in repeats:
        for result in repeat.cases:
            if result.record is None:
                continue
            try:
                data = judge_input(result.record, result.case, _BOOK_FIT_SHAPE, {}, "send")
            except EvalInputError:
                continue
            if data is None:
                continue
            verdicts = result.judge_books.get(name)
            fit = judged = 0
            for step in data.steps:
                applicable = [pick for pick in step.picks if pick.found_for is not None]
                presented += len(applicable)
                at_judged += len(applicable) if step.judged else 0
                for pick in applicable:
                    if pick.book_id is None:
                        not_applicable[pick.not_asked or "no_search"] += 1
                        continue
                    by_elements[min(3, max(len(target.tropes) for target in pick.found_for or ()))] += 1
                    if verdicts is None or pick.book_id not in verdicts:
                        not_judged += 1
                        continue
                    value = verdicts[pick.book_id]
                    yes += value is True
                    no += value is False
                    cannot_tell += value is None
                    judged += 1
                    fit += value is True
            if judged:
                per_case[result.case.id].append(fit / judged)
    return BookFit(
        presented=presented,
        at_judged_steps=at_judged,
        not_applicable=dict(not_applicable),
        not_judged=not_judged,
        yes=yes,
        no=no,
        cannot_tell=cannot_tell,
        by_elements=dict(by_elements),
        per_case={case_id: tuple(values) for case_id, values in sorted(per_case.items())},
    )


def book_fit_rows(fit: BookFit) -> list[tuple[str, str]]:
    """The figure's rows, each a label and its value with counts: what ``report`` lists and ``compare`` tabulates."""
    rows = [
        ("Books judged fit (fit / judged)", f"{fit.yes} of {fit.judged} ({_percent(fit.share)})"),
        (
            "Fit among the books decided (yes of yes + no)",
            f"{fit.yes} of {fit.yes + fit.no} ({_percent(fit.share_decided)})",
        ),
        (
            "Books judged fit, of all books at the steps asked about (not asked, not judged and cannot tell count as"
            " not fitting)",
            f"{fit.yes} of {fit.at_judged_steps} ({_percent(fit.share_of_all)})",
        ),
        (
            "Fit of all books presented at recommend steps (every book not judged yes counts as not fitting)",
            f"{fit.yes} of {fit.presented} ({_percent(fit.share_of_presented)})",
        ),
        ("Judged not to fit", str(fit.no)),
        ("Could not be told (counted as not fitting)", str(fit.cannot_tell)),
        ("Not judged yet (no counting verdict, or it errored)", str(fit.not_judged)),
    ]
    rows += [(f"Not applicable: {words}", str(fit.not_applicable.get(key, 0))) for key, words in _NOT_ASKED_ROWS]
    rows += [
        (f"Books asked about, looked for with {label}", str(fit.by_elements.get(count, 0)))
        for count, label in ((1, "1 story element"), (2, "2 story elements"), (3, "3 or more story elements"))
    ]
    rows.append(("Books presented at recommend steps", str(fit.presented)))
    return rows


# What a share at these counts can and cannot say; compare reads the gap itself by a paired bootstrap over cases.
BOOK_FIT_NOISE = (
    "A share of books is not a pass rate of cases: the books of one case are not independent (one search found them),"
    " so its noise is that of the cases. `compare` reads the gap between two sides by a paired bootstrap over cases of"
    " each case's share; with about 20 cases a gap of 10 points is often within noise."
)


def book_fit_lines(fit: BookFit, side: str | None = None) -> list[str]:
    """Under the scorer table: the share of books that fit what they were found for, never without its counts.

    Nothing when no book has a verdict, so a report of runs never judged with this rubric is as it was. ``side``
    names a comparison's side.
    """
    if not fit.judged:
        return []
    where = f", the {side} side" if side else ""
    lines = [
        "",
        f"Books fit what they were found for (judge `{BOOK_FIT_RUBRIC}`, book by book){where}. The table's"
        f" `{FEEDBACK_PREFIX}{BOOK_FIT_RUBRIC}` row is per case: a case passes only when every book asked about in it"
        " fits. The owner's labels check one marked book of a case each.",
        "",
        "| Books | Count |",
        "|---|---|",
    ]
    lines += [f"| {label} | {value} |" for label, value in book_fit_rows(fit)]
    lines += ["", BOOK_FIT_NOISE]
    return lines


def to_markdown(summary: RunSummary) -> str:
    """Write a summary as markdown: what was measured first, then the results.

    The real readers' cases appear only in counts and rates.

    Args:
        summary: The summary.

    Returns:
        The markdown, ending in a newline.
    """
    lines = ["# Librarian eval summary", "", "## What was measured", ""]
    lines += _parameter_rows(summary.params)
    lines += ["", "Cases read:", "", "| Run (one per repeat) | Cases read |", "|---|---|"]
    lines += [f"| {run_id} | {count} |" for run_id, count in zip(summary.run_ids, summary.cases_read, strict=True)]
    lines += [f"Warning: {warning}" for warning in summary.warnings]
    lines += ["", "Errored message steps (a step that errored, or never ran, is not checkable):", ""]
    kinds = sorted({kind for e in summary.errors for kind in e.by_kind})
    lines += [
        "| Run | Message steps | Errored | Errored cases | " + " | ".join(kinds) + (" |" if kinds else ""),
        "|---|---|---|---|" + "---|" * len(kinds),
    ]
    lines += [
        f"| {e.run_id} | {e.message_steps} | {sum(e.by_kind.values())} ({e.share:.1%}) | {e.errored_cases} | "
        + " | ".join(str(e.by_kind.get(kind, 0)) for kind in kinds)
        + (" |" if kinds else "")
        for e in summary.errors
    ]
    lines += ["", "Models that answered, per agent:", ""]
    if summary.answering_models:
        lines += [f"- {agent}: {', '.join(names)}" for agent, names in summary.answering_models.items()]
    else:
        lines.append("- none recorded")
    if summary.rerouted_calls:
        lines.append(f"- {summary.rerouted_calls} calls were rerouted to another model than the one requested")
    lines += [""]
    lines += [f"Measured cost of the runs: {money.usd(summary.measured_usd)}", ""]
    calls, dollars = summary.behind_tools
    if calls:
        lines += [
            f"Of that, {money.usd(dollars)} is for {calls} model calls that code made behind find_books. They are in the"
            " app's usage rows and not in the traces. Each web request is charged at least two searches.",
            "",
        ]
    per_run = ", ".join(str(n) for n in summary.chained_librarian_turns)
    lines += [
        "Chained Librarian turns (Interactions API; turns whose first Librarian request continued the"
        f" previous turn's interaction): {sum(summary.chained_librarian_turns)} (per run: {per_run})",
        "",
    ]
    lines += [
        "A result is passed, failed, not checkable (nothing to check) or a scorer error (the scorer",
        "raised). Pass rate = passed / (passed + failed); n/a when nothing was checkable. Spread is",
        "the lowest and highest pass rate of a single repeat.",
        "",
        "## All cases",
        "",
    ]
    lines += _scorer_table(summary.scorers)
    lines += wanted_kind_lines(summary.wanted_kind_rule)
    lines += pick_count_lines(summary.pick_count_rule)
    lines += book_fit_lines(summary.book_fit)
    lines += _agreement_lines(summary)
    for tag, tallies in summary.by_tag.items():
        lines += ["", f"## Tag: {tag}", ""]
        lines += _scorer_table(tallies)

    lines += ["", "## Cost and speed (per message step)", ""]
    if summary.measures:
        lines += ["| Measure | Value |", "|---|---|"]
        lines += [f"| {key} | {value:.4g} |" for key, value in summary.measures.items()]
    else:
        lines.append("No message step was recorded.")
    no_usage = ", ".join(str(n) for n in summary.model_calls_without_usage)
    lines += [
        "",
        f"- Model calls without usage (zero input tokens, priced at $0): {sum(summary.model_calls_without_usage)}"
        f" (per run: {no_usage})",
    ]
    for who, (calls, summed, total) in (
        ("Model calls", summary.token_totals),
        ("Librarian model calls", summary.librarian_token_totals),
    ):
        if calls:
            lines.append(
                f"- {who} whose response gave a total token count: {calls}; their input + output tokens: {summed};"
                f" the total as recorded by ADK (reported by the API, or filled in by ADK as input plus output"
                f" when the API omits it): {total}"
            )
    if summary.reply_times is not None:
        lines += reply_time_lines(summary.reply_times)
    if summary.steps_calls_not_traced or summary.steps_failed_before_model_call:
        lines += [
            "",
            f"- Message steps that ran but whose model calls were not traced: {summary.steps_calls_not_traced}",
            f"- Message steps that failed before their first model call: {summary.steps_failed_before_model_call}",
        ]

    lines += summary.searches
    lines += ["", "## Persona overlap", ""]
    if summary.persona_overlap is None:
        lines.append("Persona overlap: n/a (no generic request was sent to two different personas)")
    else:
        lines.append(
            f"Persona overlap: {summary.persona_overlap:.3f} (mean Jaccard overlap of presented books over"
            f" {summary.overlap_pairs} pairs of personas given the same generic request; lower is more customized)"
        )

    lines += ["", "## Failures", ""]
    synthetic = [f for f in summary.failures if f.reader not in REAL_READERS]
    withheld = len(summary.failures) - len(synthetic)
    # A judge's rationale can span lines; one line keeps the markdown list intact.
    lines += [f"- repeat {f.repeat}, `{f.case_id}`, {f.scorer}: {' '.join(f.rationale.split())}" for f in synthetic]
    if withheld:
        plural = "" if withheld == 1 else "s"
        lines.append(f"- {withheld} failure{plural} in the real readers' cases (details are not written down)")
    if not summary.failures:
        lines.append("None.")
    return "\n".join(lines) + "\n"
