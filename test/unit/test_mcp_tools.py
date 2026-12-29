from __future__ import annotations

import json
from datetime import date, timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.db.models import Author, Work, WorkContributor
from agentic_librarian.mcp.server import (
    check_reading_history,
    get_user_trope_preferences,
    get_work_details,
    search_internal_database,
    update_reading_status,
    update_suggestion_status,
)
from agentic_librarian.series import service as series_service

LABELLED = "Emberwing (The Cindermarch, #1)"
STORED_AUTHOR = "Jamie S. A. Carrow"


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


@pytest.fixture(autouse=True)
def _series_links_can_be_read(monkeypatch):
    monkeypatch.setattr(series_service, "links_can_be_read", lambda _session: True)


def _mock_history(session, works, reads):
    """What check_reading_history reads: the catalog's authors, their works (`works`:
    (work id, title, author name)), the reader's reads on the works that matched (`reads`:
    (date completed, rating, work id)), and series links, of which no work has any. The history
    statement is kept for inspection."""
    asked = {"history": []}
    titles = {work_id: title for work_id, title, _name in works}

    def execute(statement, *args, **kwargs):
        sql = str(statement)
        if "reading_history" in sql:
            asked["history"].append(statement)
            wanted = set(statement.compile(dialect=postgresql.dialect()).params["work_id_1"])
            rows = [(day, rating, work_id, titles[work_id]) for day, rating, work_id in reads if work_id in wanted]
        elif "work_series" in sql:
            rows = []
        elif "work_contributors" in sql:
            rows = list(works)
        else:
            rows = [(f"author-of-{name}", name) for name in sorted({name for _id, _title, name in works})]
        return MagicMock(all=MagicMock(return_value=rows))

    session.execute.side_effect = execute
    return asked


def test_check_reading_history_unread_reply(mock_db_manager):
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    asked = _mock_history(session, [("other-id", "Another Book", STORED_AUTHOR)], [])

    assert check_reading_history("Emberwing", STORED_AUTHOR) == {"status": "Unread", "is_re_read_candidate": True}
    # No work matched, so the reader's history is not read at all.
    assert asked["history"] == []
    session.query.assert_not_called()


@pytest.mark.parametrize(
    ("stored", "asked_title"),
    [
        (LABELLED, "Emberwing"),  # an import stores the Goodreads form; chat asks with the bare title
        ("Emberwing", LABELLED),
        (LABELLED, "emberwing (the cindermarch #1)"),
    ],
)
def test_check_reading_history_finds_a_read_on_a_work_titled_with_or_without_its_series_label(
    mock_db_manager, stored, asked_title
):
    """A reader whose imported history holds "Emberwing (The Cindermarch, #1)" was told
    "Unread" for "Emberwing": the tool compared title and author exactly. The Critic's check of
    earlier volumes and the Librarian's own history checks then offered a book already read."""
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    finished = date.today() - timedelta(days=400)
    asked = _mock_history(session, [("stored-id", stored, STORED_AUTHOR)], [(finished, 4, "stored-id")])

    reply = check_reading_history(asked_title, "Jamie S.A. Carrow")

    assert reply == {
        "status": "Read",
        "title": stored,  # the catalog's title, so the model sees which book the read is on
        "date_completed": finished.isoformat(),
        "years_since_completion": round(400 / 365.25, 2),
        "is_re_read_candidate": False,
        "rating": 4,
        "times_read": 1,
    }
    assert len(asked["history"]) == 1


def test_check_reading_history_counts_reads_on_both_works_of_a_duplicate_pair_once_each(mock_db_manager):
    """Until the pair is merged the reader's history is split across both works. All of it
    counts, the latest read decides, and a read recorded on both copies is one read."""
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    today = date.today()
    first_read, both_copies, latest = (today - timedelta(days=n) for n in (1500, 900, 30))
    works = [("bare-id", "Emberwing", STORED_AUTHOR), ("labelled-id", LABELLED, STORED_AUTHOR)]
    reads = [
        (first_read, 3, "bare-id"),
        (both_copies, None, "bare-id"),
        (both_copies, 5, "labelled-id"),
        (latest, 5, "labelled-id"),
    ]
    asked = _mock_history(session, works, reads)

    reply = check_reading_history("Emberwing", STORED_AUTHOR)

    assert reply == {
        "status": "Read",
        "title": LABELLED,  # the latest read is on the labelled copy
        "date_completed": latest.isoformat(),
        "years_since_completion": round(30 / 365.25, 2),
        "is_re_read_candidate": False,
        "rating": 5,
        "times_read": 3,
    }
    # One statement for both works, not one answer per work.
    (statement,) = asked["history"]
    assert set(statement.compile(dialect=postgresql.dialect()).params["work_id_1"]) == {"bare-id", "labelled-id"}


