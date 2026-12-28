"""The To Read list wired into what already existed (GH #160/#129): history writes, the
import worker, the Librarian's suggestion tools and candidate exclusion. Each test asserts
both tables — `to_read` AND `suggestions` — plus reading_history, since the bug class here
is "the right function ran and one of its promised side effects did not"."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select

from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user
from agentic_librarian.db.models import (
    ImportJob,
    ImportRow,
    ReadingHistory,
    Suggestions,
    ToRead,
    Trope,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.imports import worker
from agentic_librarian.mcp import server as mcp_server
from agentic_librarian.toread import service
from test.integration.toread_helpers import (
    count,
    history_count,
    make_read,
    make_suggestion,
    make_user,
    make_work,
    snapshot,
    suggestion_status,
)

pytestmark = pytest.mark.db_integration

ME = DEFAULT_USER_ID
_FIXTURE = json.loads((Path(__file__).parent.parent / "data" / "trope_embeddings.json").read_text())
_OLD = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def manager(db_url, monkeypatch):
    m = DatabaseManager(db_url)
    monkeypatch.setattr(two_phase, "db_manager", m)
    monkeypatch.setattr(worker, "db_manager", m)
    monkeypatch.setattr(mcp_server, "db_manager", m)
    monkeypatch.setattr(worker, "enqueue_enrichment", lambda work_id, user_id=None: True)
    yield m
    m.engine.dispose()


def _work(manager, title="Wired Book", author="Wired Author"):
    with manager.get_session() as s:
        return make_work(s, title, author)


def _save(manager, work_id, *, user_id=ME, source="reader", suggestion_id=None, reading_fmt=None, start=False):
    with manager.get_session() as s:
        entry, _ = service.save(s, user_id=user_id, work_id=work_id, source=source, suggestion_id=suggestion_id)
        if start:
            service.start(s, user_id=user_id, entry_id=entry.id, fmt=reading_fmt)
        s.flush()
        s.execute(ToRead.__table__.update().where(ToRead.id == entry.id).values(updated_at=_OLD))
        return entry.id


def _entries(manager, user_id=ME) -> list[dict]:
    with manager.get_session() as s:
        rows = s.execute(select(ToRead.__table__).where(ToRead.user_id == user_id)).mappings().all()
        return [dict(r) for r in rows]


def _snap(manager, entry_id) -> dict:
    with manager.get_session() as s:
        return snapshot(s, entry_id)


# --- add_read_event -----------------------------------------------------------------------


@pytest.mark.parametrize("start", [False, True], ids=["saved", "reading"])
def test_add_read_event_finishes_the_active_entry(manager, start):
    work_id = _work(manager)
    entry_id = _save(manager, work_id, start=start, reading_fmt="audiobook")
    before = _snap(manager, entry_id)

    event = two_phase.add_read_event(work_id, completed=date(2026, 5, 1), rating=4, notes=None, fmt="audiobook")

    assert event == {
        "read_number": 1,
        "already_logged": False,
        "pick_resolved": False,
        "to_read_resolved": True,
        "title": "Wired Book",
    }
    after = _snap(manager, entry_id)
    assert after["state"] == "finished"
    assert after["resolved_at"] is not None
    assert after["updated_at"] > before["updated_at"]
    assert {k for k in before if before[k] != after[k]} == {"state", "resolved_at", "updated_at"}
    with manager.get_session() as s:
        rows = s.query(ReadingHistory).filter_by(user_id=ME).all()
        assert [(r.date_completed, r.user_rating, r.edition.format) for r in rows] == [
            (date(2026, 5, 1), 4, "audiobook")
        ]


def test_add_read_event_already_logged_still_finishes_the_entry(manager):
    """Review Focus 2: the work and date are already in history. The entry must still
    leave the list, and no second history row may appear."""
    work_id = _work(manager)
    with manager.get_session() as s:
        make_read(s, work_id, date(2026, 5, 1))
    entry_id = _save(manager, work_id, start=True, reading_fmt="ebook")

    event = two_phase.add_read_event(work_id, completed=date(2026, 5, 1), rating=None, notes=None, fmt="ebook")

    assert event == {
        "read_number": 1,
        "already_logged": True,
        "pick_resolved": False,
        "to_read_resolved": True,
        "title": "Wired Book",
    }
    assert _snap(manager, entry_id)["state"] == "finished"
    with manager.get_session() as s:
        assert history_count(s) == 1


def test_add_read_event_resolves_the_pick_and_the_entry_together(manager):
    work_id = _work(manager)
    with manager.get_session() as s:
        sid = make_suggestion(s, work_id)
    entry_id = _save(manager, work_id, source="chat", suggestion_id=sid)

    event = two_phase.add_read_event(work_id, completed=date(2026, 5, 2), rating=None, notes=None, fmt="ebook")

    assert (event["pick_resolved"], event["to_read_resolved"]) == (True, True)
    assert _snap(manager, entry_id)["state"] == "finished"
    with manager.get_session() as s:
        assert suggestion_status(s, sid) == "Read"


def test_add_read_event_without_an_entry_reports_false_and_touches_no_one_elses(manager):
    work_id = _work(manager)
    with manager.get_session() as s:
        other = make_user(s)
    theirs = _save(manager, work_id, user_id=other)
    before = _snap(manager, theirs)

    event = two_phase.add_read_event(work_id, completed=date(2026, 5, 3), rating=None, notes=None, fmt="ebook")

    assert event["to_read_resolved"] is False
    assert _snap(manager, theirs) == before


# --- import worker ------------------------------------------------------------------------


def _import_row(manager, *, title, author, shelf, user_id=ME):
    with manager.get_session() as s:
        job = ImportJob(user_id=user_id, source="goodreads", total_rows=1)
        s.add(job)
        s.flush()
        row = ImportRow(
            import_job_id=job.id,
            user_id=user_id,
            raw_title=title,
            raw_author=author,
            raw_format=None,
            raw_date="",
            date_completed=None,
            destination="suggestion",
            shelf=shelf,
            status="pending",
        )
        s.add(row)
        s.flush()
        return row.id


def _outcome(manager, row_id):
    with manager.get_session() as s:
        row = s.get(ImportRow, row_id)
        return row.status, row.outcome


def test_import_to_read_shelf_saves_an_entry_and_no_suggestion(manager):
    work_id = _work(manager, "Wishlist Book", "W Author")
    row_id = _import_row(manager, title="Wishlist Book", author="W Author", shelf="to-read")

    assert worker.process_import_row(row_id) == "done"

    (entry,) = _entries(manager)
    assert (entry["work_id"], entry["source"], entry["state"]) == (work_id, "import", "saved")
    assert (entry["format"], entry["started_at"], entry["resolved_at"], entry["suggestion_id"]) == (
        None,
        None,
        None,
        None,
    )
    assert _outcome(manager, row_id) == ("done", "linked")
    with manager.get_session() as s:
        assert count(s, Suggestions) == 0
        assert history_count(s) == 0


def test_import_currently_reading_shelf_starts_in_reading_without_a_format(manager):
    work_id = _work(manager, "In Hand", "R Author")
    row_id = _import_row(manager, title="In Hand", author="R Author", shelf="currently-reading")
    before_call = datetime.now(UTC)

    assert worker.process_import_row(row_id) == "done"

    (entry,) = _entries(manager)
    assert (entry["work_id"], entry["source"], entry["state"]) == (work_id, "import", "reading")
    assert entry["format"] is None  # never "Unknown": asked for at Finished
    assert entry["started_at"] >= before_call
    assert entry["resolved_at"] is None
    with manager.get_session() as s:
        assert count(s, Suggestions) == 0
        assert history_count(s) == 0


@pytest.mark.parametrize("shelf", ["to-read", "currently-reading"])
def test_reimport_is_idempotent(manager, shelf):
    _work(manager, "Twice", "T Author")
    first = _import_row(manager, title="Twice", author="T Author", shelf=shelf)
    worker.process_import_row(first)
    (before,) = _entries(manager)

    second = _import_row(manager, title="Twice", author="T Author", shelf=shelf)
    assert worker.process_import_row(second) == "done"

    assert _entries(manager) == [before]
    assert _outcome(manager, second) == ("done", "duplicate")


def test_redelivery_of_a_processing_row_does_not_duplicate_or_restart(manager):
    """Cloud Tasks redelivers a row that never reached 'done'. The entry is found, not
    re-created, and `started_at` is not reset."""
    _work(manager, "Redelivered", "D Author")
    row_id = _import_row(manager, title="Redelivered", author="D Author", shelf="currently-reading")
    worker.process_import_row(row_id)
    (before,) = _entries(manager)
    with manager.get_session() as s:
        s.get(ImportRow, row_id).status = "processing"

    assert worker.process_import_row(row_id) == "done"

    assert _entries(manager) == [before]


def test_reimport_of_currently_reading_does_not_override_put_back(manager):
    """The reader put the book back after the first import. Re-importing the same file
    must not drag it into Reading now again."""
    _work(manager, "Put Back", "P Author")
    worker.process_import_row(_import_row(manager, title="Put Back", author="P Author", shelf="currently-reading"))
    (entry,) = _entries(manager)
    with manager.get_session() as s:
        service.put_back(s, user_id=ME, entry_id=entry["id"])
    (before,) = _entries(manager)
    assert before["state"] == "saved"

    worker.process_import_row(_import_row(manager, title="Put Back", author="P Author", shelf="currently-reading"))

    assert _entries(manager) == [before]


def test_import_is_scoped_to_the_rows_user(manager):
    _work(manager, "Theirs", "O Author")
    with manager.get_session() as s:
        other = make_user(s)
    row_id = _import_row(manager, title="Theirs", author="O Author", shelf="to-read", user_id=other)

    worker.process_import_row(row_id)

    assert _entries(manager, ME) == []
    assert [e["source"] for e in _entries(manager, other)] == ["import"]


# The Librarian's suggestion tools (log_suggestion, update_suggestion_status and the #163
# tools) are pinned in test_pitch_tools_db.py.

_WHY = "A tight heist with a crew you will root for."


# --- exclusion: Suggested picks UNION the To Read list ---------------------------------------

_ROMANCE = ["enemies to lovers", "slow burn romance"]


def _trope_work(manager, title):
    with manager.get_session() as s:
        work_id = make_work(s, title)
        for name in _ROMANCE:
            trope = s.execute(select(Trope).where(Trope.name == name)).scalar_one_or_none()
            if trope is None:
                trope = Trope(name=name, embedding=_FIXTURE[name])
                s.add(trope)
                s.flush()
            s.add(WorkTrope(work_id=work_id, trope_id=trope.id, justification=f"{title} embodies {name}."))
        return work_id


def _search_titles() -> set[str]:
    with patch("agentic_librarian.mcp.server.TropeManager._get_embedding", lambda self, text: _FIXTURE[text]):
        return {r["title"] for r in mcp_server.search_internal_database(target_tropes=["enemies to lovers"])}


def _put(manager, work_id, how):
    """Arrange one exclusion shape. Returns a callable that frees the work again."""
    if how == "suggested_pick_only":
        with manager.get_session() as s:
            sid = make_suggestion(s, work_id)

        def free():
            # GH #163: a pitch frees the book when its cooldown has passed (dismissing it
            # no longer does: a dismissal holds the book back for good).
            with manager.get_session() as s:
                s.get(Suggestions, sid).suggested_at = _OLD

        return free
    entry_id = _save(manager, work_id, source="reader", start=(how == "reading_entry_only"), reading_fmt="ebook")

    def free():
        with manager.get_session() as s:
            service.remove(s, user_id=ME, entry_id=entry_id)

    return free


@pytest.mark.parametrize("how", ["suggested_pick_only", "saved_entry_only", "reading_entry_only"])
def test_both_search_paths_exclude_picks_and_list_entries(manager, monkeypatch, how):
    """A pitch with no entry and an entry with no pitch (reader-added, imported) are both
    excluded, by BOTH paths, and both are candidates again once freed."""
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    excluded = _trope_work(manager, "On The List")
    _trope_work(manager, "Fresh")
    free = _put(manager, excluded, how)

    assert mcp_server.get_excluded_work_ids() == {str(excluded)}
    assert _search_titles() == {"Fresh"}

    free()

    assert mcp_server.get_excluded_work_ids() == set()
    assert _search_titles() == {"Fresh", "On The List"}


def test_exclusion_is_per_user(manager, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    work_id = _trope_work(manager, "Someone Else's")
    with manager.get_session() as s:
        other = make_user(s)
    _save(manager, work_id, user_id=other)

    assert mcp_server.get_excluded_work_ids() == set()
    assert _search_titles() == {"Someone Else's"}
    with as_user(other):
        assert mcp_server.get_excluded_work_ids() == {str(work_id)}
        assert _search_titles() == set()


def test_remove_from_the_list_leaves_a_recent_pitch_cooling_down(manager, monkeypatch):
    """GH #163: Remove is neutral. A book pitched recently, saved and then removed is still
    held back by the pitch's cooldown, and is a candidate again once that has passed."""
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    work_id = _trope_work(manager, "Pitched")
    with manager.get_session() as s:
        sid = make_suggestion(s, work_id)
    entry_id = _save(manager, work_id, source="chat", suggestion_id=sid)

    with manager.get_session() as s:
        service.remove(s, user_id=ME, entry_id=entry_id)

    assert _search_titles() == set()
    assert mcp_server.get_excluded_work_ids() == {str(work_id)}
    with manager.get_session() as s:
        assert suggestion_status(s, sid) == "Suggested"
        s.get(Suggestions, sid).suggested_at = _OLD

    assert _search_titles() == {"Pitched"}
    assert mcp_server.get_excluded_work_ids() == set()


