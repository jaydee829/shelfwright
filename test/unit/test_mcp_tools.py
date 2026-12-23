from __future__ import annotations

import json
from datetime import date, timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from agentic_librarian.db.models import Author, Work, WorkContributor
from agentic_librarian.mcp.server import (
    check_reading_history,
    get_user_trope_preferences,
    get_work_details,
    search_internal_database,
    update_reading_status,
    update_suggestion_status,
)


@pytest.fixture
def standard_books():
    with open("test/data/standard_books.json") as f:
        return json.load(f)


@pytest.fixture
def mock_db_manager():
    # The To Read service runs real SQL through the session, which a MagicMock session
    # cannot answer meaningfully; these mock-session tests stub it as "nothing on the
    # list". Its behavior against Postgres is pinned in test_to_read_wiring_db.py.
    with (
        patch("agentic_librarian.mcp.server.db_manager") as mock,
        patch("agentic_librarian.mcp.server.toread") as to_read,
        patch("agentic_librarian.mcp.server.pitches") as pitches,
    ):
        session = MagicMock()
        mock.get_session.return_value.__enter__.return_value = session
        to_read.active_work_ids.return_value = set()
        to_read.active_entry.return_value = None
        to_read.remove_for_work.return_value = False
        to_read.VALID_FORMATS = ("ebook", "audiobook", "paperback", "hardcover")
        pitches.excluded_work_ids.return_value = set()
        mock.to_read = to_read
        yield mock


@pytest.fixture
def mock_trope_manager():
    with patch("agentic_librarian.mcp.server.TropeManager") as mock:
        tm_inst = mock.return_value
        tm_inst._get_embedding.return_value = [0.1] * 1536
        yield tm_inst


def test_search_internal_database_mock(mock_db_manager, mock_trope_manager, standard_books):
    session = mock_db_manager.get_session.return_value.__enter__.return_value

    # Setup mock return data using WorkContributor
    mock_works = []
    for b in standard_books:
        author = Author(name=b["author"])
        work = Work(id=uuid4(), title=b["title"])
        contributor = WorkContributor(work=work, author=author, role="Author")
        work.contributors = [contributor]
        mock_works.append(work)

    # To handle multiple different query chains, we use side_effect on session.query
    mock_query = MagicMock()
    session.query.return_value = mock_query

    # 1. Trope search: return a mock object with an ID
    mock_trope = MagicMock(id=uuid4())

    # We'll make most chain methods return the same mock_query
    mock_query.order_by.return_value = mock_query
    mock_query.limit.return_value = mock_query
    mock_query.join.return_value = mock_query
    mock_query.filter.return_value = mock_query
    mock_query.distinct.return_value = mock_query
    mock_query.options.return_value = mock_query  # Support .options()

    # session.query(...).all() calls, in order: trope prefilter, final Work retrieval (#125
    # rewrite — the ranked pool itself comes from session.execute(<select>).all(), mocked
    # separately below). The exclusion set comes from pitches.excluded_work_ids (#163),
    # stubbed empty by the fixture.
    mock_query.all.side_effect = [
        [mock_trope],  # nearest-tag trope prefilter
        mock_works,  # final Work retrieval
    ]

    # session.execute(<select>) calls, in order: "is any work style-tagged?" (GH #72, asked
    # before the session to decide whether tag embeddings are needed: no), trope-rank, the
    # same question again in the style arm. No work is tagged, so the style arm adds
    # nothing: style is read from tags only (ADR-087) and no legacy statement runs.
    trope_rank = MagicMock(all=MagicMock(return_value=[(mock_works[0].id, 0.1)]))
    no_tagged_work = MagicMock(scalar=MagicMock(return_value=False))
    session.execute.side_effect = [no_tagged_work, trope_rank, no_tagged_work]

    results = search_internal_database(target_tropes=["fantasy"], target_styles=["grimdark"])
    assert session.execute.call_count == 3
    assert len(results) == 1
    assert results[0]["id"] == str(mock_works[0].id)
    for row, work in zip(results, [mock_works[0]], strict=True):
        assert row["title"] == work.title
        assert row["authors"] == [c.author.name for c in work.contributors]
        assert row["genres"] == work.genres
        assert row["description"] == work.description


