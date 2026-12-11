"""GH #128 cleanup tool, driven the way the operator runs it: a dry run through the CLI entry
point writes the report, then `--apply --report <that file>` consumes it. Every test compares
the whole `suggestions` table before and after, so a write to any column of any row fails."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import InternalError

from agentic_librarian.db.models import Suggestions, User, Work
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import justification_cleanup as jc
from agentic_librarian.mcp.server import MAX_JUSTIFICATION_CHARS

pytestmark = pytest.mark.db_integration

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "cleanup_long_justifications.py"

MULTI_BOOK_REPLY = (
    "  Here are three picks for a rainy week.\n\n"
    "1. The Invented Lighthouse — a slow, salt-stained mystery ✦\n"
    "2. Clockwork Orchard — found family among automatons\n"
    "3. A Ledger of Small Storms — epistolary and quietly devastating\n"
    + "Each of these leans on atmosphere over plot. " * 20
    + "\n  "
)
# The columns migration e5f6a7b8c9d0 (to_read) added to `suggestions`, with its DDL types. A
# database is on one side of that migration or the other when the operator runs this tool.
MIGRATION_COLUMNS = {
    "turn_id": "uuid",
    "because_tropes": "jsonb",
    "because_title": "text",
    "verdict_at": "timestamptz",
    "turn_position": "smallint",
}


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
    """Two readers' picks. Keys starting `long_` are the only rows the tool may select."""
    manager = DatabaseManager(db_url)
    ids: dict[str, str] = {}
    with manager.get_session() as session:
        reader = User(email="reader-one@example.test")
        other = User(email="reader-two@example.test")
        session.add_all([reader, other])
        session.flush()

        def pick(key: str, user: User, justification: str | None, *, status: str = "Suggested") -> None:
            work = Work(title=f"Invented Title: {key}")
            session.add(work)
            session.flush()
            row = Suggestions(
                work_id=work.id,
                user_id=user.id,
                suggested_at=datetime(2026, 11, 1 + len(ids), 9, 30, tzinfo=UTC),
                context=f"context for {key}",
                justification=justification,
                status=status,
                conversation_id=uuid4(),
            )
            session.add(row)
            session.flush()
            ids[key] = str(row.id)

        limit = MAX_JUSTIFICATION_CHARS
        pick("long_reply", reader, MULTI_BOOK_REPLY)
        pick("long_one_over", reader, "x" * (limit + 1))
        pick("long_other_reader", other, "Another whole reply. " * 60)
        pick("exactly_at_limit", reader, "y" * limit)
        # Stored text is longer than the limit; the trimmed text the selection measures is not.
        pick("at_limit_inside_padding", reader, "   " + "z" * limit + "   ")
        pick("short", reader, "A locked-room mystery with the dry humour you liked.")
        pick("short_other_reader", other, "Found family, low stakes.")
        pick("no_justification", reader, None)
        pick("empty_justification", other, "")
        pick("long_but_read", reader, "r" * (limit * 3), status="Read")
        pick("long_but_dismissed", other, "d" * (limit * 3), status="Dismissed")
        ids["reader"], ids["other"] = str(reader.id), str(other.id)
    manager.engine.dispose()
    return ids


def _long_ids(ids: dict[str, str]) -> set[str]:
    return {value for key, value in ids.items() if key.startswith("long_") and "_but_" not in key}


def _table(engine) -> dict[str, dict]:
    """Every column of every suggestion — including columns the ORM model does not know."""
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT * FROM suggestions")).mappings().all()
    return {str(row["id"]): dict(row) for row in rows}


def _expected_after_apply(before: dict[str, dict], nulled: set[str]) -> dict[str, dict]:
    return {
        suggestion_id: {**row, "justification": None} if suggestion_id in nulled else row
        for suggestion_id, row in before.items()
    }


def _dry_run(report: Path) -> int:
    return jc.main(["--report", str(report)])


def _apply(report: Path) -> int:
    return jc.main(["--apply", "--report", str(report)])


