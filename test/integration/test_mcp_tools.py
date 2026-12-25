import json
from unittest.mock import patch
from uuid import UUID

import pytest
from sqlalchemy import text

from agentic_librarian.db.models import (
    Author,
    Edition,
    ReadingHistory,
    Suggestions,
    Trope,
    Work,
    WorkContributor,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.mcp import server as mcp_server
from agentic_librarian.mcp.server import (
    check_reading_history,
    log_suggestion,
    search_internal_database,
    set_db_manager,
    update_reading_status,
    update_suggestion_status,
)


@pytest.fixture
def standard_books():
    with open("test/data/standard_books.json") as f:
        return json.load(f)


@pytest.mark.db_integration
def test_mcp_discovery_and_filtering_real_db(db_url, standard_books):
    """Verify high-level MCP tool interactions using a real database."""
    test_db_manager = DatabaseManager(db_url)
    set_db_manager(test_db_manager)
    # update_reading_status logs the read through two_phase; without this the test only
    # passed when an earlier test had left two_phase pointed at the test database.
    two_phase.set_db_manager(test_db_manager)

    with test_db_manager.get_session() as session:
        session.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))

        # 1. Seed DB
        for book in standard_books:
            author = Author(name=book["author"])
            session.add(author)
            session.flush()

            work = Work(title=book["title"], genres=book["genres"])
            session.add(work)
            session.flush()

            wc = WorkContributor(work=work, author=author, role="Author")
            session.add(wc)
            session.flush()

            for trope_name in book["tropes"]:
                trope = Trope(name=trope_name, embedding=[0.1] * 1536)
                session.add(trope)
                session.flush()
                wt = WorkTrope(work=work, trope=trope)
                session.add(wt)

        # Commit the seed: the MCP tools open their own independent sessions
        # (coarse-grained, ADR-013), so they can only see committed data.
        session.commit()

        # 2. Verify search_internal_database
        with patch("agentic_librarian.mcp.server.TropeManager._get_embedding", return_value=[0.1] * 1536):
            results = search_internal_database(target_tropes=["any"])
            assert len(results) > 0

            # 3. Verify check_reading_history (Initial: Unread)
            status = check_reading_history(standard_books[0]["title"], standard_books[0]["author"])
            assert status["status"] == "Unread"

            # 4. Verify update_reading_status
            reply = update_reading_status(
                standard_books[0]["title"], standard_books[0]["author"], "read", format="ebook"
            )
            assert reply.startswith("Successfully updated status"), reply

            # 5. Verify check_reading_history (Now: Read)
            status_after = check_reading_history(standard_books[0]["title"], standard_books[0]["author"])
            assert status_after["status"] == "Read"


@pytest.mark.db_integration
def test_suggestion_persistence_real_db(db_url, standard_books):
    test_db_manager = DatabaseManager(db_url)
    set_db_manager(test_db_manager)
    with test_db_manager.get_session() as session:
        # Create a work to suggest
        author = Author(name="Persistence Author")
        session.add(author)
        session.flush()
        work = Work(title="Persistent Title")
        session.add(work)
        session.flush()
        wc = WorkContributor(work=work, author=author, role="Author")
        session.add(wc)
        session.flush()

        # Commit the seed: log_suggestion opens its own session and references
        # work_id as an FK, so the work must be committed first.
        session.commit()

        # Log it
        log_suggestion(work_id=str(work.id), context="Vibe", justification="Logic")

        # GH #163: a logged pick is a pitch the Librarian can recall, and is held back from
        # fresh candidates; it is NOT on the reader's To Read list. Patch the embedding so
        # ranking needs no API call — db_integration runs in CI with only a dummy key.
        with (
            patch("agentic_librarian.mcp.server.TropeManager._get_embedding", return_value=[0.1] * 1536),
            patch("agentic_librarian.mcp.server._warm_embeddings", lambda texts: None),
        ):
            recalled = mcp_server.recall_pitches("any")
        assert [(r["title"], r["status"], r["on_list"]) for r in recalled] == [("Persistent Title", "pitched", False)]
        assert mcp_server.get_excluded_work_ids() == {str(work.id)}
        assert mcp_server.get_to_read_list([], []) == []


@pytest.fixture
def seeded_work_id(db_url):
    """Create a minimal Work (with one contributor) in the test DB and return its str UUID.
    Follows the seeding style of test_suggestion_persistence_real_db: create a local
    DatabaseManager, call set_db_manager, seed inside a committed session."""
    test_db_manager = DatabaseManager(db_url)
    set_db_manager(test_db_manager)
    two_phase.set_db_manager(test_db_manager)  # add_book_to_history now routes through two_phase
    with test_db_manager.get_session() as session:
        author = Author(name="Security Test Author")
        session.add(author)
        session.flush()
        work = Work(title="Security Test Work")
        session.add(work)
        session.flush()
        wc = WorkContributor(work=work, author=author, role="Author")
        session.add(wc)
        session.flush()
        session.commit()
        return str(work.id)


