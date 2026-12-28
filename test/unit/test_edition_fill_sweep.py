"""GH #304 sweep of the empty editions readers chose: the classes, the SQL it sends (compiled
for Postgres and inspected, never run on sqlite), the report and its checks, and the CLI
round trip the operator runs (dry run, then `--apply` of that report) with the database
read replaced at the tool's one read seam and Cloud Tasks replaced at its client. The same
round trip against real Postgres is test/integration/test_edition_fill_sweep_db.py.

Every apply test asserts the tasks the queue was given (all of them, with their arguments),
the exit code and what the operator is told."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from google.api_core.exceptions import DeadlineExceeded, PermissionDenied
from sqlalchemy.dialects import postgresql

from agentic_librarian.api import internal
from agentic_librarian.enrichment import tasks, two_phase
from agentic_librarian.etl import edition_fill_sweep as sweep
from agentic_librarian.etl import report_store
from agentic_librarian.scouts import metadata_scout
from agentic_librarian.scouts.metadata_scout import HardcoverScout

QUEUE = "projects/p/locations/us-central1/queues/librarian-enrich"
BASE = "https://librarian.example.run.app"
INVOKER = "enrich-invoker@p.iam.gserviceaccount.com"
QUEUE_ENV = {
    "CLOUD_TASKS_QUEUE": QUEUE,
    "ENRICH_TARGET_BASE_URL": BASE,
    "ENRICH_INVOKER_SA": INVOKER,
    "ENRICH_OIDC_AUDIENCE": BASE,
}
DATABASE = "db.example:5432/catalog"
# The one moment the tool reads its clock at (`sweep._now`, replaced for every test here).
NOW = datetime(2026, 12, 25, 2, 9, 0, tzinfo=UTC)
# What the fake connection of the read-seam tests answers for the database's clock.
DATABASE_NOW = datetime(2026, 12, 25, 2, 9, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The tool's clock, stopped at NOW; `reads` counts how often it was read."""
    state = SimpleNamespace(reads=0)

    def _now() -> datetime:
        state.reads += 1
        return NOW

    monkeypatch.setattr(sweep, "_now", _now)
    return state


def _id(n: int) -> str:
    return f"{n:08d}-0000-4000-8000-000000000000"


def _edition(n: int, **overrides) -> sweep.EditionState:
    """A reader-chosen edition with no details at all; `overrides` give it some."""
    fields = {
        "edition_id": _id(n),
        "work_id": _id(1000 + n),
        "title": f"Invented Title {n}",
        "format": "ebook",
        "isbn_13": None,
        "page_count": None,
        "audio_minutes": None,
        "publication_date": None,
        "narrators": 0,
        "work_has_author": True,
        "readers_with_history": 1,
        "readers_reading_now": 0,
    }
    return sweep.EditionState(**{**fields, **overrides})


EMPTY_EBOOK = _edition(1)
EMPTY_AUDIOBOOK = _edition(2, format="audiobook", readers_with_history=0, readers_reading_now=1)
DETAILED_HARDCOVER = _edition(
    3, format="hardcover", isbn_13="9780000003041", page_count=412, publication_date=date(2021, 3, 4)
)
NARRATORLESS_AUDIOBOOK = _edition(4, format="audiobook", isbn_13="9780000003042", audio_minutes=600)
EMPTY_NO_AUTHOR = _edition(5, format="paperback", work_has_author=False)
ISBN_ONLY_EBOOK = _edition(6, isbn_13="9780000003043")
GAP = sweep.ReadingGap(work_id=_id(2007), title="Invented Title 7", format="audiobook", readers=1)


def _sql(statement) -> str:
    compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    return re.sub(r"\s+", " ", str(compiled)).strip()


# --- the classes ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("edition", "expected"),
    [
        (EMPTY_EBOOK, sweep.EMPTY),
        (EMPTY_AUDIOBOOK, sweep.EMPTY),
        # A date is never replaced by the fill, so an edition holding only a date is still safe.
        (_edition(10, publication_date=date(2020, 1, 1)), sweep.EMPTY),
        # Narrators are added to, never replaced.
        (_edition(11, format="audiobook", narrators=2), sweep.EMPTY),
        # Anything the fill could replace keeps the edition out of the plan.
        (ISBN_ONLY_EBOOK, None),
        (_edition(12, format="paperback", page_count=300), None),
        (_edition(13, format="audiobook", audio_minutes=600, narrators=1), None),
        (DETAILED_HARDCOVER, None),
        (NARRATORLESS_AUDIOBOOK, sweep.AUDIOBOOK_WITHOUT_NARRATOR),
        (_edition(14, format="audiobook", page_count=1), sweep.AUDIOBOOK_WITHOUT_NARRATOR),
        # The pass answers "missing" for these: a task would only be redelivered until it gives up.
        (EMPTY_NO_AUTHOR, sweep.EMPTY_UNFILLABLE),
        (_edition(15, format=None), sweep.EMPTY_UNFILLABLE),
    ],
)
def test_classify(edition, expected):
    assert sweep.classify(edition) == expected


@pytest.mark.parametrize(
    ("edition", "expected"),
    [
        (EMPTY_EBOOK, ["isbn", "pages", "date"]),
        (EMPTY_AUDIOBOOK, ["isbn", "length", "date", "narrators"]),
        (_edition(20, format="audiobook", narrators=1, publication_date=date(2020, 1, 1)), ["isbn", "length"]),
        (NARRATORLESS_AUDIOBOOK, ["date", "narrators"]),
        (ISBN_ONLY_EBOOK, ["pages", "date"]),
        (DETAILED_HARDCOVER, []),
    ],
)
def test_missing_names_what_the_edition_lacks_for_its_format(edition, expected):
    assert sweep.missing(edition) == expected


def test_what_a_fill_could_replace_is_named_for_a_report_only_edition():
    assert sweep.replaceable(NARRATORLESS_AUDIOBOOK) == ["isbn", "length"]
    assert sweep.replaceable(_edition(21, page_count=10)) == ["pages"]
    assert sweep.replaceable(EMPTY_EBOOK) == []


# --- the SQL ----------------------------------------------------------------------------------

ALLOWED_COLUMNS = {
    "editions": {"id", "work_id", "format", "isbn_13", "page_count", "audio_minutes", "publication_date"},
    "works": {"id", "title"},
    "reading_history": {"edition_id", "user_id"},
    "to_read": {"work_id", "user_id", "state", "format"},
    "edition_narrators": {"edition_id"},
    "work_contributors": {"work_id", "role"},
}