def test_check_reading_history_mock(mock_db_manager):
    session = mock_db_manager.get_session.return_value.__enter__.return_value

    # Robust mock: use a more flexible chain to ensure 'first()' returns None
    mock_query = session.query.return_value
    mock_query.join.return_value = mock_query
    mock_query.filter.return_value = mock_query
    mock_query.order_by.return_value = mock_query
    mock_query.first.return_value = None

    res = check_reading_history("Unread Book", "Author")
    assert res["status"] == "Unread"
    assert res["is_re_read_candidate"] is True


def test_update_reading_status_mock(mock_db_manager):
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    _mock_work_lookup(session)

    with patch("agentic_librarian.mcp.server.two_phase.add_read_event") as mock_add_read_event:
        mock_add_read_event.return_value = {"read_number": 1, "already_logged": False}
        resp = update_reading_status("Test Book", "Author", "read")

    assert "Successfully updated" in resp
    mock_add_read_event.assert_called_once()


def _mock_work_lookup(session, work_id="work-uuid", editions=None, title="Test Book", author="Author"):
    """update_reading_status resolves the work through two_phase.find_existing_work (the
    catalog's authors, then those authors' works; PR #295 review) and loads it by id, then
    reads its edition formats through the mocked query chain. The read-event write itself
    goes through two_phase.add_read_event (mocked separately per test), not this session.
    `editions` stubs the edition-format query's .all() result; by default the work has one
    ebook edition, so a "read" with no format has one to reuse."""
    if editions is None:
        editions = [MagicMock(format="ebook")]
    mock_work = Work(id=work_id, title=title)

    def execute(statement, *args, **kwargs):
        works_query = "work_contributors" in str(statement)
        rows = [(work_id, title, author)] if works_query else [("author-uuid", author)]
        return MagicMock(all=MagicMock(return_value=rows))

    session.execute.side_effect = execute
    session.get.return_value = mock_work
    mock_query = session.query.return_value
    mock_query.filter.return_value = mock_query
    mock_query.all.return_value = list(editions)
    return mock_work


LABELLED = "Emberwing (The Cindermarch, #1)"
STORED_AUTHOR = "Jamie S. A. Carrow"


def test_update_reading_status_reading_finds_a_work_stored_with_its_series_label(mock_db_manager):
    """PR #295 review: with only the Goodreads form stored, "I've started Emberwing" said
    'not found', the model's recovery (enrich_and_persist_work) returned the labelled work's
    id, and the retry said 'not found' again, forever. The tool now resolves the work as
    enrich_and_persist_work does, marks THAT work and names its stored title."""
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    _mock_work_lookup(session, work_id="labelled-id", title=LABELLED, author=STORED_AUTHOR)
    to_read = mock_db_manager.to_read
    to_read.save.return_value = (MagicMock(id="entry-id"), True)

    resp = update_reading_status("Emberwing", "Jamie S.A. Carrow", "reading", format="ebook")

    assert resp == f"Marked '{LABELLED}' as reading (ebook). It is under Reading now on the To Read list."
    session.get.assert_called_once_with(Work, "labelled-id")
    assert to_read.save.call_args.kwargs["work_id"] == "labelled-id"
    started = to_read.start.call_args.kwargs
    assert (started["entry_id"], started["fmt"]) == ("entry-id", "ebook")
    session.add.assert_not_called()  # no work, author or history row from this tool


def test_update_reading_status_read_logs_against_the_labelled_work_and_names_it(mock_db_manager):
    """PR #295 review: the same dead end for a finished book. The read lands on the labelled
    work's id and the reply names the stored title, so the model sees which book it marked."""
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    _mock_work_lookup(session, work_id="labelled-id", title=LABELLED, author=STORED_AUTHOR)

    finished_on = date.today() - timedelta(days=20)
    with patch("agentic_librarian.mcp.server.two_phase.add_read_event") as mock_add_read_event:
        mock_add_read_event.return_value = {"read_number": 1, "already_logged": False}
        first = update_reading_status("emberwing", "Jamie SA Carrow", "read", date_completed=finished_on.isoformat())
        mock_add_read_event.return_value = {"read_number": 1, "already_logged": True}
        again = update_reading_status("emberwing", "Jamie SA Carrow", "read", date_completed=finished_on.isoformat())

    assert first == f"Successfully updated status for '{LABELLED}' to read."
    assert again == f"'{LABELLED}' is already logged as completed {finished_on.isoformat()}. No new entry written."
    assert [call.args[0] for call in mock_add_read_event.call_args_list] == ["labelled-id", "labelled-id"]
    assert mock_add_read_event.call_args.kwargs["completed"] == finished_on
    session.add.assert_not_called()


