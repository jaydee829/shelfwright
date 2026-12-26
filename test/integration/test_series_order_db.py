"""GH #300 / ADR-111: the order report, driven the way the operator runs it (CLAUDE.md rule 6)
against Postgres: a dry run through the command line writes the report and the checkpoint,
and `--apply --report <that file> --expect-report-sha256 <sha>` consumes it. Hardcover's
series-side request replays the answers recorded live on 2026-12-26 through a fake request
seam; the scout is a fake keyed by series name (no model is called by any test here).
Everything else is the real tool against Postgres.

Seeded catalog, one shape per row of the design's table and per row the tool must leave alone:

* "Discworld" (1018) and its "City Watch" (11094), both holding "Guards! Guards!": a universe
  list the scout agrees with (off, by `data`) and a plain series it says matters (on, `scout`);
* "Hercule Poirot" (1157): the scout is unsure (both answers kept, listed for the owner);
* "The Realm of the Elderlings" (7744): the rule calls it a universe list, the scout says
  order matters (they disagree: kept, listed);
* "Tide Tales", no Hardcover id: the scout alone (off, `scout`);
* "BookShots" (777), ruled not a series, and "Owned" (888), the owner's decision: never asked,
  never written.

Every test compares works, authors, credits, series (every column but `created_at`) and links
before and after, so a row changed that the report did not name fails."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, text

from agentic_librarian.db.models import Author, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import report_store
from agentic_librarian.etl import series_order as so
from agentic_librarian.scouts import grounded_llm
from agentic_librarian.scouts.metadata_scout import HardcoverScout
from agentic_librarian.series import order, service
from agentic_librarian.series.order import DATA, DOES_NOT_MATTER, MATTERS, OWNER, SCOUT, UNSURE, ScoutAnswer

pytestmark = pytest.mark.db_integration

FIXTURES = Path(__file__).resolve().parents[1] / "data" / "series_order_live"
RECORDED = {
    1018: "discworld",
    11094: "city_watch",
    1157: "hercule_poirot",
    7744: "the_realm_of_the_elderlings",
}
SCOUT_SAYS = {
    "Discworld": DOES_NOT_MATTER,
    "Discworld - Ankh-Morpork City Watch": MATTERS,
    "Hercule Poirot": UNSURE,
    "The Realm of the Elderlings": MATTERS,
    "Tide Tales": DOES_NOT_MATTER,
}


class FakeHardcover:
    """The real scout's `_graphql` over a request seam that replays the recorded answers."""

    source_name = "HardcoverScout"
    api_key = "replayed"

    def __init__(self) -> None:
        self.asked: list[int] = []

    def _make_request(self, method, url, **kwargs):
        series_id = kwargs["json"]["variables"]["id"]
        self.asked.append(series_id)
        raw = json.loads((FIXTURES / f"{RECORDED[series_id]}.json").read_text(encoding="utf-8"))
        return raw["hardcover_response"]

    def _graphql(self, query, variables, *, light=False):
        return HardcoverScout._graphql(self, query, variables)


class FakeOrderScout:
    model_name = "fake-model"
    backend = "gemini"
    shape_enforced = True

    def __init__(self) -> None:
        self.asked: list[str] = []

    def question_key(self, name, authors, volumes):
        return f"{self.backend}|{name}|{','.join(authors)}|{[(v.position, v.title) for v in volumes]}"

    def ask(self, name, authors, volumes):
        self.asked.append(name)
        grounded_llm.record_llm_call("gemini", "fake-model", 100, 20)
        return ScoutAnswer(SCOUT_SAYS[name], f"The scout on {name}.", {"model": "fake-model", "prompt_version": 1})


@pytest.fixture
def manager(db_url):
    m = DatabaseManager(db_url)
    yield m
    m.engine.dispose()


@pytest.fixture(autouse=True)
def _operator_env(monkeypatch, db_url):
    monkeypatch.setenv("DATABASE_URL", db_url)