@pytest.mark.parametrize("statement", [sweep.chosen_editions_statement(), sweep.reading_gaps_statement()])
def test_every_statement_is_a_select_that_names_its_columns(statement):
    sql = _sql(statement)

    assert sql.startswith("SELECT ")
    assert "*" not in sql.replace("count(*)", "")
    for table_name, column_name in re.findall(r"\b([a-z_]+)\.([a-z_0-9]+)\b", sql):
        assert column_name in ALLOWED_COLUMNS[table_name], f"{table_name}.{column_name}"
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|LOCK)\b", sql)


def test_chosen_editions_are_the_ones_with_history_or_a_reading_now_entry_in_their_format():
    sql = _sql(sweep.chosen_editions_statement())

    assert "FROM editions LEFT OUTER JOIN works ON works.id = editions.work_id" in sql
    assert (
        "WHERE (EXISTS (SELECT 1 FROM reading_history WHERE reading_history.edition_id = editions.id)) "
        "OR (EXISTS (SELECT 1 FROM to_read WHERE to_read.work_id = editions.work_id "
        "AND to_read.format = editions.format AND to_read.state = 'reading'))"
    ) in sql
    # Readers are counted, never listed: the only use of a user id is inside count(DISTINCT ...).
    assert sql.count("user_id") == sql.count("count(DISTINCT reading_history.user_id)") + sql.count(
        "count(DISTINCT to_read.user_id)"
    )
    assert "work_contributors.role = 'Author'" in sql
    assert sql.endswith("ORDER BY works.title, editions.work_id, editions.format, editions.id")


def test_reading_gaps_are_reading_now_formats_the_work_has_no_edition_in():
    sql = _sql(sweep.reading_gaps_statement())

    assert sql.startswith(
        "SELECT to_read.work_id, works.title, to_read.format, count(DISTINCT to_read.user_id) AS readers "
        "FROM to_read LEFT OUTER JOIN works ON works.id = to_read.work_id "
        "WHERE to_read.state = 'reading' AND to_read.format IS NOT NULL AND NOT (EXISTS (SELECT 1 FROM editions "
        "WHERE editions.work_id = to_read.work_id AND editions.format = to_read.format))"
    )
    assert sql.endswith(
        "GROUP BY to_read.work_id, works.title, to_read.format ORDER BY works.title, to_read.work_id, to_read.format"
    )


class _Connection:
    """Answers the read-only probe with `read_only` and records every statement it is sent."""

    def __init__(self, read_only: str):
        self.read_only = read_only
        self.sent: list[str] = []
        self.rolled_back = 0
        self.committed = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, statement):
        sql = re.sub(r"\s+", " ", str(statement)).strip()
        self.sent.append(sql)
        if sql == "SHOW transaction_read_only":
            return SimpleNamespace(scalar=lambda: self.read_only)
        if sql == "SELECT now() AS now_1":
            return SimpleNamespace(scalar=lambda: DATABASE_NOW)
        return []

    def rollback(self):
        self.rolled_back += 1

    def commit(self):
        self.committed += 1


def test_the_snapshot_is_read_in_a_read_only_transaction_that_is_rolled_back():
    connection = _Connection("on")

    snapshot = sweep.load_snapshot(SimpleNamespace(connect=lambda: connection))

    # The database's own clock comes back with the rows: the apply counts its schedule from it.
    assert snapshot == sweep.Snapshot(editions=(), reading_gaps=(), read_at=DATABASE_NOW)
    assert connection.sent[:2] == [
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",
        "SHOW transaction_read_only",
    ]
    assert len(connection.sent) == 5  # the two reads and the clock, and nothing else
    assert all(sql.startswith("SELECT ") for sql in connection.sent[2:])
    assert connection.sent.count("SELECT now() AS now_1") == 1
    assert (connection.rolled_back, connection.committed) == (1, 0)


def test_nothing_is_read_when_the_transaction_is_not_read_only():
    connection = _Connection("off")

    with pytest.raises(sweep.RepairRefusedError, match="not READ ONLY"):
        sweep.load_snapshot(SimpleNamespace(connect=lambda: connection))

    assert len(connection.sent) == 2
    assert (connection.rolled_back, connection.committed) == (1, 0)


# --- the report -------------------------------------------------------------------------------

SNAPSHOT = sweep.Snapshot(
    editions=(
        EMPTY_EBOOK,
        EMPTY_AUDIOBOOK,
        DETAILED_HARDCOVER,
        NARRATORLESS_AUDIOBOOK,
        EMPTY_NO_AUTHOR,
        ISBN_ONLY_EBOOK,
    ),
    reading_gaps=(GAP,),
)


def _report_text(snapshot: sweep.Snapshot = SNAPSHOT, limit: int | None = None) -> str:
    return sweep.serialize_report(snapshot, generated_at="2026-12-24T12:00:00+00:00", database=DATABASE, limit=limit)


def _planned_row(edition: sweep.EditionState) -> dict:
    return {
        "class": "empty",
        "edition_id": edition.edition_id,
        "work_id": edition.work_id,
        "title": edition.title,
        "format": edition.format,
        "missing": sweep.missing(edition),
        "narrators": edition.narrators,
        "has_date": edition.publication_date is not None,
        "readers_with_history": edition.readers_with_history,
        "readers_reading_now": edition.readers_reading_now,
    }


