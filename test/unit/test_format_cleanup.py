"""GH #81 format cleanup: the planning rules, the report and the SQL, with no database.

The round trip against Postgres is in test/integration/test_format_cleanup.py."""

from __future__ import annotations

import json
import random
from datetime import date
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.etl import format_cleanup as fc

WORK = UUID(int=0xA0)
OTHER_WORK = UUID(int=0xA1)
READER = UUID(int=0xB0)
OTHER_READER = UUID(int=0xB1)
NARRATOR_1 = UUID(int=0xC1)
NARRATOR_2 = UUID(int=0xC2)


def _edition(n: int, fmt: str | None, *, work: UUID = WORK, **fields) -> fc.EditionRow:
    values = {"isbn_13": None, "page_count": None, "audio_minutes": None, "publication_date": None, **fields}
    return fc.EditionRow(id=UUID(int=n), work_id=work, format=fmt, **values)


def _read(n: int, edition: int, completed: date, *, user: UUID = READER, **fields) -> fc.HistoryRow:
    values = {"date_started": None, "user_rating": None, "user_notes": None, **fields}
    return fc.HistoryRow(id=UUID(int=n), edition_id=UUID(int=edition), user_id=user, date_completed=completed, **values)


def _plan(editions, *, narrators=None, history=(), cells=()) -> fc.Plan:
    return fc.build_plan(
        editions,
        narrators=narrators or {},
        history=history,
        titles={WORK: "An Invented Title", OTHER_WORK: "Another Invented Title"},
        format_cells=cells,
    )


def _id(n: int) -> str:
    return str(UUID(int=n))


# --- what is selected ------------------------------------------------------------------------


def test_canonical_null_and_unmappable_formats_plan_nothing_and_unmappable_rows_are_listed():
    editions = [
        _edition(1, "ebook"),
        _edition(2, "audiobook"),
        _edition(3, "paperback"),
        _edition(4, "hardcover"),
        _edition(5, None, work=OTHER_WORK),
        _edition(6, "Unknown", work=OTHER_WORK),
        _edition(7, "graphic novel", work=OTHER_WORK),
    ]

    plan = _plan(editions)

    assert plan.operations == {"edition_renames": [], "edition_merges": [], "format_renames": []}
    assert plan.context == {
        "editions_total": 7,
        "editions_with_null_format": 1,
        "unrecognised_formats": [
            {"table": "editions", "column": "format", "value": "Unknown", "rows": 1},
            {"table": "editions", "column": "format", "value": "graphic novel", "rows": 1},
        ],
        "unmappable_rows": [
            {"table": "editions", "column": "format", "id": _id(6), "value": "Unknown"},
            {"table": "editions", "column": "format", "id": _id(7), "value": "graphic novel"},
        ],
    }
    assert plan.unmappable == plan.context["unmappable_rows"]


@pytest.mark.parametrize(
    ("stored", "canonical"),
    [
        ("e-book", "ebook"),
        ("trade paperback", "paperback"),
        ("mass market paperback", "paperback"),
        ("audio drama", "audiobook"),
        ("Hardcover", "hardcover"),
    ],
)
def test_a_lone_variant_edition_is_renamed_in_place(stored, canonical):
    plan = _plan([_edition(1, stored), _edition(2, "hardcover", work=OTHER_WORK)])

    assert plan.operations["edition_renames"] == [
        {
            "edition_id": _id(1),
            "work_id": str(WORK),
            "work_title": "An Invented Title",
            "from": stored,
            "to": canonical,
        }
    ]
    assert plan.operations["edition_merges"] == []


def test_variants_of_different_formats_on_one_work_are_separate_renames_not_a_merge():
    plan = _plan([_edition(1, "e-book"), _edition(2, "trade paperback"), _edition(3, "audiobook")])

    assert [(r["edition_id"], r["to"]) for r in plan.operations["edition_renames"]] == [
        (_id(1), "ebook"),
        (_id(2), "paperback"),
    ]
    assert plan.operations["edition_merges"] == []


