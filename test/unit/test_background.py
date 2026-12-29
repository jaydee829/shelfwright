"""Work beside a tool's thread: its context, its time limit, and the end of the turn (GH #347)."""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future
from uuid import uuid4

import pytest

from agentic_librarian.core import background
from agentic_librarian.core.background import TimeLeft
from agentic_librarian.core.turn_context import as_turn, get_turn


def _done(value: object = None) -> Future:
    future: Future = Future()
    future.set_result(value)
    return future


def test_work_runs_in_a_thread_that_can_outlive_the_process_and_keeps_the_readers_context() -> None:
    turn = (uuid4(), uuid4())

    with as_turn(*turn):
        came = background.start(lambda: (get_turn(), threading.current_thread().daemon), "a-name")

    assert came.result(timeout=10) == (turn, True)


def test_what_goes_wrong_is_raised_where_the_result_is_asked_for() -> None:
    came = background.start(lambda: 1 / 0, "broken")

    with pytest.raises(ZeroDivisionError):
        came.result(timeout=10)


def test_waiting_ends_when_all_has_come() -> None:
    assert TimeLeft(10).wait(_done(), background.start(lambda: time.sleep(0.05), "slow")) is True


def test_waiting_ends_at_the_limit_and_says_that_something_is_missing() -> None:
    started = time.monotonic()

    assert TimeLeft(0.1).wait(_done(), Future()) is False
    assert 0.1 <= time.monotonic() - started < 5


def test_a_part_never_lasts_longer_than_the_whole() -> None:
    whole = TimeLeft(5)

    assert TimeLeft(60, within=whole).seconds() <= 5
    assert TimeLeft(1, within=whole).seconds() <= 1
    assert TimeLeft(0, within=whole).is_up() and not whole.is_up()


def test_the_end_of_the_turn_is_the_end_of_the_time() -> None:
    """Waiting for something that never comes, with a minute left."""
    waiting = threading.Event()

    def wait() -> tuple[bool, bool, float]:
        time_left = TimeLeft(60)
        waiting.set()
        return time_left.wait(Future()), time_left.is_up(), time_left.seconds()

    with as_turn(uuid4(), uuid4()):
        came = background.start(wait, "waiting")
        assert waiting.wait(10)
    assert came.result(timeout=10) == (False, True, 0.0)
