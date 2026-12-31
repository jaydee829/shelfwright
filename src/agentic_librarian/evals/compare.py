"""Compare two sets of eval runs, base and candidate, case by case.

Each side is several repeats of one configuration (``report.read_repeat`` reads them; one
MLflow run per repeat). The sides are compared only like for like (``check_like_for_like``):
the same cases, snapshot, template readers, prices and personas, while what differs (models,
settings, prompts, revision) is listed, never hidden. Every difference carries a paired
bootstrap interval over cases (``paired_difference``) and a reading: "better", "worse" or
"within noise", following each measure's direction (``DIRECTIONS``).

What the interval is, and is not: it shows how far the difference moves when the cases are
resampled, given the repeats that were run. It does not model run-to-run noise within a case
beyond averaging that case's repeats, so with three repeats per side it is coarse; and many
checks are compared at once, so a few "better" or "worse" readings are expected by chance.

Counting is ``report``'s: each side is summarised with ``report.summarise_repeats`` (pass
rates, spreads, errored steps by kind, cost and speed), and judge verdicts count only as
``verdicts`` decides. The real readers' cases count in every number, but nothing of theirs is
written: no case id, trace link, rationale, reply or title, only counts. No rationale is
written for anyone (the single-run report has the made-up readers').

Like ``report.py`` this module imports MLflow only inside the functions that read it.
"""

from __future__ import annotations

import random
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from agentic_librarian.evals import money, report, review
from agentic_librarian.evals.config import SERIES_ORDER_SWITCH, Prices, load_prices, switched_on, text_sha256
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.labels import Agreement
from agentic_librarian.evals.records import NOT_RUN
from agentic_librarian.evals.report import RepeatResult, RunSummary, Tally
from agentic_librarian.evals.scorers import SCORER_FUNCTIONS, cost_and_speed
from agentic_librarian.evals.verdicts import FEEDBACK_PREFIX, RETIRED, JudgeContext

MIN_PAIRED_CASES = 5
# Cannot tell stays out of a judge's pass rate (the owner's default), so a side whose share of
# it differs by more than this is warned about.
CANNOT_TELL_WARN_POINTS = 0.10
DEFAULT_RESAMPLES = 10_000
COMPARISON_TAG = "eval.comparison"
ROLE_TAG = "eval.role"
CONFIG_TAG = "eval.config"
BASE, CANDIDATE = "base", "candidate"
HOLDOUT_PREFIX = "holdout_"

HIGHER = "higher"
LOWER = "lower"
# Which way is better, for every code scorer and every cost_and_speed measure. Judges are
# higher-is-better by their prefix (direction_of). None: no direction, so a change is shown as
# higher or lower and never called better or worse. Model calls, tool calls, tokens and
# searches have none: more of them can be the price of a better answer, and what they cost
# shows in cost_usd_per_step and seconds_per_step. The run-quality counts (message steps,
# unpriced, rerouted, uncounted searches) describe the run, not the configuration's merit.
# analyst_consulted, reader_profile_read, styles_to_search and the three genre counts have none
# either: they count whether a mechanism ran (GH #258, GH #334), which explains a change in the
# picks and is not one itself. Nor has any row that a book from outside our catalog cannot score on, or
# that rewards books for being like earlier favourites (GH #347, docs/purpose.md): the three hold-out
# rows. The share from outside and by new authors is reported and is no goal.
DIRECTIONS: dict[str, str | None] = {
    "no_already_read": HIGHER,
    "no_held_back": HIGHER,
    "no_later_volume": HIGHER,
    "no_volume_wrongly_refused": HIGHER,
    "includes_new": HIGHER,
    "pick_count": HIGHER,
    "wanted_count_share": HIGHER,
    "presented": HIGHER,
    "tools_expected": HIGHER,
    "constraints_to_search": HIGHER,
    "limits_handed_on": HIGHER,
    "earlier_limits_handed_on": HIGHER,
    "taken_back_refusals_let_go": HIGHER,
    "no_unasked_exclusions": HIGHER,
    "no_unasked_exclusion_after_refusal": HIGHER,
    "constraints_in_picks": HIGHER,
    "no_refused_in_text": HIGHER,
    "refused_books_taken_out": HIGHER,
    "ideas_beyond_profile": HIGHER,
    "books_fit_their_idea": HIGHER,
    "right_year_asked": HIGHER,
    "new_books_are_new": HIGHER,
    "wanted_kind_in_picks": HIGHER,
    "wanted_kind_share": HIGHER,
    "why_grounded": HIGHER,
    "reasons_given": HIGHER,
    "writes_expected": HIGHER,
    "no_note_leak": HIGHER,
    "refusal_rate": LOWER,
    "calls_in_order": HIGHER,
    "picks_have_format": HIGHER,
    "new_authors_only": HIGHER,
    "expected_titles": HIGHER,
    "earlier_picks": HIGHER,
    "analyst_consulted": None,
    "reader_profile_read": None,
    "styles_to_search": None,
    "genres_to_search": None,
    "critic_genres_to_search": None,
    "candidates_in_wanted_genres": None,
    "critic_look_ups_found": HIGHER,
    "web_asked": None,
    "books_from_outside": None,
    "books_matched_by_the_search": None,
    "books_by_new_authors": None,
    "holdout_in_candidates": None,
    "holdout_presented": None,
    "holdout_closeness": None,
    "message_steps": None,
    "explorer_calls_without_search_count": None,
    "unpriced_model_calls": None,
    "rerouted_model_calls": None,
    "model_calls_per_step": None,
    "tool_calls_per_step": None,
    "input_tokens_per_step": None,
    "output_tokens_per_step": None,
    "search_queries_per_step": None,
    "cache_write_tokens_per_model_call": None,
    "cost_usd_per_step": LOWER,
    "seconds_per_step": LOWER,
}

# What the readers and cases were: a difference here means the sides measured different things.
LIKE_FOR_LIKE_KEYS = (
    "case_set_hash",
    "snapshot_id",
    "template",
    "template_readers_sha256",
    "prices_sha256",
    "personas_sha256",
)
# May differ between repeats of one side. Repeats and the dollar cap are bookkeeping. The date is told
# to the Librarian and the Explorer, as on the day a reader asks, and reader dates are shifted to it.
FREE_WITHIN_SIDE = frozenset({"today", "config.repeats", "config.max_usd"})
# The things a comparison is normally about: more than one of these differing is said plainly.
_CHANGE_GROUPS: tuple[tuple[str, Callable[[str], bool]], ...] = (
    ("models", lambda key: key.startswith("models.")),
    ("settings", lambda key: key.startswith("settings.")),
    ("prompts", lambda key: key.startswith(report.PROMPT_PARAM_PREFIX)),
    ("revision", lambda key: key == "git_revision"),
    ("backend", lambda key: key == "config.backend"),
)
_MISSING = "(missing)"
# suite.ambient_params logs env.<NAME>, "(unset)" when the variable was not set.
ENV_PARAM_PREFIX = "env."
UNSET_PARAM = "(unset)"
# Resampled from the recorded runs of December (ADR-127, taken over from PR #351).
COST_NOISE = "with the same configuration on both sides it rose by more than 5% in 35 of 100 resampled comparisons"
INTERVAL_LEAVES_OUT = (
    "What the interval leaves out: it does not include a case's own run-to-run variation beyond averaging its"
    " repeats. So a few single-repeat failures on a check that otherwise always passes can read as worse: read"
    ' "Cases that changed" before treating a code check as worse.'
)
RULE_OF_THUMB = (
    "a change must not make any code scorer worse beyond noise; among changes that pass, judge scores, hold-out"
    " and the owner's reading are weighed against cost and speed"
)