def test_check_reading_history_names_the_work_spelled_as_asked_when_both_copies_hold_the_latest_read(mock_db_manager):
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    finished = date.today() - timedelta(days=1000)
    works = [("labelled-id", LABELLED, STORED_AUTHOR), ("bare-id", "Emberwing", STORED_AUTHOR)]
    _mock_history(session, works, [(finished, None, "labelled-id"), (finished, 2, "bare-id")])

    reply = check_reading_history("Emberwing", STORED_AUTHOR)

    assert (reply["title"], reply["rating"], reply["times_read"]) == ("Emberwing", 2, 1)
    assert reply["is_re_read_candidate"] is True
    assert reply["years_since_completion"] == round(1000 / 365.25, 2)


@pytest.mark.parametrize(
    ("stored", "asked_title", "asked_author"),
    [
        ("Mistborn: Secret History", "Mistborn", STORED_AUTHOR),
        ("Mistborn", "Mistborn: Secret History", STORED_AUTHOR),
        ("Emberwing (The Cindermarch, #2)", "Emberwing (The Cindermarch, #1)", STORED_AUTHOR),
        ("Emberwing", "Emberwing", "Rowan Pell"),
    ],
)
def test_check_reading_history_does_not_count_a_read_of_another_book(
    mock_db_manager, stored, asked_title, asked_author
):
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    asked = _mock_history(session, [("stored-id", stored, STORED_AUTHOR)], [(date.today(), 5, "stored-id")])

    assert check_reading_history(asked_title, asked_author) == {"status": "Unread", "is_re_read_candidate": True}
    assert asked["history"] == []


def test_the_history_query_is_scoped_to_the_calling_reader_and_the_matched_works():
    """Reader isolation is in the statement itself: the reader's id, and only the works the
    title and author named. Column-explicit, no entity load."""
    from agentic_librarian.mcp import server

    reader, first, second = uuid4(), uuid4(), uuid4()
    compiled = server.reading_history_select(reader, [first, second]).compile(dialect=postgresql.dialect())

    assert " ".join(str(compiled).split()) == (
        "SELECT reading_history.date_completed, reading_history.user_rating, works.id, works.title "
        "FROM reading_history "
        "JOIN editions ON editions.id = reading_history.edition_id "
        "JOIN works ON works.id = editions.work_id "
        "WHERE reading_history.user_id = %(user_id_1)s::UUID AND editions.work_id IN (__[POSTCOMPILE_work_id_1])"
    )
    assert compiled.params == {"user_id_1": reader, "work_id_1": [first, second]}


def test_check_reading_history_asks_for_the_calling_readers_rows_only(mock_db_manager):
    from agentic_librarian.core.user_context import as_user

    session = mock_db_manager.get_session.return_value.__enter__.return_value
    asked = _mock_history(session, [("stored-id", LABELLED, STORED_AUTHOR)], [(date.today(), None, "stored-id")])
    other_reader = uuid4()

    with as_user(other_reader):
        check_reading_history("Emberwing", STORED_AUTHOR)

    (statement,) = asked["history"]
    assert statement.compile(dialect=postgresql.dialect()).params["user_id_1"] == other_reader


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