def test_the_report_lists_each_class_and_states_its_definition():
    payload = json.loads(_report_text())

    assert payload["tool"] == "edition-fill-sweep-304"
    assert payload["format_version"] == 1
    assert payload["generated_at"] == "2026-12-24T12:00:00+00:00"
    assert payload["database"] == DATABASE
    assert set(payload["classes"]) == {
        "reader_chosen",
        "empty",
        "audiobook_without_narrator",
        "empty_unfillable",
        "reading_format_without_edition",
    }
    assert all(isinstance(text, str) and text for text in payload["classes"].values())
    assert "PLANNED" in payload["classes"]["empty"]
    for name in ("audiobook_without_narrator", "empty_unfillable", "reading_format_without_edition"):
        assert "REPORT ONLY" in payload["classes"][name]
    assert payload["planned"] == [_planned_row(EMPTY_EBOOK), _planned_row(EMPTY_AUDIOBOOK)]
    assert payload["report_only"] == {
        "audiobook_without_narrator": [
            {
                "edition_id": NARRATORLESS_AUDIOBOOK.edition_id,
                "work_id": NARRATORLESS_AUDIOBOOK.work_id,
                "title": NARRATORLESS_AUDIOBOOK.title,
                "format": "audiobook",
                "missing": ["date", "narrators"],
                "a_fill_could_replace": ["isbn", "length"],
                "readers_with_history": 1,
                "readers_reading_now": 0,
            }
        ],
        "empty_unfillable": [
            {
                "edition_id": EMPTY_NO_AUTHOR.edition_id,
                "work_id": EMPTY_NO_AUTHOR.work_id,
                "title": EMPTY_NO_AUTHOR.title,
                "format": "paperback",
                "reason": "the work has no Author credit",
                "readers_with_history": 1,
                "readers_reading_now": 0,
            }
        ],
        "reading_format_without_edition": [
            {"work_id": GAP.work_id, "title": GAP.title, "format": "audiobook", "readers": 1}
        ],
    }
    assert payload["limit"] is None
    assert payload["not_planned_this_run"] == []
    assert payload["summary"] == {
        "reader_chosen_editions": 6,
        "planned": 2,
        "planned_by_format": {"audiobook": 1, "ebook": 1},
        "planned_audiobooks": 1,
        "not_planned_this_run": 0,
        "audiobook_without_narrator": 1,
        "empty_unfillable": 1,
        "reading_format_without_edition": 1,
        "detailed_with_gaps_not_planned": 1,
    }
    assert payload["plan_sha256"] == sweep.plan_sha256(
        [sweep.PlannedRow(EMPTY_EBOOK.edition_id, EMPTY_EBOOK.work_id, "ebook")]
        + [sweep.PlannedRow(EMPTY_AUDIOBOOK.edition_id, EMPTY_AUDIOBOOK.work_id, "audiobook")]
    )


def test_a_planned_row_shows_the_narrators_and_the_date_the_edition_already_has():
    """A fill adds to the narrators an edition has and keeps its date: the reviewer sees which
    planned rows those are."""
    narrated = _edition(50, format="audiobook", narrators=2)
    dated = _edition(51, format="paperback", publication_date=date(2019, 6, 1))

    payload = json.loads(_report_text(sweep.Snapshot(editions=(narrated, dated), reading_gaps=())))

    assert [(row["narrators"], row["has_date"]) for row in payload["planned"]] == [(2, False), (0, True)]


def test_the_columns_shown_to_the_reviewer_are_not_part_of_what_the_apply_consumes():
    """The plan hash covers the class, edition, work and format of each row: what the apply
    compares and sends. The file's SHA-256 pin covers every byte, these columns included."""
    payload = json.loads(_report_text())
    expected = sweep.parse_report(json.dumps(payload))
    payload["planned"][0].update(narrators=7, has_date=True, missing=[], title="Another Title")

    assert sweep.parse_report(json.dumps(payload)) == expected


def test_a_limit_plans_the_first_editions_in_the_report_order_and_lists_the_rest():
    payload = json.loads(_report_text(limit=1))

    assert payload["limit"] == 1
    assert payload["planned"] == [_planned_row(EMPTY_EBOOK)]
    rest = _planned_row(EMPTY_AUDIOBOOK)
    del rest["class"]
    assert payload["not_planned_this_run"] == [rest]
    assert (payload["summary"]["planned"], payload["summary"]["not_planned_this_run"]) == (1, 1)
    assert payload["summary"]["planned_by_format"] == {"ebook": 1}
    assert payload["summary"]["planned_audiobooks"] == 0
    assert payload["plan_sha256"] == sweep.plan_sha256([_row(EMPTY_EBOOK)])
    assert sweep.parse_report(json.dumps(payload)).planned == (_row(EMPTY_EBOOK),)
    # The report-only classes are not cut.
    assert len(payload["report_only"]["audiobook_without_narrator"]) == 1


def test_a_limit_at_or_above_the_number_of_empty_editions_plans_them_all():
    payload = json.loads(_report_text(limit=2))

    assert (payload["limit"], len(payload["planned"]), payload["not_planned_this_run"]) == (2, 2, [])


def test_the_report_holds_counts_of_readers_and_nothing_that_names_one():
    text = _report_text()

    assert "user" not in text.lower()
    assert "email" not in text.lower()


def test_the_report_round_trips():
    report = sweep.parse_report(_report_text())

    assert report.generated_at == "2026-12-24T12:00:00+00:00"
    assert report.database == DATABASE
    assert report.planned == (
        sweep.PlannedRow(EMPTY_EBOOK.edition_id, EMPTY_EBOOK.work_id, "ebook"),
        sweep.PlannedRow(EMPTY_AUDIOBOOK.edition_id, EMPTY_AUDIOBOOK.work_id, "audiobook"),
    )


def test_an_empty_report_round_trips():
    report = sweep.parse_report(_report_text(sweep.Snapshot(editions=(DETAILED_HARDCOVER,), reading_gaps=())))

    assert report.planned == ()


def _drop_row(payload):
    del payload["planned"][0]


def _drop_row_and_fix_the_count(payload):
    del payload["planned"][0]
    payload["summary"]["planned"] = 1


def _add_row(payload):
    payload["planned"].append({**payload["planned"][0], "edition_id": DETAILED_HARDCOVER.edition_id})
    payload["summary"]["planned"] = 3


def _retarget_row(payload):
    payload["planned"][0]["edition_id"] = DETAILED_HARDCOVER.edition_id


def _change_format(payload):
    payload["planned"][0]["format"] = "hardcover"


def _repeat_row(payload):
    payload["planned"][1] = dict(payload["planned"][0])


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (lambda p: p.update(tool="isbn-repair-145"), "not an edition-fill sweep report"),
        (lambda p: p.update(format_version=2), "unsupported report format version"),
        (lambda p: p.pop("database"), "no valid 'database'"),
        (lambda p: p.pop("planned"), "no valid 'planned'"),
        (lambda p: p.pop("plan_sha256"), "no valid 'plan_sha256'"),
        (_drop_row, "summary.planned is 2 but the report lists 1"),
        (_drop_row_and_fix_the_count, "edited"),
        (_add_row, "edited"),
        (_retarget_row, "edited"),
        (_change_format, "edited"),
        (_repeat_row, "listed more than once"),
        (lambda p: p["planned"][0].update(edition_id="not-a-uuid"), "not a UUID"),
        (lambda p: p["planned"][0].update(format="vinyl"), "not a format"),
        (lambda p: p["planned"][0].update({"class": "audiobook_without_narrator"}), "only 'empty' editions"),
        (lambda p: p["planned"].__setitem__(0, "x"), "is not an object"),
    ],
)
def test_parse_refuses_a_report_that_is_not_one_or_was_edited(damage, message):
    payload = json.loads(_report_text())
    damage(payload)

    with pytest.raises(sweep.ReportError, match=message):
        sweep.parse_report(json.dumps(payload))


