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


@pytest.fixture
def mock_style_manager():
    with patch("agentic_librarian.mcp.server.StyleManager") as mock:
        sm_inst = mock.return_value
        sm_inst._get_embedding.return_value = [0.2] * 1536
        yield sm_inst


def test_search_internal_database_mock(mock_db_manager, mock_trope_manager, mock_style_manager, standard_books):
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

    # 1. Trope/Style search: return some mock objects with IDs
    mock_trope = MagicMock(id=uuid4())
    mock_style = MagicMock(id=uuid4())

    # We'll make most chain methods return the same mock_query
    mock_query.order_by.return_value = mock_query
    mock_query.limit.return_value = mock_query
    mock_query.join.return_value = mock_query
    mock_query.filter.return_value = mock_query
    mock_query.distinct.return_value = mock_query
    mock_query.options.return_value = mock_query  # Support .options()

    # session.query(...).all() calls, in order: trope prefilter, style prefilter, final Work
    # retrieval (#125 rewrite — the ranked pool itself comes from
    # session.execute(<select>).all(), mocked separately below). The exclusion set comes
    # from pitches.excluded_work_ids (#163), stubbed empty by the fixture.
    mock_query.all.side_effect = [
        [mock_trope],  # nearest-tag trope prefilter
        [mock_style],  # nearest-tag style prefilter
        mock_works,  # final Work retrieval
    ]

    # session.execute(<select>) calls, in order: "is any work style-tagged?" (GH #72, asked
    # before the session to decide whether tag embeddings are needed: no), trope-rank, the
    # same question again in the style arm (no, so the arm is the legacy one),
    # work-style-rank, author-style-rank. The rank selects return (work_id, score) rows
    # from .all().
    mock_execute_results = [
        [(mock_works[0].id, 0.1)],  # trope-rank
        [(mock_works[1].id, 0.2)],  # work-style-rank
        [],  # author-style-rank
    ]
    rank_results = [MagicMock(all=MagicMock(return_value=rows)) for rows in mock_execute_results]
    no_tagged_work = MagicMock(scalar=MagicMock(return_value=False))
    session.execute.side_effect = [no_tagged_work, rank_results[0], no_tagged_work, *rank_results[1:]]

    results = search_internal_database(target_tropes=["fantasy"], target_styles=["grimdark"])
    assert len(results) == 2
    assert results[0]["id"] == str(mock_works[0].id)  # lower (better) score ranks first
    assert results[1]["id"] == str(mock_works[1].id)
    for row, work in zip(results, [mock_works[0], mock_works[1]], strict=True):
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


def _mock_work_lookup(session, work_id="work-uuid", editions=None):
    """update_reading_status's rewritten body needs the work lookup to resolve an id, plus
    an edition-format lookup (same session, same mocked query chain) — the read-event write
    itself goes through two_phase.add_read_event (mocked separately per test), not this
    session. `editions` stubs the edition-format query's .all() result; by default the work
    has one ebook edition, so a "read" with no format has one to reuse."""
    if editions is None:
        editions = [MagicMock(format="ebook")]
    mock_work = Work(id=work_id, title="Test Book")
    mock_query = session.query.return_value
    mock_query.join.return_value = mock_query
    mock_query.filter.return_value = mock_query
    mock_query.order_by.return_value = mock_query
    mock_query.first.return_value = mock_work
    mock_query.all.return_value = list(editions)
    return mock_work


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
    mock_wt = MagicMock(trope=mock_trope, relevance_score=0.8, justification="manifests in test")
    mock_work.tropes = [mock_wt]

    # Mock Style relationship (Work Style)
    mock_style = MagicMock()
    mock_style.name = "Cinematic"
    mock_ws = MagicMock(style=mock_style, attribute_type="pacing")
    mock_work.styles = [mock_ws]

    # Mock Contributors (Author Style)
    mock_author = MagicMock()
    mock_style_author = MagicMock()
    mock_style_author.name = "Cynical"
    mock_ads = MagicMock(style=mock_style_author, attribute_type="tone")
    mock_author.styles = [mock_ads]
    mock_contributor = MagicMock(author=mock_author, role="Author")
    mock_work.contributors = [mock_contributor]

    session.query.return_value.filter_by.return_value.first.return_value = mock_work

    details = get_work_details(work_id)

    assert details["title"] == "Test Work"
    assert len(details["tropes"]) == 1
    assert details["tropes"][0]["name"] == "Test Trope"
    assert details["tropes"][0]["justification"] == "manifests in test"
    assert details["styles"]["pacing"] == "Cinematic"
    assert details["styles"]["tone"] == "Cynical"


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
    """GH #72: a tagged work lists tags per field; nothing comes from its legacy rows or its author."""
    from agentic_librarian.mcp import server
    from agentic_librarian.style_vocab.service import TagView

    session = mock_db_manager.get_session.return_value.__enter__.return_value
    work_id = uuid4()
    work = Work(id=work_id, title="Test Work", description="A test book", genres=["Drama"])
    work.tropes = []
    legacy = MagicMock(attribute_type="pacing")
    legacy.style.name = "a long paragraph about some other book"
    work.styles = [legacy]
    author_style = MagicMock(attribute_type="lexicon")
    author_style.style.name = "the author's general vocabulary"
    work.contributors = [MagicMock(author=MagicMock(styles=[author_style]), role="Author")]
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