def test_the_same_format_on_different_works_is_never_merged():
    plan = _plan([_edition(1, "ebook"), _edition(2, "e-book", work=OTHER_WORK)])

    assert plan.operations["edition_merges"] == []
    assert [r["edition_id"] for r in plan.operations["edition_renames"]] == [_id(2)]


# --- the survivor rule -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("formats", "survivor", "losers"),
    [
        # The exactly-canonical edition survives wherever its id sorts.
        ({1: "ebook", 2: "e-book"}, 1, [2]),
        ({1: "e-book", 2: "ebook"}, 2, [1]),
        ({1: "Kindle", 2: "e-book", 3: "ebook"}, 3, [1, 2]),
        # No edition is exactly canonical: the lowest id survives.
        ({1: "trade paperback", 2: "mass market paperback"}, 1, [2]),
        ({5: "e-book", 4: "Ebook", 9: "EBOOK"}, 4, [5, 9]),
    ],
)
def test_survivor_is_the_canonical_edition_else_the_lowest_id(formats, survivor, losers):
    editions = [_edition(n, fmt) for n, fmt in formats.items()]

    (merge,) = _plan(editions).operations["edition_merges"]

    assert merge["survivor"]["edition_id"] == _id(survivor)
    assert [loser["edition_id"] for loser in merge["losers"]] == [_id(n) for n in losers]
    assert merge["survivor_after"]["format"] == merge["canonical_format"]


def test_survivor_keeps_its_own_values_and_takes_a_losers_only_where_null():
    editions = [
        _edition(1, "ebook", isbn_13="9780000000011", page_count=None, audio_minutes=None, publication_date=None),
        _edition(
            2, "e-book", isbn_13="9780000000022", page_count=320, audio_minutes=None, publication_date=date(2001, 2, 3)
        ),
        _edition(
            3, "Kindle", isbn_13="9780000000033", page_count=999, audio_minutes=45, publication_date=date(1999, 9, 9)
        ),
    ]

    (merge,) = _plan(editions, narrators={UUID(int=1): [NARRATOR_1], UUID(int=3): [NARRATOR_2, NARRATOR_1]}).operations[
        "edition_merges"
    ]

    assert merge["survivor"] == {
        "edition_id": _id(1),
        "format": "ebook",
        "isbn_13": "9780000000011",
        "page_count": None,
        "audio_minutes": None,
        "publication_date": None,
        "narrator_ids": [str(NARRATOR_1)],
    }
    assert merge["survivor_after"] == {
        "format": "ebook",
        "isbn_13": "9780000000011",  # its own
        "page_count": 320,  # first loser in id order that has one
        "audio_minutes": 45,
        "publication_date": "2001-02-03",
        "narrator_ids": sorted([str(NARRATOR_1), str(NARRATOR_2)]),
    }
    assert [loser["narrator_ids"] for loser in merge["losers"]] == [[], sorted([str(NARRATOR_1), str(NARRATOR_2)])]


def test_an_empty_string_is_a_value_not_a_gap():
    editions = [_edition(1, "ebook", isbn_13=""), _edition(2, "e-book", isbn_13="9780000000022")]

    (merge,) = _plan(editions).operations["edition_merges"]

    assert merge["survivor_after"]["isbn_13"] == ""


# --- reading history -------------------------------------------------------------------------


def test_loser_reads_are_repointed_and_untouched_survivor_reads_are_not_listed():
    editions = [_edition(1, "ebook"), _edition(2, "e-book")]
    history = [
        _read(10, 1, date(2020, 1, 1), user_rating=5, user_notes="on the survivor"),
        _read(11, 2, date(2021, 1, 1), user_rating=3, user_notes="on the loser"),
        _read(12, 2, date(2020, 1, 1), user=OTHER_READER),  # same date, another reader: no collision
    ]

    (merge,) = _plan(editions, history=history).operations["edition_merges"]

    assert merge["history"] == [
        {
            "history_id": _id(11),
            "action": "repoint",
            "edition_id": _id(2),
            "user_id": str(READER),
            "date_completed": "2021-01-01",
        },
        {
            "history_id": _id(12),
            "action": "repoint",
            "edition_id": _id(2),
            "user_id": str(OTHER_READER),
            "date_completed": "2020-01-01",
        },
    ]