# --- GH #81: the Librarian's tools never write a format outside the four --------------------


def _catalog_counts(manager) -> dict[str, int]:
    from agentic_librarian.db.models import Edition, Work

    with manager.get_session() as s:
        return {
            "works": count(s, Work),
            "editions": count(s, Edition),
            "history": history_count(s),
            "to_read": count(s, ToRead),
            "suggestions": count(s, Suggestions),
        }


def _edition_formats(manager, work_id) -> list[str | None]:
    from agentic_librarian.db.models import Edition

    with manager.get_session() as s:
        return sorted(
            (e.format for e in s.query(Edition).filter_by(work_id=work_id).all()), key=lambda value: value or ""
        )


def _suggest(manager, work_id):
    with manager.get_session() as s:
        return make_suggestion(s, work_id)


def _add_edition(manager, work_id, fmt) -> None:
    from agentic_librarian.db.models import Edition

    with manager.get_session() as s:
        s.add(Edition(work_id=work_id, format=fmt))


def test_read_with_no_format_and_an_ambiguous_work_asks_and_writes_nothing(manager):
    """Two editions, no format from the reader, and a saved entry that has none either. This
    used to log the read against a new "Unknown" edition."""
    work_id = _work(manager, "Two Editions", "T Author")
    _add_edition(manager, work_id, "ebook")
    _add_edition(manager, work_id, "audiobook")
    entry_id = _save(manager, work_id)
    pick_id = _suggest(manager, work_id)
    formats_before = _edition_formats(manager, work_id)
    counts_before = _catalog_counts(manager)
    with manager.get_session() as s:
        entry_before = snapshot(s, entry_id)

    reply = mcp_server.update_reading_status("Two Editions", "T Author", "read")

    assert reply == (
        "Error: nothing was logged for 'Two Editions'. Ask the reader which format "
        "(ebook, audiobook, paperback, hardcover), then call again with format."
    )
    assert _catalog_counts(manager) == counts_before
    assert _edition_formats(manager, work_id) == formats_before
    with manager.get_session() as s:
        assert snapshot(s, entry_id) == entry_before  # still saved, not finished
        assert suggestion_status(s, pick_id) == "Suggested"  # the pick is not resolved either