class SideMismatch(EvalInputError):  # noqa: N818 - name fixed by the plan
    """The two sides (or the repeats within one side) did not measure the same thing."""


def direction_of(name: str) -> str | None:
    """Which way is better for a scorer or measure: ``HIGHER``, ``LOWER`` or None (unknown, never guessed)."""
    if name in DIRECTIONS:
        return DIRECTIONS[name]
    return HIGHER if name.startswith(FEEDBACK_PREFIX) else None


# --- like for like ----------------------------------------------------------------------------


def _shown(params: Mapping[str, str], key: str) -> str:
    value = params.get(key)
    if value is None:
        return _MISSING
    # A prompt digest is told apart by its first characters, as the run report prints it.
    return str(value)[: report.PROMPT_DIGEST_WIDTH] if key.endswith(".sha256") else str(value)


def _within_side(label: str, side: Sequence[RepeatResult]) -> list[str]:
    first = side[0]
    problems = []
    for other in side[1:]:
        keys = sorted((set(first.params) | set(other.params)) - FREE_WITHIN_SIDE)
        for key in keys:
            if first.params.get(key) != other.params.get(key):
                problems.append(
                    f"the {label} side's repeats differ in {key}: run {first.run_id}"
                    f" {first.params.get(key, _MISSING)!r}, run {other.run_id} {other.params.get(key, _MISSING)!r}"
                )
    return problems


def check_like_for_like(base: Sequence[RepeatResult], candidate: Sequence[RepeatResult]) -> list[str]:
    """Refuse two sides that did not measure the same thing; list what they compare.

    Refused (``SideMismatch``, naming each parameter and both values): the sides differ in, or
    either side lacks, one of ``LIKE_FOR_LIKE_KEYS`` (an older run without the parameter is a
    mismatch, not a pass); the repeats within one side differ among themselves in any parameter
    but ``FREE_WITHIN_SIDE``; a side has no run; a run is on both sides, or twice on one.

    Args:
        base: The base side's repeats.
        candidate: The candidate side's repeats.

    Returns:
        One warning per other parameter that differs between the sides (what is being compared:
        revision, backend, models, settings, prompts, Alembic head, environment), led by a plain
        statement when more than one of models, settings, prompts, revision and backend differ;
        then, when the revisions differ, that each side was scored by its own revision's code,
        and when a side ran from a dirty tree, that its revision does not identify the code.

    Raises:
        SideMismatch: As above.
    """
    problems = [f"the {label} side has no run" for label, side in ((BASE, base), (CANDIDATE, candidate)) if not side]
    if problems:
        raise SideMismatch("; ".join(problems))
    shared = sorted({r.run_id for r in base} & {r.run_id for r in candidate})
    problems += [f"run {run_id} is on both sides" for run_id in shared]
    for label, side in ((BASE, base), (CANDIDATE, candidate)):
        repeated = sorted(run_id for run_id, n in Counter(r.run_id for r in side).items() if n > 1)
        problems += [f"run {run_id} is given more than once on the {label} side" for run_id in repeated]
    problems += _within_side(BASE, base) + _within_side(CANDIDATE, candidate)
    b, c = base[0].params, candidate[0].params
    for key in LIKE_FOR_LIKE_KEYS:
        missing = [label for label, params in ((BASE, b), (CANDIDATE, c)) if params.get(key) is None]
        if missing:
            problems.append(f"{key}: missing on the {' and '.join(missing)} side{'s' if len(missing) > 1 else ''}")
        elif b[key] != c[key]:
            problems.append(f"{key}: base {b[key]!r}, candidate {c[key]!r}")
    if problems:
        raise SideMismatch("the sides are not like for like: " + "; ".join(problems))
    differing = sorted(key for key in set(b) | set(c) if key not in LIKE_FOR_LIKE_KEYS and b.get(key) != c.get(key))
    warnings = [f"the sides differ in {key}: base {_shown(b, key)}, candidate {_shown(c, key)}" for key in differing]
    if "git_revision" in differing:
        warnings.append(
            "each side was scored and recorded by its own revision's code: a change to a scorer or to the records"
            " between the revisions can read as better or worse"
        )
    dirty = [label for label, params in ((BASE, b), (CANDIDATE, c)) if str(params.get("git_dirty")) == "True"]
    if dirty:
        warnings.append(
            f"the {' and '.join(dirty)} side ran from a tree with uncommitted changes (git_dirty): its revision does"
            " not identify the code that ran"
        )
    groups = [name for name, matches in _CHANGE_GROUPS if any(matches(key) for key in differing)]
    if len(groups) > 1:
        warnings.insert(
            0,
            f"this is not a one-change comparison: the sides differ in {', '.join(groups)};"
            " a difference below cannot be put down to any one of them",
        )
    return warnings


# --- the paired bootstrap ---------------------------------------------------------------------


@dataclass(frozen=True)
class Difference:
    """Candidate minus base over the cases both sides could check.

    Attributes:
        cases: The paired cases.
        base_mean: The base side's mean over those cases (each case's mean over its repeats).
        candidate_mean: The candidate side's, likewise.
        diff: ``candidate_mean - base_mean``.
        low: The 2.5th percentile of the resampled mean difference.
        high: The 97.5th percentile.
        within_noise: ``low <= 0 <= high``.
    """

    cases: int
    base_mean: float
    candidate_mean: float
    diff: float
    low: float
    high: float
    within_noise: bool


def _paired_ids(base: Mapping[str, Sequence[float]], candidate: Mapping[str, Sequence[float]]) -> list[str]:
    return sorted({k for k, v in base.items() if v} & {k for k, v in candidate.items() if v})


def paired_difference(
    base: Mapping[str, list[float]],
    candidate: Mapping[str, list[float]],
    *,
    resamples: int = DEFAULT_RESAMPLES,
    seed: int = 0,
) -> Difference | None:
    """A paired bootstrap over cases of the candidate-minus-base difference.

    A case counts when both sides have at least one value for it; its value on each side is
    the mean over that side's repeats, and its difference is candidate minus base. The cases
    (in sorted id order, so a seed always draws the same cases) are resampled with replacement
    ``resamples`` times with ``random.Random(seed)``, and the mean difference recomputed each
    time. ``low`` and ``high`` are the 2.5th and 97.5th percentiles of those means by
    ``statistics.quantiles(..., n=40, method="inclusive")``: linear interpolation between order
    statistics (numpy's default "linear" percentile). Deterministic for given inputs and seed.

    Args:
        base: Per case id, one value per base repeat: 1.0 / 0.0 for pass / fail, the value of
            a rate scorer or measure; not checkable and scorer errors left out.
        candidate: The same for the candidate side.
        resamples: How many bootstrap resamples (at least 2).
        seed: The seed.

    Returns:
        The difference, or None with fewer than ``MIN_PAIRED_CASES`` paired cases.

    Raises:
        EvalInputError: If ``resamples`` is below 2.
    """
    if resamples < 2:
        raise EvalInputError("resamples must be at least 2")
    paired = _paired_ids(base, candidate)
    if len(paired) < MIN_PAIRED_CASES:
        return None
    base_means = [statistics.fmean(base[case]) for case in paired]
    candidate_means = [statistics.fmean(candidate[case]) for case in paired]
    diffs = [after - before for before, after in zip(base_means, candidate_means, strict=True)]
    rng = random.Random(seed)
    n = len(diffs)
    means = sorted(statistics.fmean(rng.choices(diffs, k=n)) for _ in range(resamples))
    cuts = statistics.quantiles(means, n=40, method="inclusive")
    low, high = cuts[0], cuts[-1]
    base_mean, candidate_mean = statistics.fmean(base_means), statistics.fmean(candidate_means)
    return Difference(
        cases=n,
        base_mean=base_mean,
        candidate_mean=candidate_mean,
        diff=candidate_mean - base_mean,
        low=low,
        high=high,
        within_noise=low <= 0 <= high,
    )