def test_a_read_on_both_editions_keeps_the_survivors_row_and_fills_its_gaps():
    editions = [_edition(1, "ebook"), _edition(2, "e-book")]
    day = date(2020, 5, 5)
    history = [
        _read(10, 1, day, user_rating=None, user_notes="kept note", date_started=None),
        _read(11, 2, day, user_rating=4, user_notes="lost note", date_started=date(2020, 5, 1)),
    ]

    (merge,) = _plan(editions, history=history).operations["edition_merges"]

    assert merge["history"] == [
        {
            "history_id": _id(10),
            "action": "keep",
            "edition_id": _id(1),
            "user_id": str(READER),
            "date_completed": "2020-05-05",
            "before": {"date_started": None, "user_rating": None, "user_notes": "kept note"},
            "set": {"date_started": "2020-05-01", "user_rating": 4},
        },
        {
            "history_id": _id(11),
            "action": "delete",
            "edition_id": _id(2),
            "user_id": str(READER),
            "date_completed": "2020-05-05",
            "kept_history_id": _id(10),
            "before": {"date_started": "2020-05-01", "user_rating": 4, "user_notes": "lost note"},
            "discarded": {"user_notes": "lost note"},
        },
    ]


def test_two_losers_with_the_same_read_keep_the_first_losers_row():
    """No row on the survivor: the first loser's row moves over, the second's is the duplicate."""
    editions = [_edition(1, "ebook"), _edition(2, "e-book"), _edition(3, "Kindle")]
    day = date(2022, 2, 2)
    history = [_read(31, 3, day, user_rating=2), _read(21, 2, day, user_notes="from the first loser")]

    (merge,) = _plan(editions, history=history).operations["edition_merges"]

    assert [(e["history_id"], e["action"]) for e in merge["history"]] == [(_id(21), "repoint"), (_id(31), "delete")]
    kept, deleted = merge["history"]
    assert kept["set"] == {"user_rating": 2}
    assert deleted["kept_history_id"] == _id(21)
    assert deleted["discarded"] == {}


def test_identical_duplicate_reads_discard_nothing():
    editions = [_edition(1, "ebook"), _edition(2, "e-book")]
    day = date(2020, 5, 5)
    history = [_read(10, 1, day, user_rating=4, user_notes="same"), _read(11, 2, day, user_rating=4, user_notes="same")]

    (merge,) = _plan(editions, history=history).operations["edition_merges"]

    keep, deleted = merge["history"]
    assert keep["set"] == {}
    assert deleted["discarded"] == {}


def test_reads_on_editions_outside_the_merge_are_ignored():
    editions = [_edition(1, "ebook"), _edition(2, "e-book"), _edition(3, "hardcover")]

    (merge,) = _plan(editions, history=[_read(10, 3, date(2020, 1, 1))]).operations["edition_merges"]

    assert merge["history"] == []


# --- formats stored outside editions ---------------------------------------------------------


def test_format_cells_are_renamed_when_recognised_and_counted_when_not():
    cells = [
        fc.FormatCell(table="to_read", column="format", id=UUID(int=2), value="Trade Paperback"),
        fc.FormatCell(table="to_read", column="format", id=UUID(int=1), value="e-book"),
        fc.FormatCell(table="import_rows", column="raw_format", id=UUID(int=3), value="audio cd"),
        fc.FormatCell(table="to_read", column="format", id=UUID(int=4), value="Unknown"),
        fc.FormatCell(table="to_read", column="format", id=UUID(int=5), value="Unknown"),
    ]

    plan = _plan([], cells=cells)

    assert plan.operations["format_renames"] == [
        {"table": "import_rows", "column": "raw_format", "id": _id(3), "from": "audio cd", "to": "audiobook"},
        {"table": "to_read", "column": "format", "id": _id(1), "from": "e-book", "to": "ebook"},
        {"table": "to_read", "column": "format", "id": _id(2), "from": "Trade Paperback", "to": "paperback"},
    ]
    assert plan.context["unrecognised_formats"] == [
        {"table": "to_read", "column": "format", "value": "Unknown", "rows": 2}
    ]
    assert plan.unmappable == [
        {"table": "to_read", "column": "format", "id": _id(4), "value": "Unknown"},
        {"table": "to_read", "column": "format", "id": _id(5), "value": "Unknown"},
    ]