@pytest.fixture
def sources(monkeypatch) -> tuple[FakeHardcover, FakeOrderScout]:
    hardcover, scout = FakeHardcover(), FakeOrderScout()
    monkeypatch.setattr(so, "_hardcover_scout", lambda: hardcover)
    monkeypatch.setattr(so, "_order_scout", lambda **_kwargs: scout)
    return hardcover, scout


SERIES_ROWS = {
    # key: (name, Hardcover id, extra columns)
    "discworld": ("Discworld", 1018, {}),
    "city_watch": ("Discworld - Ankh-Morpork City Watch", 11094, {}),
    "poirot": ("Hercule Poirot", 1157, {}),
    "elderlings": ("The Realm of the Elderlings", 7744, {}),
    "tide": ("Tide Tales", None, {}),
    "bookshots": ("BookShots", 777, {"not_a_series_at": text("now()")}),
    "owned": (
        "Owned",
        888,
        {"order_matters": False, "order_decided_by": OWNER, "order_decided_at": text("now()"), "order_reason": "Mine."},
    ),
}
WORKS = {
    # title: (author, [(series key, position)])
    "Guards! Guards!": ("Terry Pratchett", [("discworld", 8), ("city_watch", 1)]),
    "Murder on the Orient Express": ("Agatha Christie", [("poirot", 10)]),
    "Assassin's Apprentice": ("Robin Hobb", [("elderlings", 1)]),
    "A Web Serial": ("Mara Ellison", [("tide", 2)]),
    "A Short Thriller": ("Mara Ellison", [("bookshots", 1)]),
    "An Owned Book": ("Mara Ellison", [("owned", 1)]),
}


def _seed(manager) -> dict[str, UUID]:
    ids = {key: uuid4() for key in SERIES_ROWS}
    with manager.get_session() as session:
        for key, (name, hardcover_id, extra) in SERIES_ROWS.items():
            session.execute(
                insert(service.SERIES).values(
                    id=ids[key], name=name, match_key=name.lower(), hardcover_series_id=hardcover_id, **extra
                )
            )
        authors: dict[str, UUID] = {}
        for title, (author, links) in WORKS.items():
            work = Work(title=title)
            session.add(work)
            if author not in authors:
                row = Author(name=author)
                session.add(row)
                session.flush()
                authors[author] = row.id
            session.flush()
            session.add(WorkContributor(work_id=work.id, author_id=authors[author], role="Author"))
            for key, position in links:
                session.execute(
                    insert(service.WORK_SERIES).values(
                        work_id=work.id,
                        series_id=ids[key],
                        position=position,
                        position_text=str(position),
                        source="hardcover",
                    )
                )
        session.flush()
    return ids


_TABLES = {
    "works": "SELECT id, title FROM works",
    "authors": "SELECT id, name FROM authors",
    "work_contributors": "SELECT work_id, author_id, role FROM work_contributors",
    "series": (
        "SELECT id, name, match_key, alias_keys, hardcover_series_id, main_books_count, order_matters, "
        "order_decided_by, order_decided_at IS NOT NULL, order_reason, order_evidence::text, alias_hardcover_ids, "
        "owner_named_at, not_a_series_at, merged_series_ids FROM series"
    ),
    "work_series": "SELECT work_id, series_id, position, position_text, source, agreed_with FROM work_series",
}


def _snapshot(manager) -> dict[str, set]:
    with manager.engine.connect() as connection:
        return {
            table: {tuple(tuple(v) if isinstance(v, list) else v for v in row) for row in connection.execute(text(sql))}
            for table, sql in _TABLES.items()
        }


def _order(manager) -> dict[UUID, tuple]:
    with manager.engine.connect() as connection:
        return {
            row.id: (row.order_matters, row.order_decided_by, row.order_reason, row.order_evidence, row.decided)
            for row in connection.execute(
                text(
                    "SELECT id, order_matters, order_decided_by, order_reason, order_evidence, "
                    "order_decided_at IS NOT NULL AS decided FROM series"
                )
            )
        }


