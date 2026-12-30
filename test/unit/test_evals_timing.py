"""The time of a reply: median beside the mean, each run's first turn apart, and the pauses no span covers (GH #347).

Hand-built records only; nothing here opens a database, a trace store or calls a model.
"""

from __future__ import annotations

import pytest

from agentic_librarian.evals import timing
from agentic_librarian.evals.records import AgentRun, CaseRecord, ModelCall, ReaderState, StepRecord, ToolCall

EMPTY = ReaderState(*(frozenset() for _ in range(6)))
S = 1_000_000_000  # nanoseconds in a second
T0 = 1_798_575_264_000_000_000


def at(seconds: float) -> int:
    return T0 + int(seconds * S)


def model(start: float, end: float, work: float | None = None, agent: str = "Librarian") -> ModelCall:
    return ModelCall(
        agent,
        "m",
        None,
        10,
        1,
        None,
        started_ns=at(start),
        ended_ns=at(end),
        after_model_work_ns=None if work is None else int(work * S),
    )


def tool(name: str, start: float, end: float, agent: str = "Librarian") -> ToolCall:
    return ToolCall(
        agent=agent, name=name, tool_type="FunctionTool", args={}, result=None, started_ns=at(start), ended_ns=at(end)
    )


def step(
    index: int = 1,
    seconds: float = 10.0,
    started: float | None = 0.0,
    tools: tuple[ToolCall, ...] = (),
    models: tuple[ModelCall, ...] = (),
    runs: tuple[AgentRun, ...] = (),
    kind: str = "message",
) -> StepRecord:
    return StepRecord(
        index=index,
        kind=kind,  # type: ignore[arg-type]
        turn_id="t",
        text="hi",
        reply="ok",
        tool_calls=tools,
        model_calls=models,
        picks=(),
        refusals=(),
        state_before=EMPTY,
        state_after=EMPTY,
        seconds=seconds,
        error=None,
        applicable=True,
        started_ns=None if started is None else at(started),
        agent_runs=runs,
    )


def record(*steps: StepRecord, case_id: str = "c", reader: str = "cosy") -> CaseRecord:
    return CaseRecord(case_id=case_id, reader=reader, steps=steps)


# The look of 29 December: a 6.8 s wait between find_books's end and the next model call, and a 9.1 s
# wait between the Librarian's last model call and the end of its run.
STALLED = step(
    tools=(tool("find_books", 2.5, 10.0),),
    models=(model(1.0, 2.0, work=0.1), model(16.8, 18.0, work=0.05)),
    runs=(AgentRun("Librarian", at(0.5), at(27.1), last_model_ended_ns=at(18.0)),),
)


def test_the_pauses_of_a_turn_are_measured_from_the_spans_around_them() -> None:
    found = {(p.kind, p.agent, p.after): p.seconds for p in timing.pauses(STALLED)}
    assert found[(timing.AFTER_TOOL, "Librarian", "find_books")] == pytest.approx(6.8)
    assert found[(timing.AFTER_LAST_MODEL_CALL, "Librarian", "its last model call")] == pytest.approx(9.1)
    work = sorted(p.seconds for p in timing.pauses(STALLED) if p.kind == timing.AFTER_MODEL_WORK)
    assert work == [pytest.approx(0.05), pytest.approx(0.1)]


def test_parallel_tools_are_waited_for_until_the_last_one_ends_and_other_agents_tools_do_not_count() -> None:
    s = step(
        tools=(tool("a", 1.0, 5.0), tool("b", 1.0, 7.0), tool("c", 1.0, 3.0, agent="Critic")),
        models=(model(0.0, 1.0), model(7.5, 8.0)),
    )
    after_tool = [p for p in timing.pauses(s) if p.kind == timing.AFTER_TOOL]
    assert [(p.after, p.seconds) for p in after_tool] == [("b", pytest.approx(0.5))]


def test_records_without_timings_have_no_pauses() -> None:
    old = step(
        tools=(ToolCall(agent="Librarian", name="find_books", tool_type="FunctionTool", args={}, result=None),),
        models=(ModelCall("Librarian", "m", None, 1, 1, None),),
    )
    assert timing.pauses(old) == []


