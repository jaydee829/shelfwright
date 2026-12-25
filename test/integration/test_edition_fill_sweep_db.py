"""GH #304 sweep against real Postgres, driven the way the operator runs it: a dry run
through the CLI entry point writes the report, then `--apply --report <that file>
--expect-report-sha256 <its hash>` consumes it. Cloud Tasks is replaced at its client, so the
tasks are the ones the app's own enqueue builds.

The tool only reads: every test compares every table it reads, whole, before and after."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from sqlalchemy import create_engine, text

from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import Edition, Narrator, ReadingHistory, ToRead, Work
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import tasks, two_phase
from agentic_librarian.etl import edition_fill_sweep as sweep
from agentic_librarian.etl import report_store
from test.integration.toread_helpers import OTHER_USER_EMAIL, make_user, make_work

pytestmark = pytest.mark.db_integration

ME = DEFAULT_USER_ID
QUEUE = "projects/p/locations/us-central1/queues/librarian-enrich"
BASE = "https://librarian.example.run.app"
INVOKER = "enrich-invoker@p.iam.gserviceaccount.com"
THIRD_READER_EMAIL = "third-reader@example.test"
TABLES = ("editions", "works", "reading_history", "to_read", "edition_narrators", "narrators", "work_contributors")
HARDCOVER_DETAILS = {"isbn_13": "9780000003041", "page_count": 412, "publication_date": date(2021, 3, 4)}


@pytest.fixture
def engine(db_url):
    eng = create_engine(db_url)
    yield eng
    eng.dispose()


# The moment the tool reads its own clock at. The apply counts every fill's start time from
# the LATER of that clock and the database's; this one is later than any real database's, so
# the expected times do not depend on when the tests run.
NOW = datetime(2099, 1, 1, 0, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _operator_env(monkeypatch, db_url):
    """The tool finds its database the way an operator's shell gives it: DATABASE_URL."""
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setattr(sweep, "_now", lambda: NOW)


class _FakeClient:
    def __init__(self):
        self.created: list[tuple] = []

    def create_task(self, *, parent, task, **options):
        self.created.append((parent, task))
        return object()


@pytest.fixture
def queue(monkeypatch):
    """The four queue settings of an operator's shell, and a recorder for the client. Set
    here, in a requested fixture, so they follow conftest's removal of CLOUD_TASKS_QUEUE."""
    monkeypatch.setenv("CLOUD_TASKS_QUEUE", QUEUE)
    monkeypatch.setenv("ENRICH_TARGET_BASE_URL", BASE)
    monkeypatch.setenv("ENRICH_INVOKER_SA", INVOKER)
    monkeypatch.setenv("ENRICH_OIDC_AUDIENCE", BASE)
    client = _FakeClient()
    monkeypatch.setattr(tasks, "_client", lambda: client)
    return client


