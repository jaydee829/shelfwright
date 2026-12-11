"""GH #145 repair tool, driven the way the operator runs it: a dry run through the CLI entry
point writes the report, then `--apply --report <that file>` consumes it. Every test compares
the whole `editions` and `works` tables before and after, so a write to any column of any row
fails."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from agentic_librarian.db.models import Edition, Work
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import isbn_repair as ir

pytestmark = pytest.mark.db_integration

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "repair_shared_isbns.py"

ISBN_PAIR = "9780000001451"  # on two works (three editions)
ISBN_TRIO = "9780000001452"  # on three works
ISBN_ONE_WORK = "9780000001453"  # on two editions of ONE work: not shared across works
ISBN_UNIQUE = "9780000001454"
ISBN_UNIQUE_2 = "9780000001455"
ISBN_NEW = "9780000001456"


@pytest.fixture
def engine(db_url):
    eng = create_engine(db_url)
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def _operator_env(monkeypatch, db_url):
    """The tool finds its database the way an operator's shell gives it: DATABASE_URL."""
    monkeypatch.setenv("DATABASE_URL", db_url)


def _seed(db_url) -> dict[str, str]:
    """Edition ids by key. Keys starting `shared_` are the only rows the tool may select."""
    manager = DatabaseManager(db_url)
    ids: dict[str, str] = {}
    with manager.get_session() as session:

        def work(title: str) -> Work:
            row = Work(title=title)
            session.add(row)
            session.flush()
            ids[f"work:{title}"] = str(row.id)
            return row

        def edition(key: str, owner: Work, fmt: str, isbn: str | None) -> None:
            row = Edition(
                work_id=owner.id,
                format=fmt,
                isbn_13=isbn,
                page_count=300 + len(ids),
                audio_minutes=600 if fmt == "audiobook" else None,
                publication_date=date(2020, 1, 1 + len(ids) % 27),
            )
            session.add(row)
            session.flush()
            ids[key] = str(row.id)

        chicken, chicken_2 = work("Beware of Chicken"), work("Beware of Chicken 2")
        edition("shared_pair_book1_ebook", chicken, "ebook", ISBN_PAIR)
        edition("shared_pair_book1_audio", chicken, "audiobook", ISBN_PAIR)
        edition("shared_pair_book2_ebook", chicken_2, "ebook", ISBN_PAIR)

        game, shadow, gods = work("Ender's Game"), work("Ender's Shadow"), work("The Shadow of the Gods")
        edition("shared_trio_game", game, "ebook", ISBN_TRIO)
        edition("shared_trio_shadow", shadow, "ebook", ISBN_TRIO)
        edition("shared_trio_gods", gods, "paperback", ISBN_TRIO)
        # A second edition of a work in a shared group, holding its own ISBN.
        edition("own_isbn_in_shared_work", shadow, "audiobook", ISBN_UNIQUE_2)

        lighthouse = work("The Invented Lighthouse")
        edition("one_work_ebook", lighthouse, "ebook", ISBN_ONE_WORK)
        edition("one_work_audio", lighthouse, "audiobook", ISBN_ONE_WORK)

        orchard = work("Clockwork Orchard")
        edition("unique", orchard, "ebook", ISBN_UNIQUE)
        edition("no_isbn", orchard, "audiobook", None)
        edition("no_isbn_other_work", work("A Ledger of Small Storms"), "ebook", None)
    manager.engine.dispose()
    return ids


def _shared_ids(ids: dict[str, str]) -> set[str]:
    return {value for key, value in ids.items() if key.startswith("shared_")}


def _tables(engine) -> dict[str, dict[str, dict]]:
    """Every column of every edition and work — including columns the ORM does not know."""
    with engine.connect() as connection:
        return {
            name: {str(row["id"]): dict(row) for row in connection.execute(text(f"SELECT * FROM {name}")).mappings()}
            for name in ("editions", "works")
        }


def _expected_after_apply(before: dict, nulled: set[str]) -> dict:
    editions = {
        edition_id: {**row, "isbn_13": None} if edition_id in nulled else row
        for edition_id, row in before["editions"].items()
    }
    return {"editions": editions, "works": before["works"]}


def _dry_run(report: Path) -> int:
    return ir.main(["--report", str(report)])


def _apply(report: Path) -> int:
    return ir.main(["--apply", "--report", str(report)])


def _execute(engine, sql: str, **params) -> None:
    with engine.begin() as connection:
        connection.execute(text(sql), params)


# --- the round trip -------------------------------------------------------------------------


