"""GH #304 against real Postgres: a format a reader chooses gets its edition, and the fill
for that edition is queued exactly once.

The case from the issue, through both doors (the To Read list's Start reading route and the
Librarian's `update_reading_status`): a work added as an ebook is started as an audiobook.
And a read logged in a format the work did not have, through every door that logs one.

Each test asserts every table the action touches (`to_read`, `editions` column by column,
`edition_narrators`, `reading_history`) and the queued task's arguments. Cloud Tasks is
replaced at the one seam the new paths queue through (`edition_fill.enqueue_edition_completion`)."""

from __future__ import annotations

from datetime import date
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy import text as sa_text

from agentic_librarian.api import auth
from agentic_librarian.api import main as api_main
from agentic_librarian.api import to_read as api
from agentic_librarian.core.formats import canonical_format
from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID, as_user
from agentic_librarian.db.models import (
    Author,
    Edition,
    ImportJob,
    ImportRow,
    Narrator,
    ReadingHistory,
    ToRead,
    WorkContributor,
    edition_narrators,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import edition_fill, two_phase
from agentic_librarian.imports import worker
from agentic_librarian.mcp import server as mcp_server
from agentic_librarian.scouts import metadata_scout as md_scout
from agentic_librarian.scouts.errors import SourceUnavailableError
from agentic_librarian.toread import service
from test.integration.toread_helpers import history_count, make_user, make_work

pytestmark = pytest.mark.db_integration

ME = DEFAULT_USER_ID
TITLE, AUTHOR = "The Salt Cartographer", "Ines Varga"
ISBN = "9781234567897"
EMPTY = {"isbn_13": None, "page_count": None, "audio_minutes": None, "publication_date": None, "narrators": 0}


@pytest.fixture
def manager(db_url, monkeypatch):
    m = DatabaseManager(db_url)
    monkeypatch.setattr(api, "db_manager", m)
    monkeypatch.setattr(two_phase, "db_manager", m)
    monkeypatch.setattr(mcp_server, "db_manager", m)
    monkeypatch.setattr(worker, "db_manager", m)
    yield m
    m.engine.dispose()


@pytest.fixture
def client(manager, monkeypatch):
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=ME, email=DEFAULT_USER_EMAIL),
    )
    return TestClient(api_main.app)


class _NothingFound:
    """The completion scouts when no source knows the edition: the pass answers "empty"."""

    def enrich(self, title, author, format="Paperback", **kwargs):
        return {}


@pytest.fixture
def queued(manager, monkeypatch):
    """Every edition fill queued, as (work id, format, user id).

    PR #307 review: each enqueue is also a probe on the REAL session manager, for every path
    these tests drive. At the moment the task is queued, no connection is checked out of the
    pool, and the pass the task names is run on the spot: it must see the edition, so it must
    not answer "missing". (The scouts find nothing here, so it answers "empty" and writes
    nothing.) `edition_fill.request` swallows whatever its enqueue raises, so the probe
    records what it saw and the fixture asserts it when the test ends."""
    tasks: list[tuple] = []
    probes: list[tuple] = []
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: _NothingFound())

    def _enqueue(work_id, fmt, user_id=None, schedule_time=None):
        checked_out = manager.engine.pool.checkedout()
        probes.append((checked_out, two_phase.complete_edition(UUID(work_id), fmt)))
        tasks.append((work_id, fmt, user_id))
        return True

    monkeypatch.setattr(edition_fill, "enqueue_edition_completion", _enqueue)
    yield tasks
    assert probes == [(0, "empty")] * len(tasks)


@pytest.fixture
def no_scouts(monkeypatch):
    """The book is in the catalog: nothing in these tests may go looking for it."""
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: pytest.fail("the fast scouts ran"))


def _book(manager, title=TITLE, author=AUTHOR) -> UUID:
    """A catalog work as the app adds one by default: one ebook edition, with its details."""
    with manager.get_session() as s:
        work_id = make_work(s, title, author)
        s.add(Edition(work_id=work_id, format="ebook", isbn_13=ISBN, page_count=412, publication_date=date(2021, 3, 4)))
        return work_id


def _saved(manager, work_id, *, user_id=ME) -> str:
    with manager.get_session() as s:
        entry, _created = service.save(s, user_id=user_id, work_id=work_id, source="reader")
        return str(entry.id)


def _entries(manager, user_id=ME) -> list[dict]:
    with manager.get_session() as s:
        return [dict(r) for r in s.execute(select(ToRead.__table__).where(ToRead.user_id == user_id)).mappings()]