def _seed(db_url) -> dict[str, str]:
    """Edition ids by key, and `work:<key>` for each edition's work. Only the four keys
    starting `planned_` are editions the tool may queue."""
    manager = DatabaseManager(db_url)
    ids: dict[str, str] = {}
    with manager.get_session() as s:
        second = make_user(s)
        third = make_user(s, THIRD_READER_EMAIL)
        ids["reader:second"], ids["reader:third"] = str(second), str(third)

        def edition(key: str, work_id: UUID, fmt: str | None, **details) -> Edition:
            row = Edition(work_id=work_id, format=fmt, **details)
            s.add(row)
            s.flush()
            ids[key], ids[f"work:{key}"] = str(row.id), str(work_id)
            return row

        def read(row: Edition, user_id: UUID = ME, on: date = date(2024, 5, 1)) -> None:
            s.add(ReadingHistory(edition_id=row.id, user_id=user_id, date_completed=on))

        def to_read(work_id: UUID, fmt: str, user_id: UUID, state: str = "reading") -> None:
            s.add(ToRead(user_id=user_id, work_id=work_id, source="reader", state=state, format=fmt))

        def narrated_by(row: Edition, name: str) -> None:
            narrator = Narrator(name=name)
            s.add(narrator)
            s.flush()
            row.narrators.append(narrator)

        # One work, three editions: an empty one two readers have in their history (one of
        # them twice), an empty one a third reader is reading now, and a detailed one.
        salt = make_work(s, "The Salt Cartographer", "Ines Varga")
        ebook = edition("planned_salt_ebook", salt, "ebook")
        read(ebook)
        read(ebook, on=date(2025, 1, 1))
        read(ebook, second)
        edition("planned_salt_audiobook", salt, "audiobook")
        to_read(salt, "audiobook", third)
        read(edition("detailed_hardcover", salt, "hardcover", **HARDCOVER_DETAILS), second, date(2023, 2, 2))

        # Only a date, which the fill never replaces: still planned.
        orchard = make_work(s, "Clockwork Orchard", "Tomas Brandt")
        read(edition("planned_dated_paperback", orchard, "paperback", publication_date=date(2019, 6, 1)))

        # Empty but for a narrator, which the fill only adds to: still planned.
        ledger = make_work(s, "A Ledger of Small Storms", "Odile Marsh")
        narrated = edition("planned_narrated_audiobook", ledger, "audiobook")
        narrated_by(narrated, "Mara Okafor")
        read(narrated)

        # Report only: an audiobook with details and no narrator.
        lighthouse = make_work(s, "The Invented Lighthouse", "Per Lindqvist")
        read(edition("narratorless_audiobook", lighthouse, "audiobook", isbn_13="9780000003042", audio_minutes=600))
        # A hardcover with no date, and an ebook with an ISBN and no pages: counted, not listed.
        undated = edition("undated_hardcover", lighthouse, "hardcover", isbn_13="9780000003046", page_count=200)
        read(undated, second)
        read(edition("isbn_only_ebook", lighthouse, "ebook", isbn_13="9780000003043"), third)

        # Report only: empty, and its work has no Author credit.
        almanac = Work(title="Uncredited Almanac")
        s.add(almanac)
        s.flush()
        read(edition("unfillable_no_author", almanac.id, "ebook"))

        # Empty, and no reader chose it: a saved entry and a removed one do not count.
        harbor = make_work(s, "Quiet Harbor", "Lena Fischer")
        edition("unchosen_empty_ebook", harbor, "ebook")
        to_read(harbor, "ebook", ME, state="saved")
        to_read(harbor, "hardcover", second, state="removed")

        # Report only: two readers are reading it as an audiobook and it has no such edition.
        engine_work = make_work(s, "Tidewater Engine", "Sunniva Aas")
        edition("ebook_beside_the_gap", engine_work, "ebook", isbn_13="9780000003047", page_count=350)
        to_read(engine_work, "audiobook", ME)
        to_read(engine_work, "audiobook", second)
        ids["work:gap"] = str(engine_work)
    manager.engine.dispose()
    return ids


# In the report's order: by title, then work, format and edition id.
PLANNED = ("planned_narrated_audiobook", "planned_dated_paperback", "planned_salt_audiobook", "planned_salt_ebook")
FORMATS = {
    "planned_narrated_audiobook": "audiobook",
    "planned_dated_paperback": "paperback",
    "planned_salt_audiobook": "audiobook",
    "planned_salt_ebook": "ebook",
}


def _tables(engine) -> dict[str, list[tuple]]:
    """Every column of every row of every table the tool reads."""
    with engine.connect() as connection:
        return {
            name: sorted(
                (tuple(sorted((key, repr(value)) for key, value in row.items())))
                for row in connection.execute(text(f"SELECT * FROM {name}")).mappings()
            )
            for name in TABLES
        }


def _task(ids: dict[str, str], key: str, *, after: int | None = None) -> tuple:
    task = {
        "http_request": {
            "http_method": "POST",
            "url": f"{BASE}/internal/complete-edition/{ids[f'work:{key}']}?format={FORMATS[key]}",
            "oidc_token": {"service_account_email": INVOKER, "audience": BASE},
        }
    }
    if after is not None:
        task["schedule_time"] = NOW + timedelta(seconds=after)
    return (QUEUE, task)


def _tasks(ids: dict[str, str], keys) -> list[tuple]:
    """One apply's tasks (GH #304): the first is the app's own task and runs at once; each
    later one carries a start time, the default interval after the one before."""
    return [_task(ids, key, after=index * sweep.DEFAULT_INTERVAL_SECONDS or None) for index, key in enumerate(keys)]


def _dry_run(path: Path) -> str:
    assert sweep.main(["--report", str(path)]) == 0
    return report_store.sha256(path.read_bytes())


def _apply(path: Path, sha: str) -> int:
    return sweep.main(["--apply", "--report", str(path), "--expect-report-sha256", sha])