@pytest.mark.parametrize("year", ["2025", " 2025 ", 2025.0])
def test_update_reading_status_takes_a_year_in_the_forms_a_model_sends_it(mock_db_manager, year):
    """The declaration says integer, and models send text: every recorded call with a year sent it that
    way and was refused, and one book was then logged as read today."""
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    _mock_work_lookup(session)

    with patch("agentic_librarian.mcp.server.two_phase.add_read_event") as mock_add_read_event:
        mock_add_read_event.return_value = {"read_number": 1, "already_logged": False}
        resp = update_reading_status("Test Book", "Author", "read", year=year)

    assert mock_add_read_event.call_args.kwargs["completed"] == date(2025, 1, 1)
    assert resp == "Successfully updated status for 'Test Book' to read."


@pytest.mark.parametrize(
    "year",
    [
        "last year",
        "",
        " ",
        "2025-06",
        "20²",
        "1899",
        "9999",
        1899,
        2025.5,
        float("inf"),
        float("nan"),
        True,
        "True",
        [2025],
    ],
)
def test_update_reading_status_refuses_what_is_no_year_and_logs_nothing(mock_db_manager, year):
    """A blank is refused too, as a blank date is: taken for "not given" it would log a read of today."""
    with patch("agentic_librarian.mcp.server.two_phase.add_read_event") as mock_add_read_event:
        resp = update_reading_status("Test Book", "Author", "read", year=year)
    assert resp == f"Error: year must be between 1900 and {date.today().year}; got {year!r}."
    mock_add_read_event.assert_not_called()


def test_update_reading_status_takes_this_year_and_refuses_the_next(mock_db_manager):
    session = mock_db_manager.get_session.return_value.__enter__.return_value
    _mock_work_lookup(session)
    this_year = date.today().year
    with patch("agentic_librarian.mcp.server.two_phase.add_read_event") as mock_add_read_event:
        mock_add_read_event.return_value = {"read_number": 1, "already_logged": False}
        for year in (str(this_year), str(this_year + 1)):
            resp = update_reading_status("Test Book", "Author", "read", year=year)
    assert [call.kwargs["completed"] for call in mock_add_read_event.call_args_list] == [date(this_year, 1, 1)]
    assert resp == f"Error: year must be between 1900 and {this_year}; got '{this_year + 1}'."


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


@pytest.mark.parametrize(
    ("title", "author"),
    [
        ("x" * 501, STORED_AUTHOR),
        ("Emberwing", "y" * 501),
        ("", STORED_AUTHOR),
        ("Emberwing", "   "),
        (None, STORED_AUTHOR),
    ],
)
def test_check_reading_history_refuses_an_unbounded_or_empty_name_before_any_lookup(mock_db_manager, title, author):
    """PR #306 review: every other tool bounds an agent-supplied title and author
    (`_valid_name`); this one handed them to the lookup as they came."""
    session = mock_db_manager.get_session.return_value.__enter__.return_value

    reply = check_reading_history(title, author)

    assert reply == {
        "status": "Error",
        "error": "title and author must be non-empty strings of at most 500 characters. Nothing was looked up.",
    }
    mock_db_manager.get_session.assert_not_called()
    session.execute.assert_not_called()


def test_add_book_to_history_names_the_stored_title_in_its_reply():
    """PR #306 review: asked for as "Emberwing", the read lands on the work stored as
    "Emberwing (The Cindermarch, #1)". The reply named the
    title asked for, so the model could not see which book it had logged; `update_reading_status`
    already names the stored title."""
    from agentic_librarian.mcp import server

    work_id = uuid4()
    logged = {"read_number": 2, "already_logged": False, "title": LABELLED}
    with (
        patch.object(server.two_phase, "enrich_fast", return_value=(work_id, False)),
        patch.object(server.two_phase, "add_read_event", return_value=logged),
    ):
        added = server.add_book_to_history("Emberwing", "Jamie S.A. Carrow", date_completed="2020-01-02")
    with (
        patch.object(server.two_phase, "enrich_fast", return_value=(work_id, False)),
        patch.object(server.two_phase, "add_read_event", return_value={**logged, "already_logged": True}),
    ):
        again = server.add_book_to_history("Emberwing", "Jamie S.A. Carrow", date_completed="2020-01-02")

    assert added == f"Added '{LABELLED}' to your reading history (work {work_id}, read #2)."
    assert again == f"'{LABELLED}' is already logged as completed 2020-01-02. No new entry written."
