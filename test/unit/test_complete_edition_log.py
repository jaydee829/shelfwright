"""The completion endpoint's one log line (GH #304): the result of each fill is in the service
log, so an operator can see what a sweep's tasks did without reading response bodies.

The line is written the way `core/search_log` writes its others: one JSON object on stdout.
The app configures no logging, so a `logger.info` here would never reach the service log
(PR #311 review)."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from agentic_librarian.api import internal as internal_mod
from agentic_librarian.api.main import app

client = TestClient(app)


@pytest.fixture
def as_queue(monkeypatch):
    """Past the OIDC gate and under budget: both have their own tests."""
    monkeypatch.setattr(internal_mod, "_require_queue_caller", lambda authorization: None)
    monkeypatch.setattr(internal_mod.budgets, "enrichment_allowed", lambda user_id: (True, ""))


def _completion_lines(out: str) -> list[dict]:
    lines = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    return [line for line in lines if line.get("message") == "edition_completion"]


@pytest.mark.parametrize(("result", "status_code"), [("done", 200), ("empty", 200), ("missing", 404)])
def test_each_completion_writes_its_work_format_and_result_and_no_reader(
    as_queue, monkeypatch, capsys, result, status_code
):
    monkeypatch.setattr(internal_mod.two_phase, "complete_edition", lambda work_id, fmt: result)
    work_id, reader = uuid4(), uuid4()

    response = client.post(
        f"/internal/complete-edition/{work_id}?format=audiobook&user_id={reader}",
        headers={"Authorization": "Bearer x"},
    )

    assert response.status_code == status_code
    out = capsys.readouterr().out
    assert _completion_lines(out) == [
        {
            "severity": "INFO",
            "message": "edition_completion",
            "work_id": str(work_id),
            "format": "audiobook",
            "status": result,
        }
    ]
    assert str(reader) not in out


def test_a_deferred_task_writes_no_completion_line(monkeypatch, capsys):
    """Over budget, the fill did not run: there is no result to report yet."""
    monkeypatch.setattr(internal_mod, "_require_queue_caller", lambda authorization: None)
    monkeypatch.setattr(internal_mod.budgets, "enrichment_allowed", lambda user_id: (False, "over"))
    monkeypatch.setattr(internal_mod, "enqueue_edition_completion", lambda *args, **kwargs: True)
    monkeypatch.setattr(
        internal_mod.two_phase, "complete_edition", lambda work_id, fmt: pytest.fail("the fill ran over budget")
    )

    response = client.post(f"/internal/complete-edition/{uuid4()}?format=ebook", headers={"Authorization": "Bearer x"})

    assert (response.status_code, response.json()["status"]) == (200, "deferred")
    assert _completion_lines(capsys.readouterr().out) == []


# --- a fill that keeps being redelivered is given up (review of PR #318) ---------------------------
#
# The queue redelivers every answer outside 200-299, and a request that outran its deadline,
# up to its --max-attempts=12. Each redelivery of a fill runs its scouts again; for an
# audiobook that is the model call again.


@pytest.mark.parametrize(
    ("retry_count", "runs"),
    [
        pytest.param(None, True, id="no_header"),
        pytest.param("0", True, id="first_delivery"),
        pytest.param("2", True, id="second_redelivery"),
        pytest.param("5", True, id="fifth_redelivery"),
        pytest.param("6", False, id="sixth_redelivery"),
        pytest.param("99", False, id="the_queues_last_attempt"),
        pytest.param("many", True, id="a_header_that_is_no_number"),
    ],
)
def test_a_fill_redelivered_more_than_five_times_is_given_up_with_a_line_and_no_reader(
    as_queue, monkeypatch, capsys, caplog, retry_count, runs
):
    ran = []
    monkeypatch.setattr(
        internal_mod.two_phase, "complete_edition", lambda work_id, fmt: ran.append((work_id, fmt)) or "done"
    )
    work_id, reader = uuid4(), uuid4()
    headers = {"Authorization": "Bearer x"}
    if retry_count is not None:
        headers["X-CloudTasks-TaskRetryCount"] = retry_count
    caplog.set_level("WARNING", logger=internal_mod.__name__)

    response = client.post(f"/internal/complete-edition/{work_id}?format=audiobook&user_id={reader}", headers=headers)

    status = "done" if runs else "gave_up"
    # 200 either way: that is what stops the queue.
    assert (response.status_code, response.json()) == (
        200,
        {"work_id": str(work_id), "format": "audiobook", "status": status},
    )
    assert ran == ([(work_id, "audiobook")] if runs else [])
    out = capsys.readouterr().out
    assert _completion_lines(out) == [
        {
            "severity": "INFO",
            "message": "edition_completion",
            "work_id": str(work_id),
            "format": "audiobook",
            "status": status,
        }
    ]
    warnings = " ".join(record.getMessage() for record in caplog.records)
    assert ("gave up" in warnings and str(work_id) in warnings) is (not runs)
    assert str(reader) not in out and str(reader) not in warnings


def test_a_given_up_fill_is_not_deferred_or_queued_again(monkeypatch, capsys):
    """The count is read before the budget: a task past its limit is not put back on the
    queue for tomorrow as a new task with a count of zero."""
    monkeypatch.setattr(internal_mod, "_require_queue_caller", lambda authorization: None)
    monkeypatch.setattr(
        internal_mod.budgets,
        "enrichment_allowed",
        lambda user_id: pytest.fail("the budget was read for a given-up task"),
    )
    monkeypatch.setattr(
        internal_mod, "enqueue_edition_completion", lambda *args, **kwargs: pytest.fail("a given-up task was queued")
    )
    monkeypatch.setattr(
        internal_mod.two_phase, "complete_edition", lambda work_id, fmt: pytest.fail("a given-up task ran")
    )

    response = client.post(
        f"/internal/complete-edition/{uuid4()}?format=ebook",
        headers={"Authorization": "Bearer x", "X-CloudTasks-TaskRetryCount": "6"},
    )

    assert (response.status_code, response.json()["status"]) == (200, "gave_up")
    assert [line["status"] for line in _completion_lines(capsys.readouterr().out)] == ["gave_up"]


def test_the_queues_gate_still_comes_before_giving_up(monkeypatch, capsys):
    from fastapi import HTTPException

    def refuse(authorization):
        raise HTTPException(status_code=403, detail="not the queue")

    monkeypatch.setattr(internal_mod, "_require_queue_caller", refuse)

    response = client.post(
        f"/internal/complete-edition/{uuid4()}?format=ebook", headers={"X-CloudTasks-TaskRetryCount": "9"}
    )

    assert response.status_code == 403
    assert _completion_lines(capsys.readouterr().out) == []


def test_the_fill_gets_six_runs_and_the_style_scout_keeps_its_three():
    """Review of PR #318: the live queue's first retries come 0.1 s, 0.2 s and 0.4 s apart, so
    a bound of two was spent inside one second of a database restart."""
    assert internal_mod.EDITION_FILL_GIVE_UP_AFTER_RETRIES == 5
    assert internal_mod.STYLE_SCOUT_GIVE_UP_AFTER_RETRIES == 2


def test_the_enrich_queue_is_created_with_a_ten_second_minimum_backoff():
    from pathlib import Path

    script = (Path(__file__).resolve().parents[2] / "infra" / "08-cloud-tasks.sh").read_text(encoding="utf-8")
    flags = next(line for line in script.splitlines() if line.startswith("ENRICH_QUEUE_FLAGS=("))

    assert "--min-backoff=10s" in flags
    assert "--max-attempts=12" in flags and "--max-concurrent-dispatches=4" in flags  # as they were