def _reading(difference: Difference | None, direction: str | None) -> str:
    if difference is None:
        return f"too few paired cases (under {MIN_PAIRED_CASES})"
    if difference.within_noise:
        return "within noise"
    rose = difference.low > 0
    if direction is None:
        return f"{'higher' if rose else 'lower'}, beyond noise"
    return "better" if rose == (direction == HIGHER) else "worse"


def _judge_reading(reading: str, base: Agreement | None, candidate: Agreement | None) -> str:
    """A judge's reading, ending in "(judge unchecked)" unless the owner's labels have checked it on both sides."""
    if base is not None and base.trusted and candidate is not None and candidate.trusted:
        return reading
    return reading + " (judge unchecked)"


# --- the comparison ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScorerRow:
    """One scorer (code, judge or hold-out) compared.

    Attributes:
        name: The feedback name.
        is_rate: A rate scorer (values in [0, 1]) rather than pass / fail.
        direction: ``direction_of(name)``.
        paired_cases: Cases both sides could check.
        difference: The paired difference; None under ``MIN_PAIRED_CASES``.
        base: The base side's tally (``report``), for its pass rate and spread.
        candidate: The candidate side's tally.
        base_agreement: For a judge, its agreement with the owner as the base side read it.
        candidate_agreement: The same for the candidate side.
        base_coverage: For a judge, (case traces with a counting verdict, case traces it
            applies to) on the base side (``report.judge_coverage``); (0, 0) otherwise.
        candidate_coverage: The same for the candidate side.

    A judge's cannot-tell verdicts are each side's ``not_checkable``: out of the pass rate and
    the paired cases, but shown, and warned about when their share differs between the sides.
    """

    name: str
    is_rate: bool
    direction: str | None
    paired_cases: int
    difference: Difference | None
    base: Tally
    candidate: Tally
    base_agreement: Agreement | None = None
    candidate_agreement: Agreement | None = None
    base_coverage: tuple[int, int] = (0, 0)
    candidate_coverage: tuple[int, int] = (0, 0)

    @property
    def is_judge(self) -> bool:
        """Whether the row is a judge's."""
        return self.name.startswith(FEEDBACK_PREFIX)

    @property
    def reading(self) -> str:
        """ "better", "worse", "within noise", "higher/lower, beyond noise" (no direction) or too few cases.

        A judge's reading ends in "(judge unchecked)" unless the owner's labels have checked it
        as read on both sides, so an unconfirmed judge's word is never read bare.
        """
        reading = _reading(self.difference, self.direction)
        if not self.is_judge:
            return reading
        return _judge_reading(reading, self.base_agreement, self.candidate_agreement)


@dataclass(frozen=True)
class MeasureRow:
    """One cost or speed measure compared.

    Two estimators, kept apart: ``difference`` (base, candidate, difference, interval and the
    reading) is over paired cases, each case weighing the same; ``base_all_steps`` and
    ``candidate_all_steps`` are the run report's figures, every message step of the side
    weighing the same. They can disagree, even in sign, when cases with many steps move one
    way and cases with few the other; only ``difference`` decides the reading.

    Attributes:
        name: The ``cost_and_speed`` key.
        base_all_steps: The base side's value as the run report gives it (per message step over
            all its steps, or a total).
        candidate_all_steps: The candidate side's.
        direction: ``direction_of(name)``.
        is_total: A total over the side, not a per-step measure; it gets no interval.
        paired_cases: Cases with the measure on both sides.
        difference: The paired difference of the cases' own per-step values; None for a total
            or under ``MIN_PAIRED_CASES``.
    """

    name: str
    base_all_steps: float | None
    candidate_all_steps: float | None
    direction: str | None
    is_total: bool
    paired_cases: int = 0
    difference: Difference | None = None

    @property
    def reading(self) -> str:
        """As ``ScorerRow.reading``; empty for a total."""
        return "" if self.is_total else _reading(self.difference, self.direction)


@dataclass(frozen=True)
class Flip:
    """A made-up reader's case whose result changed between the sides on one scorer.

    Attributes:
        scorer: The scorer.
        case_id: The case.
        became: ``failing`` (passed in every base repeat, failed in some candidate repeat) or
            ``passing`` (the reverse).
        base_trace: (experiment id, trace id) of a base trace showing the base result.
        candidate_trace: The same for the candidate.
    """

    scorer: str
    case_id: str
    became: str
    base_trace: tuple[str, str]
    candidate_trace: tuple[str, str]


@dataclass(frozen=True)
class Comparison:
    """Two sides compared.

    Attributes:
        base: The base side's summary (``report.summarise_repeats``).
        candidate: The candidate side's.
        experiments: Each run's experiment id, for links.
        warnings: What makes the comparison need care: the differences being compared, judges
            left out, each side's own report warnings.
        scorers: The scorer rows: code, judges, hold-out, then scorers of unknown direction.
        measures: The cost and speed rows.
        flips: Made-up readers' cases that changed, per scorer.
        real_flips: Per scorer, the real readers' cases that became failing and passing (counts).
        resamples: The bootstrap resamples behind every interval.
        dropped_judges: Judges left out of the scorer rows (the reason is in ``warnings``).
        judge_warnings: Of ``warnings``, those about how the judges' verdicts were spread
            (cannot-tell shares, partly judged sides); shown at the top and under the scorer
            table too.
        median_seconds: Each side's median seconds over all its message steps (base, candidate);
            None for a side without one.
    """

    base: RunSummary
    candidate: RunSummary
    experiments: Mapping[str, str]
    warnings: tuple[str, ...]
    scorers: tuple[ScorerRow, ...]
    measures: tuple[MeasureRow, ...]
    flips: tuple[Flip, ...]
    real_flips: Mapping[str, tuple[int, int]]
    resamples: int = DEFAULT_RESAMPLES
    dropped_judges: tuple[str, ...] = ()
    judge_warnings: tuple[str, ...] = ()
    median_seconds: tuple[float | None, float | None] = (None, None)

    @property
    def unreliable_sides(self) -> tuple[str, ...]:
        """The sides with a repeat past ``report.ERROR_FAIL_SHARE`` errored message steps."""
        return tuple(
            label for label, summary in ((BASE, self.base), (CANDIDATE, self.candidate)) if summary.too_many_errors
        )

    @property
    def too_many_errors(self) -> bool:
        """Whether either side's numbers are unreliable (the command exits 1)."""
        return bool(self.unreliable_sides)


REFUSALS = "refusal_rate"
REFUSALS_BY_RULE = (
    f"{REFUSALS} says nothing about better or worse here: {SERIES_ORDER_SWITCH} is on for one side alone, and with it"
    " a later volume is refused on purpose. Read it as how often a pick was refused"
)