def _editions(manager, work_id) -> dict[str, dict]:
    """Every edition of the work by format: all its columns and its number of narrators."""
    with manager.get_session() as s:
        rows = s.execute(select(Edition.__table__).where(Edition.work_id == work_id)).mappings().all()
        narrated = list(s.execute(select(edition_narrators.c.edition_id)).scalars())
        return {r["format"]: {**dict(r), "narrators": narrated.count(r["id"])} for r in rows}


def _details(edition: dict) -> dict:
    return {key: edition[key] for key in EMPTY}


def _history(manager, user_id=ME) -> list[tuple]:
    with manager.get_session() as s:
        rows = s.execute(
            select(
                ReadingHistory.edition_id,
                ReadingHistory.user_id,
                ReadingHistory.date_completed,
                ReadingHistory.user_rating,
            )
            .where(ReadingHistory.user_id == user_id)
            .order_by(ReadingHistory.date_completed)
        ).all()
        return [tuple(r) for r in rows]


def _history_rows(manager) -> int:
    with manager.get_session() as s:
        return history_count(s)


# --- the case in the issue: added as an ebook, started as an audiobook ---------------------------


def test_start_reading_as_an_audiobook_from_the_list_gets_the_work_that_edition_and_one_fill(client, manager, queued):
    work_id = _book(manager)
    ebook = _editions(manager, work_id)["ebook"]
    entry_id = _saved(manager, work_id)

    resp = client.post(f"/api/to-read/{entry_id}/start", json={"format": "Audiobook"})

    assert resp.status_code == 200
    assert (resp.json()["id"], resp.json()["state"], resp.json()["format"]) == (entry_id, "reading", "audiobook")
    (entry,) = _entries(manager)
    assert (str(entry["id"]), entry["work_id"], entry["state"], entry["format"]) == (
        entry_id,
        work_id,
        "reading",
        "audiobook",
    )
    assert entry["started_at"] is not None
    editions = _editions(manager, work_id)
    assert set(editions) == {"ebook", "audiobook"}  # exactly one audiobook edition, beside the ebook
    assert editions["ebook"] == ebook  # untouched, column for column
    assert _details(editions["audiobook"]) == EMPTY  # created empty; the queued pass fills it
    assert _history_rows(manager) == 0  # starting a book is never a history write
    one_task = [(str(work_id), "audiobook", str(ME))]
    assert queued == one_task

    # Tapped again: refused, and nothing more is created or queued.
    assert client.post(f"/api/to-read/{entry_id}/start", json={"format": "audiobook"}).status_code == 409
    assert (_editions(manager, work_id), queued) == (editions, one_task)

    # Put back and started again in the same format: the edition is already there.
    assert client.post(f"/api/to-read/{entry_id}/put-back").status_code == 200
    assert client.post(f"/api/to-read/{entry_id}/start", json={"format": "audiobook"}).status_code == 200
    assert (_editions(manager, work_id), queued) == (editions, one_task)

    # Finished: the read lands on that same audiobook edition, and nothing more is queued.
    finished = client.post(f"/api/to-read/{entry_id}/finish", json={"date_completed": "2024-05-01", "rating": 5})
    assert finished.status_code == 200
    assert _history(manager) == [(editions["audiobook"]["id"], ME, date(2024, 5, 1), 5)]
    (entry,) = _entries(manager)
    assert (entry["state"], entry["format"]) == ("finished", "audiobook")
    assert (_editions(manager, work_id), queued) == (editions, one_task)


def test_start_reading_as_an_audiobook_through_the_librarian_gets_the_work_that_edition_and_one_fill(
    manager, queued, no_scouts
):
    work_id = _book(manager)
    ebook = _editions(manager, work_id)["ebook"]

    reply = mcp_server.update_reading_status(TITLE, AUTHOR, "reading", format="Audiobook")

    assert reply == f"Marked '{TITLE}' as reading (audiobook). It is under Reading now on the To Read list."
    (entry,) = _entries(manager)
    assert (entry["work_id"], entry["source"], entry["state"], entry["format"]) == (
        work_id,
        "chat",
        "reading",
        "audiobook",
    )
    assert entry["started_at"] is not None
    editions = _editions(manager, work_id)
    assert set(editions) == {"ebook", "audiobook"}
    assert editions["ebook"] == ebook
    assert _details(editions["audiobook"]) == EMPTY
    assert _history_rows(manager) == 0
    one_task = [(str(work_id), "audiobook", str(ME))]
    assert queued == one_task

    # Said again: already reading, nothing more.
    again = mcp_server.update_reading_status(TITLE, AUTHOR, "reading", format="audiobook")
    assert again == f"'{TITLE}' is already marked as reading."
    assert (_entries(manager), _editions(manager, work_id), queued) == ([entry], editions, one_task)

    # Finished in chat with no format named: the entry's format, that same edition, no new task.
    finished = mcp_server.update_reading_status(TITLE, AUTHOR, "read", date_completed="2024-05-01")
    assert finished == f"Successfully updated status for '{TITLE}' to read."
    assert _history(manager) == [(editions["audiobook"]["id"], ME, date(2024, 5, 1), None)]
    assert _entries(manager)[0]["state"] == "finished"
    assert (_editions(manager, work_id), queued) == (editions, one_task)