# --- determinism, summary, report ------------------------------------------------------------


def _busy_inputs():
    editions = [
        _edition(1, "ebook", isbn_13="9780000000011"),
        _edition(2, "e-book", page_count=200),
        _edition(3, "trade paperback"),
        _edition(4, "mass market paperback"),
        _edition(5, "audio drama", work=OTHER_WORK),
        _edition(6, "hardcover", work=OTHER_WORK),
        _edition(7, None, work=OTHER_WORK),
    ]
    day = date(2020, 5, 5)
    history = [
        _read(10, 1, day, user_notes="kept"),
        _read(11, 2, day, user_notes="dropped", user_rating=5),
        _read(12, 2, date(2021, 1, 1)),
        _read(13, 4, date(2021, 1, 1), user=OTHER_READER),
    ]
    narrators = {UUID(int=2): [NARRATOR_1], UUID(int=4): [NARRATOR_2]}
    cells = [fc.FormatCell(table="to_read", column="format", id=UUID(int=40), value="e-book")]
    return editions, history, narrators, cells


def test_the_plan_does_not_depend_on_the_order_rows_are_read_in():
    editions, history, narrators, cells = _busy_inputs()
    expected = _plan(editions, narrators=narrators, history=history, cells=cells)

    shuffled = random.Random(81)
    for rows in (editions, history, cells):
        shuffled.shuffle(rows)
    again = _plan(editions, narrators=narrators, history=history, cells=cells)

    assert again == expected
    assert fc.plan_sha256(again.operations) == fc.plan_sha256(expected.operations)


def test_summary_counts_every_kind_of_change():
    editions, history, narrators, cells = _busy_inputs()

    summary = fc.summarize(_plan(editions, narrators=narrators, history=history, cells=cells))

    assert summary == {
        "edition_renames": 1,
        "edition_merges": 2,
        "editions_deleted_by_merge": 2,
        "editions_by_format_change": {
            "audio drama -> audiobook": 1,
            "e-book -> ebook": 1,
            "mass market paperback -> paperback": 1,
            "trade paperback -> paperback": 1,
        },
        "history_rows_repointed": 2,
        "history_rows_deleted_as_duplicate_reads": 1,
        "history_rows_deleted_with_discarded_values": 1,
        "narrator_links_added_to_survivors": 2,
        "format_renames": {"to_read": 1},
        "editions_total": 7,
        "editions_with_null_format": 1,
        "unrecognised_formats": [],
        "unmappable_rows": [],
    }


def test_printed_summary_holds_counts_but_no_titles_notes_or_ids():
    editions, history, narrators, cells = _busy_inputs()
    plan = _plan(editions, narrators=narrators, history=history, cells=cells)

    printed = fc.format_summary(fc.summarize(plan))

    assert "Editions to rename in place: 1" in printed
    assert "Edition merges (one survivor each): 2" in printed
    assert "e-book -> ebook: 1" in printed
    assert "of which a rating, note or start date differs and is discarded: 1" in printed
    assert "to_read.format values to rename: 1" in printed
    assert "import_rows.raw_format values to rename: 0" in printed
    assert "Invented Title" not in printed
    assert "dropped" not in printed
    assert str(READER) not in printed


def _report_text(plan: fc.Plan) -> str:
    return fc.serialize_report(plan, generated_at="2026-12-11T00:00:00+00:00", database="host:5432/db")


def test_report_round_trips():
    editions, history, narrators, cells = _busy_inputs()
    plan = _plan(editions, narrators=narrators, history=history, cells=cells)

    report = fc.parse_report(_report_text(plan))

    assert report == fc.Report(
        generated_at="2026-12-11T00:00:00+00:00", database="host:5432/db", operations=plan.operations
    )
    payload = json.loads(_report_text(plan))
    assert payload["summary"] == fc.summarize(plan)
    assert payload["vocabulary"] == ["ebook", "audiobook", "paperback", "hardcover"]