def test_parse_refuses_text_that_is_not_json():
    with pytest.raises(sweep.ReportError, match="not valid JSON"):
        sweep.parse_report("{")


# --- report against database ------------------------------------------------------------------


def _row(edition: sweep.EditionState) -> sweep.PlannedRow:
    return sweep.PlannedRow(edition.edition_id, edition.work_id, edition.format)


def test_compare_queues_only_what_is_in_the_report_and_still_empty():
    rows = [_row(_edition(n)) for n in range(30, 37)]
    now = sweep.Snapshot(
        editions=(
            _edition(30),  # as reviewed
            _edition(31, isbn_13="9780000003044"),  # filled since
            _edition(32, work_id=_id(9999)),  # moved to another work (a works merge)
            _edition(33, format="paperback"),  # format changed
            _edition(34, work_has_author=False),  # no longer fillable
            # 35 is gone: deleted, or nobody has it in their history now
            _edition(36, publication_date=date(2024, 1, 1)),  # gained only a date: still safe
            _edition(37),  # empty now, never reviewed
            DETAILED_HARDCOVER,
        ),
        reading_gaps=(),
    )

    result = sweep.compare(rows, now)

    assert result.queue == (rows[0], rows[6])
    assert result.stale == (
        (rows[1], "has details now"),
        (rows[2], "is on another work or in another format now"),
        (rows[3], "is on another work or in another format now"),
        (rows[4], "cannot be filled now (its work has no Author credit, or it has no format)"),
        (rows[5], "is no longer an edition a reader has chosen (deleted, merged away, or its history is gone)"),
    )
    assert result.new == (_edition(37),)


# --- the CLI round trip -------------------------------------------------------------------------


class _FakeClient:
    """The Cloud Tasks client: records each create_task; `failures` are raised, one per call,
    after `succeed_first` calls have succeeded."""

    def __init__(self):
        self.created: list[tuple] = []
        self.options: list[dict] = []
        self.failures: list[Exception] = []
        self.succeed_first = 0

    def create_task(self, *, parent, task, **options):
        self.created.append((parent, task))
        self.options.append(options)
        if len(self.created) > self.succeed_first and self.failures:
            raise self.failures.pop(0)
        return object()


def _task(edition: sweep.EditionState, *, after: int | None = None) -> tuple:
    """Exactly what the app's own enqueue sends for this edition, with no reader attached;
    `after` seconds past NOW when the task is scheduled, and no schedule at all when not."""
    task = {
        "http_request": {
            "http_method": "POST",
            "url": f"{BASE}/internal/complete-edition/{edition.work_id}?format={edition.format}",
            "oidc_token": {"service_account_email": INVOKER, "audience": BASE},
        }
    }
    if after is not None:
        task["schedule_time"] = NOW + timedelta(seconds=after)
    return (QUEUE, task)


def _tasks(*editions: sweep.EditionState, interval: int = 30) -> list[tuple]:
    """One apply's tasks: the first as the app sends it, each later one `interval` after the one before."""
    return [_task(edition, after=index * interval or None) for index, edition in enumerate(editions)]


@pytest.fixture
def catalog(monkeypatch):
    """The database, as the tool's one read seam returns it. `editions` and `gaps` can be
    changed between a dry run and an apply; `loads` counts the reads; `host` is the address
    the tool believes it is connected to; `database_now` is the database's own clock at the read."""
    state = SimpleNamespace(editions=list(SNAPSHOT.editions), gaps=[GAP], loads=0, host="db.example", database_now=NOW)

    def _load(engine):
        state.loads += 1
        return sweep.Snapshot(
            editions=tuple(state.editions), reading_gaps=tuple(state.gaps), read_at=state.database_now
        )

    def _manager():
        engine = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"),
            url=SimpleNamespace(host=state.host, port=5432, database="catalog"),
            dispose=lambda: None,
        )
        return SimpleNamespace(engine=engine)

    monkeypatch.setattr(sweep, "load_snapshot", _load)
    monkeypatch.setattr(sweep, "DatabaseManager", _manager)
    return state


@pytest.fixture
def queue(monkeypatch):
    """A configured queue whose client is a recorder."""
    for name, value in QUEUE_ENV.items():
        monkeypatch.setenv(name, value)
    client = _FakeClient()
    monkeypatch.setattr(tasks, "_client", lambda: client)
    return client


def _dry_run(path) -> str:
    """Run the dry run; return the SHA-256 the operator is told to pin."""
    assert sweep.main(["--report", str(path)]) == 0
    return report_store.sha256(path.read_bytes())


def _apply(path, sha: str, *extra: str) -> int:
    return sweep.main(["--apply", "--report", str(path), "--expect-report-sha256", sha, *extra])


def test_dry_run_then_apply_queues_one_fill_per_planned_edition(catalog, queue, tmp_path, capsys):
    path = tmp_path / "reports" / "sweep.json"

    sha = _dry_run(path)

    out = capsys.readouterr().out
    assert "dry run (nothing was queued, nothing was changed)" in out
    assert f"Database: {DATABASE}" in out
    assert "Planned (a fill is queued for each): 2" in out
    assert "Planned audiobooks (each can also start a style scout of its work): 1" in out
    assert "  audiobook: 1" in out
    assert "  ebook: 1" in out
    assert "audiobook_without_narrator: 1" in out
    assert "empty_unfillable: 1" in out
    assert "reading_format_without_edition: 1" in out
    assert f"Report SHA-256: {sha}" in out
    assert "Invented Title" not in out  # counts only; the titles are in the report
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert [row["edition_id"] for row in payload["planned"]] == [EMPTY_EBOOK.edition_id, EMPTY_AUDIOBOOK.edition_id]
    assert queue.created == []  # a dry run queues nothing
    reviewed = path.read_bytes()

    assert _apply(path, sha) == 0

    assert queue.created == _tasks(EMPTY_EBOOK, EMPTY_AUDIOBOOK)
    assert queue.options == [{"timeout": tasks.COMPLETION_ENQUEUE_TIMEOUT_SECONDS}] * 2
    out = capsys.readouterr().out
    # Every setting the tasks are built from, before the first one is queued: a value picked
    # up from a .env file instead of the operator's shell is there to be seen.
    header = out[: out.index("QUEUED")]
    assert f"Queue (CLOUD_TASKS_QUEUE): {QUEUE}" in header
    assert f"Target (ENRICH_TARGET_BASE_URL): {BASE}" in header
    assert f"Invoker (ENRICH_INVOKER_SA): {INVOKER}" in header
    assert f"Audience (ENRICH_OIDC_AUDIENCE): {BASE}" in header
    assert "QUEUED 2 of 2 planned fill(s)" in out
    assert EMPTY_EBOOK.edition_id in out and EMPTY_AUDIOBOOK.edition_id in out
    assert "Dropped as stale: 0" in out
    assert "Empty now but not in the report (not queued): 0" in out
    assert path.read_bytes() == reviewed  # the apply never rewrites the reviewed report
    assert catalog.loads == 2  # one read per run