def test_update_reading_status_still_refuses_another_book_by_the_author(mock_db_manager):
    """ADR-073 holds: a subtitle or another volume is another book, and nothing is written."""
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    _mock_work_lookup(session, work_id="labelled-id", title="Mistborn: Secret History", author=STORED_AUTHOR)

    with patch("agentic_librarian.mcp.server.two_phase.add_read_event") as mock_add_read_event:
        resp = update_reading_status("Mistborn", STORED_AUTHOR, "read", format="ebook")

    assert resp == f"Work 'Mistborn' by {STORED_AUTHOR} not found in database."
    session.get.assert_not_called()
    mock_add_read_event.assert_not_called()
    mock_db_manager.to_read.start.assert_not_called()


def test_update_reading_status_honors_year(mock_db_manager):
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    _mock_work_lookup(session)

    with patch("agentic_librarian.mcp.server.two_phase.add_read_event") as mock_add_read_event:
        mock_add_read_event.return_value = {"read_number": 1, "already_logged": False}
        resp = update_reading_status("Test Book", "Author", "read", year=2019)

    assert mock_add_read_event.call_args.kwargs["completed"] == date(2019, 1, 1)
    assert "assumed" not in resp
    assert "Successfully updated" in resp


def test_update_reading_status_rejects_bad_year(mock_db_manager):
    resp = update_reading_status("Test Book", "Author", "read", year=1200)
    assert "Error" in resp
    assert f"1900 and {date.today().year}" in resp


def test_update_reading_status_flags_assumed_today(mock_db_manager):
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    _mock_work_lookup(session)

    with patch("agentic_librarian.mcp.server.two_phase.add_read_event") as mock_add_read_event:
        mock_add_read_event.return_value = {"read_number": 1, "already_logged": False}
        resp = update_reading_status("Test Book", "Author", "read")

    assert mock_add_read_event.call_args.kwargs["completed"] == date.today()
    assert "assumed" in resp


def test_update_reading_status_rejects_future_date(mock_db_manager):
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    resp = update_reading_status("Test Book", "Author", "read", date_completed=tomorrow)
    assert "Error" in resp
    assert "future" in resp


def test_update_reading_status_reuses_sole_edition_format(mock_db_manager):
    """Exactly one edition on the work -> its format is reused instead of "Unknown"."""
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    sole_edition = MagicMock(format="audiobook")
    _mock_work_lookup(session, editions=[sole_edition])

    with patch("agentic_librarian.mcp.server.two_phase.add_read_event") as mock_add_read_event:
        mock_add_read_event.return_value = {"read_number": 1, "already_logged": False}
        resp = update_reading_status("Test Book", "Author", "read")

    assert mock_add_read_event.call_args.kwargs["fmt"] == "audiobook"
    assert "Successfully updated" in resp


@pytest.mark.parametrize(
    "editions",
    [
        [],
        [MagicMock(format="ebook"), MagicMock(format="audiobook")],
        [MagicMock(format="Unknown")],
        [MagicMock(format=None)],
    ],
    ids=["zero_editions", "two_editions", "sole_edition_unmappable", "sole_edition_no_format"],
)
def test_update_reading_status_asks_for_a_format_it_cannot_determine(mock_db_manager, editions):
    """GH #81: no format from the reader, none on the To Read entry, and no single edition
    with a usable one. The tool asks instead of logging the read as "Unknown", and writes
    nothing."""
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    _mock_work_lookup(session, editions=editions)

    with patch("agentic_librarian.mcp.server.two_phase.add_read_event") as mock_add_read_event:
        resp = update_reading_status("Test Book", "Author", "read")

    assert resp == (
        "Error: nothing was logged for 'Test Book'. Ask the reader which format "
        "(ebook, audiobook, paperback, hardcover), then call again with format."
    )
    mock_add_read_event.assert_not_called()
    session.add.assert_not_called()
    mock_db_manager.to_read.mark_finished.assert_not_called()
    mock_db_manager.to_read.start.assert_not_called()