def _dry_run(tmp_path: Path, name: str, *extra: str, expect: int = 0) -> tuple[Path, dict | None]:
    report = tmp_path / name
    arguments = ["--report", str(report), "--request-interval", "0", *extra]
    if "--rulings-only" not in extra:
        arguments += ["--checkpoint", str(tmp_path / "answers.jsonl")]
    assert so.main(arguments) == expect
    return report, (json.loads(report.read_text(encoding="utf-8")) if report.exists() else None)


def _apply(report: Path) -> int:
    return so.main(
        ["--apply", "--report", str(report), "--expect-report-sha256", report_store.sha256(report.read_bytes())]
    )


def _unchanged_but_series(before: dict, after: dict) -> None:
    for table in ("works", "authors", "work_contributors", "work_series"):
        assert after[table] == before[table], table


def test_dry_run_then_apply_writes_exactly_the_reviewed_flags_and_settles(manager, tmp_path, sources, capsys):
    hardcover, scout = sources
    ids = _seed(manager)
    before, flags_before = _snapshot(manager), _order(manager)

    report_path, report = _dry_run(tmp_path, "report.json")

    assert _snapshot(manager) == before, "a dry run must change nothing"
    printed = capsys.readouterr().out
    assert "Before asking: 5 series in scope. Hardcover requests: 4" in printed
    assert "questions to the scout: 5" in printed and "up to 10 billed model calls" in printed
    # Never the dismissed row nor the owner's; one request a series with a Hardcover id.
    assert sorted(hardcover.asked) == sorted(RECORDED)
    assert sorted(scout.asked) == sorted(SCOUT_SAYS)
    summary = report["summary"]
    assert summary["by_operation"] == {so.SET_ORDER: 3, so.KEEP_ANSWERS: 2, so.CLEAR_ORDER: 0}
    assert summary["run"]["hardcover_requests"] == 4 and summary["run"]["questions_asked"] == 5
    assert summary["run"]["billed_model_calls"] == 5
    five = {"vendor": "gemini", "model": "fake-model", "calls": 5, "input_tokens": 500, "output_tokens": 100}
    assert summary["run"]["usage_this_run"] == [five] and summary["run"]["usage_pricing_these_answers"] == [five]
    assert summary["run"]["usage_reused_paid_earlier"] == []
    assert so.main(["--settle-check", "--report", str(report_path)]) == 1  # not applied yet
    assert {e["series_id"] for e in report["for_owner_ruling"]} == {str(ids["poirot"]), str(ids["elderlings"])}
    assert {(e["series_id"], e["decided_by"]) for e in report["order_does_not_matter"]} == {
        (str(ids["discworld"]), DATA),
        (str(ids["tide"]), SCOUT),
    }
    assert [e["series_id"] for e in report["already_does_not_matter"]] == [str(ids["owned"])]

    assert _apply(report_path) == 0

    after, flags = _snapshot(manager), _order(manager)
    _unchanged_but_series(before, after)
    changed = {series_id for series_id in flags if flags[series_id] != flags_before[series_id]}
    assert changed == {ids[k] for k in ("discworld", "city_watch", "poirot", "elderlings", "tide")}
    discworld = flags[ids["discworld"]]
    assert discworld[:3] == (False, DATA, "40 of 41 main volumes are in smaller series") and discworld[4] is True
    assert discworld[3]["data"]["verdict"] == order.UNIVERSE_LIST and discworld[3]["scout"]["answer"] == DOES_NOT_MATTER
    assert discworld[3]["data"]["hardcover_series_id"] == 1018
    assert flags[ids["city_watch"]][:3] == (True, SCOUT, "The scout on Discworld - Ankh-Morpork City Watch.")
    assert flags[ids["tide"]][:3] == (False, SCOUT, "The scout on Tide Tales.")
    assert flags[ids["tide"]][3]["data"]["reason"] == "the series has no Hardcover id"
    for key, answer in (("poirot", UNSURE), ("elderlings", MATTERS)):
        matters, decided_by, reason, evidence, decided = flags[ids[key]]
        assert (matters, decided_by, reason, decided) == (True, None, None, False)
        assert evidence["scout"]["answer"] == answer and "verdict" in evidence["data"]
    for key in ("bookshots", "owned"):
        assert flags[ids[key]] == flags_before[ids[key]]

    # Settle: the report re-planned now plans nothing, and a new dry run asks nothing and plans nothing.
    assert so.main(["--settle-check", "--report", str(report_path)]) == 0
    hardcover.asked.clear()
    scout.asked.clear()
    _again_path, again = _dry_run(tmp_path, "again.json")
    assert hardcover.asked == [] and scout.asked == []
    assert again["operations"] == []
    assert {e["series_id"] for e in again["waiting_from_earlier_runs"]} == {str(ids["poirot"]), str(ids["elderlings"])}