def test_a_format_the_reader_did_not_name_writes_nothing_and_is_asked_once(manager, queued, no_scouts):
    """GH #429, the eval's case: "I'll start with the first one" and the model passes "ebook". Nothing is
    written; the reader is asked once, answers "yes", and the start goes through as above."""
    work_id = _book(manager)
    editions_before = _editions(manager, work_id)
    conversation = uuid4()

    with as_turn(conversation, uuid4(), reader_message="I'll start with the first one"):
        asked = mcp_server.update_reading_status(TITLE, AUTHOR, "reading", format="ebook")

    assert asked == mcp_server.SET_ASIDE_FORMAT_REPLY
    assert _entries(manager) == []
    assert _editions(manager, work_id) == editions_before
    assert _history_rows(manager) == 0
    assert queued == []

    with as_turn(conversation, uuid4(), reader_message="yes"):
        started = mcp_server.update_reading_status(TITLE, AUTHOR, "reading", format="audiobook")

    assert started == f"Marked '{TITLE}' as reading (audiobook). It is under Reading now on the To Read list."
    (entry,) = _entries(manager)
    assert (entry["work_id"], entry["source"], entry["state"], entry["format"]) == (
        work_id,
        "chat",
        "reading",
        "audiobook",
    )
    assert entry["started_at"] is not None
    editions = _editions(manager, work_id)
    assert set(editions) == {"ebook", "audiobook"}
    assert editions["ebook"] == editions_before["ebook"]
    assert _details(editions["audiobook"]) == EMPTY
    assert _history_rows(manager) == 0
    assert queued == [(str(work_id), "audiobook", str(ME))]


def test_the_queued_fill_finds_the_edition_start_reading_created_and_fills_it(client, manager, queued, monkeypatch):
    """The round trip as prod runs it: the task is queued after the commit, so the pass it
    names (`two_phase.complete_edition`) sees the edition and does not answer "missing"."""
    work_id = _book(manager)
    ebook = _editions(manager, work_id)["ebook"]
    entry_id = _saved(manager, work_id)
    assert client.post(f"/api/to-read/{entry_id}/start", json={"format": "audiobook"}).status_code == 200
    ((task_work, task_fmt, _task_user),) = queued

    class _Completion:
        def enrich(self, title, author, format="Paperback", **kwargs):
            assert (title, author, format) == (TITLE, AUTHOR, "audiobook")
            return {
                "isbn_13": "9789876543217",
                "audio_minutes": 615,
                "publication_date": "2022-09-13",
                "narrator_names": ["Odile Brandt"],
                "source_priority": ["HardcoverScout"],
            }

    style_requests = []
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: _Completion())
    monkeypatch.setattr(two_phase, "_request_style_scout", style_requests.append)

    assert two_phase.complete_edition(UUID(task_work), task_fmt) == "done"

    editions = _editions(manager, work_id)
    assert set(editions) == {"ebook", "audiobook"}
    assert editions["ebook"] == ebook
    audiobook = editions["audiobook"]
    assert (audiobook["isbn_13"], audiobook["audio_minutes"], audiobook["narrators"]) == ("9789876543217", 615, 1)
    # PR #307 review: the pass only ever meets an edition that exists, and used to drop the date.
    assert audiobook["publication_date"] == date(2022, 9, 13)
    assert audiobook["page_count"] is None
    assert style_requests == [work_id]  # an audiobook edition with a narrator: its style scout is asked for


def test_the_fill_dates_only_an_edition_that_has_no_date(manager, monkeypatch):
    """PR #307 review: a stored date is never replaced, and an implausible one is not stored."""
    work_id = _book(manager)  # its ebook edition is dated 2021-03-04
    with manager.get_session() as s:
        s.add(Edition(work_id=work_id, format="paperback"))
    payload = {"page_count": 430, "publication_date": "2019-12-16", "source_priority": ["HardcoverScout"]}

    class _Completion:
        def enrich(self, title, author, format="Paperback", **kwargs):
            return dict(payload)

    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: _Completion())

    assert two_phase.complete_edition(work_id, "ebook") == "done"
    assert two_phase.complete_edition(work_id, "paperback") == "done"
    editions = _editions(manager, work_id)
    assert (editions["ebook"]["publication_date"], editions["ebook"]["page_count"]) == (date(2021, 3, 4), 430)
    assert (editions["paperback"]["publication_date"], editions["paperback"]["page_count"]) == (date(2019, 12, 16), 430)

    with manager.get_session() as s:
        s.add(Edition(work_id=work_id, format="hardcover"))
    payload["publication_date"] = "0180-01-01"  # the work's own first year, not an edition's date

    assert two_phase.complete_edition(work_id, "hardcover") == "done"
    hardcover = _editions(manager, work_id)["hardcover"]
    assert (hardcover["publication_date"], hardcover["page_count"]) == (None, 430)


