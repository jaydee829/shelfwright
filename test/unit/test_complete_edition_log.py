"""The completion endpoint's one log line (GH #304): the result of each fill is in the service
log, so an operator can see what a sweep's tasks did without reading response bodies."""

from __future__ import annotations

import logging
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


@pytest.mark.parametrize(("result", "status_code"), [("done", 200), ("empty", 200), ("missing", 404)])
def test_each_completion_logs_its_work_format_and_result_and_no_reader(
    as_queue, monkeypatch, caplog, result, status_code
):
    monkeypatch.setattr(internal_mod.two_phase, "complete_edition", lambda work_id, fmt: result)
    work_id, reader = uuid4(), uuid4()

    with caplog.at_level(logging.INFO, logger="agentic_librarian.api.internal"):
        response = client.post(
            f"/internal/complete-edition/{work_id}?format=audiobook&user_id={reader}",
            headers={"Authorization": "Bearer x"},
        )

    assert response.status_code == status_code
    lines = [r.getMessage() for r in caplog.records if r.name == "agentic_librarian.api.internal"]
    assert lines == [f"edition completion: work_id={work_id} format=audiobook status={result}"]
    assert str(reader) not in caplog.text
