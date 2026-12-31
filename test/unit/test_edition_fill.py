"""GH #304: a format a reader chooses gets its edition, and the edition gets its details.

Without a database. Each rule is measured where it is promised, at every entry point (a
logged read, the Librarian's `update_reading_status`, the To Read list's Start reading
route):

- the fill is queued only for an edition the reader's own action created;
- it is queued after the creating transaction has committed, with no session open;
- a Cloud Tasks failure, or no queue configured, neither fails nor undoes the action;
- the task carries the work, the stored format and the reader (for metering).

The same paths against Postgres: test/integration/test_edition_fill_db.py."""

from __future__ import annotations

import contextlib
import logging
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from agentic_librarian.api import auth
from agentic_librarian.api import main as api_main
from agentic_librarian.api import to_read as api
from agentic_librarian.core.formats import UnknownFormatError
from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import Edition, ReadingHistory, Work
from agentic_librarian.enrichment import edition_fill, tasks, two_phase
from agentic_librarian.imports import worker
from agentic_librarian.mcp import server
from agentic_librarian.toread import service

ME = DEFAULT_USER_ID
WORK_ID = uuid4()
ENTRY_ID = uuid4()
TITLE, AUTHOR = "The Salt Cartographer", "Ines Varga"
QUEUE_ENV = ("CLOUD_TASKS_QUEUE", "ENRICH_TARGET_BASE_URL", "ENRICH_INVOKER_SA")


class _Timeline:
    """What happened, in order, and how many sessions were open at each queue call."""

    def __init__(self) -> None:
        self.open_sessions = 0
        self.events: list[str] = []
        self.queued: list[dict] = []
        self.sessions: list[MagicMock] = []


class _CountingManager:
    """`DatabaseManager.get_session` as the code sees it: commit on a clean exit, roll back
    and re-raise otherwise. Counts the sessions open at any moment."""

    def __init__(self, timeline: _Timeline, configure=None, commit_error: Exception | None = None) -> None:
        self._timeline = timeline
        self._configure = configure
        self._commit_error = commit_error

    @contextlib.contextmanager
    def get_session(self):
        session = MagicMock()
        if self._configure is not None:
            self._configure(session)
        self._timeline.sessions.append(session)
        self._timeline.open_sessions += 1
        try:
            yield session
            if self._commit_error is not None:
                raise self._commit_error
            self._timeline.events.append("commit")
        except Exception:
            self._timeline.events.append("rollback")
            raise
        finally:
            self._timeline.open_sessions -= 1


@pytest.fixture
def timeline() -> _Timeline:
    return _Timeline()


@pytest.fixture
def queue(monkeypatch, timeline):
    """The one seam every new path queues through. Records each task and the number of
    sessions open while it was being queued."""

    def _enqueue(work_id, fmt, user_id=None, schedule_time=None):
        timeline.events.append("queue")
        timeline.queued.append(
            {"work_id": work_id, "fmt": fmt, "user_id": user_id, "open_sessions": timeline.open_sessions}
        )
        return True

    monkeypatch.setattr(edition_fill, "enqueue_edition_completion", _enqueue)
    return timeline.queued


@pytest.fixture
def queue_is_down(monkeypatch):
    def _boom(work_id, fmt, user_id=None, schedule_time=None):
        raise RuntimeError("Cloud Tasks is down")

    monkeypatch.setattr(edition_fill, "enqueue_edition_completion", _boom)


@pytest.fixture
def no_queue_configured(monkeypatch):
    """The real enqueue with no queue configured (local dev): it must answer False without
    ever building a client."""
    for name in QUEUE_ENV:
        monkeypatch.delenv(name, raising=False)

    def _no_client():
        raise AssertionError("a Cloud Tasks client was built with no queue configured")

    monkeypatch.setattr(tasks, "_client", _no_client)


def _edition_lookup(monkeypatch, module, *, created: bool) -> list[tuple]:
    """Stand in for the constraint-backed lookup: the edition existed, or this call made it."""
    calls: list[tuple] = []

    def _get_or_create(session, model, **keys):
        calls.append((session, model, keys))
        return SimpleNamespace(id="edition-id"), created

    monkeypatch.setattr(module, "get_or_create", _get_or_create)
    return calls