# --- nothing is queued when nothing was created ---------------------------------------------------


def test_start_reading_in_the_format_the_work_already_has_queues_nothing(client, manager, queued, no_scouts):
    work_id = _book(manager)
    editions = _editions(manager, work_id)
    entry_id = _saved(manager, work_id)

    assert client.post(f"/api/to-read/{entry_id}/start", json={"format": "ebook"}).status_code == 200

    assert _entries(manager)[0]["format"] == "ebook"
    assert _editions(manager, work_id) == editions
    assert queued == []

    other_book = _book(manager, "A Ledger of Small Hours", "Tomas Ruiz")
    other_editions = _editions(manager, other_book)
    reply = mcp_server.update_reading_status("A Ledger of Small Hours", "Tomas Ruiz", "reading", format="ebook")
    assert reply.startswith("Marked 'A Ledger of Small Hours' as reading (ebook)")
    assert _editions(manager, other_book) == other_editions
    assert queued == []


def test_a_start_that_is_refused_creates_no_edition_and_queues_nothing(client, manager, queued):
    work_id = _book(manager)
    editions = _editions(manager, work_id)
    with manager.get_session() as s:
        someone_else = make_user(s)
    their_entry = _saved(manager, work_id, user_id=someone_else)

    resp = client.post(f"/api/to-read/{their_entry}/start", json={"format": "audiobook"})

    assert resp.status_code == 404
    assert _entries(manager, someone_else)[0]["state"] == "saved"
    assert _editions(manager, work_id) == editions
    assert queued == []


def test_a_second_reader_starting_the_same_format_shares_the_edition_and_queues_nothing(client, manager, queued):
    work_id = _book(manager)
    entry_id = _saved(manager, work_id)
    assert client.post(f"/api/to-read/{entry_id}/start", json={"format": "audiobook"}).status_code == 200
    editions = _editions(manager, work_id)
    one_task = [(str(work_id), "audiobook", str(ME))]
    assert queued == one_task
    with manager.get_session() as s:
        second_reader = make_user(s)

    with as_user(second_reader):
        reply = mcp_server.update_reading_status(TITLE, AUTHOR, "reading", format="audiobook")

    assert reply.startswith(f"Marked '{TITLE}' as reading (audiobook)")
    assert _entries(manager, second_reader)[0]["state"] == "reading"
    assert _editions(manager, work_id) == editions
    assert queued == one_task


def test_a_queue_failure_leaves_the_start_and_its_edition_committed(client, manager, monkeypatch):
    def _boom(work_id, fmt, user_id=None, schedule_time=None):
        raise RuntimeError("Cloud Tasks is down")

    monkeypatch.setattr(edition_fill, "enqueue_edition_completion", _boom)
    work_id = _book(manager)
    entry_id = _saved(manager, work_id)

    resp = client.post(f"/api/to-read/{entry_id}/start", json={"format": "audiobook"})

    assert (resp.status_code, resp.json()["state"], resp.json()["format"]) == (200, "reading", "audiobook")
    assert (_entries(manager)[0]["state"], _entries(manager)[0]["format"]) == ("reading", "audiobook")
    assert _details(_editions(manager, work_id)["audiobook"]) == EMPTY


# --- a read logged in a format the work did not have ----------------------------------------------


def _log_directly(client, work_id):
    return two_phase.add_read_event(work_id, completed=date(2024, 5, 1), rating=4, notes=None, fmt="paperback")


def _log_through_the_tool(client, work_id):
    return mcp_server.add_book_to_history(TITLE, AUTHOR, date_completed="2024-05-01", rating=4, format="Paperback")


def _log_through_the_api(client, work_id):
    body = {"title": TITLE, "author": AUTHOR, "format": "paperback", "date_completed": "2024-05-01", "rating": 4}
    resp = client.post("/api/books", json=body)
    assert resp.status_code == 200
    return resp