def _edit(mutate):
    def edited(text: str) -> str:
        payload = json.loads(text)
        mutate(payload)
        return json.dumps(payload)

    return edited


def _retarget_rename(payload):
    payload["operations"]["edition_renames"][0]["edition_id"] = _id(6)


def _drop_a_delete(payload):
    merge = payload["operations"]["edition_merges"][0]
    merge["history"] = [entry for entry in merge["history"] if entry["action"] != "delete"]


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        (lambda text: "not json", "not valid JSON"),
        (_edit(lambda p: p.update(tool="justification-cleanup-128")), "not a format-cleanup report"),
        (_edit(lambda p: p.update(format_version=2)), "unsupported report format version"),
        (_edit(lambda p: p.update(format_version=True)), "unsupported report format version"),
        (_edit(lambda p: p.update(vocabulary=["ebook", "audiobook", "print"])), "the vocabulary is now"),
        (_edit(lambda p: p.pop("plan_sha256")), "no valid 'plan_sha256'"),
        (_edit(lambda p: p.pop("operations")), "no valid 'operations'"),
        (_edit(lambda p: p["operations"].pop("format_renames")), "no valid 'operations'"),
        (_edit(lambda p: p["operations"].update(extra=[])), "no valid 'operations'"),
        (_edit(_retarget_rename), "sha256 mismatch"),
        (_edit(_drop_a_delete), "sha256 mismatch"),
        (_edit(lambda p: p["operations"]["format_renames"].clear()), "sha256 mismatch"),
    ],
)
def test_a_report_that_is_not_ours_or_was_edited_is_refused(edit, reason):
    editions, history, narrators, cells = _busy_inputs()
    text = _report_text(_plan(editions, narrators=narrators, history=history, cells=cells))

    with pytest.raises(fc.ReportError, match=reason):
        fc.parse_report(edit(text))


# --- drift -----------------------------------------------------------------------------------


def test_identical_plans_have_no_differences_even_when_a_title_changed():
    editions, history, narrators, cells = _busy_inputs()
    reported = _plan(editions, narrators=narrators, history=history, cells=cells).operations
    current = json.loads(json.dumps(reported))
    current["edition_renames"][0]["work_title"] = "Retitled Since"
    current["edition_merges"][0]["work_title"] = None

    assert fc.describe_differences(reported, current) == []


def _without_first(kind):
    def change(operations):
        del operations[kind][0]

    return change


def _extra_rename(operations):
    operations["edition_renames"].append({"edition_id": _id(99), "work_id": str(WORK), "from": "Kindle", "to": "ebook"})


def _survivor_enriched(operations):
    operations["edition_merges"][0]["survivor"]["page_count"] = 111
    operations["edition_merges"][0]["survivor_after"]["page_count"] = 111


def _new_read_on_a_loser(operations):
    operations["edition_merges"][0]["history"].append(
        {
            "history_id": _id(77),
            "action": "repoint",
            "edition_id": _id(2),
            "user_id": str(OTHER_READER),
            "date_completed": "2026-12-11",
        }
    )


def _cell_changed(operations):
    operations["format_renames"][0]["from"] = "Kindle"


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (
            _without_first("edition_renames"),
            f"edition rename, edition {_id(5)}: in the report but not planned now",
        ),
        (_extra_rename, f"edition rename, edition {_id(99)}: planned now but not in the report"),
        (
            _without_first("edition_merges"),
            f"edition merge, work {WORK} format ebook: in the report but not planned now",
        ),
        (
            _survivor_enriched,
            f"edition merge, work {WORK} format ebook: differs from the report in survivor, survivor_after",
        ),
        (_new_read_on_a_loser, f"edition merge, work {WORK} format ebook: differs from the report in history"),
        (
            _without_first("format_renames"),
            f"format rename, to_read row {_id(40)}: in the report but not planned now",
        ),
        (_cell_changed, f"format rename, to_read row {_id(40)}: differs from the report in from"),
    ],
)
def test_every_difference_between_report_and_database_is_named(change, expected):
    editions, history, narrators, cells = _busy_inputs()
    reported = _plan(editions, narrators=narrators, history=history, cells=cells).operations
    current = json.loads(json.dumps(reported))
    change(current)

    assert fc.describe_differences(reported, current) == [expected]