def test_dry_run_report_lists_exactly_the_editions_sharing_an_isbn_across_works(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    before = _tables(engine)
    report_path = tmp_path / "report.json"

    assert _dry_run(report_path) == 0

    assert _tables(engine) == before
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    groups = {group["isbn_13"]: group for group in payload["groups"]}
    assert set(groups) == {ISBN_PAIR, ISBN_TRIO}
    assert (groups[ISBN_PAIR]["works"], groups[ISBN_TRIO]["works"]) == (2, 3)
    listed = {edition["edition_id"]: (isbn, edition) for isbn, g in groups.items() for edition in g["editions"]}
    assert set(listed) == _shared_ids(ids)
    for edition_id, (isbn, edition) in listed.items():
        stored = before["editions"][edition_id]
        assert isbn == stored["isbn_13"]
        assert edition["work_id"] == str(stored["work_id"])
        assert edition["format"] == stored["format"]
        assert edition["work_title"] == before["works"][edition["work_id"]]["title"]
    assert listed[ids["shared_pair_book2_ebook"]][1]["work_title"] == "Beware of Chicken 2"
    assert payload["summary"] == {
        "editions_selected": 6,
        "shared_isbns": 2,
        "works_involved": 5,
        "isbns_by_number_of_works": {"2": 1, "3": 1},
        "editions_with_isbn": 10,
        "editions_with_isbn_untouched": 4,
    }
    assert datetime.fromisoformat(payload["generated_at"]).tzinfo is not None

    printed = capsys.readouterr().out
    assert "ISBNs on more than one work: 2" in printed
    assert "  on 2 works: 1 ISBN(s)" in printed
    assert "  on 3 works: 1 ISBN(s)" in printed
    assert "Works involved: 5" in printed
    assert "Editions selected (isbn_13 would become NULL): 6" in printed
    assert "Editions with an ISBN left untouched: 4" in printed
    assert str(report_path) in printed


def test_apply_nulls_exactly_the_reported_isbns_and_nothing_else(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    before = _tables(engine)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    report_bytes = report_path.read_bytes()
    capsys.readouterr()

    assert _apply(report_path) == 0

    after = _tables(engine)
    assert after == _expected_after_apply(before, _shared_ids(ids))
    # Spelled out for the rows next to the selection: each still holds its own ISBN.
    assert after["editions"][ids["one_work_ebook"]]["isbn_13"] == ISBN_ONE_WORK
    assert after["editions"][ids["one_work_audio"]]["isbn_13"] == ISBN_ONE_WORK
    assert after["editions"][ids["unique"]]["isbn_13"] == ISBN_UNIQUE
    assert after["editions"][ids["own_isbn_in_shared_work"]]["isbn_13"] == ISBN_UNIQUE_2
    assert report_path.read_bytes() == report_bytes
    printed = capsys.readouterr().out
    assert "APPLIED: set isbn_13 = NULL on 6 edition(s)" in printed
    for edition_id in _shared_ids(ids):
        assert edition_id in printed


def test_round_trip_through_the_script_file_as_an_operator_runs_it(db_url, engine, tmp_path):
    ids = _seed(db_url)
    before = _tables(engine)
    report_path = tmp_path / "reports" / "isbn-repair.json"
    env = {**os.environ, "DATABASE_URL": db_url, "PYTHONIOENCODING": "utf-8"}

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True, encoding="utf-8", check=False
        )

    dry = run("--dry-run", "--report", str(report_path))
    assert dry.returncode == 0, dry.stderr
    assert "Editions selected (isbn_13 would become NULL): 6" in dry.stdout
    assert _tables(engine) == before

    applied = run("--apply", "--report", str(report_path))
    assert applied.returncode == 0, applied.stderr
    assert "APPLIED" in applied.stdout
    assert _tables(engine) == _expected_after_apply(before, _shared_ids(ids))


def test_second_apply_of_the_same_report_refuses_and_changes_nothing(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    assert _apply(report_path) == 0
    after_first = _tables(engine)
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert _tables(engine) == after_first
    printed = capsys.readouterr().out
    assert "REFUSED" in printed
    assert "6 edition(s) in the report but the ISBN is already NULL" in printed
    for edition_id in _shared_ids(ids):
        assert edition_id in printed
    assert "APPLIED" not in printed


def test_a_dry_run_after_apply_selects_nothing_and_its_report_applies_as_a_no_op(db_url, engine, tmp_path, capsys):
    _seed(db_url)
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    assert _dry_run(first) == 0
    assert _apply(first) == 0
    after_first = _tables(engine)

    assert _dry_run(second) == 0
    payload = json.loads(second.read_text(encoding="utf-8"))
    assert payload["groups"] == []
    assert payload["summary"]["editions_with_isbn"] == 4
    capsys.readouterr()
    assert _apply(second) == 0

    assert "nothing to do" in capsys.readouterr().out
    assert _tables(engine) == after_first


def test_an_empty_catalog_writes_an_empty_report(db_url, engine, tmp_path, capsys):
    report_path = tmp_path / "report.json"

    assert _dry_run(report_path) == 0

    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["groups"] == []
    assert payload["summary"]["editions_selected"] == 0
    assert "ISBNs on more than one work: 0" in capsys.readouterr().out


def test_a_report_is_never_overwritten(db_url, engine, tmp_path, capsys):
    _seed(db_url)
    report_path = tmp_path / "report.json"
    report_path.write_text("a report someone already reviewed", encoding="utf-8")

    assert _dry_run(report_path) == 1

    assert report_path.read_text(encoding="utf-8") == "a report someone already reviewed"
    assert "already exists" in capsys.readouterr().out


# --- drift between the dry run and the apply ------------------------------------------------


def _delete_reported(engine, ids):
    _execute(engine, "DELETE FROM editions WHERE id = :id", id=ids["shared_trio_gods"])


def _blank_reported(engine, ids):
    _execute(engine, "UPDATE editions SET isbn_13 = NULL WHERE id = :id", id=ids["shared_trio_gods"])


def _rewrite_reported(engine, ids):
    _execute(engine, "UPDATE editions SET isbn_13 = :isbn WHERE id = :id", isbn=ISBN_NEW, id=ids["shared_trio_gods"])


def _move_reported_to_another_work(engine, ids):
    _execute(
        engine,
        "UPDATE editions SET work_id = :work WHERE id = :id",
        work=ids["work:A Ledger of Small Storms"],
        id=ids["shared_trio_gods"],
    )
    # no_isbn_other_work is that work's ebook; the moved edition is a paperback, so no clash.


def _unshare_a_pair(engine, ids):
    # Book 2 loses the ISBN: book 1's two editions still hold it, but on one work only.
    _execute(
        engine, "UPDATE editions SET isbn_13 = :isbn WHERE id = :id", isbn=ISBN_NEW, id=ids["shared_pair_book2_ebook"]
    )


def _new_edition_joins_a_reported_isbn(engine, ids):
    _execute(
        engine,
        "INSERT INTO editions (id, work_id, format, isbn_13) VALUES (gen_random_uuid(), :work, 'hardcover', :isbn)",
        work=ids["work:Clockwork Orchard"],
        isbn=ISBN_TRIO,
    )


def _a_new_pair_appears(engine, ids):
    # The unique ISBN is copied onto another work's blank edition: a shared group nobody reviewed.
    _execute(
        engine, "UPDATE editions SET isbn_13 = :isbn WHERE id = :id", isbn=ISBN_UNIQUE, id=ids["no_isbn_other_work"]
    )


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        pytest.param(_delete_reported, "1 edition(s) in the report but no longer in the database", id="deleted"),
        pytest.param(_blank_reported, "1 edition(s) in the report but the ISBN is already NULL", id="already_null"),
        pytest.param(_rewrite_reported, "1 edition(s) in the report but now holding a different ISBN", id="rewritten"),
        pytest.param(
            _move_reported_to_another_work,
            "1 edition(s) in the report but now belonging to a different work",
            id="moved_to_another_work",
        ),
        pytest.param(
            _unshare_a_pair,
            "2 edition(s) in the report but the ISBN is no longer on more than one work",
            id="no_longer_shared",
        ),
        pytest.param(
            _new_edition_joins_a_reported_isbn,
            "1 edition(s) sharing an ISBN across works now but not in the report",
            id="new_edition_on_a_reported_isbn",
        ),
        pytest.param(
            _a_new_pair_appears,
            "2 edition(s) sharing an ISBN across works now but not in the report",
            id="new_shared_isbn",
        ),
    ],
)
def test_apply_refuses_on_drift_and_changes_nothing(db_url, engine, tmp_path, capsys, change, reason):
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    change(engine, ids)
    drifted = _tables(engine)
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert _tables(engine) == drifted
    printed = capsys.readouterr().out
    assert "REFUSED: the database has drifted from the report; nothing was changed." in printed
    assert reason in printed
    assert "APPLIED" not in printed