@pytest.mark.db_integration
def test_log_suggestion_rejects_invalid_and_missing_work(db_url):
    # SEC-002: ids are validated upfront; a valid-but-unknown UUID is rejected by a
    # referent check, not by an IntegrityError.
    test_db_manager = DatabaseManager(db_url)
    set_db_manager(test_db_manager)
    assert "Error" in log_suggestion(work_id="the daughters war", context="rec", justification="x")
    missing = "0b54ee04-19b9-4cd9-a0a3-9bb9a89c0f1e"
    out = log_suggestion(work_id=missing, context="rec", justification="x")
    assert "Error" in out and "no work exists" in out
    with mcp_server.db_manager.get_session() as session:
        assert session.query(Suggestions).count() == 0  # rejections wrote NOTHING


@pytest.mark.db_integration
def test_log_suggestion_caps_context_and_refuses_an_overlong_justification(db_url, seeded_work_id):
    # GH #128: context is truncated; a justification too long to be about one book is not stored
    # at all (a truncated prefix of a multi-book reply is still the wrong text). The pick survives.
    out = log_suggestion(
        work_id=seeded_work_id,
        context="c" * 500,
        justification="j" * (mcp_server.MAX_JUSTIFICATION_CHARS + 1),
        conversation_id="not-a-uuid",
    )
    assert out.startswith("Logged suggestion") and "NOT stored" in out
    with mcp_server.db_manager.get_session() as session:
        (row,) = session.query(Suggestions).filter_by(work_id=seeded_work_id).all()
        assert row.justification is None
        assert len(row.context) == 200
        assert row.conversation_id is None
        assert row.status == "Suggested"


@pytest.mark.db_integration
def test_log_suggestion_retry_fills_a_missing_justification_once(db_url, seeded_work_id):
    # The retry the tool asks for after a refusal: same active pick, rationale added — and a
    # later call never replaces it.
    log_suggestion(work_id=seeded_work_id, context="rec", justification="j" * 5000)
    retry = log_suggestion(work_id=seeded_work_id, context="other", justification="  A quiet heist novel. ")
    assert "not duplicated" in retry and "justification added" in retry
    again = log_suggestion(work_id=seeded_work_id, context="other", justification="A different reason.")
    assert "not duplicated" in again and "justification added" not in again
    with mcp_server.db_manager.get_session() as session:
        (row,) = session.query(Suggestions).filter_by(work_id=seeded_work_id).all()
        assert row.justification == "A quiet heist novel."
        assert row.context == "rec"
        assert row.status == "Suggested"


@pytest.mark.db_integration
def test_log_suggestion_stores_a_one_book_justification_verbatim(db_url, seeded_work_id):
    out = log_suggestion(work_id=seeded_work_id, context="rec", justification="A quiet heist novel.")
    assert out == f"Logged suggestion for work {seeded_work_id}."
    with mcp_server.db_manager.get_session() as session:
        (row,) = session.query(Suggestions).filter_by(work_id=seeded_work_id).all()
        assert row.justification == "A quiet heist novel."


@pytest.mark.db_integration
def test_update_suggestion_status_enforces_enum(db_url, seeded_work_id):
    log_suggestion(work_id=seeded_work_id, context="rec", justification="x")
    out = update_suggestion_status(work_id=seeded_work_id, status="Banana", title="Security Test Work")
    assert out == "Error: status must be one of Dismissed, Removed; got 'Banana'."  # names the allowed values
    with mcp_server.db_manager.get_session() as session:
        row = (
            session.query(Suggestions)
            .filter_by(work_id=seeded_work_id)
            .order_by(Suggestions.suggested_at.desc())
            .first()
        )
        assert row.status == "Suggested"  # rejection did not mutate
    # GH #163: the statuses older releases wrote are refused too, and mutate nothing.
    out = update_suggestion_status(work_id=seeded_work_id, status="already read", title="Security Test Work")
    assert out.startswith("Error: status must be one of Dismissed, Removed")
    # Case-insensitive normalization to the canonical value:
    out = update_suggestion_status(work_id=seeded_work_id, status="dismissed", title="Security Test Work")
    assert out == "Marked 'Security Test Work' as Not for me."
    with mcp_server.db_manager.get_session() as session:
        (row,) = session.query(Suggestions).filter_by(work_id=seeded_work_id).all()
        assert row.status == "Dismissed"
        assert row.verdict_at is not None


