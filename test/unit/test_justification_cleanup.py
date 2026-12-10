"""GH #128 cleanup tool: the SQL it sends (compiled for Postgres and inspected — never run on
sqlite), the report round trip, and the drift classification that gates --apply. The real
dry-run -> apply round trip is in test/integration/test_justification_cleanup.py."""

from __future__ import annotations

import hashlib
import json
import re
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.etl import justification_cleanup as jc
from agentic_librarian.mcp.server import MAX_JUSTIFICATION_CHARS

SELECTION_PREDICATE = (
    "suggestions.status = 'Suggested' AND suggestions.justification IS NOT NULL "
    f"AND char_length(btrim(suggestions.justification)) > {MAX_JUSTIFICATION_CHARS}"
)


def _sql(statement) -> str:
    compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    return re.sub(r"\s+", " ", str(compiled)).strip()


def _row(justification: str = "x" * 600, **overrides) -> jc.ReportRow:
    fields = {
        "suggestion_id": str(uuid4()),
        "user_id": str(uuid4()),
        "work_id": str(uuid4()),
        "work_title": "The Invented Lighthouse",
        "suggested_at": "2026-11-02T08:15:00+00:00",
        "justification_length": len(justification.strip(" ")),
        "justification_sha256": jc.justification_sha256(justification),
        "justification": justification,
    }
    return jc.ReportRow(**{**fields, **overrides})


def _report(*rows: jc.ReportRow, **overrides) -> jc.Report:
    fields = {
        "generated_at": "2026-12-10T12:00:00+00:00",
        "database": "localhost:5432/example",
        "max_justification_chars": MAX_JUSTIFICATION_CHARS,
        "untouched_active_rows": 4,
        "rows": tuple(rows),
    }
    return jc.Report(**{**fields, **overrides})


# --- SQL ------------------------------------------------------------------------------------


def test_the_limit_is_the_one_log_suggestion_enforces():
    assert jc.MAX_JUSTIFICATION_CHARS is MAX_JUSTIFICATION_CHARS


def test_selection_names_its_columns_and_selects_only_over_limit_active_rows():
    assert _sql(jc.selection_statement()) == (
        "SELECT suggestions.id, suggestions.user_id, suggestions.work_id, works.title AS work_title, "
        "suggestions.suggested_at, char_length(btrim(suggestions.justification)) AS justification_length, "
        "suggestions.justification "
        "FROM suggestions LEFT OUTER JOIN works ON works.id = suggestions.work_id "
        f"WHERE {SELECTION_PREDICATE} "
        "ORDER BY suggestions.user_id, suggestions.suggested_at, suggestions.id"
    )


def test_selected_ids_statement_uses_the_same_predicate():
    assert _sql(jc.selected_ids_statement()) == f"SELECT suggestions.id FROM suggestions WHERE {SELECTION_PREDICATE}"


def test_untouched_count_is_the_exact_complement_among_active_non_null_rows():
    assert _sql(jc.untouched_count_statement()) == (
        "SELECT count(*) AS count_1 FROM suggestions "
        "WHERE suggestions.status = 'Suggested' AND suggestions.justification IS NOT NULL "
        f"AND char_length(btrim(suggestions.justification)) <= {MAX_JUSTIFICATION_CHARS}"
    )


def test_current_state_locks_exactly_the_report_rows_and_names_its_columns():
    first, second = uuid4(), uuid4()
    assert _sql(jc.current_state_statement([first, second])) == (
        "SELECT suggestions.id, suggestions.status, suggestions.justification FROM suggestions "
        f"WHERE suggestions.id IN ('{first}', '{second}') FOR UPDATE"
    )


def test_update_sets_only_justification_and_repeats_the_selection_predicate():
    only = uuid4()
    assert _sql(jc.null_justification_statement([only])) == (
        f"UPDATE suggestions SET justification=NULL WHERE suggestions.id IN ('{only}') AND {SELECTION_PREDICATE}"
    )


@pytest.mark.parametrize(
    "statement",
    [
        jc.selection_statement(),
        jc.selected_ids_statement(),
        jc.untouched_count_statement(),
        jc.current_state_statement([uuid4()]),
        jc.null_justification_statement([uuid4()]),
    ],
    ids=["selection", "selected_ids", "untouched_count", "current_state", "update"],
)
def test_no_statement_expands_to_every_column(statement):
    """A branch in flight adds columns to `suggestions`; a statement naming one of them, or
    `*`, would fail against the schema this tool has to run on first."""
    sql = _sql(statement)
    assert "*" not in sql.replace("count(*)", "")
    named = set(re.findall(r"suggestions\.(\w+)", sql))
    assert named <= {"id", "user_id", "work_id", "suggested_at", "status", "justification"}


# --- hashing --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "stored",
    ["plain", "  padded with spaces  ", "line one\nline two\n", "naïve café — ✦", ""],
    ids=["plain", "padded", "newlines", "non_ascii", "empty"],
)
def test_hash_covers_the_exact_stored_text(stored):
    assert jc.justification_sha256(stored) == hashlib.sha256(stored.encode("utf-8")).hexdigest()
    assert jc.justification_sha256(stored) != jc.justification_sha256(stored + " ")