def test_a_trial_states_its_usage_and_the_full_run_does_not_pay_again(manager, tmp_path, sources):
    hardcover, scout = sources
    _seed(manager)

    _trial_path, trial = _dry_run(tmp_path, "trial.json", "--limit", "2")
    assert trial["summary"]["run"]["questions_asked"] == 2 and trial["summary"]["run"]["limit"] == 2
    assert trial["summary"]["run"]["usage_this_run"][0]["calls"] == 2
    first_two = list(scout.asked)
    scout.asked.clear()

    _full_path, full = _dry_run(tmp_path, "full.json")

    assert len(scout.asked) == 3 and not set(scout.asked) & set(first_two)
    assert full["summary"]["run"]["answers_reused"]["scout"] == 2
    # The full report still states what priced every answer it holds, the trial's included.
    assert full["summary"]["run"]["usage_reused_paid_earlier"][0]["calls"] == 2
    assert full["summary"]["run"]["usage_pricing_these_answers"][0]["calls"] == 5
    assert len(full["operations"]) == 5


def test_the_apply_refuses_when_a_flag_was_decided_in_between(manager, tmp_path, sources):
    ids = _seed(manager)
    report_path, _report = _dry_run(tmp_path, "report.json")
    with manager.get_session() as session:
        assert (
            order.record_decision(
                session,
                ids["city_watch"],
                order_matters=False,
                decided_by=SCOUT,
                reason="Decided meanwhile.",
                evidence={},
            )
            == 1
        )
    decided = _snapshot(manager)

    assert _apply(report_path) == 1

    assert _snapshot(manager) == decided


def test_an_owner_ruling_made_in_between_refuses_the_older_report_and_survives_later_runs(
    manager, tmp_path, sources, capsys
):
    hardcover, scout = sources
    ids = _seed(manager)
    older_path, _older = _dry_run(tmp_path, "older.json")
    ruling_path, ruling = _dry_run(
        tmp_path,
        "ruling.json",
        "--rulings-only",
        "--set-order",
        str(ids["elderlings"]),
        "on",
        "Its trilogies in order.",
    )
    assert ruling["summary"]["by_operation"][so.SET_ORDER] == 1
    assert _apply(ruling_path) == 0
    ruled = _order(manager)[ids["elderlings"]]
    assert ruled[:3] == (True, OWNER, "Its trilogies in order.")
    capsys.readouterr()

    assert _apply(older_path) == 1
    assert "drifted" in capsys.readouterr().out
    assert _order(manager)[ids["elderlings"]] == ruled

    # A later run of both deciders never asks about, nor writes, the owner's row.
    hardcover.asked.clear()
    scout.asked.clear()
    later_path, later = _dry_run(tmp_path, "later.json")
    assert "The Realm of the Elderlings" not in scout.asked and 7744 not in hardcover.asked
    assert all(token[1] != str(ids["elderlings"]) for token in later["operations"])
    assert _apply(later_path) == 0
    assert _order(manager)[ids["elderlings"]] == ruled


