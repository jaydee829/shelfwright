"""GH #145 repair tool: the SQL it sends (compiled for Postgres and inspected — never run on
sqlite), the report round trip, and the drift classification that gates --apply. The real
dry-run -> apply round trip is in test/integration/test_isbn_repair.py."""

from __future__ import annotations

import json
import re
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.etl import isbn_repair as ir

SHARED = (
    "editions.isbn_13 IS NOT NULL AND editions.isbn_13 IN (SELECT editions.isbn_13 FROM editions "
    "WHERE editions.isbn_13 IS NOT NULL GROUP BY editions.isbn_13 "
    "HAVING count(DISTINCT editions.work_id) > 1)"
)
ISBN_A, ISBN_B = "9780000001451", "9780000001452"


def _sql(statement) -> str:
    compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    return re.sub(r"\s+", " ", str(compiled)).strip()


def _row(isbn: str = ISBN_A, **overrides) -> ir.ReportRow:
    fields = {
        "edition_id": str(uuid4()),
        "work_id": str(uuid4()),
        "work_title": "The Invented Lighthouse",
        "format": "ebook",
        "isbn_13": isbn,
    }
    return ir.ReportRow(**{**fields, **overrides})


def _report(*rows: ir.ReportRow, editions_with_isbn: int = 10) -> ir.Report:
    return ir.Report(
        generated_at="2026-12-11T12:00:00+00:00",
        database="localhost:5432/example",
        editions_with_isbn=editions_with_isbn,
        rows=tuple(rows),
    )


# --- SQL ------------------------------------------------------------------------------------


def test_selection_is_the_shared_isbn_rule_and_names_its_columns():
    assert _sql(ir.selection_statement()) == (
        "SELECT editions.id, editions.work_id, works.title AS work_title, editions.format, editions.isbn_13 "
        "FROM editions LEFT OUTER JOIN works ON works.id = editions.work_id "
        f"WHERE {SHARED} "
        "ORDER BY editions.isbn_13, works.title, editions.work_id, editions.id"
    )


def test_selected_ids_use_the_same_rule():
    assert _sql(ir.selected_ids_statement()) == f"SELECT editions.id FROM editions WHERE {SHARED}"


def test_the_one_write_sets_only_the_isbn_of_the_given_ids_still_shared():
    edition_id = UUID("11111111-1111-4111-8111-111111111111")

    assert _sql(ir.null_isbn_statement([edition_id])) == (
        f"UPDATE editions SET isbn_13=NULL WHERE editions.id IN ('{edition_id}') AND {SHARED}"
    )


def test_current_state_reads_three_named_columns():
    edition_id = UUID("11111111-1111-4111-8111-111111111111")

    assert _sql(ir.current_state_statement([edition_id])) == (
        f"SELECT editions.id, editions.work_id, editions.isbn_13 FROM editions WHERE editions.id IN ('{edition_id}')"
    )


def test_the_selection_written_into_the_report_is_the_compiled_one():
    assert SHARED.replace("editions.", "") == ir.SELECTION_SQL


@pytest.mark.parametrize(
    "statement",
    [
        pytest.param(ir.selection_statement(), id="selection"),
        pytest.param(ir.selected_ids_statement(), id="selected_ids"),
        pytest.param(ir.editions_with_isbn_statement(), id="editions_with_isbn"),
        pytest.param(ir.null_isbn_statement([uuid4()]), id="null_isbn"),
        pytest.param(ir.current_state_statement([uuid4()]), id="current_state"),
    ],
)
def test_no_statement_selects_star_or_an_unlisted_column(statement):
    sql = _sql(statement)
    named = set(re.findall(r"\b(?:editions|works)\.(\w+)", sql))

    assert "*" not in sql.replace("count(*)", "")
    assert named <= {"id", "work_id", "isbn_13", "format", "title"}


# --- report ---------------------------------------------------------------------------------