def test_an_edition_filled_since_the_dry_run_is_dropped_and_the_rest_are_queued(catalog, queue, tmp_path, capsys):
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    catalog.editions[0] = replace(EMPTY_EBOOK, isbn_13="9780000003045", page_count=320)
    capsys.readouterr()

    assert _apply(path, sha) == 0

    assert queue.created == [_task(EMPTY_AUDIOBOOK)]
    out = capsys.readouterr().out
    assert "QUEUED 1 of 1 planned fill(s)" in out
    assert "Dropped as stale: 1" in out
    assert f"{EMPTY_EBOOK.edition_id}  has details now" in out


def test_an_edition_that_became_empty_after_the_dry_run_is_reported_and_not_queued(catalog, queue, tmp_path, capsys):
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    newcomer = _edition(40, format="hardcover")
    catalog.editions.append(newcomer)
    capsys.readouterr()

    assert _apply(path, sha) == 0

    assert queue.created == _tasks(EMPTY_EBOOK, EMPTY_AUDIOBOOK)
    out = capsys.readouterr().out
    assert "Empty now but not in the report (not queued): 1" in out
    assert newcomer.edition_id in out
    assert "They were not reviewed. A new dry run lists them." in out


def test_a_second_apply_after_the_fills_ran_queues_nothing(catalog, queue, tmp_path, capsys):
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    assert _apply(path, sha) == 0
    catalog.editions[0] = replace(EMPTY_EBOOK, isbn_13="9780000003045")
    catalog.editions[1] = replace(EMPTY_AUDIOBOOK, audio_minutes=540, narrators=1)
    capsys.readouterr()

    assert _apply(path, sha) == 0

    assert queue.created == _tasks(EMPTY_EBOOK, EMPTY_AUDIOBOOK)  # the first apply's two, no more
    out = capsys.readouterr().out
    assert "QUEUED 0 of 0 planned fill(s)" in out
    assert "Dropped as stale: 2" in out


def test_a_report_edited_after_it_was_approved_is_refused_before_anything_is_read(catalog, queue, tmp_path, capsys):
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    _drop_row_and_fix_the_count(payload)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    capsys.readouterr()

    assert _apply(path, sha) == 1

    assert queue.created == []
    assert catalog.loads == 1  # the dry run's read only
    out = capsys.readouterr().out
    assert "REFUSED" in out and f"not the approved {sha}" in out