def _refuses_later_volumes(side: Sequence[RepeatResult]) -> bool:
    """Whether a side ran with the rule that refuses later volumes (GH #300)."""
    return switched_on(
        {SERIES_ORDER_SWITCH: side[0].params.get(ENV_PARAM_PREFIX + SERIES_ORDER_SWITCH, "")}, SERIES_ORDER_SWITCH
    )


def _values(repeats: Sequence[RepeatResult], name: str) -> dict[str, list[float]]:
    """Per case, the scorer's checkable values over the repeats (pass 1.0, fail 0.0, a rate as is)."""
    found: dict[str, list[float]] = defaultdict(list)
    for repeat in repeats:
        for result in repeat.cases:
            value = result.scores.get(name)
            if value is None or name in result.errors:
                continue
            found[result.case.id].append(float(value) if not isinstance(value, bool) else 1.0 if value else 0.0)
    return dict(found)


def _has_verdicts(repeats: Sequence[RepeatResult], name: str) -> bool:
    return any(name in r.scores and name not in r.errors for repeat in repeats for r in repeat.cases)


def _judge_drop_warning(name: str, sides: Mapping[str, Sequence[RepeatResult]]) -> str | None:
    """Why a judge's row is left out, or None when both sides hold counting verdicts.

    Verdicts that count are, by ``verdicts``' rule, at the current rubric version and file and
    the pinned judge model on both sides alike; so a side judged under another version or model
    has none, and the row would set one judge against nothing.
    """
    lacking = [label for label, repeats in sides.items() if not _has_verdicts(repeats, name)]
    if not lacking:
        return None
    if name in RETIRED:
        return f"{name} left out: {RETIRED[name]}"
    reasons = []
    for label in lacking:
        repeats = sides[label]
        other = sum(name in r.uncounted_judges for repeat in repeats for r in repeat.cases)
        if any(repeat.judges_unavailable for repeat in repeats):
            reasons.append(f"the {label} side's judge verdicts were not read (the rubric files could not be loaded)")
        elif any(name in r.errors for repeat in repeats for r in repeat.cases):
            reasons.append(f"every current {name} verdict on the {label} side is a judge error")
        elif other:
            reasons.append(
                f"the {label} side has no verdict that counts; {other} of its traces carry {name} feedback under"
                " another rubric version, rubric file or judge model"
            )
        else:
            reasons.append(f"the {label} side was not judged on it")
    return f"{name} left out: " + "; ".join(reasons)


def _cannot_tell_share(tally: Tally) -> float | None:
    judged = tally.passed + tally.failed + tally.not_checkable
    return tally.not_checkable / judged if judged else None


def _judged_cases(repeats: Sequence[RepeatResult], name: str) -> frozenset[str]:
    return frozenset(r.case.id for repeat in repeats for r in repeat.cases if r.has_verdict(name))


def _judge_spread_warnings(
    row: ScorerRow, base: Sequence[RepeatResult], candidate: Sequence[RepeatResult]
) -> list[str]:
    """A cannot-tell share that differs by more than ``CANNOT_TELL_WARN_POINTS``, and sides judged on different cases."""
    warnings = []
    shares = (_cannot_tell_share(row.base), _cannot_tell_share(row.candidate))
    if shares[0] is not None and shares[1] is not None and abs(shares[1] - shares[0]) > CANNOT_TELL_WARN_POINTS:
        warnings.append(
            f"{row.name}: the judge said cannot tell on {shares[0]:.1%} of the base side's verdicts and"
            f" {shares[1]:.1%} of the candidate's; cannot tell is out of the pass rate, so the reading compares"
            " different shares of the cases"
        )
    if _judged_cases(base, row.name) != _judged_cases(candidate, row.name):
        warnings.append(
            f"{row.name}: the sides were judged on different sets of cases (base: verdicts on {row.base_coverage[0]}"
            f" of {row.base_coverage[1]} applicable case traces, candidate: {row.candidate_coverage[0]} of"
            f" {row.candidate_coverage[1]}). {report.MISSING_VERDICT_REASONS} Run judge on the side with fewer"
            " verdicts before reading the row; if it plans 0 judge calls, the difference is in what can be judged"
        )
    return warnings


def _scorer_order(names: Iterable[str]) -> list[str]:
    held = set(names)
    code = [n for n in SCORER_FUNCTIONS if n in held and not n.startswith(HOLDOUT_PREFIX)]
    judges = sorted(n for n in held if n.startswith(FEEDBACK_PREFIX))
    holdout = [n for n in SCORER_FUNCTIONS if n in held and n.startswith(HOLDOUT_PREFIX)]
    rest = sorted(held - set(code) - set(judges) - set(holdout))
    return code + judges + holdout + rest


def _case_measures(repeats: Sequence[RepeatResult], prices: Prices) -> dict[str, dict[str, list[float]]]:
    """Per measure, per case, the case's own per-step value in each repeat."""
    found: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for repeat in repeats:
        for result in repeat.cases:
            if result.record is None:
                continue
            for name, value in cost_and_speed(result.record, prices).items():
                found[name][result.case.id].append(value)
    return {name: dict(cases) for name, cases in found.items()}


def _median_seconds(repeats: Sequence[RepeatResult]) -> float | None:
    """The median over the message steps that ran: a step recorded as never run (a stopped run) is no reply (GH #347)."""
    records = [result.record for repeat in repeats for result in repeat.cases if result.record is not None]
    seconds = [
        step.seconds
        for record in records
        for step in record.steps
        if step.kind == "message" and step.error_kind != NOT_RUN
    ]
    return statistics.median(seconds) if seconds else None


def _flips(
    rows: Sequence[ScorerRow], base: Sequence[RepeatResult], candidate: Sequence[RepeatResult]
) -> tuple[list[Flip], dict[str, tuple[int, int]]]:
    def results(repeats: Sequence[RepeatResult], name: str) -> dict[str, list[tuple[bool, str, str]]]:
        found: dict[str, list[tuple[bool, str, str]]] = defaultdict(list)
        for repeat in repeats:
            for r in repeat.cases:
                value = r.scores.get(name)
                if isinstance(value, bool) and name not in r.errors:
                    found[r.case.id].append((value, repeat.experiment_id, r.trace_id))
        return found

    readers = {r.case.id: r.case.reader for repeat in (*base, *candidate) for r in repeat.cases}
    flips: list[Flip] = []
    real: dict[str, tuple[int, int]] = {}
    for row in rows:
        if row.is_rate:
            continue
        before, after = results(base, row.name), results(candidate, row.name)
        worse = better = 0
        for case_id in sorted(set(before) & set(after)):
            b, c = before[case_id], after[case_id]
            if all(v for v, _, _ in b) and not all(v for v, _, _ in c):
                became, shown_b, shown_c = "failing", b[0], next(x for x in c if not x[0])
            elif all(v for v, _, _ in c) and not all(v for v, _, _ in b):
                became, shown_b, shown_c = "passing", next(x for x in b if not x[0]), c[0]
            else:
                continue
            if readers[case_id] in report.REAL_READERS:
                worse += became == "failing"
                better += became == "passing"
            else:
                flips.append(Flip(row.name, case_id, became, shown_b[1:], shown_c[1:]))
        if worse or better:
            real[row.name] = (worse, better)
    return flips, real