def test_report_round_trips_and_groups_editions_under_their_isbn():
    work_one, work_two = str(uuid4()), str(uuid4())
    rows = (
        _row(ISBN_A, work_id=work_one, work_title="Beware of Chicken"),
        _row(ISBN_A, work_id=work_one, work_title="Beware of Chicken", format="audiobook"),
        _row(ISBN_A, work_id=work_two, work_title="Beware of Chicken 2"),
        _row(ISBN_B, work_title="Crazy House"),
        _row(ISBN_B, work_title="The Fall of Crazy House", format=None),
        _row(ISBN_B, work_title=None),
    )
    report = _report(*rows, editions_with_isbn=40)

    text = ir.serialize_report(report)
    payload = json.loads(text)

    assert ir.parse_report(text) == report
    assert payload["tool"] == "isbn-repair-145"
    assert payload["selection"] == ir.SELECTION_SQL
    assert [(g["isbn_13"], g["works"], len(g["editions"])) for g in payload["groups"]] == [
        (ISBN_A, 2, 3),
        (ISBN_B, 3, 3),
    ]
    assert payload["summary"] == {
        "editions_selected": 6,
        "shared_isbns": 2,
        "works_involved": 5,
        "isbns_by_number_of_works": {"2": 1, "3": 1},
        "editions_with_isbn": 40,
        "editions_with_isbn_untouched": 34,
    }


def test_empty_report_round_trips():
    report = _report(editions_with_isbn=3)

    assert ir.parse_report(ir.serialize_report(report)) == report


def _payload() -> dict:
    return json.loads(ir.serialize_report(_report(_row(ISBN_A), _row(ISBN_A), _row(ISBN_B), _row(ISBN_B))))


def _set(payload: dict, path: tuple, value) -> dict:
    target = payload
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return payload


def _drop(payload: dict, path: tuple) -> dict:
    target = payload
    for key in path[:-1]:
        target = target[key]
    del target[path[-1]]
    return payload


def _same_work(payload: dict) -> dict:
    editions = payload["groups"][0]["editions"]
    editions[1]["work_id"] = editions[0]["work_id"]
    return payload


def _merge_groups(payload: dict) -> dict:
    payload["groups"][1]["isbn_13"] = payload["groups"][0]["isbn_13"]
    return payload


def _repeat_edition(payload: dict) -> dict:
    payload["groups"][1]["editions"][0]["edition_id"] = payload["groups"][0]["editions"][0]["edition_id"]
    return payload


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        pytest.param(lambda p: _set(p, ("tool",), "justification-cleanup-128"), "not an ISBN-repair report", id="tool"),
        pytest.param(lambda p: _set(p, ("format_version",), 2), "unsupported report format version", id="version"),
        pytest.param(lambda p: _set(p, ("format_version",), True), "unsupported report format version", id="bool"),
        pytest.param(lambda p: _drop(p, ("groups",)), "no valid 'groups'", id="no_groups"),
        pytest.param(lambda p: _drop(p, ("summary", "editions_with_isbn")), "editions_with_isbn", id="no_count"),
        pytest.param(lambda p: _set(p, ("summary", "editions_selected"), 3), "editions_selected", id="count_differs"),
        pytest.param(lambda p: _drop(p, ("groups", 0, "editions", 1)), "only one work", id="row_removed_from_pair"),
        pytest.param(lambda p: _set(p, ("groups", 0, "editions"), []), "lists no editions", id="group_emptied"),
        pytest.param(lambda p: _set(p, ("groups", 0, "isbn_13"), None), "no valid 'isbn_13'", id="no_isbn"),
        pytest.param(lambda p: _set(p, ("groups", 0, "works"), 5), "says works=5", id="works_count_differs"),
        pytest.param(
            lambda p: _set(p, ("groups", 0, "editions", 0, "edition_id"), "not-a-uuid"), "not a UUID", id="bad_id"
        ),
        pytest.param(
            lambda p: _set(p, ("groups", 0, "editions", 0, "edition_id"), str(uuid4()).upper()),
            "not a canonical UUID",
            id="non_canonical_id",
        ),
        pytest.param(lambda p: _drop(p, ("groups", 0, "editions", 0, "work_title")), "work_title", id="no_title"),
        pytest.param(_same_work, "only one work", id="group_of_one_work"),
        pytest.param(_merge_groups, "more than one group", id="isbn_in_two_groups"),
        pytest.param(_repeat_edition, "listed more than once", id="edition_twice"),
    ],
)
def test_parse_refuses_a_report_that_is_not_one_or_disagrees_with_itself(damage, message):
    with pytest.raises(ir.ReportError, match=re.escape(message)):
        ir.parse_report(json.dumps(damage(_payload())))