@pytest.mark.parametrize(
    "log_the_read",
    [_log_directly, _log_through_the_tool, _log_through_the_api],
    ids=["add_read_event", "add_book_to_history", "POST /books"],
)
def test_a_read_logged_in_a_new_format_creates_the_edition_and_queues_one_fill(
    client, manager, queued, no_scouts, log_the_read
):
    work_id = _book(manager)
    ebook = _editions(manager, work_id)["ebook"]

    log_the_read(client, work_id)

    editions = _editions(manager, work_id)
    assert set(editions) == {"ebook", "paperback"}
    assert editions["ebook"] == ebook
    assert _details(editions["paperback"]) == EMPTY
    assert _history(manager) == [(editions["paperback"]["id"], ME, date(2024, 5, 1), 4)]
    one_task = [(str(work_id), "paperback", str(ME))]
    assert queued == one_task

    # The same read again: already logged, nothing written, nothing queued.
    log_the_read(client, work_id)
    assert _history_rows(manager) == 1
    assert (_editions(manager, work_id), queued) == (editions, one_task)

    # A re-read in that format: a second history row on the same edition, no second task.
    two_phase.add_read_event(work_id, completed=date(2025, 6, 2), rating=None, notes=None, fmt="paperback")
    assert [row[0] for row in _history(manager)] == [editions["paperback"]["id"]] * 2
    assert (_editions(manager, work_id), queued) == (editions, one_task)


# --- a finished read whose format the reader did not name (GH #429) ---------------------------------


@pytest.fixture
def read_calls(monkeypatch) -> list[dict]:
    """Every `add_read_event` call's keyword flags, the real function still doing the work."""
    calls: list[dict] = []
    real = two_phase.add_read_event

    def _spy(work_id, **kwargs):
        calls.append({key: kwargs.get(key) for key in ("fmt", "no_format", "fill_format")})
        return real(work_id, **kwargs)

    monkeypatch.setattr(two_phase, "add_read_event", _spy)
    return calls


def test_a_read_with_no_format_named_is_logged_on_a_format_less_edition_and_takes_the_format_named_later(
    manager, queued, no_scouts, read_calls
):
    work_id = _book(manager)
    ebook = _editions(manager, work_id)["ebook"]
    _saved(manager, work_id)
    conversation = uuid4()

    with as_turn(conversation, uuid4(), reader_message="I finished it last week"):
        logged = mcp_server.update_reading_status(TITLE, AUTHOR, "read", date_completed="2024-05-01", format="ebook")
        again = mcp_server.update_reading_status(TITLE, AUTHOR, "read", date_completed="2024-05-01")

    assert logged == f"Successfully updated status for '{TITLE}' to read.{mcp_server.NO_FORMAT_NOTE}"
    assert again == f"'{TITLE}' is already logged as completed 2024-05-01. No new entry written."
    editions = _editions(manager, work_id)
    assert set(editions) == {"ebook", None}
    assert editions["ebook"] == ebook
    assert _details(editions[None]) == EMPTY
    assert _history(manager) == [(editions[None]["id"], ME, date(2024, 5, 1), None)]
    assert [entry["state"] for entry in _entries(manager)] == ["finished"]
    assert queued == []  # nothing to look up for a format nobody named

    with as_turn(conversation, uuid4(), reader_message="it was the audiobook"):
        added = mcp_server.update_reading_status(TITLE, AUTHOR, "read", date_completed="2024-05-01", format="audiobook")

    assert added == f"'{TITLE}' was logged as completed 2024-05-01 without a format; it is now logged as audiobook."
    editions = _editions(manager, work_id)
    assert set(editions) == {"ebook", None, "audiobook"}
    assert _details(editions["audiobook"]) == EMPTY
    assert _history(manager) == [(editions["audiobook"]["id"], ME, date(2024, 5, 1), None)]
    assert queued == [(str(work_id), "audiobook", str(ME))]
    # The format-less read is asked for explicitly; GH #81's guard holds for a bare None.
    assert read_calls == [
        {"fmt": None, "no_format": True, "fill_format": True},
        {"fmt": None, "no_format": True, "fill_format": True},
        {"fmt": "audiobook", "no_format": False, "fill_format": True},
    ]


def test_a_book_started_on_the_list_and_finished_in_chat_is_logged_in_the_entrys_format(
    client, manager, queued, no_scouts, read_calls
):
    """The commonest flow (ADR-142): started as an audiobook on the To Read page, "finished it" in chat with the
    model passing a format the reader did not name. The entry's format is logged; the start already made the
    audiobook edition and queued its one fill, so the read queues nothing more."""
    work_id = _book(manager)
    entry_id = _saved(manager, work_id)
    assert client.post(f"/api/to-read/{entry_id}/start", json={"format": "audiobook"}).status_code == 200
    started = list(queued)

    with as_turn(uuid4(), uuid4(), reader_message="I finished it last week"):
        reply = mcp_server.update_reading_status(TITLE, AUTHOR, "read", date_completed="2024-05-01", format="ebook")

    assert reply == f"Successfully updated status for '{TITLE}' to read."
    editions = _editions(manager, work_id)
    assert set(editions) == {"ebook", "audiobook"}
    assert _history(manager) == [(editions["audiobook"]["id"], ME, date(2024, 5, 1), None)]
    assert [(entry["state"], entry["format"]) for entry in _entries(manager)] == [("finished", "audiobook")]
    assert started == [(str(work_id), "audiobook", str(ME))]
    assert queued == started
    assert read_calls == [{"fmt": "audiobook", "no_format": False, "fill_format": True}]