# --- report round trip ----------------------------------------------------------------------


def test_report_round_trips_through_json():
    report = _report(_row("  a multi-book reply\nwith a second line ✦ " + "y" * 600), _row())
    assert jc.parse_report(jc.serialize_report(report)) == report


def test_serialized_report_carries_every_field_an_operator_reviews():
    row = _row()
    payload = json.loads(jc.serialize_report(_report(row)))
    assert payload["tool"] == jc.TOOL_NAME
    assert payload["generated_at"] == "2026-12-10T12:00:00+00:00"
    assert payload["max_justification_chars"] == MAX_JUSTIFICATION_CHARS
    assert payload["summary"] == {
        "rows_selected": 1,
        "rows_per_user": {row.user_id: 1},
        "length_min": 600,
        "length_median": 600,
        "length_max": 600,
        "untouched_active_rows": 4,
    }
    assert payload["rows"] == [
        {
            "suggestion_id": row.suggestion_id,
            "user_id": row.user_id,
            "work_id": row.work_id,
            "work_title": "The Invented Lighthouse",
            "suggested_at": "2026-11-02T08:15:00+00:00",
            "justification_length": 600,
            "justification_sha256": row.justification_sha256,
            "justification": row.justification,
        }
    ]


def test_empty_report_round_trips():
    report = _report()
    assert jc.parse_report(jc.serialize_report(report)) == report
    assert json.loads(jc.serialize_report(report))["summary"]["length_median"] is None


def _edited(report: jc.Report, edit) -> str:
    payload = json.loads(jc.serialize_report(report))
    edit(payload)
    return json.dumps(payload)


def _set(path: list, value):
    def edit(payload):
        target = payload
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return edit


def _duplicate_first_row(payload):
    payload["rows"].append(dict(payload["rows"][0]))
    payload["summary"]["rows_selected"] = 2


@pytest.mark.parametrize(
    "edit, message",
    [
        (_set(["tool"], "some-other-tool"), "not a justification-cleanup"),
        (_set(["format_version"], 99), "format version"),
        (_set(["max_justification_chars"], MAX_JUSTIFICATION_CHARS + 100), "limit"),
        (_set(["summary", "rows_selected"], 7), "rows_selected"),
        (_set(["rows", 0, "justification"], "edited after the dry run" + "z" * 600), "sha256"),
        (_set(["rows", 0, "justification_sha256"], "0" * 64), "sha256"),
        (_set(["rows", 0, "suggestion_id"], "not-a-uuid"), "suggestion_id"),
        (_duplicate_first_row, "more than once"),
        (lambda payload: payload["rows"][0].pop("justification"), "justification"),
        (lambda payload: payload.pop("rows"), "rows"),
    ],
    ids=[
        "other_tool",
        "unknown_version",
        "different_limit",
        "row_count_disagrees",
        "text_edited",
        "hash_edited",
        "bad_id",
        "duplicate_id",
        "row_field_missing",
        "rows_missing",
    ],
)
def test_a_report_that_is_not_what_the_dry_run_wrote_is_rejected(edit, message):
    with pytest.raises(jc.ReportError, match=message):
        jc.parse_report(_edited(_report(_row()), edit))


@pytest.mark.parametrize("text", ["", "not json", "[]", '"a string"'], ids=["empty", "garbage", "list", "string"])
def test_non_report_files_are_rejected(text):
    with pytest.raises(jc.ReportError):
        jc.parse_report(text)


# --- summary --------------------------------------------------------------------------------


def test_summary_counts_per_user_and_reports_lengths():
    reader, other = str(uuid4()), str(uuid4())
    report = _report(
        _row("a" * 501, user_id=reader),
        _row("b" * 900, user_id=reader),
        _row("c" * 2000, user_id=other),
        untouched_active_rows=11,
    )
    summary = jc.format_summary(report)
    assert "Rows selected: 3" in summary
    assert f"  {reader}: 2" in summary
    assert f"  {other}: 1" in summary
    assert "min 501 / median 900 / max 2000" in summary
    assert f"{MAX_JUSTIFICATION_CHARS} or fewer characters (untouched): 11" in summary
    assert "localhost:5432/example" in summary


def test_summary_never_prints_justification_text_or_titles():
    row = _row("Secret pitch for three books " + "q" * 600, work_title="The Invented Lighthouse")
    summary = jc.format_summary(_report(row))
    assert "Secret pitch" not in summary
    assert "Invented Lighthouse" not in summary
    assert "@" not in summary


def test_summary_of_an_empty_selection():
    summary = jc.format_summary(_report(untouched_active_rows=3))
    assert "Rows selected: 0" in summary
    assert "min" not in summary


# --- drift classification -------------------------------------------------------------------


def _current(*rows: jc.ReportRow) -> dict[UUID, jc.CurrentRow]:
    return {UUID(r.suggestion_id): jc.CurrentRow(status="Suggested", justification=r.justification) for r in rows}