def _execute(engine, sql: str, **params) -> None:
    with engine.begin() as connection:
        connection.execute(text(sql), params)


# --- the dry run ----------------------------------------------------------------------------------


def test_dry_run_lists_each_class_and_changes_nothing(db_url, engine, queue, tmp_path):
    ids = _seed(db_url)
    before = _tables(engine)
    path = tmp_path / "sweep.json"

    _dry_run(path)

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert [(row["edition_id"], row["work_id"], row["format"]) for row in payload["planned"]] == [
        (ids[key], ids[f"work:{key}"], FORMATS[key]) for key in PLANNED
    ]
    by_key = dict(zip(PLANNED, payload["planned"], strict=True))
    assert by_key["planned_salt_ebook"] == {
        "class": "empty",
        "edition_id": ids["planned_salt_ebook"],
        "work_id": ids["work:planned_salt_ebook"],
        "title": "The Salt Cartographer",
        "format": "ebook",
        "missing": ["isbn", "pages", "date"],
        "narrators": 0,
        "has_date": False,
        "readers_with_history": 2,  # three history rows, two readers
        "readers_reading_now": 0,
    }
    assert (
        by_key["planned_salt_audiobook"]["missing"],
        by_key["planned_salt_audiobook"]["readers_with_history"],
        by_key["planned_salt_audiobook"]["readers_reading_now"],
    ) == (["isbn", "length", "date", "narrators"], 0, 1)
    assert by_key["planned_dated_paperback"]["missing"] == ["isbn", "pages"]
    assert by_key["planned_narrated_audiobook"]["missing"] == ["isbn", "length", "date"]
    # What each planned edition already holds, which a fill keeps (the date) or adds to (the narrator).
    assert {key: (row["narrators"], row["has_date"]) for key, row in by_key.items()} == {
        "planned_narrated_audiobook": (1, False),
        "planned_dated_paperback": (0, True),
        "planned_salt_audiobook": (0, False),
        "planned_salt_ebook": (0, False),
    }
    assert (payload["limit"], payload["not_planned_this_run"]) == (None, [])
    assert payload["report_only"] == {
        "audiobook_without_narrator": [
            {
                "edition_id": ids["narratorless_audiobook"],
                "work_id": ids["work:narratorless_audiobook"],
                "title": "The Invented Lighthouse",
                "format": "audiobook",
                "missing": ["date", "narrators"],
                "a_fill_could_replace": ["isbn", "length"],
                "readers_with_history": 1,
                "readers_reading_now": 0,
            }
        ],
        "empty_unfillable": [
            {
                "edition_id": ids["unfillable_no_author"],
                "work_id": ids["work:unfillable_no_author"],
                "title": "Uncredited Almanac",
                "format": "ebook",
                "reason": "the work has no Author credit",
                "readers_with_history": 1,
                "readers_reading_now": 0,
            }
        ],
        "reading_format_without_edition": [
            {"work_id": ids["work:gap"], "title": "Tidewater Engine", "format": "audiobook", "readers": 2}
        ],
    }
    assert payload["summary"] == {
        # The eight editions with history, and the one being read now.
        "reader_chosen_editions": 9,
        "planned": 4,
        "planned_by_format": {"audiobook": 2, "ebook": 1, "paperback": 1},
        "planned_audiobooks": 2,
        "not_planned_this_run": 0,
        "audiobook_without_narrator": 1,
        "empty_unfillable": 1,
        "reading_format_without_edition": 1,
        "detailed_with_gaps_not_planned": 2,  # the hardcover with no date, the ebook with only an ISBN
    }
    listed = json.dumps(payload)
    for key in (
        "unchosen_empty_ebook",
        "ebook_beside_the_gap",
        "detailed_hardcover",
        "undated_hardcover",
        "isbn_only_ebook",
    ):
        assert ids[key] not in listed
    for reader in (str(ME), ids["reader:second"], ids["reader:third"], OTHER_USER_EMAIL, THIRD_READER_EMAIL):
        assert reader not in listed  # readers are counted, never named
    assert queue.created == []
    assert _tables(engine) == before


# --- the round trip -------------------------------------------------------------------------------


def test_apply_queues_exactly_the_planned_fills_and_writes_nothing(db_url, engine, queue, tmp_path, capsys):
    ids = _seed(db_url)
    before = _tables(engine)
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)

    assert _apply(path, sha) == 0

    assert queue.created == _tasks(ids, PLANNED)
    out = capsys.readouterr().out
    assert "QUEUED 4 of 4 planned fill(s)" in out
    assert "the first at once (2099-01-01T00:00:00Z), the last of 4 at 2099-01-01T00:01:30Z (1 min 30 s later)" in out
    assert _tables(engine) == before