def _task(fmt: str) -> dict:
    return {"work_id": str(WORK_ID), "fmt": fmt, "user_id": str(ME), "open_sessions": 0}


# --- the two halves ---------------------------------------------------------------------------


def test_ensure_creates_an_empty_edition_in_the_format_and_reports_it():
    session = MagicMock()
    session.query.return_value.filter_by.return_value.first.return_value = None

    assert edition_fill.ensure(session, work_id=WORK_ID, fmt="audiobook") is True

    session.query.return_value.filter_by.assert_called_once_with(work_id=WORK_ID, format="audiobook")
    (added,) = (call.args[0] for call in session.add.call_args_list)
    assert isinstance(added, Edition)
    assert (added.work_id, added.format) == (WORK_ID, "audiobook")
    assert (added.isbn_13, added.page_count, added.audio_minutes, added.publication_date) == (None, None, None, None)


def test_ensure_leaves_an_existing_edition_alone_and_reports_nothing_created():
    session = MagicMock()

    assert edition_fill.ensure(session, work_id=WORK_ID, fmt="audiobook") is False

    session.add.assert_not_called()


def test_ensure_that_loses_the_insert_race_reports_nothing_created():
    """Two readers start one work in one format at once: uq_editions_work_format refuses the
    second insert. The loser finds the winner's row and must not queue a second fill."""
    session = MagicMock()
    winner = SimpleNamespace(id="winner")
    session.query.return_value.filter_by.return_value.first.side_effect = [None, winner]
    session.flush.side_effect = IntegrityError("INSERT INTO editions", {}, Exception("uq_editions_work_format"))

    assert edition_fill.ensure(session, work_id=WORK_ID, fmt="audiobook") is False


def test_request_queues_the_work_the_format_and_the_reader(queue):
    assert edition_fill.request(WORK_ID, "audiobook", user_id=ME) is True

    assert queue == [_task("audiobook")]


def test_request_without_a_reader_queues_an_unattributed_task(queue):
    edition_fill.request(WORK_ID, "paperback", user_id=None)

    assert queue == [{"work_id": str(WORK_ID), "fmt": "paperback", "user_id": None, "open_sessions": 0}]


def test_request_swallows_a_queue_failure_and_logs_it(queue_is_down, caplog):
    with caplog.at_level(logging.ERROR, logger=edition_fill.__name__):
        assert edition_fill.request(WORK_ID, "audiobook", user_id=ME) is False

    assert f"edition-completion enqueue failed for work {WORK_ID}" in caplog.text


def test_request_with_no_queue_configured_is_a_quiet_no(no_queue_configured):
    assert edition_fill.request(WORK_ID, "audiobook", user_id=ME) is False


# --- a logged read (two_phase.add_read_event: every history-writing path) -----------------------


STORED_TITLE = "The Ferry Book"


def _read_session(prior_reads=()):
    def configure(session):
        session.query.return_value.join.return_value.filter.return_value.all.return_value = list(prior_reads)
        # The event names the work's stored title (GH #285): the one column read for it.
        session.execute.return_value.scalar.return_value = STORED_TITLE

    return configure


@pytest.fixture
def read_event(monkeypatch, timeline):
    """add_read_event over a counting manager, with nothing on the reader's list or picks."""
    monkeypatch.setattr(two_phase.toread, "mark_finished", lambda s, **k: False)
    monkeypatch.setattr(two_phase, "_resolve_active_pick", lambda s, **k: False)

    def run(*, prior_reads=(), fmt="audiobook", completed=date(2026, 12, 20), commit_error=None):
        monkeypatch.setattr(
            two_phase, "db_manager", _CountingManager(timeline, _read_session(prior_reads), commit_error)
        )
        return two_phase.add_read_event(WORK_ID, completed=completed, rating=4, notes="on the ferry", fmt=fmt)

    return run


