"""GH #81 format cleanup, driven the way the operator runs it: a dry run through the CLI entry
point writes the report, then `--apply --report <that file>` consumes it. Every test compares
every column of every row of the tables the tool can reach, before and after, so a write the
plan did not name fails the test."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import InternalError

from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import (
    Edition,
    ImportJob,
    ImportRow,
    Narrator,
    ReadingHistory,
    ToRead,
    User,
    Work,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import format_cleanup as fc
from test.integration.constraint_helpers import drop_format_checks, restore_format_checks

pytestmark = pytest.mark.db_integration

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "cleanup_formats.py"

# Every table the tool reads or writes, plus `works` (read for titles, never written).
SNAPSHOT_TABLES = ("editions", "reading_history", "to_read", "import_rows", "works")

SURVIVOR_NOTE = "Read it on the train; the ending stayed with me."
LOSER_NOTE = "Same read, logged again from the other edition."


@pytest.fixture
def engine(db_url):
    eng = create_engine(db_url)
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def _schema_before_the_format_checks(engine):
    """The cleanup is for a database that has not run migration f6a7b8c9d0e1: the variants
    these tests seed are the rows its CHECK constraints refuse (CLAUDE.md rule 11). The tool
    against
    the constrained schema is covered in test_format_check_constraint_db.py."""
    with engine.begin() as connection:
        drop_format_checks(connection)
    yield
    with engine.begin() as connection:
        restore_format_checks(connection)


@pytest.fixture(autouse=True)
def _operator_env(monkeypatch, db_url):
    """The tool finds its database the way an operator's shell gives it: DATABASE_URL."""
    monkeypatch.setenv("DATABASE_URL", db_url)


def _uuid(n: int) -> UUID:
    """Fixed ids, so which edition has the lower id is the test's choice, not chance."""
    return UUID(int=0x8100_0000 + n)


def _seed(db_url) -> dict[str, str]:
    """A small catalog with every kind of row the tool meets. Returns ids by name."""
    manager = DatabaseManager(db_url)
    ids: dict[str, str] = {}
    with manager.get_session() as session:
        other = User(email="reader-two@example.test")
        session.add(other)
        narrator_one, narrator_two = Narrator(name="Invented Narrator One"), Narrator(name="Invented Narrator Two")
        session.add_all([narrator_one, narrator_two])
        session.flush()
        ids.update(reader=str(DEFAULT_USER_ID), other=str(other.id))
        ids.update(narrator_one=str(narrator_one.id), narrator_two=str(narrator_two.id))

        def work(key: str) -> Work:
            row = Work(title=f"Invented Title: {key}")
            session.add(row)
            session.flush()
            ids[f"work_{key}"] = str(row.id)
            return row

        def edition(key: str, number: int, owner: Work, fmt: str | None, **fields) -> Edition:
            row = Edition(id=_uuid(number), work_id=owner.id, format=fmt, **fields)
            session.add(row)
            session.flush()
            ids[key] = str(row.id)
            return row

        def read(key: str, on: Edition, user_id, completed: date, **fields) -> None:
            row = ReadingHistory(edition_id=on.id, user_id=user_id, date_completed=completed, **fields)
            session.add(row)
            session.flush()
            ids[key] = str(row.id)

        # "ebook" + "e-book" on one work, the production case. One reader logged the same
        # read on both.
        dup = work("dup")
        dup_canon = edition("dup_canon", 20, dup, "ebook", page_count=300)
        dup_variant = edition(
            "dup_variant",
            10,
            dup,
            "e-book",
            isbn_13="9780000000017",
            page_count=999,
            publication_date=date(2011, 3, 4),
        )
        read("read_dup_survivor", dup_canon, DEFAULT_USER_ID, date(2020, 1, 1), user_notes=SURVIVOR_NOTE)
        read(
            "read_dup_collision",
            dup_variant,
            DEFAULT_USER_ID,
            date(2020, 1, 1),
            user_rating=4,
            user_notes=LOSER_NOTE,
            date_started=date(2019, 12, 20),
        )
        read("read_dup_reread", dup_variant, DEFAULT_USER_ID, date(2021, 6, 6), user_rating=5)
        read("read_dup_other_reader", dup_variant, other.id, date(2020, 1, 1), user_notes="Another reader's note.")
        read("read_dup_survivor_other_day", dup_canon, other.id, date(2019, 7, 7))

        # Two paperback variants, neither canonical: the lower id survives.
        pb = work("pb")
        pb_mass = edition("pb_mass", 30, pb, "mass market paperback")
        pb_trade = edition("pb_trade", 31, pb, "trade paperback", page_count=412)
        read("read_pb_trade", pb_trade, other.id, date(2022, 2, 2), user_rating=3)
        ids["pb_survivor"], ids["pb_loser"] = str(pb_mass.id), str(pb_trade.id)

        # An audio variant beside the canonical audiobook, each with narrators.
        audio = work("audio")
        audio_canon = edition("audio_canon", 41, audio, "audiobook")
        audio_drama = edition("audio_drama", 40, audio, "audio drama", audio_minutes=600)
        audio_canon.narrators = [narrator_two]
        audio_drama.narrators = [narrator_one, narrator_two]

        # Lone variants: renamed in place.
        lone = work("lone")
        lone_ebook = edition("lone_ebook", 50, lone, "e-book", isbn_13="9780000000055")
        read("read_lone", lone_ebook, DEFAULT_USER_ID, date(2023, 3, 3), user_rating=2)
        mixed = work("mixed")
        edition("mixed_trade", 60, mixed, "Trade Paperback")
        edition("mixed_ebook", 61, mixed, "ebook")

        # Already clean, or with no format at all: never touched.
        clean = work("clean")
        clean_hard = edition("clean_hard", 70, clean, "hardcover", page_count=250)
        clean_audio = edition("clean_audio", 71, clean, "audiobook", audio_minutes=480)
        clean_audio.narrators = [narrator_one]
        read("read_clean", clean_hard, DEFAULT_USER_ID, date(2024, 4, 4), user_notes="Untouched.")
        odd = work("odd")
        edition("odd_null", 81, odd, None)
        session.flush()

        def entry(key: str, user_id, owner: Work, fmt: str | None, state: str) -> None:
            row = ToRead(user_id=user_id, work_id=owner.id, source="reader", state=state, format=fmt)
            session.add(row)
            session.flush()
            ids[key] = str(row.id)

        entry("to_read_variant", DEFAULT_USER_ID, clean, "e-book", "reading")
        entry("to_read_canonical", other.id, clean, "ebook", "reading")
        entry("to_read_null", DEFAULT_USER_ID, odd, None, "saved")

        job = ImportJob(user_id=DEFAULT_USER_ID, source="generic", total_rows=3)
        session.add(job)
        session.flush()

        def import_row(key: str, raw_format: str | None) -> None:
            row = ImportRow(
                import_job_id=job.id,
                user_id=DEFAULT_USER_ID,
                raw_title=f"Invented Import: {key}",
                raw_author="An Invented Author",
                raw_format=raw_format,
                destination="history",
            )
            session.add(row)
            session.flush()
            ids[key] = str(row.id)

        import_row("import_variant", "Kindle Edition")
        import_row("import_canonical", "ebook")
        import_row("import_null", None)
    manager.engine.dispose()
    return ids


