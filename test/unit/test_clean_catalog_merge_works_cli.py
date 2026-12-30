"""CLI-level test for --merge-works (Spec 2026-07-14 PR-2, H1+H2) — mirrors
test_clean_catalog_repair_fallbacks_cli.py's dry-run-only structure. --merge-works is
ALWAYS a dry-run (no --yes / prod-url / --report guard to test here — just the report-write/
return-0 wiring), but since H2 it also composes the merge plan and writes the token-bearing
apply report. The planner/report mechanics themselves are covered by test/unit/test_works_merge.py
(pure) and test/integration/test_works_merge.py (db_integration); --merge-works-apply's own
guard/drift-gate CLI wiring is covered by test/unit/test_clean_catalog_merge_works_apply_cli.py."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

spec = importlib.util.spec_from_file_location(
    "clean_catalog", Path(__file__).resolve().parents[2] / "scripts" / "clean_catalog.py"
)
clean_catalog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(clean_catalog)


class _Result:
    def __init__(self, value):
        self._value = value

    def scalar(self):
        return self._value


class _Sess:
    """A session that records what is executed on it. `read_only` is what the database
    answers to SHOW transaction_read_only."""

    def __init__(self, *, dialect="postgresql", read_only="on"):
        self.dialect, self.read_only = dialect, read_only
        self.executed: list[str] = []
        # A database without the table of alternative titles (GH #373): the merge as before it.
        self.info = {"alternative_titles_readable": False}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name=self.dialect))

    def execute(self, statement):
        self.executed.append(str(statement))
        return _Result(self.read_only)


def _patch_db(monkeypatch, *, url="postgresql://u:p@localhost/db", session=None):
    session = session or _Sess()
    monkeypatch.setattr(clean_catalog, "resolve_database_url", lambda: url)
    monkeypatch.setattr(
        clean_catalog, "DatabaseManager", lambda db_url: type("M", (), {"get_session": lambda s: session})()
    )
    return session


def test_merge_works_dry_run_never_applies(monkeypatch, capsys, tmp_path):
    """--merge-works always writes a report and returns 0 without --yes or a prod URL — it's
    read-only by construction, even against what CLI dispatch treats as a non-prod localhost
    URL. plan_works_merge itself does real SQLAlchemy query-building — stub it, same as the
    repair-fallbacks CLI test stubs plan_fallback_repair. An empty WorksMergeClusters has no
    applyable clusters, so compose_cluster_merge is never called and needs no stub."""
    _patch_db(monkeypatch, url="postgresql://u:p@localhost/db")
    monkeypatch.setattr(
        clean_catalog.dedup_backfill,
        "plan_works_merge",
        lambda session: clean_catalog.dedup_backfill.WorksMergeClusters(),
    )
    monkeypatch.chdir(tmp_path)
    rc = clean_catalog.main(["--merge-works"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "works-merge plan (detection" in out
    assert "apply composition (PR-2 part 2)" in out
    assert "apply with: --merge-works-apply --yes --report" in out
    assert (tmp_path / "data" / "reports").exists()
    written = list((tmp_path / "data" / "reports").glob("works-merge-*.txt"))
    assert len(written) == 1
    report_text = written[0].read_text(encoding="utf-8")
    assert "NEVER APPLIED" in report_text
    assert clean_catalog.dedup_backfill.PLAN_TOKENS_START in report_text
    assert clean_catalog.dedup_backfill.PLAN_TOKENS_END in report_text


READ_ONLY_STATEMENTS = ["SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY", "SHOW transaction_read_only"]


def test_merge_works_plans_inside_a_read_only_transaction(monkeypatch, tmp_path):
    """The dry run is what the owner approves as read-only against prod: the transaction is
    made READ ONLY, and checked, before the plan reads anything, so Postgres itself refuses a
    write."""
    session = _patch_db(monkeypatch)
    executed_before_plan = []

    def _plan(planning_session):
        executed_before_plan.extend(planning_session.executed)
        return clean_catalog.dedup_backfill.WorksMergeClusters()

    monkeypatch.setattr(clean_catalog.dedup_backfill, "plan_works_merge", _plan)
    monkeypatch.chdir(tmp_path)

    assert clean_catalog.main(["--merge-works"]) == 0
    assert executed_before_plan == READ_ONLY_STATEMENTS
    assert session.executed == READ_ONLY_STATEMENTS


def test_merge_works_refuses_to_plan_when_the_transaction_is_not_read_only(monkeypatch, capsys, tmp_path):
    _patch_db(monkeypatch, session=_Sess(read_only="off"))
    monkeypatch.setattr(
        clean_catalog.dedup_backfill,
        "plan_works_merge",
        lambda session: pytest.fail("planned in a transaction that is not READ ONLY"),
    )
    monkeypatch.chdir(tmp_path)

    assert clean_catalog.main(["--merge-works"]) == 1
    assert "REFUSING --merge-works: the dry-run transaction is not READ ONLY" in capsys.readouterr().out
    assert not (tmp_path / "data").exists()


def test_merge_works_sends_no_postgres_statement_to_another_dialect(monkeypatch, tmp_path):
    session = _patch_db(monkeypatch, session=_Sess(dialect="sqlite"))
    monkeypatch.setattr(
        clean_catalog.dedup_backfill,
        "plan_works_merge",
        lambda session: clean_catalog.dedup_backfill.WorksMergeClusters(),
    )
    monkeypatch.chdir(tmp_path)

    assert clean_catalog.main(["--merge-works"]) == 0
    assert session.executed == []


def test_merge_works_prints_each_new_class_and_why_every_pair_was_detected(monkeypatch, capsys, tmp_path):
    """The reviewer can tell a label pair from the other classes in the plan itself, not only
    in the report file: the class, the rule and the two titles are printed per pair, and so is
    the note that the merge would delete the only title carrying the series label."""
    db = clean_catalog.dedup_backfill
    bare, labelled, hub, first, second = sorted((uuid4() for _ in range(5)), key=str)
    titles = {
        bare: "Glass Orchard",
        labelled: "Glass Orchard (The Tidewrights, #1)",
        hub: "Hollow Tide",
        first: "Hollow Tide (Marrow Coast, #1)",
        second: "Hollow Tide (Marrow Coast, #2)",
    }
    stats = {
        wid: db.WorkStats(
            work_id=wid,
            title=title,
            justified_trope_links=4 if wid == bare else 0,
            deep_enriched_at=None,
            edition_count=0,
        )
        for wid, title in titles.items()
    }
    found = db.lookup_rule_pairs((wid, title, "Mara Ellison") for wid, title in titles.items())
    clusters = db.plan_works_merge_clusters(
        same_isbn_pairs=[],
        same_identity_pairs=[],
        detected_duplicate_pairs=[],
        fuzzy_pairs=[],
        lookup_rule_pairs=found.applyable,
        lookup_conflicts=found.conflict_groups,
        lookup_matches=found.matches,
        pair_details={"works_lookup_rule": found.details, "works_lookup_rule_conflict": found.details},
        stats_by_work=stats,
    )
    _patch_db(monkeypatch)
    monkeypatch.setattr(db, "plan_works_merge", lambda session: clusters)
    monkeypatch.setattr(
        db,
        "compose_cluster_merge",
        lambda session, cluster: db.WorkMergeComposition(
            cluster=cluster,
            survivor_id=cluster.survivor_id,
            loser_ids=[wid for wid in cluster.work_ids if wid != cluster.survivor_id],
            delete_work_ids=[wid for wid in cluster.work_ids if wid != cluster.survivor_id],
        ),
    )
    monkeypatch.chdir(tmp_path)

    assert clean_catalog.main(["--merge-works"]) == 0
    out = capsys.readouterr().out
    lines = [line.strip() for line in out.splitlines()]

    assert "works_lookup_rule                1" in lines
    assert "works_lookup_rule_conflict       1" in lines
    assert "--- works_lookup_rule ---" in lines
    assert "--- works_lookup_rule_conflict  (NEVER APPLIED — operator triage only) ---" in lines
    assert (
        f"why: {bare} + {labelled}: works_lookup_rule (title_without_label: 'Glass Orchard' is "
        "'Glass Orchard (The Tidewrights, #1)' without its trailing label; author 'Mara Ellison')"
    ) in lines
    assert sum(line.startswith("why: ") and "works_lookup_rule_conflict" in line for line in lines) == 2
    assert (
        f"CONFLICT: {first} and {second} are two different books by the lookup's rule: "
        "'Hollow Tide (Marrow Coast, #1)' / 'Hollow Tide (Marrow Coast, #2)'"
    ) in lines
    assert "--- works_conflict_blocked  (NEVER APPLIED — operator triage only) ---" in lines
    assert "--- works_lookup_rule_other_label  (NEVER APPLIED — operator triage only) ---" in lines
    # Only the applyable pair is composed and tokenised; the conflict is listed and left alone.
    (report,) = (tmp_path / "data" / "reports").glob("works-merge-*.txt")
    tokens = db.parse_works_merge_report(report.read_text(encoding="utf-8"))
    assert tokens == {f"merge_cluster:{bare}:{[str(labelled)]}", f"delete_work:{labelled}"}


def _many_clusters(count: int, *, report_only: int = 0):
    """`count` applyable lookup pairs and `report_only` fuzzy pairs, each of two made-up works."""
    db = clean_catalog.dedup_backfill
    ids = sorted((uuid4() for _ in range(2 * (count + report_only))), key=str)
    pairs = [(ids[2 * n], ids[2 * n + 1]) for n in range(count + report_only)]
    stats = {
        wid: db.WorkStats(
            work_id=wid,
            title=f"Invented Book {n // 2}",
            justified_trope_links=0,
            deep_enriched_at=None,
            edition_count=0,
        )
        for n, wid in enumerate(ids)
    }
    return pairs, db.plan_works_merge_clusters(
        same_isbn_pairs=[],
        same_identity_pairs=[],
        detected_duplicate_pairs=[],
        lookup_rule_pairs=pairs[:count],
        fuzzy_pairs=pairs[count:],
        stats_by_work=stats,
    )


def _run_dry_run(monkeypatch, capsys, tmp_path, clusters, *, stale_pitch_reasons=0) -> tuple[list[str], str]:
    db = clean_catalog.dedup_backfill
    _patch_db(monkeypatch)
    monkeypatch.setattr(db, "plan_works_merge", lambda session: clusters)
    monkeypatch.setattr(
        db,
        "compose_cluster_merge",
        lambda session, cluster: db.WorkMergeComposition(
            cluster=cluster,
            survivor_id=cluster.survivor_id,
            loser_ids=[wid for wid in cluster.work_ids if wid != cluster.survivor_id],
            delete_work_ids=[wid for wid in cluster.work_ids if wid != cluster.survivor_id],
            survivor_title="Invented Book",
            retitle="Invented Book (Made Up, #1)",
            stale_pitch_reasons=stale_pitch_reasons,
        ),
    )
    monkeypatch.chdir(tmp_path)
    assert clean_catalog.main(["--merge-works"]) == 0
    (report,) = (tmp_path / "data" / "reports").glob("works-merge-*.txt")
    return [line.strip() for line in capsys.readouterr().out.splitlines()], str(report.relative_to(tmp_path))


def test_every_applyable_cluster_is_printed_however_many_there_are(monkeypatch, capsys, tmp_path):
    """PR #303 review: the terminal plan stopped at 20 clusters per class with no word about
    the rest, and prod holds 21 lookup pairs: an approval read from the terminal missed a
    merge. Every cluster that would be merged is printed, with its composition."""
    pairs, clusters = _many_clusters(25)

    lines, _report = _run_dry_run(monkeypatch, capsys, tmp_path, clusters)

    for first, second in pairs:
        assert f"cluster: {[first, second]}" in lines
    assert sum(line.startswith("survivor=") for line in lines) == 25
    assert (
        sum(line == "survivor takes title 'Invented Book (Made Up, #1)' (was 'Invented Book')" for line in lines) == 25
    )
    assert not any("more" in line and "cluster" in line for line in lines)


def test_the_terminal_plan_says_how_many_pitch_reasons_may_stop_showing_and_nothing_when_none(
    monkeypatch, capsys, tmp_path
):
    """GH #285: the count is of reasons naming a title the surviving title will not match (the
    read side matches by the lookup's title rule), worded as the estimate it is: the terminal
    and the report print the same line, and neither calls it a bound (PR #306 review)."""
    _pairs, clusters = _many_clusters(2)
    line = (
        "pitch reasons (because_title) naming a title the surviving work's title will not match: 3 "
        "(an estimate of how many stop showing, not a bound: counted by title across all readers, and only for "
        "this cluster's titles)"
    )

    lines, report = _run_dry_run(monkeypatch, capsys, tmp_path, clusters, stale_pitch_reasons=3)
    assert sum(text == line for text in lines) == 2
    written = (tmp_path / report).read_text(encoding="utf-8")
    assert sum(text.strip() == line for text in written.splitlines()) == 2
    assert not any("at most" in text for text in [*lines, written])
    (tmp_path / report).unlink()

    lines, _report = _run_dry_run(monkeypatch, capsys, tmp_path, clusters)
    assert not any(text.startswith("pitch reasons") for text in lines)


def test_report_only_clusters_past_twenty_are_counted_and_pointed_at_the_report(monkeypatch, capsys, tmp_path):
    pairs, clusters = _many_clusters(1, report_only=25)

    lines, report = _run_dry_run(monkeypatch, capsys, tmp_path, clusters)

    printed = [pair for pair in pairs[1:] if f"cluster: {list(pair)}" in lines]
    assert len(printed) == 20
    assert f"... 5 more works_fuzzy_report_only clusters (never applied): read them in {report}" in lines


def test_twenty_report_only_clusters_need_no_remainder_line(monkeypatch, capsys, tmp_path):
    _pairs, clusters = _many_clusters(1, report_only=20)

    lines, _report = _run_dry_run(monkeypatch, capsys, tmp_path, clusters)

    assert not any(line.startswith("... ") for line in lines)


def test_merge_works_refuses_when_a_loser_holds_alternative_titles_and_writes_no_report(monkeypatch, capsys, tmp_path):
    """GH #373: until slice 3 moves them, the dry run refuses, naming the work and its titles, before any report is
    written for the owner to approve."""
    _patch_db(monkeypatch)
    monkeypatch.setattr(
        clean_catalog.dedup_backfill,
        "plan_works_merge",
        lambda session: clean_catalog.dedup_backfill.WorksMergeClusters(),
    )

    def refuse(_session, _compositions):
        raise clean_catalog.dedup_backfill.LoserHoldsAlternativeTitlesError("REFUSING the works merge: work w ('X')")

    monkeypatch.setattr(clean_catalog.dedup_backfill, "refuse_if_losers_hold_alternative_titles", refuse)
    monkeypatch.chdir(tmp_path)
    assert clean_catalog.main(["--merge-works"]) == 1
    assert "REFUSING the works merge: work w ('X')" in capsys.readouterr().out
    assert not (tmp_path / "data" / "reports").exists() or not list((tmp_path / "data" / "reports").iterdir())
