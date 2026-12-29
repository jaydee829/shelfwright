"""The trope clean-up tool driven the way the operator runs it (GH #377, ADR-135; CLAUDE.md rule 6): the
script's own command line writes a plan, a second call with its SHA-256 and a backup id applies it, a third
undoes it. CI only.

Every test compares the trope tables before and after, column by column, so a row changed that the report
did not name fails: above all `work_tropes`, which no step may touch. After the apply: what the readers of a
trope do with a removed one (the book's chips, the fallback writer, the scout lookup, the fallback prune)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import pytest
from sqlalchemy import event, select, text, update
from sqlalchemy.orm import Session, selectinload

from agentic_librarian.api.tropes import ranked_tropes
from agentic_librarian.db.models import Trope, TropeDecision, Work, WorkTrope
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import report_store, trope_backfill
from agentic_librarian.etl import trope_cleanup as tc
from agentic_librarian.scouts.trope_manager import TropeManager
from agentic_librarian.trope_vocab import service

pytestmark = pytest.mark.db_integration

_spec = importlib.util.spec_from_file_location(
    "trope_cleanup_script", Path(__file__).resolve().parents[2] / "scripts" / "trope_cleanup.py"
)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

DIM = service.EMBEDDING_DIMENSIONS
BACKUP = "1797247701269"
_TABLES = {
    "tropes": (
        "SELECT id, name, status, alias_to, description, embedding IS NOT NULL, decided_by, decided_at, reason "
        "FROM tropes"
    ),
    "work_tropes": "SELECT work_id, trope_id, relevance_score, justification FROM work_tropes",
    "trope_decisions": (
        "SELECT id, trope_id, decision, decided_by, decided_at, reason, alias_to, definition, previous_status "
        "FROM trope_decisions"
    ),
    "works": "SELECT id, title, genres, moods FROM works",
}


def _vec(index: int) -> list[float]:
    out = [0.0] * DIM
    out[index] = 1.0
    return out


@pytest.fixture
def manager(db_url, monkeypatch):
    m = DatabaseManager(db_url)
    monkeypatch.setenv("DATABASE_URL", db_url)
    yield m
    m.engine.dispose()


def _seed(manager) -> dict[str, UUID]:
    """Romance a genre on 10 works, Fantasy on 9, "dark" a mood on 10; the tropes named like them, a real story
    element whose name holds a genre word, and a trope decided before (the log is not empty)."""
    ids: dict[str, UUID] = {}
    with manager.get_session() as session:
        works = {}
        for key, count, genres, moods in (
            ("r", 10, ["Romance"], []),
            ("f", 9, ["Fantasy"], []),
            ("d", 10, [], ["dark"]),
        ):
            for n in range(count):
                work = Work(title=f"{key} book {n}", genres=genres, moods=moods)
                session.add(work)
                works[f"{key}{n}"] = work
        session.flush()
        ids.update({key: work.id for key, work in works.items()})
        for index, name in enumerate(
            ("Romance", "Fantasy", "Dark", "Romance of the Three Kingdoms", "Forbidden Love", "Hidden Heir")
        ):
            trope = Trope(name=name, embedding=_vec(index), description=f"{name} described")
            session.add(trope)
            session.flush()
            ids[name] = trope.id
        session.execute(update(Trope).where(Trope.id == ids["Hidden Heir"]).values(status="proposed"))

        def link(trope: str, keys, justified: bool) -> None:
            for key in keys:
                why = "It is in the book." if justified else None
                session.add(WorkTrope(work_id=ids[key], trope_id=ids[trope], relevance_score=0.8, justification=why))

        link("Romance", ["r0", "r1", "r2", "r3"], False)
        link("Romance", ["f0", "f1"], True)
        link("Forbidden Love", [f"r{n}" for n in range(6)], True)
        link("Dark", ["d0", "d1", "d2"], False)
        link("Fantasy", ["f0", "f1", "f2"], False)
        link("Romance of the Three Kingdoms", ["r6"], True)
        session.flush()
        service.decide(session, ids["Hidden Heir"], service.ACCEPT, decided_by=service.DISCRIMINATOR, reason="In use.")
    return ids


def _snapshot(manager) -> dict[str, set]:
    with manager.engine.connect() as connection:
        return {
            table: {tuple(tuple(v) if isinstance(v, list) else v for v in row) for row in connection.execute(text(sql))}
            for table, sql in _TABLES.items()
        }


def _plan(tmp_path, name="plan", *args, expect=0) -> dict | None:
    path = tmp_path / f"{name}.json"
    argv = ["plan", "--report", str(path), *(args or ("--rule", "genre-mood-words"))]
    assert script.main(argv) == expect
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _consume(tmp_path, command: str, name="plan", *extra) -> int:
    path = tmp_path / f"{name}.json"
    sha = report_store.sha256(path.read_bytes())
    backup = ["--backup-id", BACKUP] if command == "apply" else []
    return script.main([command, "--report", str(path), "--expect-report-sha256", sha, *backup, *extra])


def _trope_rows(snapshot) -> dict[UUID, tuple]:
    return {row[0]: row for row in snapshot["tropes"]}


# --- the operator's round trip --------------------------------------------------------------------------


def test_plan_apply_undo_round_trip(manager, tmp_path, capsys, monkeypatch):
    ids = _seed(manager)
    before = _snapshot(manager)

    # --- the plan reads in a read-only snapshot and writes nothing ---
    written: list[str] = []
    real = tc.DatabaseManager

    def recording_manager(*args, **kwargs):
        built = real(*args, **kwargs)
        event.listen(built.engine, "before_cursor_execute", lambda *a: written.append(a[2].lstrip()))
        return built

    monkeypatch.setattr(tc, "DatabaseManager", recording_manager)
    report = _plan(tmp_path)
    monkeypatch.setattr(tc, "DatabaseManager", real)
    assert _snapshot(manager) == before, "a plan must change nothing"
    snapshot_at = next(i for i, s in enumerate(written) if s.startswith("SET TRANSACTION"))
    assert written[snapshot_at] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    assert snapshot_at < min(i for i, s in enumerate(written) if "FROM tropes" in s)
    assert not [s for s in written if s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE", "LOCK")]

    assert report["inputs"] == {"rule": "genre_mood_words", "min_works": 10}
    assert report["catalog"] == {"works": 29, "tropes": 6, "approved_tropes": 6, "links": 19}
    assert [(row["name"], row["trope_id"]) for row in report["rows"]] == [
        ("Dark", str(ids["Dark"])),
        ("Romance", str(ids["Romance"])),
    ]
    romance = report["rows"][1]
    assert (romance["links"], romance["justified_links"]) == (6, 2)
    assert (romance["links_on_works_with_the_word"], romance["justified_links_on_works_without_the_word"]) == (4, 2)
    assert romance["why"] == {"word": "romance", "genre_works": 10, "mood_works": 0, "works_with_the_word": 10}
    # d0-d2 have no other trope.
    assert report["works_left_without_an_approved_trope"] == sorted(str(ids[f"d{n}"]) for n in range(3))
    assert "| Romance | 6 | 2 | 4 | 2 | 10 | 10 |" in (tmp_path / "plan.md").read_text(encoding="utf-8")
    assert "Report SHA-256:" in capsys.readouterr().out

    # --- an apply needs the approved report and a backup id ---
    path = str(tmp_path / "plan.json")
    sha = report_store.sha256((tmp_path / "plan.json").read_bytes())
    assert script.main(["apply", "--report", path, "--backup-id", BACKUP]) == 1
    assert script.main(["apply", "--report", path, "--expect-report-sha256", sha]) == 1
    assert script.main(["apply", "--report", path, "--expect-report-sha256", "0" * 64, "--backup-id", BACKUP]) == 1
    assert _snapshot(manager) == before

    # --- the apply removes those tropes and touches nothing else ---
    assert _consume(tmp_path, "apply") == 0
    assert "APPLIED, and read back as written: 2 tropes removed" in capsys.readouterr().out
    after = _snapshot(manager)
    parsed = tc.parse_report((tmp_path / "plan.json").read_text(encoding="utf-8"))
    reason = tc.removal_reason(parsed)
    assert after["work_tropes"] == before["work_tropes"] and after["works"] == before["works"]
    was, now = _trope_rows(before), _trope_rows(after)
    removed = {ids["Romance"], ids["Dark"]}
    for trope_id in was:
        if trope_id in removed:
            assert now[trope_id][:6] == (*was[trope_id][:2], "rejected", None, *was[trope_id][4:6])
            assert (now[trope_id][6], now[trope_id][8]) == ("owner", reason)
        else:
            assert now[trope_id] == was[trope_id]
    logged = after["trope_decisions"] - before["trope_decisions"]
    assert before["trope_decisions"] <= after["trope_decisions"]
    assert sorted((r[1], r[2], r[3], r[5], r[6], r[8]) for r in logged) == sorted(
        (trope_id, "remove", "owner", reason, None, "approved") for trope_id in removed
    )
    record = json.loads((tmp_path / "plan.applied.json").read_text(encoding="utf-8"))
    assert record["backup_id"] == BACKUP and record["fingerprint"] == parsed.fingerprint
    assert {t["trope_id"] for t in record["tropes"]} == {str(t) for t in removed}

    # --- what the readers of a trope do with a removed one ---
    with manager.get_session() as session:
        work = session.execute(
            select(Work).options(selectinload(Work.tropes).selectinload(WorkTrope.trope)).where(Work.id == ids["r0"])
        ).scalar_one()
        assert [link.trope.name for link in ranked_tropes(work.tropes)] == ["Forbidden Love"]
        # The discriminator's screen reads the owner's removals: a proposal "romance" is that removal.
        assert service.owner_removed_names(session) == ["Dark", "Romance"]
        # The prune keeps a removed trope's links: re-approving it must bring them all back.
        pruned = trope_backfill.plan_fallback_prune(session)
        assert all(ids["Romance"] not in change.deleted_trope_ids for change in pruned)
    with Session(manager.engine) as session, patch.object(TropeManager, "_get_embedding", return_value=_vec(0)):
        tm = TropeManager(session=session, api_key="dummy")
        # The fallback writer and the scout lookup find the removed row by its exact name: kept, unread.
        assert tm.get_or_create_fallback_trope("Romance").id == ids["Romance"]
        assert tm.standardize_trope("Romance").id == ids["Romance"]
        # A scout trope whose embedding is the removed row's never collapses onto it.
        near = tm.standardize_trope("Star-Crossed Lovers")
        assert (near.name, near.status) == ("Star-Crossed Lovers", "proposed")
        session.flush()
        assert session.scalar(select(Trope.status).where(Trope.id == ids["Romance"])) == "rejected"
        session.rollback()
    assert _snapshot(manager) == after

    # --- applied twice: refused, nothing changes ---
    assert _consume(tmp_path, "apply") == 1
    assert "already exists" in capsys.readouterr().out
    assert _snapshot(manager) == after

    # --- undone: every status, alias and link as at the start; the decisions logged ---
    assert _consume(tmp_path, "undo") == 0
    assert "UNDONE: 2 tropes approved again" in capsys.readouterr().out
    undone = _snapshot(manager)
    assert undone["work_tropes"] == before["work_tropes"] and undone["works"] == before["works"]
    assert {k: v[:6] for k, v in _trope_rows(undone).items()} == {k: v[:6] for k, v in was.items()}
    accepted = undone["trope_decisions"] - after["trope_decisions"]
    assert sorted((r[1], r[2], r[3], r[5], r[8]) for r in accepted) == sorted(
        (trope_id, "accept", "owner", tc.undo_reason(parsed), "rejected") for trope_id in removed
    )
    assert (tmp_path / "plan.undone.json").exists()
    assert _consume(tmp_path, "undo") == 1
    assert _snapshot(manager) == undone
    # And the way forward is the same as the first time.
    assert _plan(tmp_path, "again")["rows"] == report["rows"]


def test_the_prune_keeps_only_removed_tropes_links_and_prunes_an_approved_tropes_with_a_decision(manager):
    """Review of #390, F1: the prune holds rejected tropes without an alias, not every trope in the log."""
    ids = _seed(manager)
    with manager.get_session() as session:
        work = Work(title="A cosy one", genres=["Cozy"], moods=[])
        cozy = Trope(name="Cozy", embedding=_vec(7), status="proposed")
        session.add_all([work, cozy])
        session.flush()
        service.decide(session, cozy.id, service.ACCEPT, decided_by=service.DISCRIMINATOR, reason="A genre word.")
        session.add(WorkTrope(work_id=work.id, trope_id=cozy.id, relevance_score=0.5))
        session.add(WorkTrope(work_id=work.id, trope_id=ids["Forbidden Love"], relevance_score=0.5, justification="J"))
        session.flush()
        service.remove(session, ids["Romance"], reason="Removed for the test.")
        cozy_id, work_id = cozy.id, work.id
    with manager.get_session() as session:
        assert service.removed_trope_ids(session) == {ids["Romance"]}
        pruned = {change.work_id: change.deleted_trope_ids for change in trope_backfill.plan_fallback_prune(session)}
    assert pruned[work_id] == [cozy_id]
    assert all(ids["Romance"] not in deleted for deleted in pruned.values())
    assert {ids["r0"], ids["r1"]}.isdisjoint(pruned)  # their only fallback link is the removed Romance


