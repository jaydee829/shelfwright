"""The trope clean-up's move driven the way the operator runs it (GH #377, ADR-135 amendment; CLAUDE.md rule 6):
the script's own command line plans a move, a second call with the report's SHA-256 and a backup id applies it, a
third undoes it. CI only.

Every test compares `tropes`, `work_tropes`, `trope_decisions` and `works` before and after, row by row, so a row
the report did not name fails. The embedding of a new trope is the one network call of the apply; it is replaced
here by a fixed vector (`embed_name`), and its failure is tested."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.orm import selectinload

from agentic_librarian.api.tropes import ranked_tropes
from agentic_librarian.db.models import Trope, Work, WorkTrope
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import report_store
from agentic_librarian.etl import trope_cleanup as tc
from agentic_librarian.etl import trope_vocabulary as tv
from agentic_librarian.trope_vocab import service

pytestmark = pytest.mark.db_integration

_spec = importlib.util.spec_from_file_location(
    "trope_cleanup_script_moves", Path(__file__).resolve().parents[2] / "scripts" / "trope_cleanup.py"
)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

DIM = service.EMBEDDING_DIMENSIONS
BACKUP = "1798596796519"
WATCHED = "The state watches every citizen."
COUNCIL = "A council rules the domes."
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


NEW_VECTOR = _vec(50)


@pytest.fixture
def manager(db_url, monkeypatch):
    m = DatabaseManager(db_url)
    monkeypatch.setenv("DATABASE_URL", db_url)
    # The apply's one network call: a fixed vector stands in for the embedding of the new name.
    monkeypatch.setattr(tc, "embed_name", lambda name: list(NEW_VECTOR))
    yield m
    m.engine.dispose()


def _seed(manager) -> dict[str, UUID]:
    """ "Dystopian" is a genre on ten works and a trope with three justified links (two on works that carry the
    word, one on a thriller), one link with no justification and one whose justification is blank. Every work also
    links Found Family, so none is left bare. A trope decided before, so the log is not empty."""
    ids: dict[str, UUID] = {}
    with manager.get_session() as session:
        works = {}
        for key, count, genres in (("d", 10, ["Dystopian"]), ("x", 3, ["Thriller"])):
            for n in range(count):
                work = Work(title=f"Made-up {key} book {n}", genres=genres, moods=[])
                session.add(work)
                works[f"{key}{n}"] = work
        session.flush()
        ids.update({key: work.id for key, work in works.items()})
        for index, (name, description) in enumerate(
            (
                ("Dystopian", "An oppressive, controlled society."),
                ("Found Family", "Strangers become a family."),
                ("Slow Paced", "A love that takes its time."),
                ("Hidden Heir", "A secret heir."),
            )
        ):
            trope = Trope(name=name, embedding=_vec(index), description=description)
            session.add(trope)
            session.flush()
            ids[name] = trope.id
        session.execute(update(Trope).where(Trope.id == ids["Hidden Heir"]).values(status="proposed"))

        def link(trope: str, key: str, why: str | None, score: float = 0.8) -> None:
            session.add(WorkTrope(work_id=ids[key], trope_id=ids[trope], relevance_score=score, justification=why))

        link("Dystopian", "d0", WATCHED)
        link("Dystopian", "d1", WATCHED)
        link("Dystopian", "x0", COUNCIL, 0.6)
        link("Dystopian", "d2", None)
        link("Dystopian", "d3", "   ")
        for key in [f"d{n}" for n in range(10)] + ["x0", "x1", "x2"]:
            link("Found Family", key, "They choose one another.")
        link("Slow Paced", "x1", "They fall in love over years.")
        session.flush()
        service.decide(session, ids["Hidden Heir"], service.ACCEPT, decided_by=service.DISCRIMINATOR, reason="In use.")
    return ids


def _snapshot(manager) -> dict[str, set]:
    with manager.engine.connect() as connection:
        return {
            table: {tuple(tuple(v) if isinstance(v, list) else v for v in row) for row in connection.execute(text(sql))}
            for table, sql in _TABLES.items()
        }


def _write(tmp_path, name: str, content: str) -> str:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return str(path)


def _plan(tmp_path, moves: str, name="moves", leave: str | None = None, expect=0) -> dict | None:
    path = tmp_path / f"{name}.json"
    argv = ["plan", "--moves", _write(tmp_path, f"{name}.moves.txt", moves), "--report", str(path)]
    if leave is not None:
        argv += ["--leave", _write(tmp_path, f"{name}.leave.txt", leave)]
    assert script.main(argv) == expect
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _consume(tmp_path, command: str, name="moves", *extra) -> int:
    path = tmp_path / f"{name}.json"
    sha = report_store.sha256(path.read_bytes())
    backup = ["--backup-id", BACKUP] if command == "apply" else []
    return script.main([command, "--report", str(path), "--expect-report-sha256", sha, *backup, *extra])


def _rows(snapshot, table="tropes") -> dict[UUID, tuple]:
    return {row[0]: row for row in snapshot[table]}


def _trope_id(manager, name: str) -> UUID:
    with manager.engine.connect() as connection:
        return connection.execute(text("SELECT id FROM tropes WHERE name = :n"), {"n": name}).scalar_one()


def _lists(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("  ")]


MOVE_LINE = "# the owner's rename\nDystopian => Oppressive Society\n"


# --- the operator's round trip --------------------------------------------------------------------------


def test_plan_apply_undo_round_trip_of_a_move_to_a_new_trope(manager, tmp_path, capsys):
    ids = _seed(manager)
    before = _snapshot(manager)

    # --- the plan writes nothing and lists every link with its book and text ---
    report = _plan(tmp_path, MOVE_LINE)
    assert _snapshot(manager) == before, "a plan must change nothing"
    assert report["inputs"] == {
        "rule": "moves",
        "min_works": 10,
        "moves": [{"source": "Dystopian", "target": "Oppressive Society", "description": None}],
        "leave": [],
    }
    assert [(row["name"], row["operation"], row["why"]) for row in report["rows"]] == [
        ("Dystopian", "remove", {"moved_to": "Oppressive Society"})
    ]
    assert report["targets"] == [
        {
            "name": "Oppressive Society",
            "trope_id": None,
            "new": True,
            "status": None,
            "description": "An oppressive, controlled society.",
            "has_embedding": False,
            "links": 0,
        }
    ]
    actions = {(link["work_id"], link["action"], link["why"]) for link in report["links"]}
    assert actions == {
        (str(ids["d0"]), "move", None),
        (str(ids["d1"]), "move", None),
        (str(ids["x0"]), "move", None),
        (str(ids["d2"]), "leave", "unjustified"),
        (str(ids["d3"]), "leave", "unjustified"),
    }
    council = next(link for link in report["links"] if link["work_id"] == str(ids["x0"]))
    assert (council["title"], council["justification"], council["relevance_score"]) == (
        "Made-up x book 0",
        COUNCIL,
        0.6,
    )
    assert report["works_left_without_an_approved_trope"] == []
    table = (tmp_path / "moves.md").read_text(encoding="utf-8")
    assert f"| Dystopian | Oppressive Society (new) | Made-up x book 0 | {COUNCIL} | move |" in table
    assert "Report SHA-256:" in capsys.readouterr().out

    # --- a wrong SHA-256 is refused, and nothing changes ---
    path = str(tmp_path / "moves.json")
    assert script.main(["apply", "--report", path, "--expect-report-sha256", "0" * 64, "--backup-id", BACKUP]) == 1
    assert _snapshot(manager) == before

    # --- the apply: the new trope, the three links, the source removed; nothing else ---
    assert _consume(tmp_path, "apply") == 0
    assert "APPLIED, and read back as written: 3 links added to 1 tropes (1 new)" in capsys.readouterr().out
    after = _snapshot(manager)
    parsed = tc.parse_report((tmp_path / "moves.json").read_text(encoding="utf-8"))
    new_id = _trope_id(manager, "Oppressive Society")
    assert after["works"] == before["works"]
    assert after["work_tropes"] == before["work_tropes"] | {
        (ids["d0"], new_id, 0.8, WATCHED),
        (ids["d1"], new_id, 0.8, WATCHED),
        (ids["x0"], new_id, 0.6, COUNCIL),
    }
    was, now = _rows(before), _rows(after)
    assert set(now) == set(was) | {new_id}
    for trope_id, row in was.items():
        if trope_id == ids["Dystopian"]:
            assert now[trope_id][:6] == (*row[:2], "rejected", None, *row[4:6])
            assert (now[trope_id][6], now[trope_id][8]) == ("owner", tc.removal_reason(parsed))
        else:
            assert now[trope_id] == row
    created = now[new_id]
    assert created[1:7] == ("Oppressive Society", "approved", None, "An oppressive, controlled society.", True, "owner")
    assert created[8] == tc.creation_reason(parsed)
    logged = after["trope_decisions"] - before["trope_decisions"]
    assert before["trope_decisions"] <= after["trope_decisions"]
    assert sorted((r[1], r[2], r[3], r[5], r[6], r[7], r[8]) for r in logged) == sorted(
        [
            (new_id, "accept", "owner", tc.creation_reason(parsed), None, None, "proposed"),
            (ids["Dystopian"], "remove", "owner", tc.removal_reason(parsed), None, None, "approved"),
        ]
    )
    with manager.get_session() as session:
        stored = session.execute(select(Trope.embedding).where(Trope.id == new_id)).scalar_one()
        assert [float(x) for x in stored] == NEW_VECTOR
        # The new trope is matched and shown like any approved trope; the genre row is not shown.
        assert service.nearest_approved(session, NEW_VECTOR, 1)[0][:2] == (
            "Oppressive Society",
            "An oppressive, controlled society.",
        )
        work = session.execute(
            select(Work).options(selectinload(Work.tropes).selectinload(WorkTrope.trope)).where(Work.id == ids["d0"])
        ).scalar_one()
        assert {link.trope.name for link in ranked_tropes(work.tropes)} == {"Oppressive Society", "Found Family"}
        # A scout proposing the genre word again is refused without a model call, as after any removal.
        screened = tv.screen(tv.read_context(session, "dystopian", description=None, trope_id=None, vector=None))
        assert screened is not None and screened.kind == tv.REMOVED
        session.rollback()
    record = json.loads((tmp_path / "moves.applied.json").read_text(encoding="utf-8"))
    assert record["backup_id"] == BACKUP and record["fingerprint"] == parsed.fingerprint
    assert record["targets_created"] == [{"name": "Oppressive Society", "trope_id": str(new_id)}]
    assert sorted(link["work_id"] for link in record["links_added"]) == sorted(str(ids[k]) for k in ("d0", "d1", "x0"))
    assert _snapshot(manager) == after

    # --- applied twice: refused, nothing changes ---
    assert _consume(tmp_path, "apply") == 1
    assert "already exists" in capsys.readouterr().out
    assert _snapshot(manager) == after

    # --- the dry run, then the undo: the same lists; every link and status as at the start ---
    assert _consume(tmp_path, "undo", "moves", "--dry-run") == 0
    dry = capsys.readouterr().out
    assert "UNDO DRY RUN (nothing was changed): 3 links would be taken off their targets" in dry
    assert _snapshot(manager) == after and not (tmp_path / "moves.undone.json").exists()
    assert _consume(tmp_path, "undo") == 0
    out = capsys.readouterr().out
    assert "UNDONE: 3 links taken off their targets, 1 new tropes taken out of use, 1 tropes approved again" in out
    assert _lists(dry) == _lists(out)
    undone = _snapshot(manager)
    assert undone["work_tropes"] == before["work_tropes"] and undone["works"] == before["works"]
    rows = _rows(undone)
    assert {k: v[:6] for k, v in rows.items() if k != new_id} == {k: v[:6] for k, v in was.items()}
    # The created row stays, out of use (the decisions log references it: never deleted).
    assert rows[new_id][1:7] == (
        "Oppressive Society",
        "rejected",
        None,
        "An oppressive, controlled society.",
        True,
        "owner",
    )
    accepted = undone["trope_decisions"] - after["trope_decisions"]
    assert sorted((r[1], r[2], r[3], r[5], r[8]) for r in accepted) == sorted(
        [
            (ids["Dystopian"], "accept", "owner", tc.undo_reason(parsed), "rejected"),
            (new_id, "remove", "owner", tc.undo_reason(parsed), "approved"),
        ]
    )
    record = json.loads((tmp_path / "moves.undone.json").read_text(encoding="utf-8"))
    assert len(record["links_removed"]) == 3 and record["targets_taken_out_of_use"] == [
        {"name": "Oppressive Society", "trope_id": str(new_id)}
    ]

    # --- undone twice: refused, nothing changes ---
    assert _consume(tmp_path, "undo") == 1
    assert _snapshot(manager) == undone
    # A new move to the same name now meets a removed trope and is refused: the owner decides that name again.
    assert _plan(tmp_path, MOVE_LINE, "again", expect=1) is None
    assert "target 'Oppressive Society' is rejected" in capsys.readouterr().out


# --- the leave list, an existing target, a work already on it -----------------------------------------------


def test_the_leave_list_keeps_a_link_off_the_target(manager, tmp_path, capsys):
    ids = _seed(manager)
    before = _snapshot(manager)
    report = _plan(tmp_path, MOVE_LINE, leave=f"# struck by the owner\nDystopian\t{ids['d0']}\n")
    struck = next(link for link in report["links"] if link["work_id"] == str(ids["d0"]))
    assert (struck["action"], struck["why"]) == ("leave", "on_the_leave_list")
    assert _consume(tmp_path, "apply") == 0
    new_id = _trope_id(manager, "Oppressive Society")
    assert _snapshot(manager)["work_tropes"] == before["work_tropes"] | {
        (ids["d1"], new_id, 0.8, WATCHED),
        (ids["x0"], new_id, 0.6, COUNCIL),
    }


def test_a_move_to_an_existing_approved_trope_keeps_its_own_link_on_a_shared_work(manager, tmp_path, capsys):
    ids = _seed(manager)
    with manager.get_session() as session:
        target = Trope(name="Oppressive Society", embedding=_vec(20), description="Already here.")
        session.add(target)
        session.flush()
        session.add(
            WorkTrope(work_id=ids["d1"], trope_id=target.id, relevance_score=0.9, justification="Its own words.")
        )
        target_id = target.id
    before = _snapshot(manager)
    report = _plan(tmp_path, MOVE_LINE)
    assert report["targets"] == [
        {
            "name": "Oppressive Society",
            "trope_id": str(target_id),
            "new": False,
            "status": "approved",
            "description": "Already here.",
            "has_embedding": True,
            "links": 1,
        }
    ]
    shared = next(link for link in report["links"] if link["work_id"] == str(ids["d1"]))
    assert (shared["action"], shared["why"]) == ("leave", "already_on_the_target")

    assert _consume(tmp_path, "apply") == 0
    after = _snapshot(manager)
    assert after["work_tropes"] == before["work_tropes"] | {
        (ids["d0"], target_id, 0.8, WATCHED),
        (ids["x0"], target_id, 0.6, COUNCIL),
    }
    assert set(_rows(after)) == set(_rows(before)), "no trope is created for an existing target"
    assert _rows(after)[target_id] == _rows(before)[target_id], "the existing target is used as it is"
    logged = after["trope_decisions"] - before["trope_decisions"]
    assert [(r[1], r[2]) for r in logged] == [(ids["Dystopian"], "remove")]

    capsys.readouterr()
    assert _consume(tmp_path, "undo") == 0
    out = capsys.readouterr().out
    assert "0 new tropes taken out of use" in out
    undone = _snapshot(manager)
    assert undone["work_tropes"] == before["work_tropes"]
    assert _rows(undone)[target_id] == _rows(before)[target_id]
    assert _rows(undone)[ids["Dystopian"]][2] == "approved"


def test_the_undo_never_takes_a_link_the_new_trope_gained_since_and_keeps_it(manager, tmp_path, capsys):
    ids = _seed(manager)
    _plan(tmp_path, MOVE_LINE)
    assert _consume(tmp_path, "apply") == 0
    new_id = _trope_id(manager, "Oppressive Society")
    with manager.get_session() as session:
        session.add(WorkTrope(work_id=ids["d7"], trope_id=new_id, relevance_score=0.7, justification="A later scout."))
    capsys.readouterr()
    assert _consume(tmp_path, "undo") == 0
    out = capsys.readouterr().out
    assert "new trope kept, approved: 'Oppressive Society'" in out and "it holds 1 links this undo does not take" in out
    snapshot = _snapshot(manager)
    assert {(w, t) for w, t, _s, _j in snapshot["work_tropes"] if t == new_id} == {(ids["d7"], new_id)}
    assert _rows(snapshot)[new_id][2] == "approved"
    assert _rows(snapshot)[ids["Dystopian"]][2] == "approved"


# --- drift, an edited report, two plans in one second, an embedding that fails --------------------------------


def _add_link(session, ids):
    session.add(WorkTrope(work_id=ids["d5"], trope_id=ids["Dystopian"], relevance_score=0.5, justification="New."))


def _create_target(session, ids):
    session.add(Trope(name="Oppressive Society", embedding=_vec(9)))


def _edit_justification(session, ids):
    session.execute(
        update(WorkTrope)
        .where(WorkTrope.work_id == ids["d0"], WorkTrope.trope_id == ids["Dystopian"])
        .values(justification="Edited meanwhile.")
    )


@pytest.mark.parametrize(
    ("moved", "named"),
    [
        (_add_link, "link now planned, not in the report: 'Dystopian' on"),
        (_create_target, "new: True -> False"),
        (_edit_justification, f"justification: {WATCHED!r} -> 'Edited meanwhile.'"),
    ],
)
def test_apply_refuses_on_drift_names_it_and_changes_nothing(manager, tmp_path, capsys, moved, named):
    ids = _seed(manager)
    _plan(tmp_path, MOVE_LINE)
    with manager.get_session() as session:
        moved(session, ids)
    drifted = _snapshot(manager)
    capsys.readouterr()
    assert _consume(tmp_path, "apply") == 1
    out = capsys.readouterr().out
    assert "drifted from the report" in out and named in out
    assert _snapshot(manager) == drifted
    assert not (tmp_path / "moves.applied.json").exists()


def test_an_edited_report_is_refused_and_a_recomputed_one_meets_the_database(manager, tmp_path, capsys):
    _seed(manager)
    _plan(tmp_path, MOVE_LINE)
    before = _snapshot(manager)
    path = tmp_path / "moves.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["links"][0]["justification"] = "Words the owner never read."
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    capsys.readouterr()
    assert _consume(tmp_path, "apply") == 1
    assert "edited after it was written" in capsys.readouterr().out

    rows = [tc.Row.from_json(row) for row in payload["rows"]]
    payload["fingerprint"] = tc.fingerprint(
        payload["inputs"], rows, payload["works_left_without_an_approved_trope"], payload["targets"], payload["links"]
    )
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    assert _consume(tmp_path, "apply") == 1
    assert "drifted from the report" in capsys.readouterr().out
    assert _snapshot(manager) == before


def test_a_second_plan_in_the_same_second_never_overwrites_the_first(manager, tmp_path, capsys):
    ids = _seed(manager)
    _plan(tmp_path, MOVE_LINE)
    first = (tmp_path / "moves.json").read_bytes(), (tmp_path / "moves.md").read_bytes()
    with manager.get_session() as session:
        _add_link(session, ids)
    capsys.readouterr()
    assert _plan(tmp_path, MOVE_LINE, expect=1) is not None
    assert "already exists" in capsys.readouterr().out
    assert ((tmp_path / "moves.json").read_bytes(), (tmp_path / "moves.md").read_bytes()) == first


def test_an_embedding_that_fails_refuses_the_apply_with_nothing_written(manager, tmp_path, capsys, monkeypatch):
    _seed(manager)
    _plan(tmp_path, MOVE_LINE)
    before = _snapshot(manager)

    def no_key(name):
        raise ValueError("GEMINI_API_KEY is not set")

    monkeypatch.setattr(tc, "embed_name", no_key)
    capsys.readouterr()
    assert _consume(tmp_path, "apply") == 1
    out = capsys.readouterr().out
    assert "could not be made, so nothing was changed" in out
    assert _snapshot(manager) == before and not (tmp_path / "moves.applied.json").exists()