def test_update_reading_status_reuses_a_sole_edition_with_a_legacy_spelling(mock_db_manager):
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    _mock_work_lookup(session, editions=[MagicMock(format="e-book")])

    with patch("agentic_librarian.mcp.server.two_phase.add_read_event") as mock_add_read_event:
        mock_add_read_event.return_value = {"read_number": 1, "already_logged": False}
        update_reading_status("Test Book", "Author", "read")

    assert mock_add_read_event.call_args.kwargs["fmt"] == "ebook"


@pytest.mark.parametrize("status", ["Accepted", "Already Read", "Read", "Suggested", "Cleared", "", None, 3])
def test_update_suggestion_status_rejects_legacy_statuses(status):
    """GH #163: only 'Dismissed' and 'Removed' remain. The old statuses are refused before
    any database work (no db_manager is patched here: touching it would fail)."""
    with patch("agentic_librarian.mcp.server.db_manager") as db:
        resp = update_suggestion_status(work_id=str(uuid4()), status=status, title="T")
    assert resp == f"Error: status must be one of Dismissed, Removed; got {status!r}."
    db.get_session.assert_not_called()


def test_get_user_trope_preferences_mock(mock_db_manager):
    """Feed counts where raw frequency and lift DISAGREE (Fantasy has more raw links but
    is merely ubiquitous in the catalog; Sci-Fi is rarer but the user over-indexes on it)
    and assert the lift order — not the raw-frequency order — comes back."""
    session = mock_db_manager.get_session.return_value.__enter__.return_value

    user_counts_query = MagicMock()
    user_counts_query.join.return_value = user_counts_query
    user_counts_query.filter.return_value = user_counts_query
    user_counts_query.group_by.return_value = user_counts_query
    user_counts_query.all.return_value = [("Fantasy", 5), ("Sci-Fi", 3)]

    user_works_query = MagicMock()
    user_works_query.join.return_value = user_works_query
    user_works_query.filter.return_value = user_works_query
    user_works_query.scalar.return_value = 10

    catalog_counts_query = MagicMock()
    catalog_counts_query.join.return_value = catalog_counts_query
    catalog_counts_query.filter.return_value = catalog_counts_query
    catalog_counts_query.group_by.return_value = catalog_counts_query
    catalog_counts_query.all.return_value = [("Fantasy", 90), ("Sci-Fi", 4)]

    catalog_works_query = MagicMock()
    catalog_works_query.join.return_value = catalog_works_query
    catalog_works_query.filter.return_value = catalog_works_query
    catalog_works_query.scalar.return_value = 100

    session.query.side_effect = [
        user_counts_query,
        user_works_query,
        catalog_counts_query,
        catalog_works_query,
    ]

    results = get_user_trope_preferences()
    # Raw frequency would put Fantasy (5) above Sci-Fi (3); lift flips it: Fantasy is
    # near-ubiquitous in the catalog (90/100) while Sci-Fi is scarce but user-favored (4/100).
    assert results == ["Sci-Fi", "Fantasy"]


def test_get_work_details_mock(mock_db_manager):
    session = mock_db_manager.get_session.return_value.__enter__.return_value

    work_id = str(uuid4())
    mock_work = Work(id=work_id, title="Test Work", description="A test book", genres=["Drama"])

    # Mock Trope relationship
    mock_trope = MagicMock()
    mock_trope.name = "Test Trope"
    mock_trope.description = "A trope for testing"
    mock_trope.status = "approved"
    mock_wt = MagicMock(trope=mock_trope, relevance_score=0.8, justification="manifests in test")
    # GH #204: a trope the discriminator has not decided (or rejected) is not shown.
    hidden = []
    for status in ("proposed", "rejected"):
        trope = MagicMock()
        trope.name, trope.status = f"Hidden {status}", status
        hidden.append(MagicMock(trope=trope, relevance_score=1.0, justification="j"))
    mock_work.tropes = [hidden[0], mock_wt, hidden[1]]

    session.query.return_value.filter_by.return_value.first.return_value = mock_work
    # Not style-tagged: no scout record says so.
    session.execute.return_value.scalars.return_value = iter([])

    details = get_work_details(work_id)

    assert details["title"] == "Test Work"
    assert len(details["tropes"]) == 1
    assert details["tropes"][0]["name"] == "Test Trope"
    assert details["tropes"][0]["justification"] == "manifests in test"
    # ADR-087: an untagged work has every style field, all empty; there is no free-text
    # fallback from legacy rows or the author.
    assert len(details["styles"]) == 14
    assert all(value == [] for value in details["styles"].values())