# --- drift ----------------------------------------------------------------------------------------------


def _add_link(session, ids):
    session.add(WorkTrope(work_id=ids["f5"], trope_id=ids["Romance"], relevance_score=0.5, justification="New."))


def _rename(session, ids):
    session.execute(update(Trope).where(Trope.id == ids["Dark"]).values(name="Darkness"))


def _flip_status(session, ids):
    service.remove(session, ids["Dark"], reason="Removed by hand meanwhile.")


def _new_word(session, ids):
    session.add(Trope(name="romance!", embedding=_vec(9)))


@pytest.mark.parametrize(
    ("moved", "named"),
    [
        (_add_link, "links: 6 -> 7"),
        (_rename, "name: 'Dark' -> 'Darkness'"),
        (_flip_status, "status: 'approved' -> 'rejected'"),
        (_new_word, "now selected, not in the report: 'romance!'"),
    ],
)
def test_apply_refuses_on_drift_names_it_and_changes_nothing(manager, tmp_path, capsys, moved, named):
    ids = _seed(manager)
    _plan(tmp_path)
    with manager.get_session() as session:
        moved(session, ids)
    drifted = _snapshot(manager)
    capsys.readouterr()
    assert _consume(tmp_path, "apply") == 1
    out = capsys.readouterr().out
    assert "drifted from the report" in out and named in out
    assert _snapshot(manager) == drifted
    assert not (tmp_path / "plan.applied.json").exists()