def _lock_waiters(manager) -> int:
    """How many backends are waiting, right now, for a read lock (`add_read_event`'s class) not yet granted. In the
    two-key form the first key, the class, is `pg_locks.classid`, and `objsubid` is 2. A single-key (bigint) lock
    has `objsubid` 1 and its upper 32 bits in `classid`, so without `objsubid = 2` one whose upper bits happened to
    equal the namespace would be counted too."""
    with manager.get_session() as s:
        return s.execute(
            sa_text(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
                " AND classid::bigint = :namespace AND objsubid = 2"
            ),
            {"namespace": two_phase.READ_LOCK_NAMESPACE},
        ).scalar_one()


def test_a_read_waits_for_another_read_of_the_book_and_then_sees_it(manager, no_scouts, monkeypatch):
    """Two calls of one turn at once (`add_read_event`'s lock, GH #429), made deterministic: the test's own
    transaction holds the lock for this reader and work, a thread logs a read with no format, and the test sees
    the thread WAITING on that lock (pg_locks) before it commits a competing paperback read of the same date and
    lets go. The thread then runs its check after the commit, finds the read and writes nothing.

    Without the lock the thread never waits: it writes its format-less row at once, `_lock_waiters` is 0 when the
    loop ends (the thread has finished), and the test fails at that assert. Had it gone on, the paperback read would
    have been a second row for the same read."""
    import threading
    import time

    from agentic_librarian.db.get_or_create import advisory_xact_lock

    monkeypatch.setattr(edition_fill, "enqueue_edition_completion", lambda *a, **k: True)
    work_id = _book(manager)
    done = date(2024, 5, 1)
    finished = threading.Event()
    results: list[dict] = []
    errors: list[BaseException] = []

    def _log() -> None:
        try:
            with as_user(ME):  # a thread starts with no user in context
                results.append(
                    two_phase.add_read_event(work_id, completed=done, rating=None, notes=None, fmt=None, no_format=True)
                )
        except BaseException as e:  # noqa: BLE001 - reported by the main thread
            errors.append(e)
        finally:
            finished.set()

    thread = threading.Thread(target=_log, daemon=True)
    with manager.get_session() as holder:
        assert advisory_xact_lock(holder, two_phase.READ_LOCK_NAMESPACE, f"{ME}:{work_id}")
        thread.start()
        deadline = time.monotonic() + 20
        while _lock_waiters(manager) == 0 and not finished.is_set() and time.monotonic() < deadline:
            time.sleep(0.05)  # polling a condition; the condition, not the sleep, decides
        assert _lock_waiters(manager) == 1, "the read did not wait for the lock"
        assert not finished.is_set() and results == [] and errors == []
        assert _history_rows(manager) == 0

        # The competing read, committed by the lock holder as this block ends (which also releases the lock).
        paperback = Edition(work_id=work_id, format="paperback")
        holder.add(paperback)
        holder.flush()
        holder.add(ReadingHistory(edition_id=paperback.id, user_id=ME, date_completed=done))
        holder.flush()

    assert finished.wait(timeout=30), "the read did not finish once the lock was released"
    thread.join(timeout=5)
    assert errors == []
    (event,) = results
    assert (event["already_logged"], event["read_number"]) == (True, 1)
    assert _history(manager) == [(_editions(manager, work_id)["paperback"]["id"], ME, done, None)]
    assert None not in _editions(manager, work_id)  # the waiting read made no format-less edition either


# --- the import worker ---------------------------------------------------------------------------


def _import_row(manager, *, raw_format: str) -> UUID:
    with manager.get_session() as s:
        job = ImportJob(user_id=ME, source="goodreads", total_rows=1)
        s.add(job)
        s.flush()
        row = ImportRow(
            import_job_id=job.id,
            user_id=ME,
            raw_title=TITLE,
            raw_author=AUTHOR,
            raw_format=raw_format,
            raw_date="2024-01-01",
            date_completed=date(2024, 1, 1),
            destination="history",
            shelf="read",
            status="pending",
        )
        s.add(row)
        s.flush()
        return row.id


def _import_outcome(manager, row_id) -> tuple:
    with manager.get_session() as s:
        row = s.get(ImportRow, row_id)
        return row.status, row.outcome, row.work_id