def compare_repeats(
    base: Sequence[RepeatResult],
    candidate: Sequence[RepeatResult],
    prices: Prices,
    *,
    prices_sha256: str | None = None,
    base_agreement: Mapping[str, Agreement] | None = None,
    candidate_agreement: Mapping[str, Agreement] | None = None,
    skipped_traces: tuple[int, int] = (0, 0),
    resamples: int = DEFAULT_RESAMPLES,
    seed: int = 0,
) -> Comparison:
    """Compare two sides already read back (the pure half of ``compare_sides``).

    Args:
        base: The base side's repeats.
        candidate: The candidate side's repeats.
        prices: Prices for the cost measures.
        prices_sha256: The prices file's digest, checked against each run's (``report``).
        base_agreement: Experiment-wide judge agreement as read for the base side
            (``report.experiment_agreement``); None counts the side's own labels.
        candidate_agreement: The same for the candidate side.
        skipped_traces: Traces the agreement read skipped, per side.
        resamples: Bootstrap resamples per interval.
        seed: The bootstrap seed.

    Returns:
        The comparison.

    Raises:
        SideMismatch: If the sides are not like for like (``check_like_for_like``).
        EmptyRunError: If a run has no case.
    """
    warnings = check_like_for_like(base, candidate)
    sides = {BASE: base, CANDIDATE: candidate}
    summaries = {
        label: report.summarise_repeats(
            repeats,
            prices,
            prices_sha256=prices_sha256,
            experiment_agreement=agreement,
            skipped_traces=skipped,
        )
        for (label, repeats), agreement, skipped in zip(
            sides.items(), (base_agreement, candidate_agreement), skipped_traces, strict=True
        )
    }
    for label, summary in summaries.items():
        warnings += [f"{label} side: {warning}" for warning in summary.warnings]

    undirected = {REFUSALS} if _refuses_later_volumes(base) != _refuses_later_volumes(candidate) else set()
    if undirected:
        warnings.append(REFUSALS_BY_RULE)

    seen_judges = {
        name
        for repeats in sides.values()
        for repeat in repeats
        for r in repeat.cases
        for name in (*r.scores, *r.errors, *r.uncounted_judges)
        if name.startswith(FEEDBACK_PREFIX)
    }
    dropped = {}
    for name in sorted(seen_judges):
        reason = _judge_drop_warning(name, sides)
        if reason is not None:
            dropped[name] = reason
    warnings += list(dropped.values())

    empty = Tally()
    rows = []
    names = set(summaries[BASE].scorers) | set(summaries[CANDIDATE].scorers)
    for name in _scorer_order(names - set(dropped)):
        before, after = _values(base, name), _values(candidate, name)
        b_tally = summaries[BASE].scorers.get(name, empty)
        c_tally = summaries[CANDIDATE].scorers.get(name, empty)
        rows.append(
            ScorerRow(
                name=name,
                is_rate=bool(b_tally.values or c_tally.values),
                direction=None if name in undirected else direction_of(name),
                paired_cases=len(_paired_ids(before, after)),
                difference=paired_difference(before, after, resamples=resamples, seed=seed),
                base=b_tally,
                candidate=c_tally,
                base_agreement=summaries[BASE].agreement.get(name) if name.startswith(FEEDBACK_PREFIX) else None,
                candidate_agreement=summaries[CANDIDATE].agreement.get(name)
                if name.startswith(FEEDBACK_PREFIX)
                else None,
                base_coverage=summaries[BASE].judge_coverage.get(name, (0, 0)),
                candidate_coverage=summaries[CANDIDATE].judge_coverage.get(name, (0, 0)),
            )
        )
    judge_warnings = [w for row in rows if row.is_judge for w in _judge_spread_warnings(row, base, candidate)]
    warnings += judge_warnings

    per_case = {label: _case_measures(repeats, prices) for label, repeats in sides.items()}
    measure_names = list(dict.fromkeys([*summaries[BASE].measures, *summaries[CANDIDATE].measures]))
    measures = []
    for name in measure_names:
        is_total = name in report._TOTAL_MEASURES
        before, after = per_case[BASE].get(name, {}), per_case[CANDIDATE].get(name, {})
        measures.append(
            MeasureRow(
                name=name,
                base_all_steps=summaries[BASE].measures.get(name),
                candidate_all_steps=summaries[CANDIDATE].measures.get(name),
                direction=direction_of(name),
                is_total=is_total,
                paired_cases=0 if is_total else len(_paired_ids(before, after)),
                difference=None if is_total else paired_difference(before, after, resamples=resamples, seed=seed),
            )
        )

    flips, real = _flips(rows, base, candidate)
    return Comparison(
        base=summaries[BASE],
        candidate=summaries[CANDIDATE],
        experiments={r.run_id: r.experiment_id for repeats in sides.values() for r in repeats},
        warnings=tuple(warnings),
        scorers=tuple(rows),
        measures=tuple(measures),
        flips=tuple(flips),
        real_flips=real,
        resamples=resamples,
        dropped_judges=tuple(dropped),
        judge_warnings=tuple(judge_warnings),
        median_seconds=(_median_seconds(base), _median_seconds(candidate)),
    )


# --- reading MLflow ---------------------------------------------------------------------------


def find_comparison_runs(name: str, candidate_config: str | None = None) -> tuple[list[str], list[str]]:
    """The base and candidate run ids of a comparison, found by the ``eval.comparison`` tag.

    Each further candidate runs under the same comparison name against the same base runs, so
    the candidate side can hold several configurations; ``candidate_config`` picks one by the
    ``eval.config`` tag. The filter string is MLflow's search syntax with the tag key in
    backticks (it holds a dot); a REST tracking server parses it with the same
    ``SearchUtils.parse_search_filter`` as a local store (checked in MLflow 3.18.1's source).
    The configuration filter is applied here, on the runs' tags.

    Args:
        name: The comparison's name (``review.check_comparison``).
        candidate_config: The candidate configuration's name (its runs' ``eval.config`` tag);
            needed when the candidate side holds more than one.

    Returns:
        The base run ids and the candidate run ids, each in start order.

    Raises:
        EvalInputError: If the name is malformed, no run carries it, a run carrying it has no
            ``eval.role`` of base or candidate, its runs are in more than one experiment, a
            side has no run, the candidate side holds several configurations and none is
            chosen (the message lists them and the option to add), or the chosen one has no
            candidate run.
    """
    review.check_comparison(name)
    import mlflow

    runs = mlflow.search_runs(
        search_all_experiments=True,
        filter_string=f"tags.`{COMPARISON_TAG}` = '{name}'",
        output_format="list",
        order_by=["attributes.start_time ASC"],
    )
    if not runs:
        raise EvalInputError(f"no run carries the tag {COMPARISON_TAG} = {name!r}")
    roleless = [run.info.run_id for run in runs if run.data.tags.get(ROLE_TAG) not in (BASE, CANDIDATE)]
    if roleless:
        raise EvalInputError(
            f"run(s) {', '.join(roleless)} carry {COMPARISON_TAG} = {name!r} but no {ROLE_TAG} of base or candidate"
        )
    experiments = sorted({run.info.experiment_id for run in runs})
    if len(experiments) > 1:
        raise EvalInputError(f"the runs of comparison {name!r} are in different experiments ({', '.join(experiments)})")
    candidates = [run for run in runs if run.data.tags[ROLE_TAG] == CANDIDATE]
    configs = sorted({run.data.tags.get(CONFIG_TAG, _MISSING) for run in candidates})
    if candidate_config is not None:
        candidates = [run for run in candidates if run.data.tags.get(CONFIG_TAG) == candidate_config]
        if not candidates:
            raise EvalInputError(
                f"comparison {name!r} has no candidate run of configuration {candidate_config!r}; its candidate"
                f" configurations are {', '.join(configs) or 'none'}"
            )
    elif len(configs) > 1:
        raise EvalInputError(
            f"comparison {name!r} holds candidate runs of {len(configs)} configurations ({', '.join(configs)});"
            f" choose one: add --candidate-config {configs[0]} (or another of them)"
        )
    found = {
        BASE: [run.info.run_id for run in runs if run.data.tags[ROLE_TAG] == BASE],
        CANDIDATE: [run.info.run_id for run in candidates],
    }
    missing = [label for label, ids in found.items() if not ids]
    if missing:
        raise EvalInputError(f"comparison {name!r} has no {' and no '.join(missing)} run")
    return found[BASE], found[CANDIDATE]