def test_a_limited_dry_run_plans_the_first_editions_and_its_apply_queues_only_those(
    db_url, engine, queue, tmp_path, capsys
):
    ids = _seed(db_url)
    before = _tables(engine)
    path = tmp_path / "canary.json"

    assert sweep.main(["--report", str(path), "--limit", "2"]) == 0

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["limit"] == 2
    assert [row["edition_id"] for row in payload["planned"]] == [ids[key] for key in PLANNED[:2]]
    assert [row["edition_id"] for row in payload["not_planned_this_run"]] == [ids[key] for key in PLANNED[2:]]
    assert (payload["summary"]["planned"], payload["summary"]["not_planned_this_run"]) == (2, 2)

    assert _apply(path, report_store.sha256(path.read_bytes())) == 0

    assert queue.created == _tasks(ids, PLANNED[:2])
    out = capsys.readouterr().out
    assert "QUEUED 2 of 2 planned fill(s)" in out
    assert "Empty now but not in the report (not queued): 2" in out
    assert _tables(engine) == before


def test_drift_between_dry_run_and_apply_only_ever_shrinks_what_is_queued(db_url, engine, queue, tmp_path, capsys):
    ids = _seed(db_url)
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    # Another fill landed on one planned edition; a reader's history on another is gone; and a
    # reader logged a read on the empty edition nobody had chosen at the dry run.
    _execute(engine, "UPDATE editions SET isbn_13 = '9780000003048' WHERE id = :id", id=ids["planned_salt_ebook"])
    _execute(engine, "DELETE FROM reading_history WHERE edition_id = :id", id=ids["planned_dated_paperback"])
    _execute(
        engine,
        "INSERT INTO reading_history (id, edition_id, user_id, date_completed) "
        "VALUES (gen_random_uuid(), :id, :user, '2026-12-01')",
        id=ids["unchosen_empty_ebook"],
        user=str(ME),
    )
    before = _tables(engine)

    assert _apply(path, sha) == 0

    assert queue.created == _tasks(ids, ["planned_narrated_audiobook", "planned_salt_audiobook"])
    out = capsys.readouterr().out
    assert "QUEUED 2 of 2 planned fill(s)" in out
    assert "Dropped as stale: 2" in out
    assert f"{ids['planned_salt_ebook']}  has details now" in out
    assert f"{ids['planned_dated_paperback']}  is no longer an edition a reader has chosen" in out
    assert "Empty now but not in the report (not queued): 1" in out
    assert ids["unchosen_empty_ebook"] in out
    assert _tables(engine) == before