def test_the_owners_clear_asks_afresh_even_with_the_same_checkpoint(manager, tmp_path, sources):
    hardcover, scout = sources
    ids = _seed(manager)
    first_path, _first = _dry_run(tmp_path, "first.json")
    assert _apply(first_path) == 0
    assert _order(manager)[ids["discworld"]][:2] == (False, DATA)
    clear_path, _clear = _dry_run(
        tmp_path, "clear.json", "--rulings-only", "--set-order", "hardcover:1018", "clear", "Ask the deciders again."
    )
    assert _apply(clear_path) == 0
    matters, decided_by, reason, evidence, decided = _order(manager)[ids["discworld"]]
    assert (matters, decided_by, reason, decided) == (True, None, None, False)
    assert set(evidence) == {order.CLEARED_AT}
    hardcover.asked.clear()
    scout.asked.clear()

    # The checkpoint still holds Discworld's answers from before the clear: they are not replayed.
    next_path, following = _dry_run(tmp_path, "next.json")

    assert hardcover.asked == [1018] and scout.asked == ["Discworld"]
    assert [(token[0], token[1]) for token in following["operations"]] == [(so.SET_ORDER, str(ids["discworld"]))]
    assert _apply(next_path) == 0
    assert _order(manager)[ids["discworld"]][:2] == (False, DATA)


def test_the_apply_refuses_when_a_row_was_ruled_not_a_series_in_between(manager, tmp_path, sources):
    ids = _seed(manager)
    report_path, _report = _dry_run(tmp_path, "report.json")
    with manager.get_session() as session:
        assert service.mark_not_a_series(session, ids["tide"]) == 1
    ruled = _snapshot(manager)

    assert _apply(report_path) == 1

    assert _snapshot(manager) == ruled


def test_the_apply_refuses_when_a_row_was_merged_away_in_between(manager, tmp_path, sources):
    ids = _seed(manager)
    report_path, _report = _dry_run(tmp_path, "report.json")
    with manager.engine.begin() as connection:
        # What a series merge leaves of the merged row: its links moved, the row deleted.
        connection.execute(text("DELETE FROM work_series WHERE series_id = :id"), {"id": ids["tide"]})
        connection.execute(text("DELETE FROM series WHERE id = :id"), {"id": ids["tide"]})
    merged = _snapshot(manager)

    assert _apply(report_path) == 1

    assert _snapshot(manager) == merged


def test_the_apply_calls_nothing(manager, tmp_path, sources, monkeypatch):
    _seed(manager)
    report_path, _report = _dry_run(tmp_path, "report.json")

    def refuse(*_args, **_kwargs):
        raise AssertionError("the apply called an outside source")

    monkeypatch.setattr(so, "_hardcover_scout", refuse)
    monkeypatch.setattr(so, "_order_scout", refuse)
    monkeypatch.setattr(HardcoverScout, "_make_request", refuse)
    monkeypatch.setattr(grounded_llm, "get_grounded_llm", refuse)

    assert _apply(report_path) == 0


def test_a_second_dry_run_to_the_same_report_name_refuses_and_leaves_the_first(manager, tmp_path, sources):
    _seed(manager)
    report_path, _report = _dry_run(tmp_path, "report.json")
    first = report_path.read_bytes()

    _dry_run(tmp_path, "report.json", expect=1)

    assert report_path.read_bytes() == first


def test_the_writer_statements_execute_as_compiled(manager):
    ids = _seed(manager)
    with manager.get_session() as session:
        # A model may not decide a row the owner decided, nor one ruled not a series.
        args = {"order_matters": True, "decided_by": SCOUT, "reason": "r", "evidence": {}}
        assert order.record_decision(session, ids["owned"], **args) == 0
        assert order.record_decision(session, ids["bookshots"], **args) == 0
        assert order.record_answers(session, ids["owned"], {"data": {}, "scout": {}}) == 0
        # The owner replaces a decision only when he names the one he replaces.
        owner = {"order_matters": True, "decided_by": OWNER, "reason": "Mine now.", "evidence": {"owner": {}}}
        assert order.record_decision(session, ids["owned"], **owner) == 0
        assert order.record_decision(session, ids["owned"], **owner, was_decided_by=OWNER) == 1
        assert order.clear_decision(session, ids["owned"], was_decided_by=SCOUT) == 0
        assert order.clear_decision(session, ids["owned"], was_decided_by=OWNER) == 1
        assert order.record_decision(session, ids["owned"], **args) == 1
        rows = session.execute(order.lock_rows_statement([ids["owned"]])).all()
    assert [(r.order_matters, r.order_decided_by, r.order_reason) for r in rows] == [(True, SCOUT, "r")]