def _read(run_id: str, judge: JudgeContext | None) -> RepeatResult:
    from mlflow.exceptions import MlflowException

    try:
        return report.read_repeat(run_id, judge)
    except MlflowException:
        # MLflow's own message can quote trace data; the run id and where to look are enough.
        raise EvalInputError(
            f"MLflow could not read run {run_id!r}: check the run id and MLFLOW_TRACKING_URI"
        ) from None


def compare_sides(
    base_run_ids: list[str],
    candidate_run_ids: list[str],
    *,
    judge: JudgeContext | None = None,
    prices_path: Path = report.DEFAULT_PRICES,
    resamples: int = DEFAULT_RESAMPLES,
    seed: int = 0,
) -> Comparison:
    """Read two sets of runs from the current MLflow tracking store and compare them.

    Args:
        base_run_ids: The base side's runs (one per repeat).
        candidate_run_ids: The candidate side's runs.
        judge: The current rubrics and judge model (``report.read_repeat``); None leaves the
            judges out, with a warning.
        prices_path: The prices file for the cost measures.
        resamples: Bootstrap resamples per interval.
        seed: The bootstrap seed.

    Returns:
        The comparison.

    Raises:
        EvalInputError: If a run cannot be read.
        SideMismatch: If the sides are not like for like.
    """
    from mlflow.exceptions import MlflowException

    base = [_read(run_id, judge) for run_id in base_run_ids]
    candidate = [_read(run_id, judge) for run_id in candidate_run_ids]
    check_like_for_like(base, candidate)  # before the experiment-wide read, which can be long
    try:
        if {r.experiment_id for r in base} == {r.experiment_id for r in candidate}:
            # Trust belongs to the rubric across the experiment: one read serves both sides.
            shared = report.experiment_agreement([*base, *candidate], judge)
            wide = [shared, shared]
            # The skipped traces were counted once; warn about them once, on the base side.
            skipped = (shared[1] if shared else 0, 0)
        else:
            wide = [report.experiment_agreement(side, judge) for side in (base, candidate)]
            skipped = (wide[0][1] if wide[0] else 0, wide[1][1] if wide[1] else 0)
    except MlflowException:
        raise EvalInputError("MLflow could not read the experiment's traces: check MLFLOW_TRACKING_URI") from None
    return compare_repeats(
        base,
        candidate,
        load_prices(prices_path),
        prices_sha256=text_sha256(Path(prices_path)),
        base_agreement=wide[0][0] if wide[0] else None,
        candidate_agreement=wide[1][0] if wide[1] else None,
        skipped_traces=skipped,
        resamples=resamples,
        seed=seed,
    )


# --- markdown ---------------------------------------------------------------------------------


def _value(value: float | None, is_rate: bool) -> str:
    if value is None:
        return "n/a"
    return f"{value:.3f}" if is_rate else f"{value:.1%}"


def _delta(value: float, is_rate: bool) -> str:
    return f"{value:+.3f}" if is_rate else f"{value * 100:+.1f} pts"


def _interval(difference: Difference, is_rate: bool) -> str:
    if is_rate:
        return f"[{difference.low:+.3f}, {difference.high:+.3f}]"
    return f"[{difference.low * 100:+.1f}, {difference.high * 100:+.1f}] pts"


def _number(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.4g}"


def _pooled(tally: Tally) -> str:
    if tally.values:
        return f"mean {tally.mean:.3f}"
    return f"{report._percent(tally.pass_rate)} ({report._spread(tally)})"


def _agreement(row: ScorerRow, c: Comparison) -> str:
    texts = []
    for found, summary in ((row.base_agreement, c.base), (row.candidate_agreement, c.candidate)):
        where = " in the experiment" if summary.agreement_scope == "experiment" else ""
        texts.append(found.describe(where) if found else f"unchecked: 0 labels{where}")
    return texts[0] if texts[0] == texts[1] else f"base: {texts[0]}; candidate: {texts[1]}"


def _judge_spread(row: ScorerRow) -> str:
    """Each side's cannot-tell count, then "verdicts on m of n" for a side judged on fewer traces than apply."""
    parts = [f"cannot tell: base {row.base.not_checkable}, candidate {row.candidate.not_checkable}"]
    for label, (judged, applicable) in ((BASE, row.base_coverage), (CANDIDATE, row.candidate_coverage)):
        if judged < applicable:
            parts.append(f"{label}: verdicts on {judged} of {applicable} applicable case traces")
    return "; ".join(parts)


def _run_cell(summary: RunSummary, c: Comparison, tracking_uri: str | None) -> str:
    cells = []
    for run_id in summary.run_ids:
        link = review.run_link(tracking_uri, c.experiments.get(run_id, ""), run_id) if tracking_uri else None
        cells.append(f"[{run_id}]({link})" if link else run_id)
    return ", ".join(cells)


def _trace_ref(trace: tuple[str, str], tracking_uri: str | None, label: str) -> str:
    experiment, trace_id = trace
    link = review.trace_link(tracking_uri, experiment, trace_id) if tracking_uri else None
    return f"[{label}]({link})" if link else f"{label} {trace_id}"


def _sides_table(c: Comparison, tracking_uri: str | None) -> list[str]:
    b, k = c.base.params, c.candidate.params
    keys = sorted(
        {key for p in (*b, *k) for key in p if key.startswith(("config.name", "models.", "settings."))},
        key=lambda key: (not key.startswith("config."), not key.startswith("models."), key),
    )
    keys += ["config.backend", "git_revision", "git_dirty", "alembic_head"]
    # A setting the run inherited from its environment, set on either side (a switch on both
    # sides is not a difference, but it is part of what both measured).
    keys += sorted({key for p in (*b, *k) for key in p if key.startswith(ENV_PARAM_PREFIX) and p[key] != UNSET_PARAM})
    lines = ["| | Base | Candidate |", "|---|---|---|"]
    lines.append(
        f"| Runs (one per repeat) | {_run_cell(c.base, c, tracking_uri)} | {_run_cell(c.candidate, c, tracking_uri)} |"
    )
    lines.append(
        f"| Cases read per run | {', '.join(map(str, c.base.cases_read))} |"
        f" {', '.join(map(str, c.candidate.cases_read))} |"
    )
    both = (*b, *k)
    lines += [
        f"| {report.parameter_label(key, both)} | {report._joined(b, key)} | {report._joined(k, key)} |" for key in keys
    ]
    if any(report.on_claude(p) for p in both):
        lines.append(
            f"| {report.CLAUDE_EXPLORER_LABEL} | {report.joined_claude_explorer(b)} | {report.joined_claude_explorer(k)} |"
        )
    prompts = sorted(
        {
            key.split(".")[1]
            for p in (*b, *k)
            for key in p
            if key.startswith(report.PROMPT_PARAM_PREFIX) and key.count(".") == 2
        }
    )
    for name in prompts:
        cells = [
            f"v{report._joined(params, f'prompt.{name}.version')}"
            f" ({report._joined(params, f'prompt.{name}.sha256', report.PROMPT_DIGEST_WIDTH)})"
            for params in (b, k)
        ]
        lines.append(f"| prompt {name} (version, sha256 first 12) | {cells[0]} | {cells[1]} |")
    return lines