def test_a_report_edited_and_pinned_again_is_still_refused(catalog, queue, tmp_path, capsys):
    path = tmp_path / "sweep.json"
    _dry_run(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    _retarget_row(payload)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    capsys.readouterr()

    assert _apply(path, report_store.sha256(path.read_bytes())) == 1

    assert queue.created == []
    assert catalog.loads == 1
    assert "edited" in capsys.readouterr().out


def test_a_forged_row_for_a_detailed_edition_is_never_queued(catalog, queue, tmp_path, capsys):
    """Past both hashes, the last gate: only an edition that is empty in the database at
    apply time is queued, so no report can make the fill replace stored details."""
    path = tmp_path / "sweep.json"
    _dry_run(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["planned"][0].update(
        edition_id=DETAILED_HARDCOVER.edition_id, work_id=DETAILED_HARDCOVER.work_id, format="hardcover"
    )
    payload["plan_sha256"] = sweep.plan_sha256(
        [_row(DETAILED_HARDCOVER), _row(EMPTY_AUDIOBOOK)],
    )
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    capsys.readouterr()

    assert _apply(path, report_store.sha256(path.read_bytes())) == 0

    assert queue.created == [_task(EMPTY_AUDIOBOOK)]
    assert f"{DETAILED_HARDCOVER.edition_id}  has details now" in capsys.readouterr().out


def test_apply_without_the_approved_hash_is_refused(catalog, queue, tmp_path, capsys):
    path = tmp_path / "sweep.json"
    _dry_run(path)
    capsys.readouterr()

    assert sweep.main(["--apply", "--report", str(path)]) == 1

    assert queue.created == []
    assert catalog.loads == 1
    assert "--expect-report-sha256" in capsys.readouterr().out


@pytest.mark.parametrize("unset", sorted(QUEUE_ENV))
@pytest.mark.parametrize("how", ["absent", "empty"])
def test_apply_refuses_when_the_queue_is_not_fully_configured(
    catalog, queue, tmp_path, capsys, monkeypatch, unset, how
):
    """Empty counts as missing: the runbook passes each setting as `-e NAME="$NAME"`, so one
    the operator did not export arrives empty instead of being filled from a .env file."""
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    if how == "absent":
        monkeypatch.delenv(unset)
    else:
        monkeypatch.setenv(unset, "")
    capsys.readouterr()

    assert _apply(path, sha) == 1

    assert queue.created == []
    assert catalog.loads == 1  # refused before the database is read
    out = capsys.readouterr().out
    assert "REFUSED" in out and unset in out
    assert "QUEUED" not in out


def test_apply_refuses_inside_an_eval_run_and_reaches_neither_the_queue_nor_the_recorder(
    catalog, queue, tmp_path, capsys
):
    """PR #307 review: an eval run replaces the fill enqueue so that nothing reaches prod's
    queue. An apply in such a process must not report fills as queued that only a recorder saw."""
    from agentic_librarian.evals import suite

    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    capsys.readouterr()

    with suite.recording_enrichment() as recorder:
        code = _apply(path, sha)

    assert code == 1
    assert queue.created == []
    assert recorder.completions == []
    assert recorder.calls == []
    assert catalog.loads == 1
    out = capsys.readouterr().out
    assert "REFUSED" in out and "replaced in this process" in out


@pytest.mark.parametrize(
    "error",
    [PermissionDenied("cloudtasks.tasks.create denied"), DeadlineExceeded("deadline of 5.0s exceeded")],
)
def test_apply_stops_at_the_first_enqueue_that_fails_and_says_what_was_queued(catalog, queue, tmp_path, capsys, error):
    """The row the run stopped on is not called "not queued": a request that timed out, or
    whose answer was lost, may have been accepted."""
    third = _edition(41, format="paperback")
    catalog.editions.append(third)
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    queue.succeed_first = 1
    queue.failures = [error]
    capsys.readouterr()

    assert _apply(path, sha) == 1

    # The second is the failed attempt; the third is never tried.
    assert queue.created == _tasks(EMPTY_EBOOK, EMPTY_AUDIOBOOK)
    out = capsys.readouterr().out
    assert f"STOPPED at edition {EMPTY_AUDIOBOOK.edition_id}" in out and error.message in out
    assert "QUEUED 1 of 3 planned fill(s)" in out
    assert f"MAY OR MAY NOT have been queued (the request failed): {EMPTY_AUDIOBOOK.edition_id}" in out
    assert f"NOT queued: {EMPTY_AUDIOBOOK.edition_id}" not in out
    assert f"NOT queued: {third.edition_id}" in out
    assert "Check the queue before running the apply again" in out


def test_a_limited_dry_run_makes_a_small_first_apply_and_the_next_dry_run_plans_the_rest(
    catalog, queue, tmp_path, capsys
):
    path = tmp_path / "canary.json"

    assert sweep.main(["--report", str(path), "--limit", "1"]) == 0

    out = capsys.readouterr().out
    assert "Limit: 1 (empty editions not planned this run: 1)" in out
    assert "Planned (a fill is queued for each): 1" in out
    sha = report_store.sha256(path.read_bytes())

    assert _apply(path, sha) == 0

    assert queue.created == [_task(EMPTY_EBOOK)]
    out = capsys.readouterr().out
    assert "QUEUED 1 of 1 planned fill(s)" in out
    assert "Empty now but not in the report (not queued): 1" in out
    assert EMPTY_AUDIOBOOK.edition_id in out

    catalog.editions[0] = replace(EMPTY_EBOOK, isbn_13="9780000003045")  # the canary's fill ran
    rest = tmp_path / "rest.json"
    sha = _dry_run(rest)

    payload = json.loads(rest.read_text(encoding="utf-8"))
    assert (payload["limit"], [row["edition_id"] for row in payload["planned"]]) == (None, [EMPTY_AUDIOBOOK.edition_id])
    assert _apply(rest, sha) == 0
    # Two applies of one fill each: each is the first of its own run, queued to run at once.
    assert queue.created == [_task(EMPTY_EBOOK), _task(EMPTY_AUDIOBOOK)]


@pytest.mark.parametrize("limit", ["0", "-3"])
def test_a_limit_must_be_a_positive_number(catalog, queue, tmp_path, capsys, limit):
    path = tmp_path / "sweep.json"

    assert sweep.main(["--report", str(path), "--limit", limit]) == 1

    assert not path.exists()
    assert catalog.loads == 0
    assert "--limit must be 1 or more" in capsys.readouterr().out


def test_a_limit_belongs_to_the_dry_run(catalog, queue, tmp_path, capsys):
    """The apply takes its plan from the report alone; a limit there would be a second, unreviewed cut."""
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    capsys.readouterr()

    assert _apply(path, sha, "--limit", "1") == 1

    assert queue.created == []
    assert catalog.loads == 1
    assert "--limit is for a dry run only" in capsys.readouterr().out


def test_a_dry_run_never_overwrites_a_report(catalog, queue, tmp_path, capsys):
    path = tmp_path / "sweep.json"
    _dry_run(path)
    reviewed = path.read_bytes()
    catalog.editions.clear()
    capsys.readouterr()

    assert sweep.main(["--report", str(path)]) == 1

    assert path.read_bytes() == reviewed
    assert "already exists" in capsys.readouterr().out


def test_a_report_from_another_database_is_refused_unless_the_operator_names_it(catalog, queue, tmp_path, capsys):
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    catalog.host = "127.0.0.1"
    capsys.readouterr()

    assert _apply(path, sha) == 1

    assert queue.created == []
    assert catalog.loads == 1
    assert f"--accept-report-database '{DATABASE}'" in capsys.readouterr().out

    # Naming the database the apply is connected to, or any other value, is not naming the report's.
    assert _apply(path, sha, "--accept-report-database", "127.0.0.1:5432/catalog") == 1
    assert _apply(path, sha, "--accept-report-database", "db.example:5432/other") == 1
    assert queue.created == []
    assert catalog.loads == 1
    capsys.readouterr()

    assert _apply(path, sha, "--accept-report-database", DATABASE) == 0

    assert queue.created == _tasks(EMPTY_EBOOK, EMPTY_AUDIOBOOK)


def test_a_dry_run_refuses_the_flags_that_belong_to_an_apply(catalog, queue, tmp_path, capsys):
    path = tmp_path / "sweep.json"

    assert sweep.main(["--report", str(path), "--expect-report-sha256", "0" * 64]) == 1

    assert not path.exists()
    assert catalog.loads == 0
    assert "for --apply only" in capsys.readouterr().out


def test_the_tool_only_runs_against_postgres(catalog, queue, tmp_path, capsys, monkeypatch):
    engine = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"), dispose=lambda: None)
    monkeypatch.setattr(sweep, "DatabaseManager", lambda: SimpleNamespace(engine=engine))
    path = tmp_path / "sweep.json"

    assert sweep.main(["--report", str(path)]) == 1

    assert not path.exists()
    assert catalog.loads == 0
    assert "PostgreSQL" in capsys.readouterr().out


# --- the apply spaces its fills (GH #304, the sweep of 2026-12-25) --------------------------------
#
# 35 fills queued at once ran four at a time, each asking Hardcover two or three times, and
# Hardcover, which allows 60 requests a minute on a key the app shares, answered 429 to nine
# requests. The apply now gives each task its own start time and Cloud Tasks holds it till then.


def _three_empty(catalog) -> tuple[sweep.EditionState, sweep.EditionState, sweep.EditionState]:
    third = _edition(41, format="paperback")
    catalog.editions.append(third)
    return EMPTY_EBOOK, EMPTY_AUDIOBOOK, third


def test_the_apply_gives_each_fill_its_own_start_time_and_says_when_the_last_one_runs(
    catalog, queue, clock, tmp_path, capsys
):
    editions = _three_empty(catalog)
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    capsys.readouterr()
    clock.reads = 0

    assert _apply(path, sha) == 0

    # The first is the app's own task, with no schedule; the others are that task and a time.
    assert queue.created == [_task(editions[0]), _task(editions[1], after=30), _task(editions[2], after=60)]
    assert [set(task) for _parent, task in queue.created] == [
        {"http_request"},
        {"http_request", "schedule_time"},
        {"http_request", "schedule_time"},
    ]
    assert clock.reads == 1  # one reading: every time is counted from the same moment
    out = capsys.readouterr().out
    plan = out[: out.index("QUEUED")]
    assert (
        "Schedule: one fill every 30 s (--interval-seconds), the first at once (2026-12-25T02:09:00Z), "
        "the last of 3 at 2026-12-25T02:10:00Z (1 min 0 s later)." in plan
    )
    assert "Hardcover requests a minute at this interval: about 4, at the worst 42; its limit is 60" in plan
    assert f"  {editions[0].edition_id}  work {editions[0].work_id}  ebook  runs at once" in out
    assert f"  {editions[1].edition_id}  work {editions[1].work_id}  audiobook  runs at 2026-12-25T02:09:30Z" in out
    assert f"  {editions[2].edition_id}  work {editions[2].work_id}  paperback  runs at 2026-12-25T02:10:00Z" in out
    closing = out[out.index("QUEUED") :]
    assert "is still empty until its fill has run" in closing
    assert "until the queue lists no complete-edition task" in closing


def test_the_interval_is_the_operators_to_set_on_the_apply(catalog, queue, tmp_path, capsys):
    editions = _three_empty(catalog)
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    capsys.readouterr()

    assert _apply(path, sha, "--interval-seconds", "10") == 0

    assert queue.created == _tasks(*editions, interval=10)
    out = capsys.readouterr().out
    assert "Schedule: one fill every 10 s (--interval-seconds)" in out
    assert "the last of 3 at 2026-12-25T02:09:20Z (20 s later)." in out
    assert "Hardcover requests a minute at this interval: about 12, at the worst 126; its limit is 60" in out


def test_an_apply_with_nothing_left_to_queue_schedules_nothing(catalog, queue, tmp_path, capsys):
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    catalog.editions[0] = replace(EMPTY_EBOOK, isbn_13="9780000003045")
    catalog.editions[1] = replace(EMPTY_AUDIOBOOK, audio_minutes=540, narrators=1)
    capsys.readouterr()

    assert _apply(path, sha) == 0

    assert queue.created == []
    out = capsys.readouterr().out
    assert "Schedule: nothing to queue." in out
    assert "QUEUED 0 of 0 planned fill(s)" in out


def test_a_stopped_apply_says_when_the_fills_it_did_queue_will_run(catalog, queue, tmp_path, capsys):
    editions = _three_empty(catalog)
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    queue.succeed_first = 2
    queue.failures = [PermissionDenied("cloudtasks.tasks.create denied")]
    capsys.readouterr()

    assert _apply(path, sha) == 1

    assert queue.created == _tasks(*editions)  # the third is the failed attempt
    out = capsys.readouterr().out
    assert "QUEUED 2 of 3 planned fill(s)" in out
    assert f"  {editions[1].edition_id}  work {editions[1].work_id}  audiobook  runs at 2026-12-25T02:09:30Z" in out
    assert f"MAY OR MAY NOT have been queued (the request failed): {editions[2].edition_id}" in out


def test_the_dry_run_says_how_long_its_plan_takes_to_run(catalog, queue, tmp_path, capsys):
    _three_empty(catalog)

    assert sweep.main(["--report", str(tmp_path / "default.json")]) == 0

    out = capsys.readouterr().out
    assert (
        "Pacing: an apply starts one fill every 30 s (--interval-seconds); "
        "the last of 3 starts 1 min 0 s after the first." in out
    )
    assert "Hardcover requests a minute at this interval: about 4, at the worst 42; its limit is 60" in out

    assert sweep.main(["--report", str(tmp_path / "slower.json"), "--interval-seconds", "45"]) == 0

    assert "one fill every 45 s (--interval-seconds); the last of 3 starts 1 min 30 s after the first." in (
        capsys.readouterr().out
    )
    assert queue.created == []


def test_a_dry_run_that_plans_nothing_has_no_pacing_to_state(catalog, queue, tmp_path, capsys):
    catalog.editions[:] = [DETAILED_HARDCOVER]

    assert sweep.main(["--report", str(tmp_path / "sweep.json")]) == 0

    out = capsys.readouterr().out
    assert "Planned (a fill is queued for each): 0" in out
    assert "Pacing:" not in out and "Hardcover requests" not in out


def test_the_interval_is_not_part_of_the_report(catalog, queue, tmp_path):
    """The reviewed report, and so its SHA-256, is what it was: the gate is unchanged."""
    default, slower = tmp_path / "default.json", tmp_path / "slower.json"

    assert sweep.main(["--report", str(default)]) == 0
    assert sweep.main(["--report", str(slower), "--interval-seconds", "45"]) == 0

    assert default.read_bytes() == slower.read_bytes()
    payload = json.loads(default.read_text(encoding="utf-8"))
    assert payload["format_version"] == 1
    assert payload["generated_at"] == NOW.isoformat()
    assert not [key for key in payload if "interval" in key or "schedule" in key]


@pytest.mark.parametrize("interval", ["0", "-30", "1", "9"])
@pytest.mark.parametrize("mode", ["dry_run", "apply"])
def test_an_interval_under_ten_seconds_is_refused(catalog, queue, tmp_path, capsys, interval, mode):
    """Ten seconds is the shortest interval a sweep has gone through at (by hand, 2026-12-25):
    12 Hardcover requests a minute as usual. It is also the longest one enqueue can take, so
    no fill's start time is past when its task is made. The interval is not in the reviewed
    report, so the tool itself is the only check on it."""
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    capsys.readouterr()

    if mode == "apply":
        code = _apply(path, sha, "--interval-seconds", interval)
    else:
        code = sweep.main(["--report", str(tmp_path / "second.json"), "--interval-seconds", interval])

    assert code == 1
    assert queue.created == []
    assert catalog.loads == 1  # the first dry run's read only
    assert not (tmp_path / "second.json").exists()
    assert "--interval-seconds must be 10 or more" in capsys.readouterr().out


def test_ten_seconds_is_the_shortest_interval_and_no_shorter_than_one_enqueue_can_take():
    assert sweep.MIN_INTERVAL_SECONDS == 10
    assert sweep.MIN_INTERVAL_SECONDS >= tasks.COMPLETION_ENQUEUE_ATTEMPTS * tasks.COMPLETION_ENQUEUE_TIMEOUT_SECONDS


# The schedule is absolute times, and Cloud Tasks reads them on Google's clock. The apply runs
# in a container under WSL, whose clock falls behind after the host has slept: counted from
# that clock, the first fills' times would already be past and Cloud Tasks would run them
# together, as on 2026-12-25. The database's clock (Cloud SQL in prod) is read with the rows.


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.parametrize(
    ("database_ahead", "note"),
    [
        pytest.param(timedelta(minutes=5), True, id="this_machine_is_five_minutes_behind"),
        pytest.param(timedelta(seconds=11), True, id="eleven_seconds_behind"),
        pytest.param(timedelta(seconds=3), False, id="three_seconds_behind"),
    ],
)
def test_the_schedule_is_counted_from_the_databases_clock_when_this_machines_is_behind(
    catalog, queue, tmp_path, capsys, database_ahead, note
):
    editions = _three_empty(catalog)
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    catalog.database_now = NOW + database_ahead
    capsys.readouterr()

    assert _apply(path, sha) == 0

    start = NOW + database_ahead
    late = int(database_ahead.total_seconds())
    assert queue.created == [
        _task(editions[0]),
        _task(editions[1], after=late + 30),
        _task(editions[2], after=late + 60),
    ]
    out = capsys.readouterr().out
    last = start + timedelta(seconds=60)
    assert f"the first at once ({_stamp(start)}), the last of 3 at {_stamp(last)}" in out
    assert ("NOTE: this machine's clock (2026-12-25T02:09:00Z)" in out) is note
    if note:
        assert f"and the database's ({_stamp(start)}) differ" in out
        assert "counted from the later one" in out


def test_a_database_clock_in_another_zone_is_still_printed_and_sent_as_utc(catalog, queue, tmp_path, capsys):
    editions = _three_empty(catalog)
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    # The same instant as NOW + 5 min, as a session in UTC+2 gives it.
    catalog.database_now = (NOW + timedelta(minutes=5)).astimezone(timezone(timedelta(hours=2)))
    capsys.readouterr()

    assert _apply(path, sha) == 0

    assert queue.created == [_task(editions[0]), _task(editions[1], after=330), _task(editions[2], after=360)]
    assert [task["schedule_time"].utcoffset() for _parent, task in queue.created[1:]] == [timedelta(0)] * 2
    out = capsys.readouterr().out
    assert "and the database's (2026-12-25T02:14:00Z) differ" in out
    assert "the first at once (2026-12-25T02:14:00Z), the last of 3 at 2026-12-25T02:15:00Z" in out


def test_a_clock_that_is_ahead_of_the_databases_only_delays_the_schedule_and_is_noted(catalog, queue, tmp_path, capsys):
    editions = _three_empty(catalog)
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    catalog.database_now = NOW - timedelta(hours=1)
    capsys.readouterr()

    assert _apply(path, sha) == 0

    assert queue.created == _tasks(*editions)
    out = capsys.readouterr().out
    assert "NOTE: this machine's clock (2026-12-25T02:09:00Z) and the database's (2026-12-25T01:09:00Z) differ" in out


def test_without_a_database_clock_the_schedule_is_counted_from_this_machines(catalog, queue, tmp_path, capsys):
    editions = _three_empty(catalog)
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    catalog.database_now = None
    capsys.readouterr()

    assert _apply(path, sha) == 0

    assert queue.created == _tasks(*editions)
    assert "NOTE: this machine's clock" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (0, "0 s"),
        (30, "30 s"),
        (60, "1 min 0 s"),
        (1020, "17 min 0 s"),
        (3600, "1 h 0 min 0 s"),
        (5430, "1 h 30 min 30 s"),
    ],
)
def test_a_span_is_written_in_hours_minutes_and_seconds(seconds, text):
    assert sweep.span(seconds) == text