@pytest.mark.parametrize("raw_format", ["paperback", "Audible Audio", "Kindle Edition", "Hardcover"])
def test_an_imported_new_book_gets_its_edition_from_the_fast_pass_and_queues_no_fill(
    manager, queued, monkeypatch, raw_format
):
    """A bulk import of new books adds no completion tasks: the fast pass creates the
    edition in the row's format WITH the details it found, and the read is logged on it."""
    fmt = canonical_format(raw_format)

    class _FastScouts:
        def enrich(self, title, author, format="Paperback", **kwargs):
            return {
                "title": TITLE,
                "contributors": [{"name": AUTHOR, "role": "Author"}],
                "genres": ["Fantasy"],
                "moods": [],
                "isbn_13": ISBN,
                "page_count": 412,
            }

    deep = []
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _FastScouts())
    monkeypatch.setattr(worker, "enqueue_enrichment", lambda work_id, user_id=None: deep.append((work_id, user_id)))
    row_id = _import_row(manager, raw_format=raw_format)

    assert worker.process_import_row(row_id) == "done"

    status, outcome, work_id = _import_outcome(manager, row_id)
    assert (status, outcome) == ("done", "created")
    editions = _editions(manager, work_id)
    assert set(editions) == {fmt}  # one edition, in the row's format
    assert (editions[fmt]["isbn_13"], editions[fmt]["page_count"]) == (ISBN, 412)  # with its details
    assert _history(manager) == [(editions[fmt]["id"], ME, date(2024, 1, 1), None)]
    assert queued == []
    assert deep == [(str(work_id), str(ME))]  # the deep pass, as before


def test_an_imported_read_in_a_format_an_existing_work_lacks_queues_one_fill_for_the_rows_reader(
    manager, queued, no_scouts, monkeypatch
):
    deep = []
    monkeypatch.setattr(worker, "enqueue_enrichment", lambda work_id, user_id=None: deep.append(work_id))
    work_id = _book(manager)
    ebook = _editions(manager, work_id)["ebook"]
    row_id = _import_row(manager, raw_format="Audible Audio")

    assert worker.process_import_row(row_id) == "done"

    assert _import_outcome(manager, row_id) == ("done", "linked", work_id)
    editions = _editions(manager, work_id)
    assert set(editions) == {"ebook", "audiobook"}
    assert editions["ebook"] == ebook
    assert _details(editions["audiobook"]) == EMPTY
    assert _history(manager) == [(editions["audiobook"]["id"], ME, date(2024, 1, 1), None)]
    assert queued == [(str(work_id), "audiobook", str(ME))]
    assert deep == []  # the work existed: no deep pass

    # Cloud Tasks redelivers the row: done is done.
    assert worker.process_import_row(row_id) == "done"
    assert queued == [(str(work_id), "audiobook", str(ME))]


# --- a work with two Author credits (GH #304, the Cinder canary) ---------------------------------


class _Source(md_scout.BaseScout):
    """A scout that answers by the author asked under, and records what it was asked and
    how many connections were checked out of the pool at that moment."""

    def __init__(self, name: str, answers: dict, pool, *, catalog: bool = True):
        super().__init__(api_key=None)
        self.source_name = name
        self.catalog_record = catalog
        self._answers = answers
        self._pool = pool
        self.asked: list[str] = []
        self.checked_out: list[int] = []

    def search(self, title, author, **kwargs):
        self.asked.append(author)
        self.checked_out.append(self._pool.checkedout())
        assert kwargs == {"format": "audiobook", "edition_only": True}
        answer = self._answers.get(author, {})
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)