@pytest.mark.db_integration
def test_update_reading_status_rejects_unknown_status_instead_of_false_success(db_url, seeded_work_id):
    # SEC-002 regression: unknown statuses previously returned "Successfully updated..."
    # while writing NOTHING. They must now return an honest error and write nothing.
    with mcp_server.db_manager.get_session() as session:
        work = session.get(Work, UUID(seeded_work_id))
        title = work.title
        author = work.contributors[0].author.name
        before = session.query(ReadingHistory).count()
    out = mcp_server.update_reading_status(title=title, author=author, status="abandoned")
    assert "Error" in out and "read" in out  # names the allowed values
    with mcp_server.db_manager.get_session() as session:
        assert session.query(ReadingHistory).count() == before  # nothing written


@pytest.mark.db_integration
def test_update_reading_status_validates_title_author_shape(db_url):
    test_db_manager = DatabaseManager(db_url)
    set_db_manager(test_db_manager)
    assert "Error" in mcp_server.update_reading_status(title="  ", author="A", status="read")
    assert "Error" in mcp_server.update_reading_status(title="T", author="", status="read")
    assert "Error" in mcp_server.update_reading_status(title="x" * 501, author="A", status="read")


@pytest.mark.db_integration
def test_update_reading_status_dup_guard_same_resolved_date(db_url, seeded_work_id):
    """GH #112: calling update_reading_status twice with the SAME resolved completion
    date (here, the same year -> same Jan-1 convention date) must log only ONE
    ReadingHistory row — the add_read_event dup guard, inherited for free."""
    with mcp_server.db_manager.get_session() as session:
        work = session.get(Work, UUID(seeded_work_id))
        title = work.title
        author = work.contributors[0].author.name

    out1 = mcp_server.update_reading_status(title=title, author=author, status="read", year=2019, format="ebook")
    assert "Successfully updated" in out1
    out2 = mcp_server.update_reading_status(title=title, author=author, status="read", year=2019, format="ebook")
    assert "already logged" in out2

    with mcp_server.db_manager.get_session() as session:
        rows = session.query(ReadingHistory).join(Edition).filter(Edition.work_id == UUID(seeded_work_id)).all()
        assert len(rows) == 1
        assert rows[0].date_completed.isoformat() == "2019-01-01"


# ---------------------------------------------------------------------------
# add_book_to_history tests
# ---------------------------------------------------------------------------


def _stub_enrich(monkeypatch, work_id):
    """add_book_to_history delegates get-or-create+enrichment to two_phase.enrich_fast —
    stub it as a dedup HIT (created=False) so tests are offline-deterministic and exercise
    no enqueue side effect."""
    monkeypatch.setattr(mcp_server.two_phase, "enrich_fast", lambda *a, **kw: (UUID(work_id), False))


@pytest.mark.db_integration
def test_add_book_logs_a_read_event(db_url, seeded_work_id, monkeypatch):
    _stub_enrich(monkeypatch, seeded_work_id)
    out = mcp_server.add_book_to_history(
        title="Seeded Book", author="Seeded Author", date_completed="2026-06-01", rating=5, notes="great"
    )
    # The stub resolves "Seeded Book" to the seeded work, which is stored as "Security Test
    # Work": the reply names the stored title, so the model sees which book the read is on
    # (PR #306 review).
    assert "Added 'Security Test Work'" in out and "read #1" in out
    with mcp_server.db_manager.get_session() as session:
        rows = session.query(ReadingHistory).join(Edition).filter(Edition.work_id == UUID(seeded_work_id)).all()
        assert len(rows) == 1
        assert rows[0].date_completed.isoformat() == "2026-06-01"
        assert rows[0].user_rating == 5
        assert rows[0].user_notes == "great"


@pytest.mark.db_integration
def test_add_book_same_date_duplicate_noops_but_new_date_is_a_reread(db_url, seeded_work_id, monkeypatch):
    _stub_enrich(monkeypatch, seeded_work_id)
    mcp_server.add_book_to_history(title="Seeded Book", author="Seeded Author", date_completed="2024-01-01")
    # Same work + same date -> duplicate guard, no second row.
    out = mcp_server.add_book_to_history(title="Seeded Book", author="Seeded Author", date_completed="2024-01-01")
    assert "already logged" in out
    # Different date -> a RE-READ: new row, original untouched, message counts reads.
    out = mcp_server.add_book_to_history(title="Seeded Book", author="Seeded Author", date_completed="2026-05-01")
    assert "read #2" in out
    with mcp_server.db_manager.get_session() as session:
        dates = sorted(
            r.date_completed.isoformat()
            for r in session.query(ReadingHistory).join(Edition).filter(Edition.work_id == UUID(seeded_work_id))
        )
        assert dates == ["2024-01-01", "2026-05-01"]