# --- the round trip -------------------------------------------------------------------------


def test_dry_run_report_lists_exactly_the_over_limit_active_rows(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    before = _table(engine)
    report_path = tmp_path / "report.json"

    assert _dry_run(report_path) == 0

    assert _table(engine) == before
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    rows = {row["suggestion_id"]: row for row in payload["rows"]}
    assert set(rows) == _long_ids(ids)
    for suggestion_id, row in rows.items():
        stored = before[suggestion_id]
        assert row["justification"] == stored["justification"]
        assert row["justification_sha256"] == jc.justification_sha256(stored["justification"])
        assert row["justification_length"] == len(stored["justification"].strip(" "))
        assert row["user_id"] == str(stored["user_id"])
        assert row["work_id"] == str(stored["work_id"])
        assert datetime.fromisoformat(row["suggested_at"]) == stored["suggested_at"]
    assert rows[ids["long_reply"]]["work_title"] == "Invented Title: long_reply"
    assert rows[ids["long_one_over"]]["justification_length"] == MAX_JUSTIFICATION_CHARS + 1
    assert payload["summary"]["rows_per_user"] == {ids["reader"]: 2, ids["other"]: 1}
    # exactly_at_limit, at_limit_inside_padding, short, short_other_reader, empty_justification
    assert payload["summary"]["untouched_active_rows"] == 5
    assert datetime.fromisoformat(payload["generated_at"]).tzinfo is not None

    printed = capsys.readouterr().out
    assert "Rows selected: 3" in printed
    assert f"  {ids['reader']}: 2" in printed
    assert f"  {ids['other']}: 1" in printed
    assert "(untouched): 5" in printed
    assert str(report_path) in printed
    assert "@" not in printed
    assert "example.test" not in report_path.read_text(encoding="utf-8")


def test_apply_nulls_exactly_the_reported_rows_and_nothing_else(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    before = _table(engine)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    report_bytes = report_path.read_bytes()
    capsys.readouterr()

    assert _apply(report_path) == 0

    assert _table(engine) == _expected_after_apply(before, _long_ids(ids))
    assert report_path.read_bytes() == report_bytes
    printed = capsys.readouterr().out
    assert "APPLIED: set justification = NULL on 3 suggestion row(s)" in printed
    for suggestion_id in _long_ids(ids):
        assert suggestion_id in printed


def test_second_apply_of_the_same_report_refuses_and_changes_nothing(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    assert _apply(report_path) == 0
    after_first = _table(engine)
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert _table(engine) == after_first
    printed = capsys.readouterr().out
    assert "REFUSED" in printed
    assert "3 row(s) in the report but the justification is already NULL" in printed
    for suggestion_id in _long_ids(ids):
        assert suggestion_id in printed
    assert "APPLIED" not in printed


def test_a_dry_run_after_apply_selects_nothing_and_its_report_applies_as_a_no_op(db_url, engine, tmp_path, capsys):
    _seed(db_url)
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    assert _dry_run(first) == 0
    assert _apply(first) == 0
    after_first = _table(engine)

    assert _dry_run(second) == 0
    assert json.loads(second.read_text(encoding="utf-8"))["rows"] == []
    capsys.readouterr()
    assert _apply(second) == 0

    assert "nothing to do" in capsys.readouterr().out
    assert _table(engine) == after_first


def test_round_trip_through_the_script_file_as_an_operator_runs_it(db_url, engine, tmp_path):
    ids = _seed(db_url)
    before = _table(engine)
    report_path = tmp_path / "reports" / "justification-cleanup.json"
    env = {**os.environ, "DATABASE_URL": db_url, "PYTHONIOENCODING": "utf-8"}

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True, encoding="utf-8", check=False
        )

    dry = run("--dry-run", "--report", str(report_path))
    assert dry.returncode == 0, dry.stderr
    assert "Rows selected: 3" in dry.stdout
    assert _table(engine) == before

    applied = run("--apply", "--report", str(report_path))
    assert applied.returncode == 0, applied.stderr
    assert "APPLIED" in applied.stdout
    assert _table(engine) == _expected_after_apply(before, _long_ids(ids))


def test_nothing_to_clean_writes_an_empty_report(db_url, engine, tmp_path, capsys):
    report_path = tmp_path / "report.json"

    assert _dry_run(report_path) == 0

    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["rows"] == []
    assert payload["summary"]["rows_selected"] == 0
    assert "Rows selected: 0" in capsys.readouterr().out
    assert _table(engine) == {}


# --- the dry run cannot write ---------------------------------------------------------------


def test_dry_run_refuses_to_overwrite_a_report(db_url, engine, tmp_path, capsys):
    _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    first = report_path.read_bytes()
    before = _table(engine)
    capsys.readouterr()

    assert _dry_run(report_path) == 1

    assert "already exists" in capsys.readouterr().out
    assert report_path.read_bytes() == first
    assert _table(engine) == before


def test_dry_run_transaction_cannot_write(db_url, engine):
    """'Read-only' is enforced by Postgres, not by convention."""
    ids = _seed(db_url)
    with engine.connect() as connection:
        report = jc.build_report(connection, generated_at="2026-12-10T00:00:00+00:00", database="test")
        assert len(report.rows) == 3
        with pytest.raises(InternalError, match="read-only transaction"):
            connection.execute(
                text("UPDATE suggestions SET justification = NULL WHERE id = :id"), {"id": ids["long_reply"]}
            )


# --- drift: every case refuses and changes nothing ------------------------------------------


def _delete(connection, ids):
    connection.execute(text("DELETE FROM suggestions WHERE id = :id"), {"id": ids["long_reply"]})
    return ids["long_reply"]


def _mark_read(connection, ids):
    connection.execute(text("UPDATE suggestions SET status = 'Read' WHERE id = :id"), {"id": ids["long_reply"]})
    return ids["long_reply"]


def _edit_still_long(connection, ids):
    connection.execute(
        text("UPDATE suggestions SET justification = justification || ' (edited)' WHERE id = :id"),
        {"id": ids["long_one_over"]},
    )
    return ids["long_one_over"]


def _replace_with_short(connection, ids):
    connection.execute(
        text("UPDATE suggestions SET justification = 'A proper one-book reason.' WHERE id = :id"),
        {"id": ids["long_other_reader"]},
    )
    return ids["long_other_reader"]


def _null_one(connection, ids):
    connection.execute(
        text("UPDATE suggestions SET justification = NULL WHERE id = :id"), {"id": ids["long_other_reader"]}
    )
    return ids["long_other_reader"]


def _lengthen_unreported(connection, ids):
    connection.execute(
        text("UPDATE suggestions SET justification = repeat('n', :n) WHERE id = :id"),
        {"id": ids["short"], "n": MAX_JUSTIFICATION_CHARS + 1},
    )
    return ids["short"]


def _reactivate_unreported(connection, ids):
    connection.execute(
        text("UPDATE suggestions SET status = 'Suggested' WHERE id = :id"), {"id": ids["long_but_dismissed"]}
    )
    return ids["long_but_dismissed"]


@pytest.mark.parametrize(
    "mutate, reason",
    [
        (_delete, "in the report but no longer in the database"),
        (_mark_read, "in the report but no longer 'Suggested'"),
        (_edit_still_long, "in the report but the stored justification differs (sha256 mismatch)"),
        (_replace_with_short, "in the report but the stored justification differs (sha256 mismatch)"),
        (_null_one, "in the report but the justification is already NULL"),
        (_lengthen_unreported, "matches the selection now but is not in the report"),
        (_reactivate_unreported, "matches the selection now but is not in the report"),
    ],
    ids=[
        "row_deleted",
        "status_changed",
        "text_edited",
        "text_replaced_with_short",
        "one_row_already_nulled",
        "new_over_limit_row",
        "over_limit_row_reactivated",
    ],
)
def test_apply_refuses_on_drift_and_changes_nothing(db_url, engine, tmp_path, capsys, mutate, reason):
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    with engine.begin() as connection:
        drifted_id = mutate(connection, ids)
    drifted_state = _table(engine)
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert _table(engine) == drifted_state
    printed = capsys.readouterr().out
    assert "REFUSED" in printed
    assert f"1 row(s) {reason}" in printed
    assert f"  {drifted_id}" in printed
    assert "APPLIED" not in printed


def _drop_a_row(payload: dict) -> None:
    payload["rows"].pop()
    payload["summary"]["rows_selected"] -= 1


def _swap_in_another_rows_id(payload: dict) -> None:
    payload["rows"][0]["suggestion_id"] = str(uuid4())


def _retarget_at_a_short_row(payload: dict, short_id: str) -> None:
    payload["rows"][0]["suggestion_id"] = short_id


@pytest.mark.parametrize(
    "edit, reason",
    [
        (_drop_a_row, "matches the selection now but is not in the report"),
        (_swap_in_another_rows_id, "in the report but no longer in the database"),
    ],
    ids=["row_removed_from_report", "id_replaced_in_report"],
)
def test_apply_refuses_a_report_that_was_edited_after_review(db_url, engine, tmp_path, capsys, edit, reason):
    _seed(db_url)
    before = _table(engine)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    edit(payload)
    report_path.write_text(json.dumps(payload), encoding="utf-8")
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert _table(engine) == before
    printed = capsys.readouterr().out
    assert "REFUSED" in printed
    assert reason in printed


def _relabel_database(report_path: Path, label: str) -> None:
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    payload["database"] = label
    report_path.write_text(json.dumps(payload), encoding="utf-8")


def test_apply_names_the_database_and_notes_a_report_from_another_address(db_url, engine, tmp_path, capsys):
    """The address is shown, not gated on: the same database is reachable under several
    (proxy port, host alias). Ids and hashes are the gate."""
    ids = _seed(db_url)
    before = _table(engine)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    recorded = json.loads(report_path.read_text(encoding="utf-8"))["database"]
    assert recorded == f"{engine.url.host}:{engine.url.port}/{engine.url.database}"
    assert engine.url.password not in report_path.read_text(encoding="utf-8")
    _relabel_database(report_path, "elsewhere:6543/some_other_name")
    capsys.readouterr()

    assert _apply(report_path) == 0

    printed = capsys.readouterr().out
    assert f"Database: {recorded}" in printed
    assert f"NOTE: the report was generated against elsewhere:6543/some_other_name, not {recorded}" in printed
    assert engine.url.password not in printed
    assert _table(engine) == _expected_after_apply(before, _long_ids(ids))


def test_apply_prints_no_address_note_when_the_report_matches(db_url, tmp_path, capsys):
    _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    capsys.readouterr()

    assert _apply(report_path) == 0

    assert "NOTE" not in capsys.readouterr().out


def test_a_report_cannot_be_pointed_at_a_row_the_dry_run_did_not_select(db_url, engine, tmp_path, capsys):
    """The hash ties each report row to the text the reviewer read: retargeting an entry at
    a short justification must not get that row blanked."""
    ids = _seed(db_url)
    before = _table(engine)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    _retarget_at_a_short_row(payload, ids["short"])
    report_path.write_text(json.dumps(payload), encoding="utf-8")
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert _table(engine) == before
    assert "the stored justification differs" in capsys.readouterr().out


# --- both sides of the to_read migration (CLAUDE.md rule 11) --------------------------------


@contextmanager
def _seeded_on_schema(db_url, engine, side: str):
    """Seed, then put `suggestions` on one side of migration e5f6a7b8c9d0.

    `after_migration`: the five columns exist (the test schema) and are filled on every row,
    so a write to one of them shows. `before_migration`: they are dropped, mirroring a
    database that has not run the migration; a statement naming one, or an entity load of
    the model, fails there with UndefinedColumn. The seed runs first because it inserts
    through the ORM model, which names those columns.
    """
    ids = _seed(db_url)
    with engine.begin() as connection:
        if side == "before_migration":
            for name in MIGRATION_COLUMNS:
                connection.execute(text(f"ALTER TABLE suggestions DROP COLUMN {name}"))
        else:
            connection.execute(
                text(
                    "UPDATE suggestions SET turn_id = gen_random_uuid(), "
                    'because_tropes = \'["found family", "slow burn"]\'::jsonb, '
                    "because_title = 'Invented Earlier Read', verdict_at = now(), turn_position = 2"
                )
            )
    try:
        yield ids
    finally:
        with engine.begin() as connection:
            for name, sql_type in MIGRATION_COLUMNS.items():
                connection.execute(text(f"ALTER TABLE suggestions ADD COLUMN IF NOT EXISTS {name} {sql_type}"))


def _assert_on_side(before: dict[str, dict], side: str) -> None:
    present = set(MIGRATION_COLUMNS) & set(next(iter(before.values())))
    if side == "before_migration":
        assert present == set()
    else:
        assert present == set(MIGRATION_COLUMNS)
        assert all(row[name] is not None for row in before.values() for name in MIGRATION_COLUMNS)


SCHEMA_SIDES = pytest.mark.parametrize("side", ["before_migration", "after_migration"])


@SCHEMA_SIDES
def test_round_trip_on_either_side_of_the_migration(db_url, engine, tmp_path, side):
    with _seeded_on_schema(db_url, engine, side) as ids:
        before = _table(engine)
        _assert_on_side(before, side)
        report_path = tmp_path / "report.json"

        assert _dry_run(report_path) == 0
        assert _table(engine) == before
        payload = json.loads(report_path.read_text(encoding="utf-8"))
        assert {row["suggestion_id"] for row in payload["rows"]} == _long_ids(ids)
        assert not set(MIGRATION_COLUMNS) & set(payload["rows"][0])

        assert _apply(report_path) == 0
        assert _table(engine) == _expected_after_apply(before, _long_ids(ids))

        assert _apply(report_path) == 1
        assert _table(engine) == _expected_after_apply(before, _long_ids(ids))


def test_schema_is_back_to_the_models_after_the_fixture(db_url, engine):
    """Guards the helper above: a column left dropped would break every later ORM insert."""
    with engine.connect() as connection:
        columns = set(
            connection.execute(
                text("SELECT column_name FROM information_schema.columns WHERE table_name = 'suggestions'")
            ).scalars()
        )
    assert columns == {column.name for column in Suggestions.__table__.columns}
    assert UUID(_seed(db_url)["long_reply"])


# --- ids mode: a reviewed list instead of the length rule -----------------------------------
#
# The prod dry run in length mode selected nothing: the pre-fix damage there is short
# group-style reasons, which no length rule separates from good ones. The owner picks the ids.

LISTED_KEYS = ("short", "short_other_reader", "long_reply")


def _write_ids(path: Path, ids: dict[str, str], keys=LISTED_KEYS, extra: tuple[str, ...] = ()) -> Path:
    lines = ["# reviewed 2026-12-10", ""]
    lines += [f"{ids[key]}  # {key}" for key in keys]
    lines += list(extra)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _listed(ids: dict[str, str], keys=LISTED_KEYS) -> set[str]:
    return {ids[key] for key in keys}


def _dry_run_ids(ids_file: Path, report: Path) -> int:
    return jc.main(["--dry-run", "--ids-file", str(ids_file), "--report", str(report)])


def test_ids_dry_run_reports_exactly_the_listed_rows(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    before = _table(engine)
    report_path = tmp_path / "report.json"

    assert _dry_run_ids(_write_ids(tmp_path / "ids.txt", ids), report_path) == 0

    assert _table(engine) == before
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["selection_mode"] == "ids"
    rows = {row["suggestion_id"]: row for row in payload["rows"]}
    assert set(rows) == _listed(ids)
    for suggestion_id, row in rows.items():
        stored = before[suggestion_id]
        assert row["justification"] == stored["justification"]
        assert row["justification_sha256"] == jc.justification_sha256(stored["justification"])
        assert row["justification_length"] == len(stored["justification"].strip(" "))
        assert row["user_id"] == str(stored["user_id"])
        assert row["work_id"] == str(stored["work_id"])
        assert datetime.fromisoformat(row["suggested_at"]) == stored["suggested_at"]
    assert rows[ids["short"]]["work_title"] == "Invented Title: short"
    assert payload["summary"]["rows_selected"] == 3
    assert payload["summary"]["rows_per_user"] == {ids["reader"]: 2, ids["other"]: 1}
    # 8 active rows hold a justification (3 long, 2 at the limit, 2 short, 1 empty); 3 are listed.
    assert payload["summary"]["untouched_active_rows"] == 5

    printed = capsys.readouterr().out
    assert "Selection: the ids listed in the ids file" in printed
    assert "Rows selected: 3" in printed
    assert f"  {ids['reader']}: 2" in printed
    assert "not listed (untouched): 5" in printed
    assert "@" not in printed
    assert "example.test" not in report_path.read_text(encoding="utf-8")


def test_ids_apply_nulls_exactly_the_listed_rows_and_nothing_else(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    before = _table(engine)
    report_path = tmp_path / "report.json"
    assert _dry_run_ids(_write_ids(tmp_path / "ids.txt", ids), report_path) == 0
    report_bytes = report_path.read_bytes()
    capsys.readouterr()

    assert _apply(report_path) == 0

    after = _table(engine)
    assert after == _expected_after_apply(before, _listed(ids))
    # The over-limit rows that were not listed keep their text: the length rule plays no part.
    assert after[ids["long_one_over"]]["justification"] == before[ids["long_one_over"]]["justification"]
    assert after[ids["long_other_reader"]]["justification"] is not None
    assert report_path.read_bytes() == report_bytes
    printed = capsys.readouterr().out
    assert "APPLIED: set justification = NULL on 3 suggestion row(s)" in printed
    assert "does not apply" in printed
    for suggestion_id in _listed(ids):
        assert suggestion_id in printed


def test_ids_second_apply_refuses_and_changes_nothing(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run_ids(_write_ids(tmp_path / "ids.txt", ids), report_path) == 0
    assert _apply(report_path) == 0
    after_first = _table(engine)
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert _table(engine) == after_first
    printed = capsys.readouterr().out
    assert "REFUSED" in printed
    assert "3 row(s) in the report but the justification is already NULL" in printed
    assert "APPLIED" not in printed


def test_ids_dry_run_with_the_same_list_after_apply_refuses(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    ids_file = _write_ids(tmp_path / "ids.txt", ids)
    assert _dry_run_ids(ids_file, tmp_path / "first.json") == 0
    assert _apply(tmp_path / "first.json") == 0
    after_first = _table(engine)
    capsys.readouterr()

    assert _dry_run_ids(ids_file, tmp_path / "second.json") == 1

    assert "3 id(s) in the ids file whose justification is already NULL" in capsys.readouterr().out
    assert not (tmp_path / "second.json").exists()
    assert _table(engine) == after_first


@pytest.mark.parametrize(
    "bad_key, reason",
    [
        ("unknown", "in the ids file that do not exist in the database"),
        ("long_but_read", "in the ids file that are not 'Suggested'"),
        ("long_but_dismissed", "in the ids file that are not 'Suggested'"),
        ("no_justification", "in the ids file whose justification is already NULL"),
    ],
    ids=["unknown_id", "read", "dismissed", "null_justification"],
)
def test_ids_dry_run_refuses_an_unusable_id_and_writes_no_report(db_url, engine, tmp_path, capsys, bad_key, reason):
    ids = _seed(db_url)
    ids["unknown"] = str(uuid4())
    before = _table(engine)
    report_path = tmp_path / "report.json"
    ids_file = _write_ids(tmp_path / "ids.txt", ids, keys=(*LISTED_KEYS, bad_key))

    assert _dry_run_ids(ids_file, report_path) == 1

    assert not report_path.exists()
    assert _table(engine) == before
    printed = capsys.readouterr().out
    assert "REFUSED" in printed
    assert f"1 id(s) {reason}" in printed
    assert f"  {ids[bad_key]}" in printed
    for key in LISTED_KEYS:
        assert ids[key] not in printed


def test_ids_dry_run_names_every_unusable_id(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    ids["unknown"] = str(uuid4())
    bad = ("unknown", "long_but_read", "long_but_dismissed", "no_justification")
    report_path = tmp_path / "report.json"

    assert _dry_run_ids(_write_ids(tmp_path / "ids.txt", ids, keys=(*LISTED_KEYS, *bad)), report_path) == 1

    printed = capsys.readouterr().out
    assert "2 id(s) in the ids file that are not 'Suggested'" in printed
    for key in bad:
        assert ids[key] in printed
    assert not report_path.exists()


def test_ids_dry_run_refuses_to_overwrite_a_report(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    ids_file = _write_ids(tmp_path / "ids.txt", ids)
    report_path = tmp_path / "report.json"
    assert _dry_run_ids(ids_file, report_path) == 0
    first = report_path.read_bytes()
    before = _table(engine)
    capsys.readouterr()

    assert _dry_run_ids(ids_file, report_path) == 1

    assert "already exists" in capsys.readouterr().out
    assert report_path.read_bytes() == first
    assert _table(engine) == before


def test_ids_dry_run_transaction_cannot_write(db_url, engine):
    ids = _seed(db_url)
    listed = [UUID(ids[key]) for key in LISTED_KEYS]
    with engine.connect() as connection:
        report = jc.build_report(
            connection, generated_at="2026-12-10T00:00:00+00:00", database="test", listed_ids=listed
        )
        assert report.selection_mode == jc.MODE_IDS
        assert len(report.rows) == 3
        with pytest.raises(InternalError, match="read-only transaction"):
            connection.execute(text("UPDATE suggestions SET justification = NULL WHERE id = :id"), {"id": ids["short"]})


def _ids_delete(connection, ids):
    connection.execute(text("DELETE FROM suggestions WHERE id = :id"), {"id": ids["short"]})
    return ids["short"]


def _ids_dismiss(connection, ids):
    connection.execute(text("UPDATE suggestions SET status = 'Dismissed' WHERE id = :id"), {"id": ids["short"]})
    return ids["short"]


def _ids_edit(connection, ids):
    connection.execute(
        text("UPDATE suggestions SET justification = 'A different short reason.' WHERE id = :id"),
        {"id": ids["short_other_reader"]},
    )
    return ids["short_other_reader"]


def _ids_null(connection, ids):
    connection.execute(text("UPDATE suggestions SET justification = NULL WHERE id = :id"), {"id": ids["long_reply"]})
    return ids["long_reply"]


@pytest.mark.parametrize(
    "mutate, reason",
    [
        (_ids_delete, "in the report but no longer in the database"),
        (_ids_dismiss, "in the report but no longer 'Suggested'"),
        (_ids_edit, "in the report but the stored justification differs (sha256 mismatch)"),
        (_ids_null, "in the report but the justification is already NULL"),
    ],
    ids=["row_deleted", "status_changed", "text_edited", "one_row_already_nulled"],
)
def test_ids_apply_refuses_on_drift_and_changes_nothing(db_url, engine, tmp_path, capsys, mutate, reason):
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run_ids(_write_ids(tmp_path / "ids.txt", ids), report_path) == 0
    with engine.begin() as connection:
        drifted_id = mutate(connection, ids)
    drifted_state = _table(engine)
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert _table(engine) == drifted_state
    printed = capsys.readouterr().out
    assert "REFUSED" in printed
    assert f"1 row(s) {reason}" in printed
    assert f"  {drifted_id}" in printed
    assert "APPLIED" not in printed


def test_ids_apply_ignores_changes_to_rows_that_are_not_listed(db_url, engine, tmp_path, capsys):
    """Length mode refuses when an unreported row matches its rule. Ids mode has no rule to
    match: a change to an unlisted row is neither drift nor a reason to write that row."""
    ids = _seed(db_url)
    report_path = tmp_path / "report.json"
    assert _dry_run_ids(_write_ids(tmp_path / "ids.txt", ids), report_path) == 0
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE suggestions SET justification = repeat('n', :n) WHERE id = :id"),
            {"id": ids["exactly_at_limit"], "n": MAX_JUSTIFICATION_CHARS * 2},
        )
        connection.execute(
            text("UPDATE suggestions SET status = 'Suggested' WHERE id = :id"), {"id": ids["long_but_dismissed"]}
        )
    changed = _table(engine)

    assert _apply(report_path) == 0

    assert _table(engine) == _expected_after_apply(changed, _listed(ids))


def test_ids_report_cannot_be_pointed_at_a_row_that_was_not_reviewed(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    before = _table(engine)
    report_path = tmp_path / "report.json"
    assert _dry_run_ids(_write_ids(tmp_path / "ids.txt", ids), report_path) == 0
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    payload["rows"][0]["suggestion_id"] = ids["exactly_at_limit"]
    report_path.write_text(json.dumps(payload), encoding="utf-8")
    capsys.readouterr()

    assert _apply(report_path) == 1

    assert _table(engine) == before
    assert "the stored justification differs" in capsys.readouterr().out


@SCHEMA_SIDES
def test_ids_round_trip_on_either_side_of_the_migration(db_url, engine, tmp_path, side):
    with _seeded_on_schema(db_url, engine, side) as ids:
        before = _table(engine)
        _assert_on_side(before, side)
        report_path = tmp_path / "report.json"

        assert _dry_run_ids(_write_ids(tmp_path / "ids.txt", ids), report_path) == 0
        assert _table(engine) == before
        payload = json.loads(report_path.read_text(encoding="utf-8"))
        assert {row["suggestion_id"] for row in payload["rows"]} == _listed(ids)
        assert not set(MIGRATION_COLUMNS) & set(payload["rows"][0])

        assert _apply(report_path) == 0
        assert _table(engine) == _expected_after_apply(before, _listed(ids))

        assert _apply(report_path) == 1
        assert _table(engine) == _expected_after_apply(before, _listed(ids))


@SCHEMA_SIDES
def test_ids_dry_run_refusal_names_ids_on_either_side_of_the_migration(db_url, engine, tmp_path, capsys, side):
    with _seeded_on_schema(db_url, engine, side) as ids:
        before = _table(engine)
        report_path = tmp_path / "report.json"
        ids_file = _write_ids(tmp_path / "ids.txt", ids, keys=(*LISTED_KEYS, "long_but_read"))

        assert _dry_run_ids(ids_file, report_path) == 1

        assert f"  {ids['long_but_read']}" in capsys.readouterr().out
        assert not report_path.exists()
        assert _table(engine) == before


def test_schema_is_back_to_the_models_after_the_ids_mode_fixture(engine):
    with engine.connect() as connection:
        columns = set(
            connection.execute(
                text("SELECT column_name FROM information_schema.columns WHERE table_name = 'suggestions'")
            ).scalars()
        )
    assert columns == {column.name for column in Suggestions.__table__.columns}


# --- length mode is unchanged by the format bump --------------------------------------------


def test_length_mode_report_says_its_mode_and_a_version_1_report_still_applies(db_url, engine, tmp_path, capsys):
    ids = _seed(db_url)
    before = _table(engine)
    report_path = tmp_path / "report.json"
    assert _dry_run(report_path) == 0
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["selection_mode"] == "length"
    payload["format_version"] = 1
    del payload["selection_mode"]
    report_path.write_text(json.dumps(payload), encoding="utf-8")
    capsys.readouterr()

    assert _apply(report_path) == 0

    assert _table(engine) == _expected_after_apply(before, _long_ids(ids))
    assert "does not apply" not in capsys.readouterr().out