@pytest.mark.parametrize(
    ("given", "stored"),
    [("audiobook", "audiobook"), ("Audible Audio", "audiobook"), ("Trade Paperback", "paperback")],
)
def test_a_read_that_creates_its_edition_queues_the_fill_after_commit_with_no_session_open(
    monkeypatch, timeline, queue, read_event, given, stored
):
    lookups = _edition_lookup(monkeypatch, two_phase, created=True)

    event = read_event(fmt=given)

    assert event == {
        "read_number": 1,
        "already_logged": False,
        "pick_resolved": False,
        "to_read_resolved": False,
        "title": STORED_TITLE,
    }
    (session,) = timeline.sessions
    assert lookups == [(session, Edition, {"work_id": WORK_ID, "format": stored})]
    (read,) = (call.args[0] for call in session.add.call_args_list)
    assert isinstance(read, ReadingHistory)
    assert (read.edition_id, read.user_id, read.date_completed, read.user_rating, read.user_notes) == (
        "edition-id",
        ME,
        date(2026, 12, 20),
        4,
        "on the ferry",
    )
    assert timeline.events == ["commit", "queue"]  # the task can never run before the edition is visible
    assert queue == [_task(stored)]  # open_sessions == 0: the network call holds no connection


def test_a_read_on_an_edition_that_already_existed_queues_nothing(monkeypatch, timeline, queue, read_event):
    _edition_lookup(monkeypatch, two_phase, created=False)

    event = read_event()

    assert event["already_logged"] is False
    assert timeline.events == ["commit"]
    assert queue == []


def test_a_duplicate_read_writes_and_queues_nothing(monkeypatch, timeline, queue, read_event):
    lookups = _edition_lookup(monkeypatch, two_phase, created=True)

    event = read_event(prior_reads=[SimpleNamespace(date_completed=date(2026, 12, 20))])

    assert event == {
        "read_number": 1,
        "already_logged": True,
        "pick_resolved": False,
        "to_read_resolved": False,
        "title": STORED_TITLE,
    }
    assert lookups == []  # no edition is looked up or created for a read that is already logged
    timeline.sessions[0].add.assert_not_called()
    assert queue == []


# None is a read with no format (GH #429): test_finished_read_format.py.
@pytest.mark.parametrize("fmt", ["Unknown", "graphic novel", ""])
def test_a_read_in_a_refused_format_queues_nothing(monkeypatch, timeline, queue, read_event, fmt):
    _edition_lookup(monkeypatch, two_phase, created=True)

    with pytest.raises(UnknownFormatError):
        read_event(fmt=fmt)

    assert timeline.sessions == []
    assert queue == []


def test_a_read_whose_transaction_does_not_commit_queues_nothing(monkeypatch, timeline, queue, read_event):
    """The edition insert is rolled back with everything else, so a task for it would find
    nothing ("missing") and the fill would be lost."""
    _edition_lookup(monkeypatch, two_phase, created=True)

    with pytest.raises(RuntimeError, match="commit refused"):
        read_event(commit_error=RuntimeError("commit refused"))

    assert timeline.events == ["rollback"]
    assert queue == []


def test_a_queue_failure_never_fails_the_logged_read(monkeypatch, timeline, queue_is_down, read_event, caplog):
    _edition_lookup(monkeypatch, two_phase, created=True)

    with caplog.at_level(logging.ERROR, logger=edition_fill.__name__):
        event = read_event()

    assert event == {
        "read_number": 1,
        "already_logged": False,
        "pick_resolved": False,
        "to_read_resolved": False,
        "title": STORED_TITLE,
    }
    assert timeline.events == ["commit"]  # committed before the queue was tried; nothing undoes it
    assert f"edition-completion enqueue failed for work {WORK_ID}" in caplog.text


def test_no_queue_configured_never_fails_the_logged_read(monkeypatch, timeline, no_queue_configured, read_event):
    _edition_lookup(monkeypatch, two_phase, created=True)

    assert read_event()["already_logged"] is False
    assert timeline.events == ["commit"]


# --- Start reading through the Librarian (mcp.server.update_reading_status) ---------------------


@pytest.fixture
def chat(monkeypatch, timeline):
    """update_reading_status over a counting manager. The To Read service is stubbed (its
    SQL is pinned against Postgres): the book is on nobody's list until a test says so."""
    to_read = MagicMock()
    to_read.active_entry.return_value = None
    to_read.save.return_value = (SimpleNamespace(id=ENTRY_ID, state="saved", format=None), True)
    pitches = MagicMock()
    pitches.latest_pitch.return_value = None
    monkeypatch.setattr(server, "toread", to_read)
    monkeypatch.setattr(server, "pitches", pitches)
    monkeypatch.setattr(server.two_phase, "find_existing_work", lambda session, title, author: WORK_ID)

    def configure(session):
        session.get.return_value = Work(id=WORK_ID, title=TITLE)

    monkeypatch.setattr(server, "db_manager", _CountingManager(timeline, configure))
    return to_read