def test_the_default_interval_keeps_the_sweep_under_hardcovers_limit_even_at_its_worst():
    """The arithmetic the default stands on, pinned to the constants it is made of."""
    assert sweep.DEFAULT_INTERVAL_SECONDS == 30
    assert sweep.HARDCOVER_REQUESTS_PER_MINUTE == 60
    assert sweep.FILL_USUAL_HARDCOVER_REQUESTS == 2  # one search, one book request
    # Two searches (GH #230) and up to five book requests (below), under each of up to three credits.
    assert sweep.FILL_WORST_HARDCOVER_REQUESTS == two_phase.MAX_AUTHOR_CREDITS_ASKED * (2 + 5) == 21
    # Two fills start a minute: 4 requests as usual, 42 at the worst, of the 60 the app shares.
    assert sweep.hardcover_requests_per_minute(sweep.DEFAULT_INTERVAL_SECONDS) == (4, 42)
    # While Hardcover is refusing: a fill's six deliveries each end at one request, sent four
    # times by the HTTP retry. Two fills a minute: 48 sends a minute, still under the 60.
    runs = internal.EDITION_FILL_GIVE_UP_AFTER_RETRIES + 1
    sends = metadata_scout._API_RETRY.total + 1
    assert (runs, sends, 2 * runs * sends) == (6, 4, 48)
    # The sweep of 2026-12-25, one every 10 s by hand, went through: 12 as usual.
    assert sweep.hardcover_requests_per_minute(10) == (12, 126)


@pytest.mark.parametrize(("audio", "requests"), [(True, 5), (False, 3)])
def test_hardcover_is_asked_for_one_book_at_most_five_times(monkeypatch, audio, requests):
    """The "five" above, from the scout itself: a book query Hardcover refuses is asked again
    with fewer parts, five times in all for an audiobook and three for any other format."""
    scout = HardcoverScout(api_key="k")
    sent = []
    monkeypatch.setattr(
        scout, "_make_request", lambda *args, **kwargs: sent.append(args) or {"errors": [{"message": "refused"}]}
    )

    assert scout._fetch_book(7, audio=audio) is None

    assert len(sent) == requests