def test_get_work_details_returns_empty_on_non_uuid():
    # A web-discovered candidate has no DB id; an agent may pass a title instead of a
    # UUID. That must return no details, not crash the run (the guard short-circuits
    # before any DB access, so no db_manager mock is needed).
    assert get_work_details("the daughters war") == {}
    assert get_work_details("") == {}


def test_parse_uuid_accepts_valid_and_rejects_garbage():
    from uuid import UUID

    from agentic_librarian.mcp import server

    valid = "0b54ee04-19b9-4cd9-a0a3-9bb9a89c0f1e"
    assert server._parse_uuid(valid) == UUID(valid)
    assert server._parse_uuid(f"  {valid}  ") == UUID(valid)  # whitespace tolerated
    assert server._parse_uuid("the daughters war") is None  # the REC-016 crash class
    assert server._parse_uuid(None) is None
    assert server._parse_uuid(42) is None
    assert server._parse_uuid("") is None  # falsy fast-path
    assert server._parse_uuid(UUID(valid)) == UUID(valid)  # already-parsed UUID passes through


def test_normalize_status_matches_case_insensitively():
    from agentic_librarian.mcp import server

    allowed = ("Accepted", "Dismissed", "Already Read")
    assert server._normalize_status("accepted", allowed) == "Accepted"
    assert server._normalize_status("ALREADY READ", allowed) == "Already Read"
    assert server._normalize_status("  Dismissed ", allowed) == "Dismissed"
    assert server._normalize_status("Banana", allowed) is None
    assert server._normalize_status(None, allowed) is None
    assert server._normalize_status(7, allowed) is None


def test_enrich_and_persist_work_rejects_invalid_input(caplog):
    from agentic_librarian.mcp import server

    with caplog.at_level("WARNING", logger="agentic_librarian.mcp.server"):
        assert server.enrich_and_persist_work(title="", author="A") is None
        assert server.enrich_and_persist_work(title="T", author="   ") is None
        assert server.enrich_and_persist_work(title="x" * 501, author="A") is None
        assert server.enrich_and_persist_work(title="T", author=None) is None  # type: ignore[arg-type]
    assert "rejected invalid" in caplog.text  # visible, not silent (no-silent-except rule)


@pytest.mark.parametrize("raw", ["Removed", "removed", "REMOVED"])
def test_suggestion_statuses_include_neutral_removed(raw):
    # GH #130: the chat door to neutral removal — 'Removed' is canonical vocabulary
    # and case-normalizes like the other statuses.
    from agentic_librarian.mcp.server import _SUGGESTION_STATUSES, _normalize_status

    assert "Removed" in _SUGGESTION_STATUSES
    assert _normalize_status(raw, _SUGGESTION_STATUSES) == "Removed"


# --- formats (GH #81): a model-supplied variant collapses before anything is written. ---


@pytest.mark.parametrize(
    ("given", "expected"),
    [("e-book", "ebook"), ("Trade Paperback", "paperback"), ("audio drama", "audiobook"), ("Hardback", "hardcover")],
)
def test_update_reading_status_collapses_a_format_variant(mock_db_manager, given, expected):
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    _mock_work_lookup(session, editions=[])

    with patch("agentic_librarian.mcp.server.two_phase.add_read_event") as mock_add_read_event:
        mock_add_read_event.return_value = {"read_number": 1, "already_logged": False}
        resp = update_reading_status("Test Book", "Author", "read", format=given)

    assert mock_add_read_event.call_args.kwargs["fmt"] == expected
    assert "Successfully updated" in resp


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("e-book", "ebook"),
        ("Trade Paperback", "paperback"),
        ("Audio Drama", "audiobook"),
        ("hardcover", "hardcover"),
        (None, "ebook"),
        ("", "ebook"),
    ],
)
def test_add_book_to_history_collapses_a_format_variant(given, expected):
    from agentic_librarian.mcp import server

    work_id = uuid4()
    with (
        patch.object(server.two_phase, "enrich_fast", return_value=(work_id, False)) as enrich_fast,
        patch.object(
            server.two_phase, "add_read_event", return_value={"read_number": 1, "already_logged": False}
        ) as add_read_event,
    ):
        resp = server.add_book_to_history("Test Book", "Author", date_completed="2020-01-02", format=given)

    assert enrich_fast.call_args.args == ("Test Book", "Author", expected)
    assert add_read_event.call_args.kwargs["fmt"] == expected
    assert resp.startswith("Added 'Test Book'")