def test_the_median_and_the_slowest_stand_beside_the_mean_and_each_runs_first_turn_is_apart() -> None:
    first = record(step(1, seconds=20.0, started=0.0), step(2, seconds=10.0, started=21.0), case_id="a")
    later = record(step(1, seconds=12.0, started=40.0), case_id="b")
    times = timing.reply_times([("run-1", [later, first])])

    assert (times.every.count, times.every.mean, times.every.median, times.every.slowest) == (
        3,
        pytest.approx(14.0),
        12.0,
        20.0,
    )
    assert (times.first.count, times.first.median) == (1, 20.0)
    assert (times.rest.count, times.rest.median, times.rest.slowest) == (2, 11.0, 12.0)
    assert times.unsplit_runs == 0
    assert times.slowest_where == ("run-1", "a", 1)


def test_turns_that_started_before_the_first_one_ended_share_its_cold_start() -> None:
    # Two cases at once (workers > 1): both pay what the process pays once.
    one = record(step(1, seconds=10.0, started=0.0), case_id="a")
    two = record(step(1, seconds=8.0, started=1.0), step(2, seconds=5.0, started=12.0), case_id="b")
    times = timing.reply_times([("run-1", [one, two])])
    assert (times.first.count, times.rest.count) == (2, 1)


def test_each_run_has_its_own_first_turn_and_old_records_fall_back_on_their_first_span() -> None:
    new = record(step(1, seconds=20.0, started=0.0), step(2, seconds=10.0, started=21.0))
    # Stored before steps carried their start: the first tool's start stands in for it.
    old = record(
        step(1, seconds=30.0, started=None, tools=(tool("find_books", 100.0, 110.0),)),
        step(2, seconds=9.0, started=None, tools=(tool("find_books", 140.0, 145.0),)),
    )
    blind = record(step(1, seconds=7.0, started=None))
    times = timing.reply_times([("run-1", [new]), ("run-2", [old]), ("run-3", [blind])])
    assert (times.first.count, times.first.median) == (2, 25.0)
    assert times.rest.count == 2
    assert times.every.count == 5
    assert times.unsplit_runs == 1


def test_press_steps_are_not_replies() -> None:
    times = timing.reply_times(
        [("run-1", [record(step(1, seconds=5.0), step(2, seconds=0.1, kind="press", started=6.0))])]
    )
    assert times.every.count == 1


def test_the_markdown_lists_long_pauses_and_names_no_real_readers_case() -> None:
    made_up = record(STALLED, case_id="precise-cut-off-mystery-no-gore", reader="thriller_no_romance")
    real = record(STALLED, case_id="secret-real-case", reader="reader_a")
    lines = "\n".join(timing.reply_time_lines(timing.reply_times([("c1d6d6b6c946", [made_up, real])])))

    assert "| All message steps |" in lines and "Median" in lines and "Slowest" in lines
    assert "Each run's first turn" in lines and "The other turns" in lines
    assert (
        "`precise-cut-off-mystery-no-gore`, step 1: 9.1 s between the Librarian's last model call and the end" in lines
    )
    assert "6.8 s between the end of find_books and the Librarian's next model call" in lines
    assert "secret-real-case" not in lines
    assert "2 pauses in the real readers' cases" in lines
    assert "after-model work" in lines.casefold()


def test_the_markdown_says_when_nothing_was_timed() -> None:
    lines = "\n".join(timing.reply_time_lines(timing.reply_times([("run-1", [record(step(1, started=None))])])))
    assert "No pause over 2 s" not in lines
    assert "not recorded" in lines


