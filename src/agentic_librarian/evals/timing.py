"""The time of a reply, read so that one stall or a cold start cannot decide a comparison (GH #347).

``reply_times`` gives the median and the slowest reply beside the mean that ``seconds_per_step``
has always given, and sets each run's first turn apart. A run's first turn pays what later turns do
not: new database connections, caches filled once per run database, the first model call of a
process. It is shown on its own row and kept in the row of all message steps, so the mean and median
of earlier reports stay comparable.

``pauses`` measures, from the timings the trace holds, the time inside a turn that no span covers:
between a tool's end and the agent's next model call, between an agent's last model call and the
end of its run; and, per model call, how long the app's after-model plugins (usage metering) held
it (``tracing.after_model_clock``). The report lists every pause over ``PAUSE_SECONDS``. What the
time was spent on is not known from here: the app's code has no span there. ADK 2.17 ends a model
span only after its response was handled (tools included), so the pause after an agent's last model
call is what follows that handling.

The real readers' cases are counted, never named.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from agentic_librarian.evals.constants import REAL_READERS
from agentic_librarian.evals.records import NOT_RUN, CaseRecord, StepRecord

PAUSE_SECONDS = 2.0
# After-model work over this is counted on its own line: the app writes one usage row there.
AFTER_MODEL_NOTE_SECONDS = 1.0
AFTER_TOOL = "after_tool"
AFTER_LAST_MODEL_CALL = "after_last_model_call"
AFTER_MODEL_WORK = "after_model_work"
_NS = 1_000_000_000


@dataclass(frozen=True)
class Pause:
    """Time in a turn that no span covers.

    Attributes:
        kind: ``AFTER_TOOL``, ``AFTER_LAST_MODEL_CALL`` or ``AFTER_MODEL_WORK``.
        agent: The agent that waited.
        after: What it waited after: a tool's name, "its last model call" or "a model call".
        seconds: How long.
    """

    kind: str
    agent: str
    after: str
    seconds: float


def pauses(step: StepRecord) -> list[Pause]:
    """Every uncovered stretch of a step's turn that its timings show, of any length.

    Records stored before the timings existed show none.

    Args:
        step: One step.

    Returns:
        The pauses, in no particular order.
    """
    found: list[Pause] = [
        Pause(AFTER_MODEL_WORK, m.agent, "a model call", m.after_model_work_ns / _NS)
        for m in step.model_calls
        if m.after_model_work_ns is not None
    ]
    # (agent, start, end) of every model call whose span times are known.
    timed = [
        (m.agent, m.started_ns, m.ended_ns)
        for m in step.model_calls
        if m.started_ns is not None and m.ended_ns is not None
    ]
    for agent in {t[0] for t in timed}:
        starts = sorted(start for who, start, _end in timed if who == agent)
        tools = [(t.ended_ns, t.name) for t in step.tool_calls if t.agent == agent and t.ended_ns is not None]
        # Measured from the previous call's start, not its end: ADK 2.17 ends a model span only after its
        # response was handled, so the tools it asked for end inside it.
        since: int | None = None
        for start in starts:
            waited = [(ended, name) for ended, name in tools if ended <= start and (since is None or ended >= since)]
            if waited:
                ended, name = max(waited)
                found.append(Pause(AFTER_TOOL, agent, name, (start - ended) / _NS))
            since = start
    for run in step.agent_runs:
        if run.last_model_ended_ns is not None:
            found.append(
                Pause(
                    AFTER_LAST_MODEL_CALL,
                    run.agent,
                    "its last model call",
                    (run.ended_ns - run.last_model_ended_ns) / _NS,
                )
            )
    return found


def step_start_ns(step: StepRecord) -> int | None:
    """When the step began; for a record stored before steps carried it, the start of its first span; None when unknown."""
    if step.started_ns is not None:
        return step.started_ns
    starts = [
        *(t.started_ns for t in step.tool_calls),
        *(m.started_ns for m in step.model_calls),
        *(r.started_ns for r in step.agent_runs),
    ]
    known = [s for s in starts if s is not None]
    return min(known) if known else None


@dataclass(frozen=True)
class Stats:
    """Seconds of a set of replies."""

    count: int
    mean: float
    median: float
    slowest: float

    @classmethod
    def of(cls, seconds: Sequence[float]) -> Stats | None:
        """The stats of ``seconds``; None when empty."""
        if not seconds:
            return None
        return cls(len(seconds), sum(seconds) / len(seconds), statistics.median(seconds), max(seconds))


@dataclass(frozen=True)
class LongPause:
    """A pause over ``PAUSE_SECONDS``, and where it was (the case id is None for a real reader's case)."""

    run_id: str
    case_id: str | None
    step: int
    pause: Pause


@dataclass(frozen=True)
class ReplyTimes:
    """How long the replies of a set of runs took.

    Attributes:
        every: Every message step that ran (``seconds_per_step`` also counts the steps never run, as 0 s).
        first: Each run's first turn, with any turn that started before it ended (cases run at once).
        rest: The other turns of the runs whose first turn is known.
        unsplit_runs: Runs none of whose steps says when it began: in ``every`` only.
        slowest_where: (run, case id, step) of the slowest reply; the case id is None for a real reader's.
        long_pauses: Pauses of the kinds after a tool and after the last model call over ``PAUSE_SECONDS``.
        after_model: The after-model work of every timed model call; None when no call was timed.
        after_model_over_note: Of those, how many took over ``AFTER_MODEL_NOTE_SECONDS``.
        long_after_model: After-model work over ``PAUSE_SECONDS``, listed like the pauses.
        timed_steps: Message steps with a timed model call or agent run, so that their pauses could be measured.
        unplaced_steps: Message steps of split runs whose start is not known: in ``every`` only.
        not_run_steps: Message steps recorded as never run (a stopped run): no reply, so in no row.
    """

    every: Stats | None
    first: Stats | None
    rest: Stats | None
    unsplit_runs: int
    slowest_where: tuple[str, str | None, int] | None
    long_pauses: tuple[LongPause, ...]
    after_model: Stats | None
    after_model_over_note: int
    long_after_model: tuple[LongPause, ...]
    timed_steps: int = 0
    unplaced_steps: int = 0
    not_run_steps: int = 0


def _first_turns(steps: Sequence[tuple[StepRecord, int | None]]) -> set[int] | None:
    """Indices (into ``steps``) of the run's first turn and any turn that started before it ended; None when no start is known."""
    known = [(start, i) for i, (_, start) in enumerate(steps) if start is not None]
    if not known:
        return None
    start, first = min(known)
    ends = step_end_ns(steps[first][0], start)
    return {i for s, i in known if s < ends}


def step_end_ns(step: StepRecord, start: int) -> int:
    """When the step ended: its start plus its seconds; for a record stored before steps carried their start, the
    end of its last span (its stand-in start is later than the real one, so adding its seconds would overshoot)."""
    if step.started_ns is not None:
        return step.started_ns + int(step.seconds * _NS)
    ends = [
        *(t.ended_ns for t in step.tool_calls),
        *(m.ended_ns for m in step.model_calls),
        *(r.ended_ns for r in step.agent_runs),
    ]
    known = [e for e in ends if e is not None]
    return max(known) if known else start


def reply_times(runs: Iterable[tuple[str, Sequence[CaseRecord]]]) -> ReplyTimes:
    """The reply times of runs (one run per repeat), each given as its id and its case records.

    Args:
        runs: (run id, records) per run.

    Returns:
        The reply times.
    """
    every: list[float] = []
    first: list[float] = []
    rest: list[float] = []
    unsplit = 0
    slowest: tuple[float, tuple[str, str | None, int]] | None = None
    long_pauses: list[LongPause] = []
    work: list[float] = []
    long_work: list[LongPause] = []
    timed = unplaced = never = 0
    for run_id, records in runs:
        steps: list[tuple[StepRecord, int | None]] = []
        for record in records:
            name = None if record.reader in REAL_READERS else record.case_id
            for step in record.steps:
                if step.kind != "message":
                    continue
                if step.error_kind == NOT_RUN:
                    never += 1
                    continue
                steps.append((step, step_start_ns(step)))
                timed += bool(step.agent_runs or any(m.ended_ns is not None for m in step.model_calls))
                if slowest is None or step.seconds > slowest[0]:
                    slowest = (step.seconds, (run_id, name, step.index))
                for pause in pauses(step):
                    if pause.kind == AFTER_MODEL_WORK:
                        work.append(pause.seconds)
                        if pause.seconds > PAUSE_SECONDS:
                            long_work.append(LongPause(run_id, name, step.index, pause))
                    elif pause.seconds > PAUSE_SECONDS:
                        long_pauses.append(LongPause(run_id, name, step.index, pause))
        every += [s.seconds for s, _ in steps]
        firsts = _first_turns(steps)
        if firsts is None:
            unsplit += bool(steps)
            continue
        first += [s.seconds for i, (s, _) in enumerate(steps) if i in firsts]
        rest += [s.seconds for i, (s, start) in enumerate(steps) if i not in firsts and start is not None]
        unplaced += sum(1 for _, start in steps if start is None)
    return ReplyTimes(
        every=Stats.of(every),
        first=Stats.of(first),
        rest=Stats.of(rest),
        unsplit_runs=unsplit,
        slowest_where=slowest[1] if slowest else None,
        long_pauses=tuple(long_pauses),
        after_model=Stats.of(work),
        after_model_over_note=sum(1 for s in work if s > AFTER_MODEL_NOTE_SECONDS),
        long_after_model=tuple(long_work),
        timed_steps=timed,
        unplaced_steps=unplaced,
        not_run_steps=never,
    )


def _row(label: str, stats: Stats | None) -> str:
    if stats is None:
        return f"| {label} | 0 | n/a | n/a | n/a |"
    return f"| {label} | {stats.count} | {stats.mean:.1f} | {stats.median:.1f} | {stats.slowest:.1f} |"


def _described(pause: Pause) -> str:
    if pause.kind == AFTER_TOOL:
        return f"{pause.seconds:.1f} s between the end of {pause.after} and the {pause.agent}'s next model call"
    if pause.kind == AFTER_LAST_MODEL_CALL:
        return f"{pause.seconds:.1f} s between the {pause.agent}'s last model call and the end of its run"
    return f"{pause.seconds:.1f} s of after-model work on a model call of the {pause.agent}"


def _listed(found: Sequence[LongPause]) -> list[str]:
    lines = [
        f"- run {p.run_id[:8]}, `{p.case_id}`, step {p.step}: {_described(p.pause)}"
        for p in found
        if p.case_id is not None
    ]
    withheld = sum(1 for p in found if p.case_id is None)
    if withheld:
        lines.append(f"- {withheld} pause{'' if withheld == 1 else 's'} in the real readers' cases (not named)")
    return lines


def reply_time_lines(times: ReplyTimes) -> list[str]:
    """The report's section on reply times, as markdown lines (starting with a blank line).

    Args:
        times: ``reply_times``' result.

    Returns:
        The lines.
    """
    skipped = times.not_run_steps
    if skipped:
        plural = "step" if skipped == 1 else "steps"
        pronoun = "it" if skipped == 1 else "them"
        mean = (
            f"`seconds_per_step` counts the {skipped} {plural} that never ran as 0 seconds; this section leaves"
            f" {pronoun} out, so its mean is not `seconds_per_step`."
        )
    else:
        mean = "The mean of all message steps is `seconds_per_step`."
    lines = [
        "",
        "## Time per reply (message steps)",
        "",
        f"Seconds per reply. {mean} A run's first turn pays what"
        " later turns do not (connections, caches, a process's first model call), so it has a row of its own, as"
        " has any turn that started before it ended; it stays in the first row, so earlier reports stay comparable.",
        "",
        "| Replies | How many | Mean | Median | Slowest |",
        "|---|---|---|---|---|",
        _row("All message steps", times.every),
        _row("Each run's first turn", times.first),
        _row("The other turns", times.rest),
    ]
    if times.unsplit_runs:
        lines.append(
            f"\n{times.unsplit_runs} run(s) could not be split: no step says when it began (records stored before"
            " steps carried their start and with no timed span). Their turns are in the first row only."
        )
    if times.not_run_steps:
        plural = "" if times.not_run_steps == 1 else "s"
        lines.append(f"\n{times.not_run_steps} step{plural} that never ran (a stopped run) left out of every row.")
    if times.unplaced_steps:
        plural = "" if times.unplaced_steps == 1 else "s"
        lines.append(
            f"\n{times.unplaced_steps} turn{plural} with no known start (an old record without a timed span) in the"
            " first row only."
        )
    if times.slowest_where is not None and times.every is not None:
        run_id, case_id, index = times.slowest_where
        where = f"`{case_id}`, step {index}" if case_id is not None else "a real reader's case"
        lines.append(f"\nThe slowest reply: {times.every.slowest:.1f} s, run {run_id[:8]}, {where}.")
    lines += [
        "",
        f"Pauses over {PAUSE_SECONDS:g} s that no span covers, between a tool's end and the agent's next model call or"
        " between an agent's last model call and the end of its run (no span says what the time went to):",
        "",
    ]
    if times.long_pauses:
        lines += _listed(times.long_pauses)
    elif not times.timed_steps:
        lines.append(
            "- not recorded: no step of these runs holds a timed model call or agent run (stored before GH #347)"
        )
    else:
        lines.append(f"- none over {PAUSE_SECONDS:g} s")
    if times.after_model is None:
        lines += ["", "After-model work (the app's after-model plugins, usage metering among them): not recorded."]
    else:
        work = times.after_model
        lines += [
            "",
            "After-model work (from the eval's plugin, first of the plugins, to the eval's agent callback: the app's after-model"
            f" plugins, usage metering among them): median {work.median:.2f} s, longest {work.slowest:.2f} s over"
            f" {work.count} model calls; {times.after_model_over_note} over {AFTER_MODEL_NOTE_SECONDS:g} s.",
        ]
        if times.long_after_model:
            lines += ["", *_listed(times.long_after_model)]
    return lines