def test_parse_refuses_text_that_is_not_json():
    with pytest.raises(ir.ReportError, match="not valid JSON"):
        ir.parse_report("isbn_13,edition_id\n")


# --- drift ----------------------------------------------------------------------------------


def _current(row: ir.ReportRow, **overrides) -> dict:
    state = {"work_id": UUID(row.work_id), "isbn_13": row.isbn_13}
    return {UUID(row.edition_id): ir.CurrentRow(**{**state, **overrides})}


ROW = _row(ISBN_A)
ROW_ID = UUID(ROW.edition_id)
STRANGER = uuid4()


@pytest.mark.parametrize(
    ("current", "selected_now", "expected"),
    [
        pytest.param(_current(ROW), {ROW_ID}, ir.Drift(), id="unchanged"),
        pytest.param({}, set(), ir.Drift(missing=(ROW.edition_id,)), id="deleted"),
        pytest.param(_current(ROW, isbn_13=None), set(), ir.Drift(already_null=(ROW.edition_id,)), id="already_null"),
        pytest.param(
            _current(ROW, isbn_13=ISBN_B), {ROW_ID}, ir.Drift(isbn_changed=(ROW.edition_id,)), id="isbn_changed"
        ),
        pytest.param(
            _current(ROW, work_id=uuid4()), {ROW_ID}, ir.Drift(work_changed=(ROW.edition_id,)), id="moved_to_other_work"
        ),
        pytest.param(_current(ROW), set(), ir.Drift(no_longer_shared=(ROW.edition_id,)), id="no_longer_shared"),
        pytest.param(_current(ROW), {ROW_ID, STRANGER}, ir.Drift(unreported=(str(STRANGER),)), id="new_shared_edition"),
        pytest.param(
            {}, {STRANGER}, ir.Drift(missing=(ROW.edition_id,), unreported=(str(STRANGER),)), id="two_kinds_at_once"
        ),
    ],
)
def test_classify_drift(current, selected_now, expected):
    drift = ir.classify_drift([ROW], current, selected_now)

    assert drift == expected
    assert bool(drift) is (expected != ir.Drift())


def test_describe_drift_names_every_id_under_its_reason():
    drift = ir.Drift(missing=("m-1",), unreported=("u-1", "u-2"))

    assert ir.describe_drift(drift) == (
        "1 edition(s) in the report but no longer in the database:\n"
        "  m-1\n"
        "2 edition(s) sharing an ISBN across works now but not in the report:\n"
        "  u-1\n"
        "  u-2"
    )


def test_summary_prints_counts_and_no_titles():
    rows = (_row(ISBN_A, work_title="Beware of Chicken"), _row(ISBN_A, work_title="Beware of Chicken 2"))

    summary = ir.format_summary(_report(*rows, editions_with_isbn=9))

    assert "ISBNs on more than one work: 1" in summary
    assert "  on 2 works: 1 ISBN(s)" in summary
    assert "Works involved: 2" in summary
    assert "Editions selected (isbn_13 would become NULL): 2" in summary
    assert "Editions with an ISBN left untouched: 7" in summary
    assert "Chicken" not in summary and ISBN_A not in summary


def test_refuses_a_database_that_is_not_postgres():
    with pytest.raises(ir.RepairRefusedError, match="only runs against PostgreSQL"):
        ir._require_postgres("sqlite")