@pytest.mark.parametrize("given", ["graphic novel", "Unknown", "vinyl", 7])
def test_add_book_to_history_refuses_an_unrecognised_format_and_writes_nothing(given):
    from agentic_librarian.mcp import server

    with (
        patch.object(server, "db_manager") as db,
        patch.object(server.two_phase, "enrich_fast") as enrich_fast,
        patch.object(server.two_phase, "add_read_event") as add_read_event,
        patch.object(server, "enqueue_enrichment") as enqueue,
    ):
        resp = server.add_book_to_history("Test Book", "Author", date_completed="2020-01-02", format=given)

    assert resp == (
        f"Error: format must be one of ebook, audiobook, paperback, hardcover; got {given!r}. Nothing was written."
    )
    enrich_fast.assert_not_called()
    add_read_event.assert_not_called()
    enqueue.assert_not_called()
    db.get_session.assert_not_called()


@pytest.mark.parametrize(
    ("given", "expected"),
    [("e-book", "ebook"), ("Audio CD", "audiobook"), ("hardcover", "hardcover"), (None, "ebook"), ("", "ebook")],
)
def test_enrich_and_persist_work_passes_the_canonical_format(given, expected):
    from agentic_librarian.mcp import server

    work_id = uuid4()
    with patch.object(server.two_phase, "enrich_fast", return_value=(work_id, False)) as enrich_fast:
        result = server.enrich_and_persist_work("Test Book", "Author", given)

    assert result == str(work_id)
    assert enrich_fast.call_args.args == ("Test Book", "Author", expected)


@pytest.mark.parametrize("given", ["graphic novel", "Unknown", "vinyl", 7])
def test_enrich_and_persist_work_refuses_an_unrecognised_format_and_writes_nothing(given):
    from agentic_librarian.mcp import server

    with (
        patch.object(server, "db_manager") as db,
        patch.object(server.two_phase, "enrich_fast") as enrich_fast,
        patch.object(server, "enqueue_enrichment") as enqueue,
    ):
        result = server.enrich_and_persist_work("Test Book", "Author", given)

    assert result == (
        f"Error: format must be one of ebook, audiobook, paperback, hardcover; got {given!r}. Nothing was written."
    )
    enrich_fast.assert_not_called()
    enqueue.assert_not_called()
    db.get_session.assert_not_called()


def test_get_work_details_reports_a_tagged_works_own_tags_and_no_author_overlay(mock_db_manager, monkeypatch):
    """GH #72: a tagged work lists tags per field; nothing comes from its author."""
    from agentic_librarian.mcp import server
    from agentic_librarian.style_vocab.service import TagView

    session = mock_db_manager.get_session.return_value.__enter__.return_value
    work_id = uuid4()
    work = Work(id=work_id, title="Test Work", description="A test book", genres=["Drama"])
    work.tropes = []
    session.query.return_value.filter_by.return_value.first.return_value = work
    tags = {
        "pacing": [TagView("Brisk", "evidence", 2)],
        "tone": [TagView("Dark", "evidence"), TagView("Wry", "memory")],
    }
    monkeypatch.setattr(server.style_reads, "work_style_tags", lambda _session, ids: {work_id: tags})

    styles = get_work_details(str(work_id))["styles"]

    assert styles["pacing"] == ["Brisk"]
    assert styles["tone"] == ["Dark", "Wry"]
    assert styles["lexicon"] == []  # the author's value is not filled in
    assert len(styles) == 14 and all(isinstance(value, list) for value in styles.values())
    assert sum(len(value) for value in styles.values()) == 3