def test_starting_in_a_new_format_through_the_librarian_creates_the_edition_and_queues_its_fill(
    monkeypatch, timeline, queue, chat
):
    lookups = _edition_lookup(monkeypatch, edition_fill, created=True)

    reply = server.update_reading_status(TITLE, AUTHOR, "reading", format="Audiobook")

    assert reply == f"Marked '{TITLE}' as reading (audiobook). It is under Reading now on the To Read list."
    (session,) = timeline.sessions
    started = chat.start.call_args
    assert started.args == (session,)
    assert started.kwargs == {"user_id": ME, "entry_id": ENTRY_ID, "fmt": "audiobook"}
    # The edition is made in the transaction that moves the entry: both or neither.
    assert lookups == [(session, Edition, {"work_id": WORK_ID, "format": "audiobook"})]
    assert timeline.events == ["commit", "queue"]
    assert queue == [_task("audiobook")]


def test_starting_in_a_format_the_work_already_has_through_the_librarian_queues_nothing(
    monkeypatch, timeline, queue, chat
):
    _edition_lookup(monkeypatch, edition_fill, created=False)

    reply = server.update_reading_status(TITLE, AUTHOR, "reading", format="ebook")

    assert reply.startswith(f"Marked '{TITLE}' as reading (ebook)")
    assert timeline.events == ["commit"]
    assert queue == []


def test_starting_again_from_the_format_on_the_entry_ensures_that_formats_edition(monkeypatch, timeline, queue, chat):
    """Started as a hardcover, put back, started again in chat without naming a format."""
    chat.active_entry.return_value = SimpleNamespace(id=ENTRY_ID, state="saved", format="hardcover")
    lookups = _edition_lookup(monkeypatch, edition_fill, created=True)

    reply = server.update_reading_status(TITLE, AUTHOR, "reading")

    assert "(hardcover)" in reply
    assert [keys for _session, _model, keys in lookups] == [{"work_id": WORK_ID, "format": "hardcover"}]
    assert queue == [_task("hardcover")]


def test_a_book_already_being_read_is_left_alone_and_queues_nothing(monkeypatch, timeline, queue, chat):
    chat.active_entry.return_value = SimpleNamespace(id=ENTRY_ID, state="reading", format="ebook")
    lookups = _edition_lookup(monkeypatch, edition_fill, created=True)

    reply = server.update_reading_status(TITLE, AUTHOR, "reading", format="audiobook")

    assert reply == f"'{TITLE}' is already marked as reading."
    chat.start.assert_not_called()
    assert lookups == []
    assert queue == []


def test_starting_with_no_format_known_writes_and_queues_nothing(monkeypatch, timeline, queue, chat):
    lookups = _edition_lookup(monkeypatch, edition_fill, created=True)

    reply = server.update_reading_status(TITLE, AUTHOR, "reading")

    assert reply == server.ASK_FORMAT_REPLY
    chat.save.assert_not_called()
    chat.start.assert_not_called()
    assert lookups == []
    assert queue == []


def test_starting_in_a_refused_format_through_the_librarian_queues_nothing(monkeypatch, timeline, queue, chat):
    lookups = _edition_lookup(monkeypatch, edition_fill, created=True)

    reply = server.update_reading_status(TITLE, AUTHOR, "reading", format="vinyl")

    assert reply.startswith("Error: format must be one of")
    assert timeline.sessions == []
    assert lookups == []
    assert queue == []


def test_a_start_that_is_refused_through_the_librarian_queues_nothing(monkeypatch, timeline, queue, chat):
    chat.start.side_effect = service.InvalidTransition("cannot start an entry that is reading")
    lookups = _edition_lookup(monkeypatch, edition_fill, created=True)

    reply = server.update_reading_status(TITLE, AUTHOR, "reading", format="audiobook")

    assert reply.startswith("Error updating status")
    assert lookups == []
    assert timeline.events == ["rollback"]
    assert queue == []