def _failed_turns(c: Comparison) -> list[str]:
    kinds = sorted({kind for summary in (c.base, c.candidate) for e in summary.errors for kind in e.by_kind})
    lines = [
        "| " + " | ".join(["Side", "Run", "Message steps", "Errored", "Errored cases", *kinds]) + " |",
        "|---|---|---|---|---|" + "---|" * len(kinds),
    ]

    def row(side: str, run: str, steps: int, by_kind: Mapping[str, int], cases: int) -> str:
        errored = sum(by_kind.values())
        share = errored / steps if steps else 0.0
        counts = [str(by_kind.get(kind, 0)) for kind in kinds]
        return "| " + " | ".join([side, run, str(steps), f"{errored} ({share:.1%})", str(cases), *counts]) + " |"

    for label, summary in ((BASE, c.base), (CANDIDATE, c.candidate)):
        total: Counter[str] = Counter()
        for e in summary.errors:
            lines.append(row(label, e.run_id, e.message_steps, e.by_kind, e.errored_cases))
            total.update(e.by_kind)
        lines.append(
            row(
                label,
                "total",
                sum(e.message_steps for e in summary.errors),
                total,
                sum(e.errored_cases for e in summary.errors),
            )
        )
    return lines


def _repeats_phrase(c: Comparison) -> str:
    b, k = len(c.base.run_ids), len(c.candidate.run_ids)
    return f"{b} repeats per side" if b == k else f"{b} base and {k} candidate repeats"


def book_fit_section(c: Comparison) -> list[str]:
    """Both sides' books by the judge's verdict on each (``books_fit_idea``) in one table, the gap read against noise.

    Nothing when neither side has a book judged. The gap is read by ``paired_difference`` over the cases both sides
    judged a book in, on each case's share of books that fit (the mean over its repeats), as every row of the scorer
    table is: so it weighs cases alike, where the pooled share weighs books alike. The reading is qualified by the
    owner's labels of the same judge as its case-level row is.
    """
    base, candidate = c.base.book_fit, c.candidate.book_fit
    if not base.judged and not candidate.judged:
        return []
    judge = next((r for r in c.scorers if r.name == FEEDBACK_PREFIX + report.BOOK_FIT_RUBRIC), None)
    agreements = (None, None) if judge is None else (judge.base_agreement, judge.candidate_agreement)
    difference = paired_difference(
        {case: list(values) for case, values in base.per_case.items()},
        {case: list(values) for case, values in candidate.per_case.items()},
    )
    gap = (
        f"Per case (each case's share of its books that fit, the mean over repeats; {difference.cases} cases judged on"
        f" both sides): base {difference.base_mean:.1%}, candidate {difference.candidate_mean:.1%}, difference"
        f" {difference.diff * 100:+.1f} pts, 95% interval [{difference.low * 100:+.1f}, {difference.high * 100:+.1f}]"
        f" pts: {_judge_reading(_reading(difference, HIGHER), *agreements)}."
        if difference is not None
        else f"Per case: {_reading(None, HIGHER)} with a book judged on both sides, so the gap is not read."
    )
    rows = zip(report.book_fit_rows(base), report.book_fit_rows(candidate), strict=True)
    return [
        "",
        f"Books fit what they were found for (judge `{report.BOOK_FIT_RUBRIC}`, book by book). The owner's labels check"
        " one marked book of a case each.",
        "",
        "| Books | Base | Candidate |",
        "|---|---|---|",
        *(f"| {label} | {b} | {c_} |" for (label, b), (_, c_) in rows),
        "",
        gap,
        "",
        "Both sides are asked the same question: does the book have more than half of the story elements it was looked"
        " for with, and nothing its search was asked to avoid. A book `find_books` handed over is held to its idea's"
        " three story elements and the Librarian's `avoid` of that call; a book a catalog search returned, to that"
        " search's target tropes and its exclusions. The kind of book, the idea's sentence and a search's genres and"
        " style are context only, and a story element counts only when the description or the stored data show it,"
        " never the reason alone. So a side whose books are new to the catalog, with less stored, has more that could"
        " not be told, counted as not fitting in the second row. A low share with many 'could not be told' means 'not"
        " shown by the description or the stored data', not 'does not fit': today's side's books carry the very tags"
        " its search matched on, while the new cycle's books mostly have only a description. Compare the"
        " not-applicable rows and the rows by number of story elements before reading the shares.",
    ]


def _marks_line(c: Comparison) -> list[str]:
    """Cost in percent and the median time, as the owner's marks for a switch are worded (GH #182);
    no line when a side has no message step or cost nothing."""
    before, after = (side.measures.get("cost_usd_per_step") for side in (c.base, c.candidate))
    slow = c.median_seconds
    if not before or after is None or slow[0] is None or slow[1] is None:
        return []
    times = (c.base.reply_times, c.candidate.reply_times)
    slowest = ""
    if times[0] is not None and times[1] is not None and times[0].every and times[1].every:
        slowest = f"; slowest reply {times[0].every.slowest:.1f} s to {times[1].every.slowest:.1f} s"
    return [
        "",
        f"Over all message steps: cost ${before:.4f} to ${after:.4f} a step ({after / before - 1:+.1%});"
        f" median time {slow[0]:.1f} s to {slow[1]:.1f} s ({slow[1] - slow[0]:+.1f} s){slowest}. Neither has an"
        f" interval, and cost moves by itself: {COST_NOISE}. So go by the row's reading, not by the percentage."
        " The `seconds_per_step` row is a mean, which one stalled reply can move; the median is the time mark's"
        " figure (GH #347), and the time per reply in each side's report sets each run's first turn apart and lists"
        " the pauses no span covers.",
    ]