def test_a_work_with_a_wrong_author_credit_is_filled_under_the_one_the_catalog_sources_know(manager, monkeypatch):
    """The work is credited to its author and to a publisher, whose name sorts first. The
    catalog sources are asked under both; the fill is the author's, the model is asked once,
    no connection is held while any source is asked, and no credit is touched."""
    publisher, author = "Aardvark Learning Corporation", "Marissa Meyer"
    with manager.get_session() as s:
        work_id = make_work(s, "Cinder", publisher)
        real = Author(name=author)
        s.add(real)
        s.flush()
        s.add(WorkContributor(work_id=work_id, author_id=real.id, role="Author"))
        s.add(Edition(work_id=work_id, format="ebook", isbn_13=ISBN, page_count=412, publication_date=date(2021, 3, 4)))
        s.add(Edition(work_id=work_id, format="audiobook"))

    def credits() -> list[tuple]:
        with manager.get_session() as s:
            return sorted(
                s.execute(
                    select(Author.name, WorkContributor.role)
                    .join(WorkContributor, WorkContributor.author_id == Author.id)
                    .where(WorkContributor.work_id == work_id)
                ).all()
            )

    before = _editions(manager, work_id)
    assert _details(before["audiobook"]) == EMPTY
    assert credits() == [(publisher, "Author"), (author, "Author")]

    def record(**details) -> dict:
        return {"title": "Cinder", "contributors": [{"name": author, "role": "Author"}], **details}

    pool = manager.engine.pool
    hardcover = _Source(
        "HardcoverScout", {author: record(isbn_13="9781427215000", publication_date="2012-01-01")}, pool
    )
    open_library = _Source("OpenLibraryScout", {author: record(isbn_13="9781427215000")}, pool)
    said = {"narrator_names": ["Rebecca Soler"], "audio_minutes": 606}
    model = _Source("DirectKnowledgeScout", {publisher: said, author: said}, pool, catalog=False)
    scouts = md_scout.ScoutManager()
    for priority, scout in enumerate((hardcover, open_library, model), start=1):
        scouts.register_scout(scout, priority=priority)
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: scouts)
    style_requests = []
    monkeypatch.setattr(two_phase, "_request_style_scout", style_requests.append)

    assert two_phase.complete_edition(work_id, "audiobook") == "done"

    assert (hardcover.asked, open_library.asked, model.asked) == ([publisher, author], [publisher, author], [author])
    assert hardcover.checked_out + open_library.checked_out + model.checked_out == [0] * 5
    after = _editions(manager, work_id)
    assert set(after) == {"ebook", "audiobook"}
    assert after["ebook"] == before["ebook"]
    assert _details(after["audiobook"]) == {
        "isbn_13": "9781427215000",
        "page_count": None,
        "audio_minutes": 606,
        "publication_date": date(2012, 1, 1),
        "narrators": 1,
    }
    assert after["audiobook"]["id"] == before["audiobook"]["id"]
    assert credits() == [(publisher, "Author"), (author, "Author")]  # the wrong credit is an operator's to remove
    assert style_requests == [work_id]


# --- Hardcover did not answer (GH #304, the sweep of 2026-12-25) ----------------------------------


def test_a_fill_whose_hardcover_did_not_answer_writes_nothing_and_the_next_delivery_fills_the_edition(
    manager, monkeypatch
):
    """Rate-limited, Hardcover is not a source with nothing: the edition, its narrators and
    the narrator table are as they were, no other source and no model is asked, and no style
    scout is requested. The same task delivered again, with Hardcover answering, fills it."""
    work_id = _book(manager)
    with manager.get_session() as s:
        s.add(Edition(work_id=work_id, format="audiobook"))

    def narrator_names() -> list[str]:
        with manager.get_session() as s:
            return sorted(s.execute(select(Narrator.name)).scalars())

    before = _editions(manager, work_id)
    assert _details(before["audiobook"]) == EMPTY
    narrators_before = narrator_names()

    def record(**details) -> dict:
        return {"title": TITLE, "contributors": [{"name": AUTHOR, "role": "Author"}], **details}

    pool = manager.engine.pool
    hardcover_answers: dict = {AUTHOR: SourceUnavailableError("Hardcover did not answer")}
    hardcover = _Source("HardcoverScout", hardcover_answers, pool)
    open_library = _Source("OpenLibraryScout", {AUTHOR: record(isbn_13="9781427215000")}, pool)
    model = _Source(
        "DirectKnowledgeScout",
        {AUTHOR: {"narrator_names": ["Odile Brandt"], "audio_minutes": 600}},
        pool,
        catalog=False,
    )
    scouts = md_scout.ScoutManager()
    for priority, scout in enumerate((hardcover, open_library, model), start=1):
        scouts.register_scout(scout, priority=priority)
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: scouts)
    style_requests = []
    monkeypatch.setattr(two_phase, "_request_style_scout", style_requests.append)

    assert two_phase.complete_edition(work_id, "audiobook") == "source_unavailable"

    assert (hardcover.asked, open_library.asked, model.asked) == ([AUTHOR], [], [])
    assert hardcover.checked_out == [0]
    assert _editions(manager, work_id) == before
    assert narrator_names() == narrators_before
    assert style_requests == []

    hardcover_answers[AUTHOR] = record(isbn_13="9781427215000", audio_minutes=615, publication_date="2022-09-13")

    assert two_phase.complete_edition(work_id, "audiobook") == "done"

    assert (hardcover.asked, open_library.asked, model.asked) == ([AUTHOR, AUTHOR], [AUTHOR], [AUTHOR])
    after = _editions(manager, work_id)
    assert after["ebook"] == before["ebook"]
    assert after["audiobook"]["id"] == before["audiobook"]["id"]
    assert _details(after["audiobook"]) == {
        "isbn_13": "9781427215000",
        "page_count": None,
        "audio_minutes": 615,
        "publication_date": date(2022, 9, 13),
        "narrators": 1,
    }
    assert narrator_names() == sorted([*narrators_before, "Odile Brandt"])
    assert style_requests == [work_id]