def test_drift_error_lists_every_difference_and_says_nothing_changed():
    error = fc.DriftError(["first difference", "second difference"])

    assert "nothing was changed" in str(error)
    assert "first difference" in str(error) and "second difference" in str(error)
    assert "Run a new dry run" in str(error)


# --- SQL: compile for Postgres and read it (CLAUDE.md rule 4) --------------------------------


def _sql(statement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


@pytest.mark.parametrize(
    ("statement", "columns"),
    [
        (
            fc.editions_statement(),
            "editions.id, editions.work_id, editions.format, editions.isbn_13, editions.page_count, "
            "editions.audio_minutes, editions.publication_date",
        ),
        (
            fc.history_statement([UUID(int=1)]),
            "reading_history.id, reading_history.edition_id, reading_history.user_id, "
            "reading_history.date_started, reading_history.date_completed, reading_history.user_rating, "
            "reading_history.user_notes",
        ),
        (fc.narrators_statement([UUID(int=1)]), "edition_narrators.edition_id, edition_narrators.narrator_id"),
        (fc.titles_statement([UUID(int=1)]), "works.id, works.title"),
        (fc.format_cells_statement(fc.TO_READ, "format"), "to_read.id, to_read.format AS value"),
        (fc.format_cells_statement(fc.IMPORT_ROWS, "raw_format"), "import_rows.id, import_rows.raw_format AS value"),
    ],
)
def test_every_select_names_exactly_its_columns(statement, columns):
    sql = " ".join(_sql(statement).split())

    assert sql.startswith(f"SELECT {columns} FROM ")
    assert "*" not in sql


def test_format_cells_skip_null_and_canonical_values():
    where = " ".join(_sql(fc.format_cells_statement(fc.TO_READ, "format")).split()).split(" WHERE ", 1)[1]

    assert where.startswith("to_read.format IS NOT NULL AND (to_read.format NOT IN (")


def test_apply_locks_everything_but_plain_reads_out_of_every_table_it_touches():
    lock = str(fc.LOCK_TABLES)

    assert lock == "LOCK TABLE editions, reading_history, edition_narrators, to_read, import_rows IN EXCLUSIVE MODE"
    assert "lock_timeout = '10s'" in str(fc.LOCK_TIMEOUT)


def test_the_tool_only_runs_on_postgres():
    with pytest.raises(fc.CleanupRefusedError, match="only runs against PostgreSQL"):
        fc._require_postgres("sqlite")


def test_printed_summary_says_apply_is_blocked_while_a_format_cannot_be_mapped():
    plan = _plan([_edition(1, "e-book"), _edition(2, "Unknown", work=OTHER_WORK)])

    printed = fc.format_summary(fc.summarize(plan))

    assert "BLOCKED: 1 row(s) hold a format that cannot be mapped." in printed
    assert "--apply will refuse" in printed
    assert "editions.format = 'Unknown': 1 row(s)" in printed


def test_printed_summary_is_not_blocked_when_every_format_maps():
    printed = fc.format_summary(fc.summarize(_plan([_edition(1, "e-book"), _edition(2, None, work=OTHER_WORK)])))

    assert "BLOCKED" not in printed
    assert "Formats the vocabulary does not recognise: none" in printed


def test_unmappable_error_names_every_row_and_what_to_do():
    error = fc.UnmappableFormatsError(
        [
            {"table": "editions", "column": "format", "id": _id(6), "value": "Unknown"},
            {"table": "to_read", "column": "format", "id": _id(4), "value": "vinyl"},
        ]
    )

    message = str(error)
    assert message.startswith("2 stored format(s) cannot be mapped to ebook, audiobook, paperback, hardcover")
    assert "nothing was changed" in message
    assert f"editions.format = 'Unknown' on row {_id(6)}" in message
    assert f"to_read.format = 'vinyl' on row {_id(4)}" in message
    assert "run a new dry run" in message
    assert isinstance(error, fc.CleanupRefusedError)