@pytest.mark.db_integration
def test_add_book_defaults_date_to_today(db_url, seeded_work_id, monkeypatch):
    from datetime import date as _date

    _stub_enrich(monkeypatch, seeded_work_id)
    out = mcp_server.add_book_to_history(title="Seeded Book", author="Seeded Author")
    assert "Added" in out
    with mcp_server.db_manager.get_session() as session:
        row = session.query(ReadingHistory).join(Edition).filter(Edition.work_id == UUID(seeded_work_id)).one()
        assert row.date_completed == _date.today()


@pytest.mark.db_integration
def test_add_book_rejections_write_nothing(db_url, monkeypatch):
    # Validation precedes enrichment: a call that reaches enrich here is a failure.
    def _fail_enrich(*a, **kw):
        pytest.fail("enrich must not run on invalid input")

    monkeypatch.setattr(mcp_server.two_phase, "enrich_fast", _fail_enrich)
    test_db_manager = DatabaseManager(db_url)
    set_db_manager(test_db_manager)
    two_phase.set_db_manager(test_db_manager)  # add_book_to_history now routes through two_phase
    assert "Error" in mcp_server.add_book_to_history(title="  ", author="A")
    assert "Error" in mcp_server.add_book_to_history(title="T", author="A", date_completed="June 1st")
    assert "Error" in mcp_server.add_book_to_history(title="T", author="A", date_completed="2999-01-01")
    assert "Error" in mcp_server.add_book_to_history(title="T", author="A", rating=0)
    assert "Error" in mcp_server.add_book_to_history(title="T", author="A", rating=6)
    assert "Error" in mcp_server.add_book_to_history(title="T", author="A", rating=3.5)  # type: ignore[arg-type]
    assert "Error" in mcp_server.add_book_to_history(title="T", author="A", rating=True)  # type: ignore[arg-type]
    with mcp_server.db_manager.get_session() as session:
        assert session.query(ReadingHistory).count() == 0  # nothing written


@pytest.mark.db_integration
def test_add_book_unresolvable_title_errors(db_url, monkeypatch):
    monkeypatch.setattr(mcp_server.two_phase, "enrich_fast", lambda *a, **kw: None)
    test_db_manager = DatabaseManager(db_url)
    set_db_manager(test_db_manager)
    two_phase.set_db_manager(test_db_manager)  # add_book_to_history now routes through two_phase
    out = mcp_server.add_book_to_history(title="Definitely Fake", author="Nobody")
    assert "Error" in out and "could not resolve" in out


@pytest.mark.db_integration
def test_duplicate_noop_does_not_create_a_dangling_edition(db_url, seeded_work_id, monkeypatch):
    # Gemini (PR #37): the duplicate guard must run BEFORE edition get-or-create, otherwise
    # a duplicate add with a NEW format commits an empty Edition despite writing no history.
    _stub_enrich(monkeypatch, seeded_work_id)
    mcp_server.add_book_to_history(
        title="Seeded Book", author="Seeded Author", date_completed="2024-01-01", format="ebook"
    )
    with mcp_server.db_manager.get_session() as session:
        editions_before = session.query(Edition).filter_by(work_id=UUID(seeded_work_id)).count()
    out = mcp_server.add_book_to_history(
        title="Seeded Book", author="Seeded Author", date_completed="2024-01-01", format="hardcover"
    )
    assert "already logged" in out
    with mcp_server.db_manager.get_session() as session:
        assert session.query(Edition).filter_by(work_id=UUID(seeded_work_id)).count() == editions_before


@pytest.mark.db_integration
def test_check_reading_history_uses_latest_read(db_url, seeded_work_id, monkeypatch):
    # Pins the read-event model's guarantee: an old read + a recent re-read means
    # the work is NOT a re-read candidate (server.py already orders by date desc —
    # this test freezes that property).
    _stub_enrich(monkeypatch, seeded_work_id)
    mcp_server.add_book_to_history(title="Seeded Book", author="Seeded Author", date_completed="2020-01-01")
    mcp_server.add_book_to_history(title="Seeded Book", author="Seeded Author", date_completed="2026-06-01")
    with mcp_server.db_manager.get_session() as session:
        work = session.get(Work, UUID(seeded_work_id))
        title, author = work.title, work.contributors[0].author.name
    result = mcp_server.check_reading_history(title=title, author=author)
    assert result["date_completed"] == "2026-06-01"
    assert result["is_re_read_candidate"] is False