def _rewrite(tmp_path, change) -> None:
    path = tmp_path / "plan.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    change(payload)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def test_a_report_edited_by_hand_is_refused_even_with_its_new_sha256(manager, tmp_path, capsys):
    _seed(manager)
    _plan(tmp_path)
    before = _snapshot(manager)
    _rewrite(tmp_path, lambda p: p["rows"][1].update(links=5))
    assert _consume(tmp_path, "apply") == 1
    assert "edited after it was written" in capsys.readouterr().out

    def operation(payload):
        payload["rows"][1]["operation"] = "alias"
        rows = [tc.Row.from_json(r, check_operation=False) for r in payload["rows"]]
        payload["fingerprint"] = tc.fingerprint(payload["inputs"], rows)

    _rewrite(tmp_path, lambda p: p["rows"][1].update(links=6))
    _rewrite(tmp_path, operation)
    assert _consume(tmp_path, "apply") == 1
    assert "operation 'alias'" in capsys.readouterr().out
    assert _snapshot(manager) == before


def test_a_second_plan_in_the_same_second_never_overwrites_the_first(manager, tmp_path, capsys):
    ids = _seed(manager)
    _plan(tmp_path)
    first = (tmp_path / "plan.json").read_bytes(), (tmp_path / "plan.md").read_bytes()
    with manager.get_session() as session:
        _add_link(session, ids)
    assert _plan(tmp_path, expect=1) is not None
    assert "already exists" in capsys.readouterr().out
    assert ((tmp_path / "plan.json").read_bytes(), (tmp_path / "plan.md").read_bytes()) == first
    assert _plan(tmp_path, "plan-2")["rows"][1]["links"] == 7