def test_a_queue_failure_never_fails_a_start_through_the_librarian(monkeypatch, timeline, queue_is_down, chat, caplog):
    _edition_lookup(monkeypatch, edition_fill, created=True)

    with caplog.at_level(logging.ERROR, logger=edition_fill.__name__):
        reply = server.update_reading_status(TITLE, AUTHOR, "reading", format="audiobook")

    assert reply == f"Marked '{TITLE}' as reading (audiobook). It is under Reading now on the To Read list."
    assert timeline.events == ["commit"]
    assert f"edition-completion enqueue failed for work {WORK_ID}" in caplog.text


def test_no_queue_configured_never_fails_a_start_through_the_librarian(
    monkeypatch, timeline, no_queue_configured, chat
):
    _edition_lookup(monkeypatch, edition_fill, created=True)

    reply = server.update_reading_status(TITLE, AUTHOR, "reading", format="audiobook")

    assert reply.startswith(f"Marked '{TITLE}' as reading (audiobook)")
    assert timeline.events == ["commit"]


# --- Start reading from the To Read list (POST /api/to-read/{id}/start) --------------------------


@pytest.fixture
def start_route(monkeypatch, timeline):
    """The route over a counting manager, with the service's move and the payload stubbed.
    Returns the list of (session, kwargs) the service's `start` was called with."""
    started: list[tuple] = []

    def _start(session, **kwargs):
        started.append((session, kwargs))
        return SimpleNamespace(id=ENTRY_ID, work_id=WORK_ID)

    monkeypatch.setattr(service, "start", _start)
    monkeypatch.setattr(api, "_load_payload", lambda session, user_id, entry_id: {"id": str(entry_id)})
    monkeypatch.setattr(api, "db_manager", _CountingManager(timeline))
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=ME, email="reader@example.test"),
    )
    return started


def _post_start(fmt="Audiobook"):
    return TestClient(api_main.app).post(f"/api/to-read/{ENTRY_ID}/start", json={"format": fmt})


def test_starting_in_a_new_format_from_the_list_creates_the_edition_and_queues_its_fill(
    monkeypatch, timeline, queue, start_route
):
    lookups = _edition_lookup(monkeypatch, edition_fill, created=True)

    resp = _post_start()

    assert (resp.status_code, resp.json()) == (200, {"id": str(ENTRY_ID)})
    (session,) = timeline.sessions
    assert start_route == [(session, {"user_id": ME, "entry_id": ENTRY_ID, "fmt": "audiobook"})]
    # The edition is made in the transaction that moves the entry: both or neither.
    assert lookups == [(session, Edition, {"work_id": WORK_ID, "format": "audiobook"})]
    assert timeline.events == ["commit", "queue"]
    assert queue == [_task("audiobook")]


def test_starting_in_a_format_the_work_already_has_from_the_list_queues_nothing(
    monkeypatch, timeline, queue, start_route
):
    _edition_lookup(monkeypatch, edition_fill, created=False)

    assert _post_start("ebook").status_code == 200

    assert timeline.events == ["commit"]
    assert queue == []


@pytest.mark.parametrize(
    ("refusal", "status"),
    [(service.EntryNotFound("x"), 404), (service.InvalidTransition("x"), 409)],
)
def test_a_start_the_service_refuses_from_the_list_queues_nothing(
    monkeypatch, timeline, queue, start_route, refusal, status
):
    def _refuse(session, **kwargs):
        raise refusal

    monkeypatch.setattr(service, "start", _refuse)
    lookups = _edition_lookup(monkeypatch, edition_fill, created=True)

    assert _post_start().status_code == status

    assert lookups == []
    assert timeline.events == ["rollback"]
    assert queue == []


@pytest.mark.parametrize("fmt", [None, "", "Unknown", "vinyl"])
def test_a_start_in_a_refused_format_from_the_list_queues_nothing(monkeypatch, timeline, queue, start_route, fmt):
    lookups = _edition_lookup(monkeypatch, edition_fill, created=True)

    assert _post_start(fmt).status_code == 422

    assert (start_route, lookups, timeline.sessions, queue) == ([], [], [], [])


