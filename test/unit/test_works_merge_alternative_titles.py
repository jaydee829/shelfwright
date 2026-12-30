"""A works merge whose loser holds an alternative title (GH #373, ADR-136) refuses before it writes, naming the work
and its titles, instead of failing at the delete on the foreign key. Slice 3 will move the titles to the survivor.
Without the table (before migration b4c5d6e7f8a9) the check asks nothing. The plan and the apply on Postgres are
test/integration/test_alternative_titles_db.py's (CI)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.enrichment import alternative_titles
from agentic_librarian.etl import dedup_backfill

LOSER, OTHER_LOSER, SURVIVOR = UUID(int=2), UUID(int=3), UUID(int=1)


class _Session:
    def __init__(self, rows, *, table=True):
        self.rows, self.statements = rows, []
        self.info = {alternative_titles.READABLE: table}

    def execute(self, statement, _params=None):
        self.statements.append(statement)
        return SimpleNamespace(all=lambda: list(self.rows))


def _composition(*losers):
    return SimpleNamespace(survivor_id=SURVIVOR, loser_ids=list(losers), delete_work_ids=list(losers))


def test_a_loser_with_alternative_titles_refuses_naming_it_and_them():
    session = _Session([(LOSER, "The Final Empire"), (LOSER, "Mistborn: The Final Empire")])
    with pytest.raises(dedup_backfill.LoserHoldsAlternativeTitlesError) as refused:
        dedup_backfill.refuse_if_losers_hold_alternative_titles(session, [_composition(LOSER, OTHER_LOSER)])
    message = str(refused.value)
    assert str(LOSER) in message and "'The Final Empire'" in message and "'Mistborn: The Final Empire'" in message
    assert "Nothing was changed" in message and "#373" in message
    assert isinstance(refused.value, ValueError)  # the CLI's refusal path catches it and rolls back
    (statement,) = session.statements
    compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"render_postcompile": True})
    assert " ".join(str(compiled).split()) == (
        "SELECT work_alternative_titles.work_id, work_alternative_titles.title FROM work_alternative_titles "
        "WHERE work_alternative_titles.work_id IN (%(work_id_1_1)s::UUID, %(work_id_1_2)s::UUID)"
    )
    assert set(compiled.params.values()) == {LOSER, OTHER_LOSER}  # the losers only, never the survivor


def test_losers_without_alternative_titles_pass():
    dedup_backfill.refuse_if_losers_hold_alternative_titles(_Session([]), [_composition(LOSER)])


def test_before_the_migration_nothing_is_asked():
    session = _Session([(LOSER, "The Final Empire")], table=False)
    dedup_backfill.refuse_if_losers_hold_alternative_titles(session, [_composition(LOSER)])
    assert session.statements == []


def test_no_loser_asks_nothing():
    session = _Session([])
    dedup_backfill.refuse_if_losers_hold_alternative_titles(session, [_composition()])
    assert session.statements == []


def test_the_apply_checks_before_its_first_write(monkeypatch):
    """`apply_works_merge` asks right after the drift check and the legacy-style check, before any write."""
    calls = []
    monkeypatch.setattr(dedup_backfill, "parse_works_merge_report", lambda _text: set())
    monkeypatch.setattr(dedup_backfill, "plan_works_merge", lambda _s: SimpleNamespace())
    monkeypatch.setattr(dedup_backfill, "applyable_works_merge_clusters", lambda _c: ["cluster"])
    monkeypatch.setattr(dedup_backfill, "compose_cluster_merge", lambda _s, _c: _composition(LOSER))
    monkeypatch.setattr(dedup_backfill, "works_merge_tokens", lambda _c: set())
    monkeypatch.setattr(dedup_backfill, "_refuse_stale_titles", lambda _s, _c: calls.append("titles"))
    monkeypatch.setattr(dedup_backfill.legacy_styles, "refuse_if_referenced", lambda _s, **_k: calls.append("legacy"))
    monkeypatch.setattr(dedup_backfill.Path, "read_text", lambda _self, encoding=None: "")

    def refuse(_session, _compositions):
        calls.append("alternatives")
        raise dedup_backfill.LoserHoldsAlternativeTitlesError("held")

    monkeypatch.setattr(dedup_backfill, "refuse_if_losers_hold_alternative_titles", refuse)
    session = SimpleNamespace(query=lambda *_a: pytest.fail("read or wrote past the check"))
    with pytest.raises(dedup_backfill.LoserHoldsAlternativeTitlesError):
        dedup_backfill.apply_works_merge(session, "report.txt")
    assert calls == ["titles", "legacy", "alternatives"]