def test_an_old_records_first_turn_ends_where_its_last_span_ends_not_its_stand_in_start_plus_its_seconds() -> None:
    # The stand-in start (the first tool) is later than the real one: adding the step's seconds to it would
    # reach into the next case's turn and call that one a first turn too.
    first = record(step(1, seconds=12.0, started=None, tools=(tool("get_reader_profile", 9.0, 9.5),)), case_id="a")
    second = record(step(1, seconds=15.0, started=None, tools=(tool("find_books", 15.0, 20.0),)), case_id="b")
    unknown = record(step(1, seconds=3.0, started=None), case_id="c")
    times = timing.reply_times([("run-1", [first, second, unknown])])
    assert (times.first.count, times.rest.count, times.every.count) == (1, 1, 3)
    assert times.unplaced_steps == 1
    assert "1 turn with no known start" in "\n".join(timing.reply_time_lines(times))


def test_a_tool_inside_the_previous_model_span_still_counts_as_waited_after() -> None:
    # ADK 2.17 ends a model span only after its response was handled, tools included: find_books runs from 2.5 s
    # to 10 s inside the first span (1 s to 10.2 s), and the next model call starts at 16.8 s.
    s = step(tools=(tool("find_books", 2.5, 10.0),), models=(model(1.0, 10.2), model(16.8, 18.0)))
    after_tool = [p for p in timing.pauses(s) if p.kind == timing.AFTER_TOOL]
    assert [(p.after, p.seconds) for p in after_tool] == [("find_books", pytest.approx(6.8))]


def test_steps_that_never_ran_are_not_zero_second_replies() -> None:
    # A run stopped at its cost cap records the rest of its steps as not run, 0.0 s, with no start.
    from dataclasses import replace

    from agentic_librarian.evals.records import NOT_RUN

    not_run = replace(step(2, seconds=0.0, started=None), error="not run: the run was stopped", error_kind=NOT_RUN)
    ran = record(step(1, seconds=20.0, started=0.0), not_run, case_id="a")
    stopped = record(replace(not_run, index=1), case_id="b")
    times = timing.reply_times([("run-1", [ran, stopped])])
    assert (times.every.count, times.every.median, times.every.mean) == (1, 20.0, 20.0)
    assert times.unplaced_steps == 0 and times.not_run_steps == 2
    assert "2 steps that never ran" in "\n".join(timing.reply_time_lines(times))


def test_a_pause_between_two_and_five_seconds_is_listed() -> None:
    s = step(tools=(tool("find_books", 1.0, 4.0),), models=(model(0.0, 4.5), model(7.0, 8.0)))
    times = timing.reply_times([("run-1", [record(s, case_id="short-wait")])])
    assert [(p.pause.kind, round(p.pause.seconds, 1)) for p in times.long_pauses] == [(timing.AFTER_TOOL, 3.0)]
    assert "`short-wait`, step 1: 3.0 s between the end of find_books" in "\n".join(timing.reply_time_lines(times))


def test_a_model_call_with_no_tool_before_it_does_not_pick_up_an_earlier_tools_end() -> None:
    # Call 1 asks for find_books (ends at 3 s); call 2 starts at 4 s (a 1 s pause). Call 3 starts at 20 s with no
    # tool since call 2: it must not count 17 s since find_books.
    s = step(tools=(tool("find_books", 1.0, 3.0),), models=(model(0.0, 3.5), model(4.0, 5.0), model(20.0, 21.0)))
    after_tool = [(p.after, round(p.seconds, 1)) for p in timing.pauses(s) if p.kind == timing.AFTER_TOOL]
    assert after_tool == [("find_books", 1.0)]


def test_the_section_says_seconds_per_step_is_its_mean_only_when_no_step_was_skipped() -> None:
    from dataclasses import replace

    from agentic_librarian.evals.records import NOT_RUN

    full = "\n".join(timing.reply_time_lines(timing.reply_times([("run-1", [record(step(1, seconds=20.0))])])))
    assert "The mean of all message steps is `seconds_per_step`" in full
    not_run = replace(step(2, seconds=0.0, started=None), error="not run: the run was stopped", error_kind=NOT_RUN)
    stopped = "\n".join(
        timing.reply_time_lines(timing.reply_times([("run-1", [record(step(1, seconds=20.0), not_run)])]))
    )
    assert "The mean of all message steps is `seconds_per_step`" not in stopped
    assert "`seconds_per_step` counts the 1 step that never ran as 0 seconds; this section leaves it out" in stopped