def test_a_queue_failure_never_fails_a_start_from_the_list(monkeypatch, timeline, queue_is_down, start_route, caplog):
    _edition_lookup(monkeypatch, edition_fill, created=True)

    with caplog.at_level(logging.ERROR, logger=edition_fill.__name__):
        resp = _post_start()

    assert (resp.status_code, resp.json()) == (200, {"id": str(ENTRY_ID)})
    assert timeline.events == ["commit"]
    assert f"edition-completion enqueue failed for work {WORK_ID}" in caplog.text


def test_no_queue_configured_never_fails_a_start_from_the_list(monkeypatch, timeline, no_queue_configured, start_route):
    _edition_lookup(monkeypatch, edition_fill, created=True)

    assert _post_start().status_code == 200
    assert timeline.events == ["commit"]


# --- the import worker ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_format", "fmt"),
    [("audiobook", "audiobook"), ("Trade Paperback", "paperback"), ("Unknown Binding", "ebook"), (None, "ebook")],
)
def test_an_import_row_logs_its_read_in_the_format_the_fast_pass_made_the_edition_in(monkeypatch, raw_format, fmt):
    """Why a bulk import of new books queues no fill: the fast pass persists the new work's
    edition in the row's format WITH its details, and the read is then logged in that same
    format, so add_read_event finds the edition instead of creating an empty one. (That
    persist really makes the edition in that format is pinned against Postgres.)"""
    row = SimpleNamespace(
        status="pending",
        raw_title=TITLE,
        raw_author=AUTHOR,
        raw_format=raw_format,
        date_completed=date(2024, 3, 9),
        rating=5,
        notes=None,
        destination="history",
        shelf="read",
        user_id=ME,
        outcome=None,
        work_id=None,
    )
    timeline = _Timeline()

    def configure(session):
        session.get.return_value = row

    monkeypatch.setattr(worker, "db_manager", _CountingManager(timeline, configure))
    monkeypatch.setattr(worker, "enqueue_enrichment", lambda work_id, user_id=None: True)
    seen = {}

    def _enrich_fast(title, author, fast_fmt):
        seen["fast"] = fast_fmt
        return WORK_ID, True

    def _add_read_event(work_id, *, completed, rating, notes, fmt):
        seen["read"] = fmt
        return {"read_number": 1, "already_logged": False, "pick_resolved": False, "to_read_resolved": False}

    monkeypatch.setattr(worker.two_phase, "enrich_fast", _enrich_fast)
    monkeypatch.setattr(worker.two_phase, "add_read_event", _add_read_event)

    assert worker.process_import_row(uuid4()) == "done"

    assert seen == {"fast": fmt, "read": fmt}
    assert (row.status, row.outcome, row.work_id) == ("done", "created", WORK_ID)


@pytest.mark.parametrize("fmt", ["ebook", "audiobook", "paperback", "hardcover"])
def test_the_fast_pass_persists_the_edition_in_the_format_it_was_asked_for(fmt):
    """The row the persist reads carries the caller's format beside what the scouts found, so
    the edition is created in the format the read is then logged in. (No scout reports a
    "format" of its own today; one that did would override the caller's in `_run_scouts`.)"""

    class _Scouts:
        def enrich(self, title, author, format="Paperback", **kwargs):
            return {"title": title, "isbn_13": "9781234567897", "page_count": 412, "genres": ["Fantasy"]}

    row = two_phase._run_scouts(_Scouts(), title=TITLE, author=AUTHOR, fmt=fmt, write_fallback_tropes=False)

    assert (row["format"], row["isbn_13"], row["page_count"]) == (fmt, "9781234567897", 412)


# --- every door that logs a read, with its caller's own sessions counted (PR #307 review) --------
#
# The cases above measure add_read_event's own session. These drive it through each caller,
# with the caller's manager and add_read_event's on ONE timeline: a caller that held a session
# around the call would show as a session open while the task is queued.