def _ids(*rows: jc.ReportRow) -> set[UUID]:
    return {UUID(r.suggestion_id) for r in rows}


def test_no_drift_when_reality_matches_the_report():
    rows = (_row(), _row("  padded " + "p" * 600))
    drift = jc.classify_drift(rows, _current(*rows), _ids(*rows))
    assert drift == jc.Drift()
    assert not drift


@pytest.mark.parametrize(
    "current, expected_field",
    [
        (None, "missing"),
        (jc.CurrentRow(status="Read", justification="x" * 600), "not_active"),
        (jc.CurrentRow(status="Dismissed", justification=None), "not_active"),
        (jc.CurrentRow(status="Suggested", justification=None), "already_null"),
        (jc.CurrentRow(status="Suggested", justification="x" * 601), "justification_changed"),
        (jc.CurrentRow(status="Suggested", justification="a short one-book reason"), "justification_changed"),
        (jc.CurrentRow(status="Suggested", justification="x" * 600 + " "), "justification_changed"),
    ],
    ids=["deleted", "status_changed", "status_changed_and_nulled", "nulled", "edited", "shortened", "whitespace_only"],
)
def test_each_way_a_report_row_can_drift(current, expected_field):
    drifted, steady = _row("x" * 600), _row("y" * 700)
    state = _current(steady)
    selected = _ids(steady)
    if current is not None:
        state[UUID(drifted.suggestion_id)] = current
    drift = jc.classify_drift((drifted, steady), state, selected)
    assert drift
    expected = {
        name: (drifted.suggestion_id,) if name == expected_field else ()
        for name in ("missing", "not_active", "already_null", "justification_changed", "unreported")
    }
    assert {name: getattr(drift, name) for name in expected} == expected


def test_a_row_that_now_matches_the_selection_but_was_never_reviewed_is_drift():
    reviewed = _row()
    newcomer = uuid4()
    drift = jc.classify_drift((reviewed,), _current(reviewed), _ids(reviewed) | {newcomer})
    assert drift == jc.Drift(unreported=(str(newcomer),))


def test_every_drifted_row_is_reported_not_just_the_first():
    gone, nulled, fine = _row(), _row(), _row()
    newcomer = uuid4()
    state = _current(fine)
    state[UUID(nulled.suggestion_id)] = jc.CurrentRow(status="Suggested", justification=None)
    drift = jc.classify_drift((gone, nulled, fine), state, _ids(fine) | {newcomer})
    assert drift == jc.Drift(
        missing=(gone.suggestion_id,), already_null=(nulled.suggestion_id,), unreported=(str(newcomer),)
    )
    described = jc.describe_drift(drift)
    for suggestion_id in (gone.suggestion_id, nulled.suggestion_id, str(newcomer)):
        assert suggestion_id in described
    assert fine.suggestion_id not in described


# --- CLI guards that need no database -------------------------------------------------------


def test_dry_run_and_apply_are_mutually_exclusive(tmp_path, capsys):
    with pytest.raises(SystemExit) as exit_info:
        jc.main(["--dry-run", "--apply", "--report", str(tmp_path / "r.json")])
    assert exit_info.value.code == 2


def test_report_path_is_required(capsys):
    with pytest.raises(SystemExit) as exit_info:
        jc.main([])
    assert exit_info.value.code == 2


@pytest.mark.parametrize("mode", [[], ["--dry-run"], ["--apply"]], ids=["default", "dry_run", "apply"])
def test_refuses_a_database_that_is_not_postgres(monkeypatch, tmp_path, capsys, mode):
    """The statements are Postgres-only; on anything else the tool stops before running one."""
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    report = tmp_path / "report.json"
    if mode == ["--apply"]:
        report.write_text(jc.serialize_report(_report(_row())), encoding="utf-8")
    before = report.read_bytes() if report.exists() else None

    assert jc.main([*mode, "--report", str(report)]) == 1

    assert "PostgreSQL" in capsys.readouterr().out
    assert (report.read_bytes() if report.exists() else None) == before


def test_dry_run_refuses_an_existing_report_before_touching_the_database(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody:nothing@127.0.0.1:1/nowhere")
    report = tmp_path / "report.json"
    report.write_text("an earlier report", encoding="utf-8")

    assert jc.main(["--report", str(report)]) == 1

    assert "already exists" in capsys.readouterr().out
    assert report.read_text(encoding="utf-8") == "an earlier report"


@pytest.mark.parametrize("content", [None, "not a report"], ids=["missing_file", "unreadable_report"])
def test_apply_refuses_a_missing_or_malformed_report_before_touching_the_database(
    monkeypatch, tmp_path, capsys, content
):
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody:nothing@127.0.0.1:1/nowhere")
    report = tmp_path / "report.json"
    if content is not None:
        report.write_text(content, encoding="utf-8")

    assert jc.main(["--apply", "--report", str(report)]) == 1

    assert "REFUSED" in capsys.readouterr().out
