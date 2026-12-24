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