def test_a_report_with_a_group_removed_by_hand_is_refused(db_url, engine, tmp_path, capsys):
    """Keeping some of the reviewed rows is a different repair; the tool applies all or none."""
    ids = _seed(db_url)
    before = _tables(engine)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    payload["groups"] = [group for group in payload["groups"] if group["isbn_13"] != ISBN_TRIO]
    payload["summary"]["editions_selected"] = 3
    report_path.write_text(json.dumps(payload), encoding="utf-8")
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert _tables(engine) == before
    printed = capsys.readouterr().out
    assert "3 edition(s) sharing an ISBN across works now but not in the report" in printed
    assert ids["shared_trio_gods"] in printed


def test_apply_refuses_instead_of_waiting_behind_a_session_writing_editions(
    db_url, engine, tmp_path, capsys, monkeypatch
):
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    before = _tables(engine)
    monkeypatch.setattr(ir, "LOCK_TIMEOUT", text("SET LOCAL lock_timeout = '200ms'"))
    capsys.readouterr()

    with engine.connect() as writer:
        # An uncommitted write to any edition: the apply must not decide on a table in motion.
        writer.execute(text("UPDATE editions SET page_count = 1 WHERE id = :id"), {"id": ids["unique"]})
        result = _apply(report_path)
        writer.rollback()

    assert result == 1
    assert _tables(engine) == before
    printed = capsys.readouterr().out
    assert "REFUSED: could not lock the editions table" in printed
    assert "APPLIED" not in printed