@pytest.fixture
def logged_read(monkeypatch, timeline):
    """The real add_read_event over a counting manager, creating its edition, with nothing
    on the reader's list or picks."""
    monkeypatch.setattr(two_phase.toread, "mark_finished", lambda s, **k: False)
    monkeypatch.setattr(two_phase, "_resolve_active_pick", lambda s, **k: False)
    monkeypatch.setattr(two_phase, "db_manager", _CountingManager(timeline, _read_session()))
    monkeypatch.setattr(two_phase, "enrich_fast", lambda title, author, fmt="ebook": (WORK_ID, False))
    return _edition_lookup(monkeypatch, two_phase, created=True)


def test_a_read_logged_through_the_librarians_status_tool_queues_after_both_sessions_have_closed(
    timeline, queue, chat, logged_read
):
    reply = server.update_reading_status(TITLE, AUTHOR, "read", date_completed="2024-05-01", format="Paperback")

    assert reply == f"Successfully updated status for '{TITLE}' to read."
    assert [keys for _session, _model, keys in logged_read] == [{"work_id": WORK_ID, "format": "paperback"}]
    assert timeline.events == ["commit", "commit", "queue"]  # the tool's lookup, the read, then the task
    assert queue == [_task("paperback")]  # open_sessions == 0


def test_a_read_logged_through_the_librarians_history_tool_queues_after_its_session_has_closed(
    monkeypatch, timeline, queue, logged_read
):
    # The tool opens no session of its own today; counted, so that one held around the read shows.
    monkeypatch.setattr(server, "db_manager", _CountingManager(timeline))

    reply = server.add_book_to_history(TITLE, AUTHOR, date_completed="2024-05-01", rating=4, format="Hardback")

    # The reply names the title the catalog stores, not the one asked for (GH #285).
    assert reply.startswith(f"Added '{STORED_TITLE}' to your reading history")
    assert timeline.events == ["commit", "queue"]
    assert queue == [_task("hardcover")]


def test_a_read_logged_by_finishing_from_the_list_queues_with_no_session_of_the_routes_open(
    monkeypatch, timeline, queue, logged_read
):
    entry = SimpleNamespace(state="reading", work_id=WORK_ID, format="audiobook")
    monkeypatch.setattr(service, "get_entry", lambda session, **kwargs: entry)
    monkeypatch.setattr(api, "_load_payload", lambda session, user_id, entry_id: {"id": str(entry_id)})
    monkeypatch.setattr(api, "db_manager", _CountingManager(timeline))
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=ME, email="reader@example.test"),
    )

    resp = TestClient(api_main.app).post(f"/api/to-read/{ENTRY_ID}/finish", json={"date_completed": "2024-05-01"})

    assert resp.status_code == 200
    assert (resp.json()["entry"], resp.json()["read_number"], resp.json()["already_logged"]) == (
        {"id": str(ENTRY_ID)},
        1,
        False,
    )
    # The route reads the entry, the read commits, the task is queued, the route reads back.
    assert timeline.events == ["commit", "commit", "queue", "commit"]
    assert queue == [_task("audiobook")]


def test_a_read_logged_through_post_books_queues_after_its_session_has_closed(
    monkeypatch, timeline, queue, logged_read
):
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=ME, email="reader@example.test"),
    )
    body = {"title": TITLE, "author": AUTHOR, "format": "paperback", "date_completed": "2024-05-01"}

    resp = TestClient(api_main.app).post("/api/books", json=body)

    assert (resp.status_code, resp.json()["already_logged"]) == (200, False)
    assert timeline.events == ["commit", "queue"]
    assert queue == [_task("paperback")]


def test_a_read_logged_by_the_import_worker_queues_with_no_session_of_the_workers_open(
    monkeypatch, timeline, queue, logged_read
):
    row = SimpleNamespace(
        status="pending",
        raw_title=TITLE,
        raw_author=AUTHOR,
        raw_format="Audible Audio",
        date_completed=date(2024, 3, 9),
        rating=None,
        notes=None,
        destination="history",
        shelf="read",
        user_id=ME,
        outcome=None,
        work_id=None,
    )

    def configure(session):
        session.get.return_value = row

    monkeypatch.setattr(worker, "db_manager", _CountingManager(timeline, configure))
    monkeypatch.setattr(worker, "enqueue_enrichment", _raise_if_called("a deep pass for a work that existed"))

    assert worker.process_import_row(uuid4()) == "done"

    assert (row.status, row.outcome, row.work_id) == ("done", "linked", WORK_ID)
    # The worker claims the row, the read commits, the task is queued, the worker finishes the row.
    assert timeline.events == ["commit", "commit", "queue", "commit"]
    assert queue == [_task("audiobook")]  # for the row's reader, with no session open