def _state(engine) -> dict[str, object]:
    """Every column of every row of the tables in reach, read with SELECT * so a column the
    tool does not name is compared too."""
    state: dict[str, object] = {}
    with engine.connect() as connection:
        for name in SNAPSHOT_TABLES:
            rows = connection.execute(text(f"SELECT * FROM {name}")).mappings().all()  # noqa: S608 - fixed names
            state[name] = {str(row["id"]): dict(row) for row in rows}
        links = connection.execute(text("SELECT edition_id, narrator_id FROM edition_narrators")).all()
        state["edition_narrators"] = {(str(link.edition_id), str(link.narrator_id)) for link in links}
    return state


def _expected_after_apply(before: dict, ids: dict[str, str]) -> dict:
    """The seeded catalog after the cleanup, written out by hand."""
    after = copy.deepcopy(before)
    editions, history = after["editions"], after["reading_history"]

    # ebook + e-book: the canonical edition survives and fills only its gaps.
    del editions[ids["dup_variant"]]
    editions[ids["dup_canon"]].update(isbn_13="9780000000017", publication_date=date(2011, 3, 4))
    assert editions[ids["dup_canon"]]["page_count"] == 300
    del history[ids["read_dup_collision"]]
    history[ids["read_dup_survivor"]].update(user_rating=4, date_started=date(2019, 12, 20))
    assert history[ids["read_dup_survivor"]]["user_notes"] == SURVIVOR_NOTE
    history[ids["read_dup_reread"]]["edition_id"] = UUID(ids["dup_canon"])
    history[ids["read_dup_other_reader"]]["edition_id"] = UUID(ids["dup_canon"])

    # Two paperback variants: lower id survives, takes the canonical name and the loser's pages.
    del editions[ids["pb_loser"]]
    editions[ids["pb_survivor"]].update(format="paperback", page_count=412)
    history[ids["read_pb_trade"]]["edition_id"] = UUID(ids["pb_survivor"])

    # Audio: the audiobook edition gains the drama's running time and its other narrator.
    del editions[ids["audio_drama"]]
    editions[ids["audio_canon"]]["audio_minutes"] = 600
    after["edition_narrators"] = {
        (ids["audio_canon"], ids["narrator_one"]),
        (ids["audio_canon"], ids["narrator_two"]),
        (ids["clean_audio"], ids["narrator_one"]),
    }

    editions[ids["lone_ebook"]]["format"] = "ebook"
    editions[ids["mixed_trade"]]["format"] = "paperback"
    after["to_read"][ids["to_read_variant"]]["format"] = "ebook"
    after["import_rows"][ids["import_variant"]]["raw_format"] = "ebook"
    return after


EXPECTED_SUMMARY = {
    "edition_renames": 2,
    "edition_merges": 3,
    "editions_deleted_by_merge": 3,
    "editions_by_format_change": {
        "Trade Paperback -> paperback": 1,
        "audio drama -> audiobook": 1,
        "e-book -> ebook": 2,
        "mass market paperback -> paperback": 1,
        "trade paperback -> paperback": 1,
    },
    "history_rows_repointed": 3,
    "history_rows_deleted_as_duplicate_reads": 1,
    "history_rows_deleted_with_discarded_values": 1,
    "narrator_links_added_to_survivors": 1,
    "format_renames": {"import_rows": 1, "to_read": 1},
    "editions_total": 12,
    "editions_with_null_format": 1,
    "unrecognised_formats": [],
    "unmappable_rows": [],
}


def _dry_run(report: Path) -> int:
    return fc.main(["--report", str(report)])


def _apply(report: Path) -> int:
    return fc.main(["--apply", "--report", str(report)])