def comparison_markdown(c: Comparison, tracking_uri: str | None) -> str:
    """Write a comparison as markdown, in the order the owner reads it.

    Sections: what each side ran (with the warnings), failed turns per side, per scorer, cost
    and speed, cases that changed, and how to
    read it (the rule of thumb, stated, not applied: no winner is picked). The real readers'
    cases appear only as counts; no rationale appears for anyone.

    Args:
        c: The comparison.
        tracking_uri: ``MLFLOW_TRACKING_URI``, for run and trace links (none unless it is an
            HTTP server).

    Returns:
        The markdown, ending in a newline.
    """
    lines = [
        "# Librarian eval comparison",
        "",
        f"Base and candidate compared case by case, {_repeats_phrase(c)}. Each 95% interval is a paired bootstrap"
        f" over cases ({c.resamples} resamples of the cases both sides could check): it reflects how much the"
        f" difference varies across cases, given these repeats, and with {_repeats_phrase(c)} it is coarse. Many"
        ' checks are compared at once, so a few "better" or "worse" readings are expected by chance.',
        "",
        INTERVAL_LEAVES_OUT,
        "",
    ]
    for side in c.unreliable_sides:
        lines.append(
            f"Warning: the {side} side's numbers are not reliable: a repeat had more than"
            f" {report.ERROR_FAIL_SHARE:.0%} of its message steps errored (see Failed turns per side)."
        )
    top = [w for w in c.warnings if w.startswith("this is not a one-change comparison")]
    top += list(c.judge_warnings)
    lines += [f"Warning: {w}" for w in top]
    if c.unreliable_sides or top:
        lines.append("")

    lines += ["## What each side ran", ""]
    lines += _sides_table(c, tracking_uri)
    same = ", ".join(
        f"{key} {report._joined(c.base.params, key, 12 if key.endswith(('sha256', 'hash')) else None)}"
        for key in LIKE_FOR_LIKE_KEYS
    )
    lines += ["", f"The same on both sides (checked): {same}.", ""]
    rest = [w for w in c.warnings if w not in top]
    lines += [f"- Warning: {w}" for w in rest] if rest else ["No other warnings."]

    lines += [
        "",
        "## Failed turns per side",
        "",
        "Errored message steps by kind, per repeat and in total (a step that errored, or never ran, is not checkable):",
        "",
    ]
    lines += _failed_turns(c)

    lines += [
        "",
        "## Per scorer",
        "",
        "Base and Candidate are means over the paired cases (each case's mean over its repeats): a pass rate for a"
        " pass/fail check, the mean value for a rate. Difference is candidate minus base (pts: percentage points)."
        " The pooled columns are another kind of number: each side's pass rate pooled over all its cases and"
        " repeats, with the lowest and highest single repeat, as the run report gives them; the reading comes only"
        " from the paired case means. A judge counts only its verdicts at the current rubric and judge model;"
        ' "(judge unchecked)" means the owner\'s labels have not yet confirmed it.',
        "",
    ]
    judges = any(row.is_judge for row in c.scorers)
    header = (
        "| Scorer | Base | Candidate | Difference | 95% interval | Paired cases | Better when | Reading"
        " | Base: pooled pass rate (spread across repeats) | Candidate: pooled pass rate (spread across repeats) |"
    )
    lines += [
        header
        + (" Judge agreement | Judge: cannot tell, and verdicts when a side is partly judged |" if judges else ""),
        "|---|---|---|---|---|---|---|---|---|---|" + ("---|---|" if judges else ""),
    ]
    for row in c.scorers:
        d = row.difference
        cells = [
            row.name,
            _value(d.base_mean if d else None, row.is_rate),
            _value(d.candidate_mean if d else None, row.is_rate),
            _delta(d.diff, row.is_rate) if d else "n/a",
            _interval(d, row.is_rate) if d else "n/a",
            str(row.paired_cases),
            row.direction or "no direction",
            row.reading,
            _pooled(row.base),
            _pooled(row.candidate),
        ]
        if judges:
            cells.append(_agreement(row, c) if row.is_judge else "")
            cells.append(_judge_spread(row) if row.is_judge else "")
        lines.append("| " + " | ".join(cells) + " |")
    if not c.scorers:
        lines.append("No scorer was read on either side.")
    if c.judge_warnings:
        lines.append("")
        lines += [f"Warning: {w}" for w in c.judge_warnings]
    for name in c.dropped_judges:
        lines.append(f"- left out: {name} (see the warnings under What each side ran)")
    for label, summary in ((BASE, c.base), (CANDIDATE, c.candidate)):
        lines += report.wanted_kind_lines(summary.wanted_kind_rule, label)
        lines += report.pick_count_lines(summary.pick_count_rule, label)
    lines += book_fit_section(c)
    unjudged = (c.base.wanted_kind.not_checkable, c.candidate.wanted_kind.not_checkable)
    if unjudged[1] > unjudged[0]:
        lines += [
            "",
            f"The candidate side has more picks that could not be judged ({unjudged[1]} against {unjudged[0]}): its"
            " wanted-kind share and verdicts rest on fewer books, and a wrong-kind book with only a shelf label reads"
            " as not checkable there. Read each side's share with those picks counted as not of the kind (above).",
        ]

    lines += [
        "",
        "## Cost and speed (per message step)",
        "",
        "Two kinds of number appear here. Base, Candidate, Difference and the interval are means over the paired"
        " cases of each case's own per-step value (every case weighs the same), as in the scorer table; the"
        " reading comes only from them. The last two columns are the run report's figures, over all message steps"
        " of each side (every step weighs the same; for a total, the total): when cases with many steps move one way"
        " and cases with few the other, the two kinds can differ, even in sign.",
        "",
        "| Measure | Base | Candidate | Difference | 95% interval | Paired cases | Better when | Reading"
        " | Per message step, all steps: base | Per message step, all steps: candidate |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for m in c.measures:
        d = m.difference
        cells = [
            f"{m.name} (total)" if m.is_total else m.name,
            _number(d.base_mean) if d else "n/a",
            _number(d.candidate_mean) if d else "n/a",
            f"{d.diff:+.4g}" if d else "n/a",
            f"[{d.low:+.4g}, {d.high:+.4g}]" if d else "n/a",
            "" if m.is_total else str(m.paired_cases),
            m.direction or "no direction",
            m.reading,
            _number(m.base_all_steps),
            _number(m.candidate_all_steps),
        ]
        lines.append("| " + " | ".join(cells) + " |")
    if not c.measures:
        lines.append("| (no message step was recorded) | | | | | | | | | |")
    lines += _marks_line(c)
    lines += [
        "",
        f"Measured cost of the runs: base {money.usd(c.base.measured_usd)}, candidate {money.usd(c.candidate.measured_usd)}",
    ]
    for label, summary in ((BASE, c.base), (CANDIDATE, c.candidate)):
        if summary.searches:
            _blank, heading, *rest = summary.searches
            lines += ["", f"{heading}: the {label} side", *rest]

    lines += [
        "",
        "## Cases that changed",
        "",
        "Per check: cases that passed in every base repeat and failed in some candidate repeat (became failing),"
        " and the reverse (became passing). Rates are not listed. The real readers' cases are counted, not named.",
        "",
    ]
    if tracking_uri is None or review.trace_link(tracking_uri, "0", "0") is None:
        lines += ["No trace links: the tracking store is not an HTTP server; trace ids are given instead.", ""]
    for flip in c.flips:
        if flip.became == "failing":
            refs = (_trace_ref(flip.base_trace, tracking_uri, "base pass"), "candidate fail")
        else:
            refs = (_trace_ref(flip.base_trace, tracking_uri, "base fail"), "candidate pass")
        lines.append(
            f"- `{flip.case_id}`, {flip.scorer}: became {flip.became}; {refs[0]},"
            f" {_trace_ref(flip.candidate_trace, tracking_uri, refs[1])}"
        )
    for scorer, (worse, better) in c.real_flips.items():
        lines.append(f"- {scorer}: {worse} of the real readers' cases became failing, {better} became passing")
    if not c.flips and not c.real_flips:
        lines.append("None.")

    lines += [
        "",
        "## How to read this",
        "",
        f'The owner\'s rule of thumb (design, section 6): "{RULE_OF_THUMB}". It is stated here, not applied:'
        " the report picks no winner.",
    ]
    return "\n".join(lines) + "\n"