def _raise_if_called(what: str):
    def _refuse(*args, **kwargs):
        raise AssertionError(what)

    return _refuse


# --- the eval harness's queue guard (PR #307 review) ----------------------------------------------
#
# `evals.suite.recording_enrichment` exists because a real enqueue from an eval run would
# reach prod's queue. Before GH #304 no chat tool could reach the completion enqueue, so the
# guard replaced only `enqueue_enrichment`. An eval case that starts a book as an audiobook,
# or logs a read in a new format, now can.


@pytest.fixture
def prod_queue_in_the_environment(monkeypatch):
    """A host whose environment holds the Cloud Tasks variables: the real enqueue would put a
    task on that queue. Returns the client it would use, so a test can see it was never used."""
    monkeypatch.setenv("CLOUD_TASKS_QUEUE", "projects/prod/locations/us-central1/queues/enrich")
    monkeypatch.setenv("ENRICH_TARGET_BASE_URL", "https://prod.example.run.app")
    monkeypatch.setenv("ENRICH_INVOKER_SA", "queue@prod.iam.gserviceaccount.com")
    client = MagicMock()
    monkeypatch.setattr(tasks, "_client", lambda: client)
    return client


def test_an_eval_case_that_starts_a_book_as_an_audiobook_never_reaches_the_real_queue(
    monkeypatch, timeline, chat, prod_queue_in_the_environment
):
    from agentic_librarian.evals import suite

    _edition_lookup(monkeypatch, edition_fill, created=True)
    real = edition_fill.enqueue_edition_completion

    with suite.recording_enrichment() as recorder:
        reply = server.update_reading_status(TITLE, AUTHOR, "reading", format="audiobook")

    assert reply.startswith(f"Marked '{TITLE}' as reading (audiobook)")
    prod_queue_in_the_environment.create_task.assert_not_called()
    assert recorder.completions == [(str(WORK_ID), "audiobook", str(ME))]
    assert recorder.calls == []  # the deep-pass record is a separate list, as before
    assert edition_fill.enqueue_edition_completion is real  # put back when the run ends


def test_an_eval_case_that_logs_a_read_in_a_new_format_never_reaches_the_real_queue(
    timeline, logged_read, prod_queue_in_the_environment
):
    from agentic_librarian.evals import suite

    with suite.recording_enrichment() as recorder:
        reply = server.add_book_to_history(TITLE, AUTHOR, date_completed="2024-05-01", format="paperback")

    # The reply names the title the catalog stores, not the one asked for (GH #285).
    assert reply.startswith(f"Added '{STORED_TITLE}' to your reading history")
    prod_queue_in_the_environment.create_task.assert_not_called()
    assert recorder.completions == [(str(WORK_ID), "paperback", str(ME))]


def test_the_eval_guard_on_the_completion_queue_stays_while_a_case_is_still_in_flight(
    monkeypatch, prod_queue_in_the_environment
):
    """The harness's rule for the deep-pass guard, kept for this one: a case still running
    when the run ends would reach the real queue if the guard were lifted under it."""
    from agentic_librarian.evals import suite

    real = edition_fill.enqueue_edition_completion
    monkeypatch.setattr(edition_fill, "enqueue_edition_completion", real)  # restored after the test

    with suite.recording_enrichment(held=lambda: True) as recorder:
        pass

    assert edition_fill.enqueue_edition_completion is not real
    assert edition_fill.request(WORK_ID, "audiobook", user_id=ME) is True
    assert recorder.completions == [(str(WORK_ID), "audiobook", str(ME))]
    prod_queue_in_the_environment.create_task.assert_not_called()


def test_the_eval_guard_is_lifted_when_the_run_fails(prod_queue_in_the_environment):
    from agentic_librarian.evals import suite

    real = edition_fill.enqueue_edition_completion

    with pytest.raises(RuntimeError, match="boom"), suite.recording_enrichment():
        raise RuntimeError("boom")

    assert edition_fill.enqueue_edition_completion is real