def test_read_after_the_reader_names_the_format_logs_it(manager):
    work_id = _work(manager, "Two Editions", "T Author")
    _add_edition(manager, work_id, "ebook")
    _add_edition(manager, work_id, "audiobook")
    assert mcp_server.update_reading_status("Two Editions", "T Author", "read").startswith("Error: nothing was logged")

    reply = mcp_server.update_reading_status("Two Editions", "T Author", "read", format="Audio CD")

    assert reply.startswith("Successfully updated status")
    with manager.get_session() as s:
        (read,) = s.query(ReadingHistory).all()
        assert read.edition.format == "audiobook"
    assert "Unknown" not in _edition_formats(manager, work_id)


@pytest.mark.parametrize("fmt", ["graphic novel", "Unknown", "vinyl"])
def test_add_book_to_history_with_an_unrecognised_format_writes_nothing(manager, fmt):
    work_id = _work(manager, "Already Here", "H Author")
    entry_id = _save(manager, work_id)
    counts_before = _catalog_counts(manager)
    formats_before = _edition_formats(manager, work_id)

    reply = mcp_server.add_book_to_history("Already Here", "H Author", date_completed="2020-01-02", format=fmt)

    assert reply == (
        f"Error: format must be one of ebook, audiobook, paperback, hardcover; got {fmt!r}. Nothing was written."
    )
    assert _catalog_counts(manager) == counts_before
    assert _edition_formats(manager, work_id) == formats_before
    with manager.get_session() as s:
        assert snapshot(s, entry_id)["state"] == "saved"


@pytest.mark.parametrize("fmt", ["graphic novel", "Unknown", None, ""])
def test_add_read_event_with_an_unrecognised_format_writes_nothing(manager, fmt):
    """Underneath the tools and routes: the write path itself refuses, before the To Read
    entry or the pick is resolved."""
    from agentic_librarian.core.formats import UnknownFormatError

    work_id = _work(manager, "Guarded", "G Author")
    entry_id = _save(manager, work_id)
    pick_id = _suggest(manager, work_id)
    counts_before = _catalog_counts(manager)
    formats_before = _edition_formats(manager, work_id)

    with as_user(ME), pytest.raises(UnknownFormatError):
        two_phase.add_read_event(work_id, completed=date(2020, 1, 2), rating=4, notes="n", fmt=fmt)

    assert _catalog_counts(manager) == counts_before
    assert _edition_formats(manager, work_id) == formats_before
    with manager.get_session() as s:
        assert snapshot(s, entry_id)["state"] == "saved"
        assert suggestion_status(s, pick_id) == "Suggested"