def test_the_queued_tasks_fill_the_reviewed_editions_and_a_second_apply_queues_nothing(
    db_url, engine, queue, tmp_path, monkeypatch, capsys
):
    """Each queued task names its edition the way the pass looks it up (work id and stored
    format): run for real, the pass finds every planned edition and fills it. The detailed
    editions are as they were, and the same report applied again finds nothing left to queue."""
    ids = _seed(db_url)
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    assert _apply(path, sha) == 0
    manager = DatabaseManager(db_url)
    monkeypatch.setattr(two_phase, "db_manager", manager)
    monkeypatch.setattr(two_phase, "_request_style_scout", lambda work_id: None)
    scouted: list[tuple] = []

    class _Completion:
        def enrich(self, title, author, format="Paperback", **kwargs):
            scouted.append((title, format))
            found = {"isbn_13": f"97811110000{len(scouted):02d}", "source_priority": ["HardcoverScout"]}
            found["audio_minutes" if format == "audiobook" else "page_count"] = 500 + len(scouted)
            return found

    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: _Completion())

    for _parent, task in queue.created:
        url = urlsplit(task["http_request"]["url"])
        work_id = UUID(url.path.rsplit("/", 1)[1])
        assert two_phase.complete_edition(work_id, parse_qs(url.query)["format"][0]) == "done"
    manager.engine.dispose()

    assert scouted == [
        ("A Ledger of Small Storms", "audiobook"),
        ("Clockwork Orchard", "paperback"),
        ("The Salt Cartographer", "audiobook"),
        ("The Salt Cartographer", "ebook"),
    ]
    with engine.connect() as connection:
        rows = {
            str(row.id): row
            for row in connection.execute(
                text("SELECT id, isbn_13, page_count, audio_minutes, publication_date FROM editions")
            )
        }
    filled = {key: rows[ids[key]] for key in PLANNED}
    assert [(row.isbn_13, row.page_count, row.audio_minutes) for row in filled.values()] == [
        ("9781111000001", None, 501),
        ("9781111000002", 502, None),
        ("9781111000003", None, 503),
        ("9781111000004", 504, None),
    ]
    assert filled["planned_dated_paperback"].publication_date == date(2019, 6, 1)  # its own date, kept
    hardcover = rows[ids["detailed_hardcover"]]
    assert (hardcover.isbn_13, hardcover.page_count, hardcover.publication_date) == tuple(HARDCOVER_DETAILS.values())
    narratorless = rows[ids["narratorless_audiobook"]]
    assert (narratorless.isbn_13, narratorless.audio_minutes) == ("9780000003042", 600)
    assert rows[ids["isbn_only_ebook"]].isbn_13 == "9780000003043"
    assert rows[ids["unchosen_empty_ebook"]].isbn_13 is None

    before = _tables(engine)
    capsys.readouterr()

    assert _apply(path, sha) == 0

    assert len(queue.created) == 4  # the first apply's four, and no more
    out = capsys.readouterr().out
    assert "QUEUED 0 of 0 planned fill(s)" in out
    assert "Dropped as stale: 4" in out
    assert _tables(engine) == before

    again = tmp_path / "after.json"
    _dry_run(again)
    assert json.loads(again.read_text(encoding="utf-8"))["planned"] == []


def test_the_read_runs_in_a_transaction_postgres_refuses_to_write_in(db_url, engine, monkeypatch):
    ids = _seed(db_url)
    seen: list[str] = []
    real = sweep.read_snapshot

    def _probe(connection):
        seen.append(connection.execute(text("SHOW transaction_read_only")).scalar())
        seen.append(connection.execute(text("SHOW transaction_isolation")).scalar())
        return real(connection)

    def _probe_with_clock(connection):
        seen.append(connection.execute(text("SELECT now()")).scalar())
        return _probe(connection)

    monkeypatch.setattr(sweep, "read_snapshot", _probe_with_clock)

    snapshot = sweep.load_snapshot(engine)

    # The clock the apply counts its schedule from is Postgres' own, with its zone: inside one
    # transaction `now()` does not move, so the probe's reading is the snapshot's.
    transaction_began = seen.pop(0)
    assert snapshot.read_at == transaction_began
    assert snapshot.read_at.tzinfo is not None
    assert seen == ["on", "repeatable read"]
    assert {e.edition_id for e in snapshot.editions if sweep.classify(e) == sweep.EMPTY} == {
        ids[key] for key in PLANNED
    }


def test_a_machine_clock_that_is_behind_does_not_put_the_schedule_in_the_past(
    db_url, engine, queue, tmp_path, monkeypatch, capsys
):
    """GH #304: the apply runs in a container whose clock can lag. Start times counted from
    it would already be past for Cloud Tasks, which would run those fills together. They are
    counted from the database's clock when that is the later one."""
    ids = _seed(db_url)
    path = tmp_path / "sweep.json"
    sha = _dry_run(path)
    monkeypatch.setattr(sweep, "_now", lambda: datetime(2000, 1, 1, tzinfo=UTC))
    snapshots = []
    real = sweep.load_snapshot

    def _load(engine_):
        snapshots.append(real(engine_))
        return snapshots[-1]

    monkeypatch.setattr(sweep, "load_snapshot", _load)
    before = _tables(engine)
    capsys.readouterr()

    assert _apply(path, sha) == 0

    (snapshot,) = snapshots
    database_now = snapshot.read_at
    assert database_now.year > 2000
    scheduled = [task.get("schedule_time") for _parent, task in queue.created]
    assert scheduled == [None, *(database_now + timedelta(seconds=30 * index) for index in range(1, len(PLANNED)))]
    assert [task["http_request"] for _parent, task in queue.created] == [
        _task(ids, key)[1]["http_request"] for key in PLANNED
    ]
    out = capsys.readouterr().out
    assert "NOTE: this machine's clock (2000-01-01T00:00:00Z) and the database's" in out
    assert "counted from the later one" in out
    assert _tables(engine) == before