def test_undo_takes_back_a_removed_row_that_gained_links_and_a_description_and_says_so(manager, tmp_path, capsys):
    """Review of #390, F2: an import after the apply links a removed row by its exact name (the fallback writer,
    the scout lookup) and fills its empty description; the undo re-approves it with them and names the growth."""
    ids = _seed(manager)
    with manager.get_session() as session:
        session.execute(update(Trope).where(Trope.id == ids["Dark"]).values(description=None))
    _plan(tmp_path)
    assert _consume(tmp_path, "apply") == 0
    with manager.get_session() as session:
        _add_link(session, ids)
        session.execute(update(Trope).where(Trope.id == ids["Dark"]).values(description="A mood, filled later."))
    grown = _snapshot(manager)
    capsys.readouterr()
    # The dry run first (review of #390, N2): the same lists, and nothing changes, not even a file.
    assert _consume(tmp_path, "undo", "plan", "--dry-run") == 0
    dry = capsys.readouterr().out
    assert "UNDO DRY RUN (nothing was changed): 2 tropes would be approved again." in dry
    assert _snapshot(manager) == grown and not (tmp_path / "plan.undone.json").exists()
    assert _consume(tmp_path, "undo") == 0
    out = capsys.readouterr().out
    assert "UNDONE: 2 tropes approved again" in out and "links: 6 -> 7" in out
    assert [line for line in dry.splitlines() if line.startswith("  ")] == [
        line for line in out.splitlines() if line.startswith("  ")
    ]
    undone = _snapshot(manager)
    assert undone["work_tropes"] == grown["work_tropes"]
    rows = _trope_rows(undone)
    assert rows[ids["Romance"]][2] == rows[ids["Dark"]][2] == "approved"
    assert rows[ids["Dark"]][4] == "A mood, filled later."
    record = json.loads((tmp_path / "plan.undone.json").read_text(encoding="utf-8"))
    assert {t["trope_id"] for t in record["tropes"]} == {str(ids["Romance"]), str(ids["Dark"])}
    assert record["left"] == []
    changed = " ".join(record["changed_since_the_apply"])
    assert "links: 6 -> 7" in changed and "description: None -> 'A mood, filled later.'" in changed


