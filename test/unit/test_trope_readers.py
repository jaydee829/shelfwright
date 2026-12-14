"""Readers see approved tropes only (GH #204, ADR-088): a proposed trope is linked at once and
invisible until the trope discriminator decides it; a rejected one stays unread. Pure tests on
stand-in works and compiled SQL; the same rule against Postgres is in
test/integration/test_trope_vocabulary_db.py."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.api.tropes import ranked_tropes
from agentic_librarian.mcp import server

STATUSES = ("approved", "proposed", "rejected")


def _link(name, status, *, vector=(1.0, 0.0), justification="j", score=1.0):
    trope = SimpleNamespace(name=name, status=status, embedding=list(vector))
    return SimpleNamespace(trope=trope, relevance_score=score, justification=justification)


def _work(links):
    return SimpleNamespace(id=uuid4(), genres=["Fantasy"], moods=[], tropes=links)


def test_the_display_ranking_drops_every_trope_that_is_not_approved():
    links = [_link(f"{status.title()} Trope", status) for status in STATUSES]
    assert [link.trope.name for link in ranked_tropes(links)] == ["Approved Trope"]


def test_the_librarians_trope_names_come_from_approved_tropes_only():
    work = _work([_link("Secret Heir", "proposed", score=1.0), _link("Found Family", "approved", score=0.5)])
    assert server.tool_trope_names(work) == ["Found Family"]


def test_a_works_vibe_reads_approved_trope_vectors_only():
    work = _work([_link("Approved", "approved", vector=(1.0, 0.0)), _link("Proposed", "proposed", vector=(0.0, 1.0))])
    assert server._vibe_score(work, np.array([1.0, 0.0]), None, {}) == pytest.approx(1.0)
    only_hidden = _work([_link("Proposed", "proposed"), _link("Rejected", "rejected")])
    assert server._vibe_score(only_hidden, np.array([1.0, 0.0]), None, {}) == 0.0


@pytest.mark.parametrize(
    "statement",
    [
        pytest.param(lambda: server._trope_rank_select([0.1, 0.2], [uuid4()], 10), id="trope-arm-ranking"),
        pytest.param(lambda: server._neg_trope_distance_select([0.1, 0.2], [uuid4()]), id="negative-exclusion"),
    ],
)
def test_the_search_arms_score_approved_tropes_only(statement):
    sql = str(statement().compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": False}))
    assert "tropes.status = %(status_1)s" in sql