def _merge(payload: dict, work_id: str) -> dict:
    (merge,) = [m for m in payload["operations"]["edition_merges"] if m["work_id"] == work_id]
    return merge


# --- the round trip -------------------------------------------------------------------------


def test_dry_run_reports_every_planned_operation_and_changes_nothing(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    before = _state(engine)
    report_path = tmp_path / "report.json"

    assert _dry_run(report_path) == 0

    assert _state(engine) == before
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["tool"] == "format-cleanup-81"
    assert payload["vocabulary"] == ["ebook", "audiobook", "paperback", "hardcover"]
    assert payload["summary"] == EXPECTED_SUMMARY
    assert payload["plan_sha256"] == fc.plan_sha256(payload["operations"])

    operations = payload["operations"]
    assert [(r["edition_id"], r["from"], r["to"]) for r in operations["edition_renames"]] == sorted(
        [(ids["lone_ebook"], "e-book", "ebook"), (ids["mixed_trade"], "Trade Paperback", "paperback")]
    )
    assert {r["work_title"] for r in operations["edition_renames"]} == {
        "Invented Title: lone",
        "Invented Title: mixed",
    }
    assert operations["format_renames"] == [
        {
            "table": "import_rows",
            "column": "raw_format",
            "id": ids["import_variant"],
            "from": "Kindle Edition",
            "to": "ebook",
        },
        {"table": "to_read", "column": "format", "id": ids["to_read_variant"], "from": "e-book", "to": "ebook"},
    ]

    dup = _merge(payload, ids["work_dup"])
    assert dup["work_title"] == "Invented Title: dup"
    assert dup["canonical_format"] == "ebook"
    assert dup["survivor"] == {
        "edition_id": ids["dup_canon"],
        "format": "ebook",
        "isbn_13": None,
        "page_count": 300,
        "audio_minutes": None,
        "publication_date": None,
        "narrator_ids": [],
    }
    assert dup["losers"] == [
        {
            "edition_id": ids["dup_variant"],
            "format": "e-book",
            "isbn_13": "9780000000017",
            "page_count": 999,
            "audio_minutes": None,
            "publication_date": "2011-03-04",
            "narrator_ids": [],
        }
    ]
    assert dup["survivor_after"] == {
        "format": "ebook",
        "isbn_13": "9780000000017",
        "page_count": 300,
        "audio_minutes": None,
        "publication_date": "2011-03-04",
        "narrator_ids": [],
    }
    by_id = {entry["history_id"]: entry for entry in dup["history"]}
    assert set(by_id) == {
        ids["read_dup_survivor"],
        ids["read_dup_collision"],
        ids["read_dup_reread"],
        ids["read_dup_other_reader"],
    }
    assert by_id[ids["read_dup_survivor"]] == {
        "history_id": ids["read_dup_survivor"],
        "action": "keep",
        "edition_id": ids["dup_canon"],
        "user_id": ids["reader"],
        "date_completed": "2020-01-01",
        "before": {"date_started": None, "user_rating": None, "user_notes": SURVIVOR_NOTE},
        "set": {"date_started": "2019-12-20", "user_rating": 4},
    }
    assert by_id[ids["read_dup_collision"]] == {
        "history_id": ids["read_dup_collision"],
        "action": "delete",
        "edition_id": ids["dup_variant"],
        "user_id": ids["reader"],
        "date_completed": "2020-01-01",
        "kept_history_id": ids["read_dup_survivor"],
        "before": {"date_started": "2019-12-20", "user_rating": 4, "user_notes": LOSER_NOTE},
        "discarded": {"user_notes": LOSER_NOTE},
    }
    assert by_id[ids["read_dup_reread"]]["action"] == "repoint"
    assert by_id[ids["read_dup_other_reader"]]["action"] == "repoint"

    paperback = _merge(payload, ids["work_pb"])
    assert paperback["survivor"]["edition_id"] == ids["pb_survivor"]
    assert [loser["edition_id"] for loser in paperback["losers"]] == [ids["pb_loser"]]
    audio = _merge(payload, ids["work_audio"])
    assert audio["survivor"]["edition_id"] == ids["audio_canon"]
    assert audio["survivor_after"]["narrator_ids"] == sorted([ids["narrator_one"], ids["narrator_two"]])
    assert audio["survivor_after"]["audio_minutes"] == 600

    printed = capsys.readouterr().out
    assert "dry run (nothing was changed)" in printed
    assert "Editions to rename in place: 2" in printed
    assert "Edition merges (one survivor each): 3" in printed
    assert "Reading-history rows deleted as the same read recorded twice: 1" in printed
    assert "Formats the vocabulary does not recognise: none" in printed
    assert "BLOCKED" not in printed
    assert str(report_path) in printed
    # The terminal gets counts only; titles and readers' notes stay in the report file.
    assert "Invented Title" not in printed
    assert SURVIVOR_NOTE not in printed and LOSER_NOTE not in printed


def test_apply_writes_exactly_the_reported_plan_and_nothing_else(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    before = _state(engine)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    capsys.readouterr()

    assert _apply(report_path) == 0

    assert _state(engine) == _expected_after_apply(before, ids)
    printed = capsys.readouterr().out
    assert "APPLIED exactly the reported plan" in printed
    assert "Editions deleted by those merges: 3" in printed
    assert "REFUSED" not in printed


def test_only_the_four_formats_remain(db_url, engine, tmp_path):
    _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    assert _apply(report_path) == 0

    with engine.connect() as connection:
        formats = connection.execute(text("SELECT format, count(*) FROM editions GROUP BY format")).all()
        per_work = connection.execute(
            text("SELECT count(*) FROM (SELECT work_id, format FROM editions GROUP BY 1, 2 HAVING count(*) > 1) AS d")
        ).scalar_one()
        orphans = connection.execute(
            text(
                "SELECT count(*) FROM reading_history h LEFT JOIN editions e ON e.id = h.edition_id WHERE e.id IS NULL"
            )
        ).scalar_one()

    assert dict(formats) == {"ebook": 3, "audiobook": 2, "paperback": 2, "hardcover": 1, None: 1}
    assert per_work == 0
    assert orphans == 0


def test_second_apply_of_the_same_report_refuses_and_changes_nothing(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    assert _apply(report_path) == 0
    after_first = _state(engine)
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert _state(engine) == after_first
    printed = capsys.readouterr().out
    assert "REFUSED" in printed and "nothing was changed" in printed
    assert f"edition rename, edition {ids['lone_ebook']}: in the report but not planned now" in printed
    assert f"edition merge, work {ids['work_dup']} format ebook: in the report but not planned now" in printed
    assert f"format rename, to_read row {ids['to_read_variant']}: in the report but not planned now" in printed


def test_a_dry_run_after_apply_plans_nothing_and_its_report_applies_as_a_no_op(db_url, engine, tmp_path, capsys):
    _seed(db_url)
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    assert _dry_run(first) == 0
    assert _apply(first) == 0
    after_first = _state(engine)

    assert _dry_run(second) == 0
    payload = json.loads(second.read_text(encoding="utf-8"))
    assert payload["operations"] == {"edition_renames": [], "edition_merges": [], "format_renames": []}
    assert payload["summary"]["editions_total"] == 9
    capsys.readouterr()

    assert _apply(second) == 0
    assert _state(engine) == after_first
    assert "nothing to do" in capsys.readouterr().out


def test_round_trip_through_the_script_file_as_an_operator_runs_it(db_url, engine, tmp_path):
    ids = _seed(db_url)
    before = _state(engine)
    report_path = tmp_path / "reports" / "format-cleanup.json"
    env = {**os.environ, "DATABASE_URL": db_url, "PYTHONIOENCODING": "utf-8"}

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True, encoding="utf-8", check=False
        )

    dry = run("--dry-run", "--report", str(report_path))
    assert dry.returncode == 0, dry.stderr
    assert "Edition merges (one survivor each): 3" in dry.stdout
    assert _state(engine) == before

    applied = run("--apply", "--report", str(report_path))
    assert applied.returncode == 0, applied.stderr
    assert "APPLIED" in applied.stdout
    assert _state(engine) == _expected_after_apply(before, ids)

    again = run("--apply", "--report", str(report_path))
    assert again.returncode == 1
    assert "REFUSED" in again.stdout
    assert _state(engine) == _expected_after_apply(before, ids)


def test_nothing_to_clean_writes_an_empty_report(db_url, engine, tmp_path, capsys):
    report_path = tmp_path / "report.json"

    assert _dry_run(report_path) == 0

    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["operations"] == {"edition_renames": [], "edition_merges": [], "format_renames": []}
    assert payload["summary"]["editions_total"] == 0
    assert "Editions to rename in place: 0" in capsys.readouterr().out


def test_dry_run_refuses_to_overwrite_a_report(db_url, engine, tmp_path, capsys):
    _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    first = report_path.read_bytes()
    capsys.readouterr()

    assert _dry_run(report_path) == 1

    assert report_path.read_bytes() == first
    assert "already exists" in capsys.readouterr().out


def test_dry_run_transaction_cannot_write(db_url, engine):
    """'Read-only' is enforced by Postgres, not by convention."""
    ids = _seed(db_url)
    with engine.connect() as connection:
        plan = fc.build_report_plan(connection)
        assert len(plan.operations["edition_merges"]) == 3
        with pytest.raises(InternalError, match="read-only transaction"):
            connection.execute(text("UPDATE editions SET format = 'ebook' WHERE id = :id"), {"id": ids["lone_ebook"]})


def test_a_retitled_work_is_not_drift(db_url, engine, tmp_path):
    """Titles are in the report for the reviewer; the tool neither compares nor writes them."""
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    with engine.begin() as connection:
        connection.execute(text("UPDATE works SET title = 'Retitled Since' WHERE id = :id"), {"id": ids["work_dup"]})
    before = _state(engine)

    assert _apply(report_path) == 0

    assert _state(engine) == _expected_after_apply(before, ids)


def test_reads_added_to_a_survivor_or_an_untouched_edition_are_not_drift(db_url, engine, tmp_path):
    """Readers keep using the app between the two commands. A new read that no planned
    operation touches must not block the apply, and must survive it."""
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    with engine.begin() as connection:
        for edition_key in ("dup_canon", "lone_ebook", "clean_hard"):
            connection.execute(
                text(
                    "INSERT INTO reading_history (id, edition_id, user_id, date_completed) "
                    "VALUES (:id, :edition, :reader, '2026-12-01')"
                ),
                {"id": str(uuid4()), "edition": ids[edition_key], "reader": ids["other"]},
            )
    before = _state(engine)

    assert _apply(report_path) == 0

    assert _state(engine) == _expected_after_apply(before, ids)


# --- drift: every case refuses and changes nothing ------------------------------------------


def _new_read_on_a_loser(connection, ids):
    connection.execute(
        text(
            "INSERT INTO reading_history (id, edition_id, user_id, date_completed) "
            "VALUES (:id, :edition, :reader, '2026-12-01')"
        ),
        {"id": str(uuid4()), "edition": ids["dup_variant"], "reader": ids["other"]},
    )
    return [f"edition merge, work {ids['work_dup']} format ebook: differs from the report in history"]


def _new_collision_on_the_survivor(connection, ids):
    """A reader logs on the surviving edition the same read a loser already holds."""
    connection.execute(
        text(
            "INSERT INTO reading_history (id, edition_id, user_id, date_completed, user_notes) "
            "VALUES (:id, :edition, :reader, '2021-06-06', 'Logged again.')"
        ),
        {"id": str(uuid4()), "edition": ids["dup_canon"], "reader": ids["reader"]},
    )
    return [f"edition merge, work {ids['work_dup']} format ebook: differs from the report in history"]


def _reader_edits_a_merged_read(connection, ids):
    connection.execute(
        text("UPDATE reading_history SET user_rating = 1 WHERE id = :id"), {"id": ids["read_dup_collision"]}
    )
    return [f"edition merge, work {ids['work_dup']} format ebook: differs from the report in history"]


def _reader_deletes_a_repointed_read(connection, ids):
    connection.execute(text("DELETE FROM reading_history WHERE id = :id"), {"id": ids["read_pb_trade"]})
    return [f"edition merge, work {ids['work_pb']} format paperback: differs from the report in history"]


def _survivor_enriched(connection, ids):
    connection.execute(text("UPDATE editions SET isbn_13 = '9780000000099' WHERE id = :id"), {"id": ids["dup_canon"]})
    return [f"edition merge, work {ids['work_dup']} format ebook: differs from the report in survivor, survivor_after"]


def _loser_enriched(connection, ids):
    connection.execute(text("UPDATE editions SET audio_minutes = 615 WHERE id = :id"), {"id": ids["audio_drama"]})
    return [
        f"edition merge, work {ids['work_audio']} format audiobook: differs from the report in losers, survivor_after"
    ]


def _narrator_unlinked_from_a_loser(connection, ids):
    connection.execute(
        text("DELETE FROM edition_narrators WHERE edition_id = :edition AND narrator_id = :narrator"),
        {"edition": ids["audio_drama"], "narrator": ids["narrator_one"]},
    )
    return [
        f"edition merge, work {ids['work_audio']} format audiobook: differs from the report in losers, survivor_after"
    ]


def _loser_removed(connection, ids):
    connection.execute(text("DELETE FROM reading_history WHERE edition_id = :id"), {"id": ids["pb_loser"]})
    connection.execute(text("DELETE FROM editions WHERE id = :id"), {"id": ids["pb_loser"]})
    return [
        f"edition rename, edition {ids['pb_survivor']}: planned now but not in the report",
        f"edition merge, work {ids['work_pb']} format paperback: in the report but not planned now",
    ]


def _rename_already_done(connection, ids):
    connection.execute(text("UPDATE editions SET format = 'ebook' WHERE id = :id"), {"id": ids["lone_ebook"]})
    return [f"edition rename, edition {ids['lone_ebook']}: in the report but not planned now"]


def _rename_source_respelled(connection, ids):
    connection.execute(text("UPDATE editions SET format = 'Kindle' WHERE id = :id"), {"id": ids["lone_ebook"]})
    return [f"edition rename, edition {ids['lone_ebook']}: differs from the report in from"]


def _sibling_appears_beside_a_rename(connection, ids):
    """The app logs an "ebook" read on a work whose only ebook edition is spelled "e-book"."""
    connection.execute(
        text("INSERT INTO editions (id, work_id, format) VALUES (:id, :work, 'ebook')"),
        {"id": str(_uuid(59)), "work": ids["work_lone"]},
    )
    return [
        f"edition rename, edition {ids['lone_ebook']}: in the report but not planned now",
        f"edition merge, work {ids['work_lone']} format ebook: planned now but not in the report",
    ]


def _new_variant_edition(connection, ids):
    connection.execute(
        text("INSERT INTO editions (id, work_id, format) VALUES (:id, :work, 'Audio CD')"),
        {"id": str(_uuid(89)), "work": ids["work_odd"]},
    )
    return [f"edition rename, edition {_uuid(89)}: planned now but not in the report"]


def _to_read_changed(connection, ids):
    connection.execute(text("UPDATE to_read SET format = 'Kindle' WHERE id = :id"), {"id": ids["to_read_variant"]})
    return [f"format rename, to_read row {ids['to_read_variant']}: differs from the report in from"]


def _to_read_fixed_by_the_reader(connection, ids):
    connection.execute(text("UPDATE to_read SET format = 'audiobook' WHERE id = :id"), {"id": ids["to_read_variant"]})
    return [f"format rename, to_read row {ids['to_read_variant']}: in the report but not planned now"]


def _to_read_variant_appears(connection, ids):
    connection.execute(text("UPDATE to_read SET format = 'Audio CD' WHERE id = :id"), {"id": ids["to_read_null"]})
    return [f"format rename, to_read row {ids['to_read_null']}: planned now but not in the report"]


def _import_row_removed(connection, ids):
    connection.execute(text("DELETE FROM import_rows WHERE id = :id"), {"id": ids["import_variant"]})
    return [f"format rename, import_rows row {ids['import_variant']}: in the report but not planned now"]


@pytest.mark.parametrize(
    "mutate",
    [
        _new_read_on_a_loser,
        _new_collision_on_the_survivor,
        _reader_edits_a_merged_read,
        _reader_deletes_a_repointed_read,
        _survivor_enriched,
        _loser_enriched,
        _narrator_unlinked_from_a_loser,
        _loser_removed,
        _rename_already_done,
        _rename_source_respelled,
        _sibling_appears_beside_a_rename,
        _new_variant_edition,
        _to_read_changed,
        _to_read_fixed_by_the_reader,
        _to_read_variant_appears,
        _import_row_removed,
    ],
)
def test_apply_refuses_on_drift_and_changes_nothing(db_url, engine, tmp_path, capsys, mutate):
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    with engine.begin() as connection:
        expected_lines = mutate(connection, ids)
    drifted = _state(engine)
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert _state(engine) == drifted
    printed = capsys.readouterr().out
    assert "REFUSED: the database has drifted from the report; nothing was changed." in printed
    assert [
        line.strip() for line in printed.splitlines() if " rename, " in line or " merge, " in line
    ] == expected_lines
    assert "Run a new dry run" in printed
    assert "APPLIED" not in printed


def _rewrite(report_path: Path, change, *, rehash: bool) -> None:
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    change(payload["operations"])
    if rehash:
        payload["plan_sha256"] = fc.plan_sha256(payload["operations"])
    report_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _retarget_rename_at_a_clean_edition(ids):
    def change(operations):
        operations["edition_renames"][0].update(edition_id=ids["clean_hard"], **{"from": "hardcover", "to": "ebook"})

    return change


def _drop_a_merge(ids):
    def change(operations):
        operations["edition_merges"] = [m for m in operations["edition_merges"] if m["work_id"] != ids["work_dup"]]

    return change


def _keep_the_losers_note_instead(ids):
    def change(operations):
        (merge,) = [m for m in operations["edition_merges"] if m["work_id"] == ids["work_dup"]]
        for entry in merge["history"]:
            if entry["action"] == "keep":
                entry["set"]["user_notes"] = LOSER_NOTE

    return change


@pytest.mark.parametrize("change", [_retarget_rename_at_a_clean_edition, _drop_a_merge, _keep_the_losers_note_instead])
@pytest.mark.parametrize(("rehash", "reason"), [(False, "sha256 mismatch"), (True, "the database has drifted")])
def test_apply_refuses_a_report_that_was_edited_after_review(db_url, engine, tmp_path, capsys, change, rehash, reason):
    """An edited report is refused whether or not its hash was recomputed: with the old hash
    it fails the file check, with a new one it no longer equals the plan for this database.
    Apply can only ever write what the tool itself would plan."""
    ids = _seed(db_url)
    before = _state(engine)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    _rewrite(report_path, change(ids), rehash=rehash)
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert _state(engine) == before
    printed = capsys.readouterr().out
    assert "REFUSED" in printed and reason in printed


def test_apply_notes_a_report_from_another_address_and_still_checks_the_plan(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    before = _state(engine)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    payload["database"] = "elsewhere:6543/other"
    report_path.write_text(json.dumps(payload), encoding="utf-8")
    capsys.readouterr()

    assert _apply(report_path) == 0

    printed = capsys.readouterr().out
    assert "NOTE: the report was generated against elsewhere:6543/other" in printed
    assert _state(engine) == _expected_after_apply(before, ids)


# --- guards ---------------------------------------------------------------------------------


@pytest.fixture
def unknown_reference(engine):
    """A table this tool has never heard of that points at editions."""
    with engine.begin() as connection:
        connection.execute(
            text("CREATE TABLE format_cleanup_probe (id uuid PRIMARY KEY, edition_id uuid REFERENCES editions (id))")
        )
    try:
        yield
    finally:
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS format_cleanup_probe"))


def test_dry_run_refuses_when_an_unknown_table_references_editions(db_url, engine, tmp_path, capsys, unknown_reference):
    _seed(db_url)
    before = _state(engine)
    report_path = tmp_path / "report.json"

    assert _dry_run(report_path) == 1

    assert not report_path.exists()
    assert _state(engine) == before
    printed = capsys.readouterr().out
    assert "REFUSED" in printed
    assert "not handled: format_cleanup_probe.edition_id" in printed


def test_apply_refuses_when_an_unknown_table_references_editions(db_url, engine, tmp_path, capsys):
    """The reference appears after the review: the reviewed report must not be applied."""
    _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    before = _state(engine)
    with engine.begin() as connection:
        connection.execute(
            text("CREATE TABLE format_cleanup_probe (id uuid PRIMARY KEY, edition_id uuid REFERENCES editions (id))")
        )
    capsys.readouterr()
    try:
        assert _apply(report_path) == 1
    finally:
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS format_cleanup_probe"))

    assert _state(engine) == before
    assert "not handled: format_cleanup_probe.edition_id" in capsys.readouterr().out


def test_the_known_references_are_the_ones_the_schema_has(engine):
    """If a migration adds a foreign key to editions or reading_history, this fails here
    first, before an operator meets the refusal."""
    with engine.connect() as connection:
        fc.check_references(connection)


def test_a_statement_that_misses_its_rows_stops_the_run(db_url, engine):
    """Belt and braces under the plan comparison: executing a plan that does not fit the
    database raises instead of writing part of it."""
    ids = _seed(db_url)
    before = _state(engine)
    with engine.connect() as connection:
        operations = fc.load_plan(connection).operations
        connection.rollback()
        operations["edition_renames"][0]["from"] = "not what is stored"
        with pytest.raises(fc.CleanupRefusedError, match="touched 0 row"):
            fc.execute_operations(connection, operations)
        connection.rollback()

    assert _state(engine) == before
    assert ids["lone_ebook"] in before["editions"]


@pytest.mark.parametrize(
    ("held", "key"),
    [
        # A write in progress.
        ("UPDATE editions SET page_count = page_count WHERE id = :id", "clean_hard"),
        # The app's To Read transitions lock the row first and update it afterwards. If apply
        # could start between the two, each would wait on the other.
        ("SELECT id FROM to_read WHERE id = :id FOR UPDATE", "to_read_variant"),
        # A foreign-key check holds a key-share lock on the edition a new read points at.
        ("SELECT id FROM editions WHERE id = :id FOR KEY SHARE", "dup_variant"),
    ],
    ids=["writer", "row_lock_before_update", "foreign_key_check"],
)
def test_apply_gives_up_cleanly_when_another_session_is_mid_transaction(
    db_url, engine, tmp_path, capsys, monkeypatch, held, key
):
    """An open transaction that wrote or row-locked a table: apply times out, says so and
    changes nothing; once that session is done the same report applies."""
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    before = _state(engine)
    monkeypatch.setattr(fc, "LOCK_TIMEOUT", text("SET LOCAL lock_timeout = '300ms'"))
    capsys.readouterr()

    with engine.connect() as writer:
        writer.execute(text(held), {"id": ids[key]})
        assert _apply(report_path) == 1
        writer.rollback()

    assert _state(engine) == before
    printed = capsys.readouterr().out
    assert "REFUSED" in printed and "could not lock" in printed

    assert _apply(report_path) == 0
    assert _state(engine) == _expected_after_apply(before, ids)


# --- formats that cannot be mapped: reported by id, and the apply will not run past them -----


def _plant_unmappable(engine, ids) -> dict[str, str]:
    """An edition, a To Read entry and a staged import row in formats outside the vocabulary."""
    planted = {"edition": str(_uuid(90)), "to_read": ids["to_read_null"], "import_row": ids["import_null"]}
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO editions (id, work_id, format) VALUES (:id, :work, 'Unknown')"),
            {"id": planted["edition"], "work": ids["work_odd"]},
        )
        connection.execute(
            text("UPDATE to_read SET format = 'graphic novel' WHERE id = :id"), {"id": planted["to_read"]}
        )
        connection.execute(
            text("UPDATE import_rows SET raw_format = 'vinyl' WHERE id = :id"), {"id": planted["import_row"]}
        )
    return planted


def _expected_unmappable(planted: dict[str, str]) -> list[dict[str, str]]:
    return [
        {"table": "editions", "column": "format", "id": planted["edition"], "value": "Unknown"},
        {"table": "import_rows", "column": "raw_format", "id": planted["import_row"], "value": "vinyl"},
        {"table": "to_read", "column": "format", "id": planted["to_read"], "value": "graphic novel"},
    ]


def test_dry_run_reports_every_unmappable_row_by_id_and_says_apply_is_blocked(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    planted = _plant_unmappable(engine, ids)
    before = _state(engine)
    report_path = tmp_path / "report.json"

    assert _dry_run(report_path) == 0

    assert _state(engine) == before
    summary = json.loads(report_path.read_text(encoding="utf-8"))["summary"]
    assert summary["unmappable_rows"] == _expected_unmappable(planted)
    assert summary["unrecognised_formats"] == [
        {"table": "editions", "column": "format", "value": "Unknown", "rows": 1},
        {"table": "import_rows", "column": "raw_format", "value": "vinyl", "rows": 1},
        {"table": "to_read", "column": "format", "value": "graphic novel", "rows": 1},
    ]
    # Everything that can be mapped is still planned, so the reviewer sees the whole job.
    assert summary["edition_merges"] == 3 and summary["edition_renames"] == 2
    printed = capsys.readouterr().out
    assert "BLOCKED: 3 row(s) hold a format that cannot be mapped." in printed
    assert "editions.format = 'Unknown': 1 row(s)" in printed
    assert "to_read.format = 'graphic novel': 1 row(s)" in printed
    assert "import_rows.raw_format = 'vinyl': 1 row(s)" in printed


def test_apply_refuses_while_a_format_cannot_be_mapped_and_changes_nothing(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    planted = _plant_unmappable(engine, ids)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    before = _state(engine)
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert _state(engine) == before
    printed = capsys.readouterr().out
    assert "REFUSED: 3 stored format(s) cannot be mapped to ebook, audiobook, paperback, hardcover" in printed
    assert "nothing was changed" in printed
    assert f"editions.format = 'Unknown' on row {planted['edition']}" in printed
    assert f"to_read.format = 'graphic novel' on row {planted['to_read']}" in printed
    assert f"import_rows.raw_format = 'vinyl' on row {planted['import_row']}" in printed
    assert "APPLIED" not in printed


@pytest.mark.parametrize(
    "plant",
    [
        "INSERT INTO editions (id, work_id, format) VALUES ('00000000-0000-4000-8000-0000000000aa', :work, 'Unknown')",
        "UPDATE to_read SET format = 'graphic novel' WHERE id = :to_read",
        "UPDATE import_rows SET raw_format = 'vinyl' WHERE id = :import_row",
    ],
    ids=["edition", "to_read", "import_row"],
)
def test_apply_refuses_when_an_unmappable_format_appears_after_the_review(db_url, engine, tmp_path, capsys, plant):
    """The report was clean. One unmappable value in any of the three columns, written
    between the two commands, stops the apply even though no planned operation changed."""
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    assert "BLOCKED" not in capsys.readouterr().out
    with engine.begin() as connection:
        connection.execute(
            text(plant), {"work": ids["work_odd"], "to_read": ids["to_read_null"], "import_row": ids["import_null"]}
        )
    drifted = _state(engine)

    assert _apply(report_path) == 1

    assert _state(engine) == drifted
    printed = capsys.readouterr().out
    assert "REFUSED: 1 stored format(s) cannot be mapped" in printed


def test_after_the_unmappable_rows_are_corrected_a_new_dry_run_applies(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    planted = _plant_unmappable(engine, ids)
    blocked = tmp_path / "blocked.json"
    assert _dry_run(blocked) == 0
    assert _apply(blocked) == 1

    # The operator decides what each one is.
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM editions WHERE id = :id"), {"id": planted["edition"]})
        connection.execute(text("UPDATE to_read SET format = NULL WHERE id = :id"), {"id": planted["to_read"]})
        connection.execute(
            text("UPDATE import_rows SET raw_format = NULL WHERE id = :id"), {"id": planted["import_row"]}
        )
    before = _state(engine)
    clean = tmp_path / "clean.json"
    capsys.readouterr()

    assert _dry_run(clean) == 0
    assert "BLOCKED" not in capsys.readouterr().out
    assert _apply(clean) == 0

    assert _state(engine) == _expected_after_apply(before, ids)


# --- the style-tag tables (migration a7b8c9d0e1f2) reference editions -------------------------------


def _style_rows(engine) -> dict[str, list[tuple]]:
    with engine.connect() as connection:
        return {
            table: sorted(tuple(str(v) for v in row) for row in connection.execute(text(f"SELECT * FROM {table}")))
            for table in ("edition_style_tags", "style_scout_records")
        }


def _tag_edition(connection, edition_id: str) -> None:
    """A style tag and a scout record on an edition, by raw SQL (the service would refuse a
    non-audiobook; the database does not, and the tool must hold either way)."""
    connection.execute(
        text(
            "INSERT INTO edition_style_tags (edition_id, vocabulary_id, entity, field, kind, provenance, scouted_at) "
            "SELECT :e, id, entity, field, kind, 'evidence', now() FROM style_vocabulary "
            "WHERE entity = 'edition' AND name = 'Full Cast'"
        ),
        {"e": edition_id},
    )
    connection.execute(
        text(
            "INSERT INTO style_scout_records (id, edition_id, scouted_at, outcome, research_attempts, source_count, "
            "verified, memory_gate, evidence_fields, memory_fields, empty_fields, thin, attempts) "
            "VALUES (:id, :e, now(), 'tagged', 1, 2, true, 'not_asked', 1, 0, 1, true, 1)"
        ),
        {"id": uuid4(), "e": edition_id},
    )


def test_the_style_tag_references_are_tolerated_and_reported_as_uncarried(engine):
    with engine.connect() as connection:
        uncarried = fc.check_references(connection)

    assert uncarried == frozenset({("edition_style_tags", "edition_id"), ("style_scout_records", "edition_id")})
    assert uncarried == fc.UNCARRIED_REFERENCES["editions"]
    assert not fc.UNCARRIED_REFERENCES["editions"] & fc.EXPECTED_REFERENCES["editions"]


def test_dry_run_refuses_a_merge_that_would_delete_an_edition_with_style_tags(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    with engine.begin() as connection:
        _tag_edition(connection, ids["dup_canon"])
        _tag_edition(connection, ids["dup_variant"])
    before = (_state(engine), _style_rows(engine))
    report_path = tmp_path / "report.json"

    assert _dry_run(report_path) == 1

    assert not report_path.exists()
    assert (_state(engine), _style_rows(engine)) == before
    printed = capsys.readouterr().out
    assert "REFUSED" in printed
    assert "has style tags (1 row(s) in edition_style_tags, 1 row(s) in style_scout_records)" in printed
    assert "does not move style tags" in printed


def test_apply_refuses_when_style_tags_appear_on_a_doomed_edition_after_the_review(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    with engine.begin() as connection:
        _tag_edition(connection, ids["dup_canon"])
        _tag_edition(connection, ids["dup_variant"])
    before = (_state(engine), _style_rows(engine))
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert (_state(engine), _style_rows(engine)) == before
    assert "does not move style tags" in capsys.readouterr().out


def test_style_tags_on_the_surviving_edition_do_not_stop_a_merge_and_are_kept(db_url, engine, tmp_path):
    ids = _seed(db_url)
    first_report = tmp_path / "first.json"
    assert _dry_run(first_report) == 0
    merges = json.loads(first_report.read_text(encoding="utf-8"))["operations"]["edition_merges"]
    survivor = next(
        m["survivor"]["edition_id"]
        for m in merges
        if {m["survivor"]["edition_id"], *[loser["edition_id"] for loser in m["losers"]]}
        == {ids["dup_canon"], ids["dup_variant"]}
    )
    with engine.begin() as connection:
        _tag_edition(connection, survivor)
    tagged = _style_rows(engine)
    before = _state(engine)
    report_path = tmp_path / "report.json"

    assert _dry_run(report_path) == 0
    assert _apply(report_path) == 0

    assert _state(engine) == _expected_after_apply(before, ids)
    assert _style_rows(engine) == tagged