def test_undo_leaves_a_trope_accepted_by_hand_and_re_approves_the_rest(manager, tmp_path, capsys):
    ids = _seed(manager)
    _plan(tmp_path)
    assert _consume(tmp_path, "apply") == 0
    with manager.get_session() as session:
        service.decide(session, ids["Dark"], service.ACCEPT, decided_by=service.OWNER, reason="Back by hand.")
    capsys.readouterr()
    assert _consume(tmp_path, "undo") == 0
    out = capsys.readouterr().out
    assert "UNDONE: 1 tropes approved again" in out and "LEFT AS THEY ARE: 1" in out
    assert "its last decision is not this report's removal (it is: accept by owner)" in out
    with manager.get_session() as session:
        log = session.execute(
            select(TropeDecision.trope_id, TropeDecision.decision).order_by(TropeDecision.decided_at)
        ).all()
    assert [d for t, d in log if t == ids["Dark"]] == ["remove", "accept"]  # no second accept
    assert [d for t, d in log if t == ids["Romance"]] == ["remove", "accept"]
    record = json.loads((tmp_path / "plan.undone.json").read_text(encoding="utf-8"))
    assert [t["name"] for t in record["tropes"]] == ["Romance"]
    assert [(t["name"], t["why"][:38]) for t in record["left"]] == [("Dark", "its last decision is not this report's")]
    # A second undo has nothing left to do, and the record of the first stays.
    assert _consume(tmp_path, "undo") == 1


# --- the explicit list ----------------------------------------------------------------------------------


def test_a_list_plans_ids_and_exact_names_and_refuses_one_it_cannot_resolve(manager, tmp_path, capsys):
    ids = _seed(manager)
    listed = tmp_path / "list.txt"
    listed.write_text(f"# the owner's picks\nRomance of the Three Kingdoms\n{ids['Fantasy']}\n", encoding="utf-8")
    report = _plan(tmp_path, "listed", "--list", str(listed))
    assert report["inputs"] == {"rule": "list", "entries": ["Romance of the Three Kingdoms", str(ids["Fantasy"])]}
    assert [row["name"] for row in report["rows"]] == ["Fantasy", "Romance of the Three Kingdoms"]
    assert _consume(tmp_path, "apply", "listed") == 0
    assert _consume(tmp_path, "undo", "listed") == 0

    listed.write_text("Romance\nHidden heir\n", encoding="utf-8")
    assert _plan(tmp_path, "refused", "--list", str(listed), expect=1) is None
    assert "differs from 'Hidden Heir'" in capsys.readouterr().out
