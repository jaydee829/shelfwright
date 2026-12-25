"""GH #300: the fast pass decides a new book's series links with no session open, and persist
hands them to the one writer without ever failing the add.

Open Library is replaced by a counting fake: the tests assert how many requests a lookup adds
(none, unless the title's label disagrees with Hardcover and Open Library's own record names
no series) and that the one request is made while no database session is open (ADR-059, the
house probe of test_two_phase_sessions.py)."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError, ProgrammingError, SAWarning

from agentic_librarian.enrichment import two_phase
from agentic_librarian.etl import persist
from agentic_librarian.scouts.errors import SourceSkippedError, SourceUnavailableError
from agentic_librarian.scouts.open_library import OpenLibraryScout
from agentic_librarian.series import service as series_service
from agentic_librarian.series.names import HARDCOVER, OPEN_LIBRARY, TITLE_LABEL

PETER_GRANT = {"series_id": 2002, "name": "Peter Grant", "position": 1, "details": "1", "compilation": False,
               "primary_books_count": 9}  # fmt: skip
DISCWORLD = {"series_id": 1018, "name": "Discworld", "position": 8, "details": "8", "compilation": False,
             "primary_books_count": 41}  # fmt: skip
CITY_WATCH = {"series_id": 11094, "name": "Discworld - Ankh-Morpork City Watch", "position": 1, "details": "1",
              "compilation": False, "primary_books_count": 8}  # fmt: skip
CRADLE_4 = {"series_id": 2001, "name": "Cradle", "position": 4, "details": "4", "compilation": False}
NO_SERIES_AT_OPEN_LIBRARY = {"work_key": "/works/OL19357929W", "work": [], "editions": []}


@pytest.fixture()
def subjects(monkeypatch):
    """Counts the Open Library work-record requests and answers them from `answer`."""
    seen = {"calls": [], "answer": []}

    def work_subjects(self, work_key):
        seen["calls"].append(work_key)
        if isinstance(seen["answer"], Exception):
            raise seen["answer"]
        return seen["answer"]

    monkeypatch.setattr(OpenLibraryScout, "work_subjects", work_subjects)
    return seen


def _row(title: str, **scouted) -> dict:
    return {"Title": title, "Author_1": "An Author", "format": "ebook", **scouted}


def _stored(row: dict) -> list[tuple]:
    return [
        (link.name, link.position, link.source, link.agreed_with, link.hardcover_series_id)
        for link in row["work_series"]
    ]


# --- what a lookup stores, and what it costs -------------------------------------------------------


def test_a_bare_title_stores_all_of_hardcovers_links_and_asks_open_library_nothing(subjects):
    """A chat lookup: no label, nothing to compare, no request added."""
    row = _row("Guards! Guards!", series_links=[DISCWORLD, CITY_WATCH], open_library_series=NO_SERIES_AT_OPEN_LIBRARY)

    two_phase._plan_series(row)

    assert _stored(row) == [
        ("Discworld", Decimal("8"), HARDCOVER, None, 1018),
        ("Discworld - Ankh-Morpork City Watch", Decimal("1"), HARDCOVER, None, 11094),
    ]
    assert subjects["calls"] == []


def test_a_label_that_agrees_asks_open_library_nothing(subjects):
    row = _row(
        "Guards! Guards! (Discworld, #8)",
        series_links=[DISCWORLD, CITY_WATCH],
        open_library_series=NO_SERIES_AT_OPEN_LIBRARY,
    )

    two_phase._plan_series(row)

    assert [link[0] for link in _stored(row)] == ["Discworld", "Discworld - Ankh-Morpork City Watch"]
    assert subjects["calls"] == []


def test_a_label_alone_is_stored_as_the_labels(subjects):
    """Hardcover does not know the book, or lists no series for it: no answer, not "in none"."""
    for scouted in ({}, {"series_links": []}):
        row = _row("Unsouled (Cradle, #1)", **scouted)
        two_phase._plan_series(row)
        assert _stored(row) == [("Cradle", Decimal("1"), TITLE_LABEL, None, None)]
    assert subjects["calls"] == []


def test_a_book_with_no_series_anywhere_stores_none(subjects):
    row = _row("Piranesi")

    two_phase._plan_series(row)

    assert row["work_series"] == []
    assert subjects["calls"] == []


def test_a_disagreement_is_settled_from_open_librarys_own_record_with_no_added_request(subjects):
    """The scout's search and editions already carry the work's series link and its editions'
    series text (checked live, 2026-12-24): the second opinion is at hand."""
    row = _row(
        "Rivers of London (Rivers of London, #1)",
        series_links=[PETER_GRANT],
        open_library_series={"work_key": "/works/OL19357929W", "work": [], "editions": ["Rivers of London #1"]},
    )

    two_phase._plan_series(row)

    assert _stored(row) == [
        ("Peter Grant", Decimal("1"), HARDCOVER, None, 2002),
        ("Rivers of London", Decimal("1"), TITLE_LABEL, OPEN_LIBRARY, None),
    ]
    assert subjects["calls"] == []


def test_a_position_dispute_never_asks_for_the_subjects_which_cannot_settle_it(subjects):
    """A subject names a series and never a position (PR #317 review): for "another position"
    the request could only cost time. With nothing else from Open Library, no two agree."""
    row = _row("Blackflame (Cradle, #3)", series_links=[CRADLE_4], open_library_series=NO_SERIES_AT_OPEN_LIBRARY)

    two_phase._plan_series(row)

    assert subjects["calls"] == []
    assert row["work_series"] == []


def test_a_junk_edition_text_does_not_stop_the_subjects_being_asked_for(subjects):
    """Live, "Fourth Wing" carries the edition series "Painted Edges Paperback". A text that
    names neither the label's series nor one of Hardcover's says nothing about the dispute,
    so the subjects are still worth one request, and what they say is added to it."""
    subjects["answer"] = ["series:Rivers of London"]
    row = _row(
        "Rivers of London (Rivers of London, #1)",
        series_links=[PETER_GRANT],
        open_library_series={"work_key": "/works/OL19357929W", "work": [], "editions": ["Painted Edges Paperback"]},
    )

    two_phase._plan_series(row)

    assert subjects["calls"] == ["/works/OL19357929W"]
    assert _stored(row) == [
        ("Peter Grant", Decimal("1"), HARDCOVER, None, 2002),
        ("Rivers of London", Decimal("1"), TITLE_LABEL, OPEN_LIBRARY, None),
    ]


def test_an_edition_text_that_bears_on_the_dispute_means_no_subjects_request(subjects):
    row = _row(
        "Rivers of London (Rivers of London, #1)",
        series_links=[PETER_GRANT],
        open_library_series={"work_key": "/works/OL19357929W", "work": [], "editions": ["Junk", "Peter Grant #1"]},
    )

    two_phase._plan_series(row)

    assert subjects["calls"] == []
    assert _stored(row) == [("Peter Grant", Decimal("1"), HARDCOVER, None, 2002)]


def test_open_librarys_editions_request_having_failed_is_no_answer_and_nothing_is_asked(subjects, caplog):
    """`editions: None` is "the editions request failed" (the scout's gate was paused, or the
    call failed). With no work link either, Open Library has not answered: the dispute is not
    settled, it is never "Open Library lists no series", and the paused source is not asked again."""
    row = _row(
        "Rivers of London (Rivers of London, #1)",
        series_links=[PETER_GRANT],
        open_library_series={"work_key": "/works/OL19357929W", "work": [], "editions": None},
    )
    caplog.set_level("INFO", logger=two_phase.__name__)

    two_phase._plan_series(row)

    assert subjects["calls"] == []
    assert row["work_series"] == []
    assert "not_settled" in caplog.text and "no_two_agree" not in caplog.text


def test_a_disagreement_open_librarys_record_cannot_settle_asks_for_the_works_subjects_once(subjects):
    """The one added request: only when the label disagrees AND the record names no series."""
    subjects["answer"] = ["Fantasy", "series:Peter Grant"]
    row = _row(
        "Rivers of London (Rivers of London, #1)",
        series_links=[PETER_GRANT],
        open_library_series=NO_SERIES_AT_OPEN_LIBRARY,
    )

    two_phase._plan_series(row)

    assert subjects["calls"] == ["/works/OL19357929W"]
    # Open Library names Hardcover's series: the label is outvoted.
    assert _stored(row) == [("Peter Grant", Decimal("1"), HARDCOVER, None, 2002)]


def test_open_library_holding_the_book_with_no_series_at_all_stores_nothing(subjects, caplog):
    """No two agree: nothing for the book, Hardcover's link included, and the case is logged."""
    subjects["answer"] = ["Fantasy"]
    row = _row(
        "Rivers of London (Rivers of London, #1)",
        series_links=[PETER_GRANT],
        open_library_series=NO_SERIES_AT_OPEN_LIBRARY,
    )
    caplog.set_level("INFO", logger=two_phase.__name__)

    two_phase._plan_series(row)

    assert row["work_series"] == []
    assert subjects["calls"] == ["/works/OL19357929W"]
    assert "1 series dispute(s) left open" in caplog.text
    assert "no_two_agree" in caplog.text and "not_settled" not in caplog.text


@pytest.mark.parametrize(
    "failure", [SourceSkippedError("OpenLibraryScout: paused for 20s more"), SourceUnavailableError("HTTP 503")]
)
def test_open_library_paused_or_down_writes_no_series_and_raises_nothing(subjects, caplog, failure):
    """A failed request is "not settled", never "Open Library lists no series"."""
    subjects["answer"] = failure
    row = _row(
        "Rivers of London (Rivers of London, #1)",
        series_links=[PETER_GRANT],
        open_library_series=NO_SERIES_AT_OPEN_LIBRARY,
    )
    caplog.set_level("INFO", logger=two_phase.__name__)

    two_phase._plan_series(row)

    assert row["work_series"] == []
    assert len(subjects["calls"]) == 1  # not retried
    assert "1 series dispute(s) left open" in caplog.text
    assert "not_settled" in caplog.text and "no_two_agree" not in caplog.text


def test_with_no_open_library_record_a_disagreement_is_not_settled_and_nothing_is_asked(subjects):
    """Open Library's record was refused as another book, or its search failed: there is no
    work to ask about, and a fresh search is not made."""
    row = _row("Rivers of London (Rivers of London, #1)", series_links=[PETER_GRANT])

    two_phase._plan_series(row)

    assert row["work_series"] == []
    assert subjects["calls"] == []


def test_a_fault_in_the_series_step_costs_the_series_never_the_book(monkeypatch, caplog):
    monkeypatch.setattr(two_phase.series_compare, "plan_links", MagicMock(side_effect=RuntimeError("boom")))
    row = _row("Guards! Guards!", series_links=[DISCWORLD])

    two_phase._plan_series(row)  # does not raise

    assert row["work_series"] == []
    assert "series links could not be planned" in caplog.text


@pytest.mark.parametrize("junk", ["Discworld", 7, {"series_id": 1}, float("nan")])
def test_scout_values_of_the_wrong_shape_are_no_answer(subjects, junk):
    row = _row("Unsouled (Cradle, #1)", series_links=junk, open_library_series=junk)

    two_phase._plan_series(row)

    assert _stored(row) == [("Cradle", Decimal("1"), TITLE_LABEL, None, None)]


# --- no session is open during the request (ADR-059) ------------------------------------------------


def _counting_manager(session_state: dict):
    class FakeSession:
        def __enter__(self):
            session_state["open"] += 1
            return MagicMock()

        def __exit__(self, *a):
            session_state["open"] -= 1
            return False

    manager = MagicMock()
    manager.get_session = lambda: FakeSession()
    return manager


def test_the_open_library_request_of_a_disagreement_is_made_with_no_session_open(monkeypatch):
    """The house probe: a counting session manager, read at the moment of the request. The
    request falls after the scouts and before the write session, and the persisted row
    carries what it settled."""
    session_state = {"open": 0}
    monkeypatch.setattr(two_phase, "db_manager", _counting_manager(session_state))
    monkeypatch.setattr(two_phase, "find_existing_work", lambda session, title, author: None)
    title = "Rivers of London (Rivers of London, #1)"
    scouted = _row(title, series_links=[PETER_GRANT], open_library_series=NO_SERIES_AT_OPEN_LIBRARY)
    monkeypatch.setattr(two_phase, "_run_scouts", lambda manager, **kwargs: dict(scouted))
    seen: dict = {}

    def work_subjects(self, work_key):
        seen["open_sessions_during_request"] = session_state["open"]
        return ["series:Rivers of London"]

    monkeypatch.setattr(OpenLibraryScout, "work_subjects", work_subjects)
    work = MagicMock(id=uuid4())

    def persist_row(session, row):
        seen["open_sessions_during_persist"] = session_state["open"]
        seen["persisted"] = _stored(row)
        return work

    monkeypatch.setattr(two_phase, "_persist_row", persist_row)
    monkeypatch.setattr(two_phase, "_warm_embeddings", lambda row: None)
    with patch.object(two_phase, "create_fast_scout_manager", return_value=MagicMock()):
        result = two_phase.enrich_fast(title, "Ben Aaronovitch")

    assert result == (work.id, True)
    assert seen["open_sessions_during_request"] == 0  # THE assertion
    assert seen["open_sessions_during_persist"] == 1
    assert seen["persisted"] == [
        ("Peter Grant", Decimal("1"), HARDCOVER, None, 2002),
        ("Rivers of London", Decimal("1"), TITLE_LABEL, OPEN_LIBRARY, None),
    ]


def test_a_lookup_that_finds_the_book_in_the_catalog_plans_and_asks_nothing(monkeypatch, subjects):
    """An existing work gets its links from the backfill, not from a lookup."""
    monkeypatch.setattr(two_phase, "db_manager", _counting_manager({"open": 0}))
    existing = uuid4()
    monkeypatch.setattr(two_phase, "find_existing_work", lambda session, title, author: existing)
    monkeypatch.setattr(two_phase, "_run_scouts", lambda *a, **k: pytest.fail("scouted"))
    monkeypatch.setattr(two_phase, "_plan_series", lambda row: pytest.fail("planned series"))

    assert two_phase.enrich_fast("Guards! Guards!", "Terry Pratchett") == (existing, False)
    assert subjects["calls"] == []


# --- persist hands the links to the one writer ------------------------------------------------------


class _Savepoint:
    def __init__(self, log: list):
        self._log = log

    def __enter__(self):
        self._log.append("savepoint")
        return self

    def __exit__(self, exc_type, exc, tb):
        self._log.append("rolled back" if exc_type else "released")
        return False


def _session(log: list):
    session = MagicMock()
    session.begin_nested.side_effect = lambda: _Savepoint(log)
    return session


def test_persist_writes_the_planned_links_through_the_service_inside_a_savepoint(monkeypatch):
    log: list = []
    written = MagicMock(return_value=series_service.WriteResult(links_added=1))
    monkeypatch.setattr(series_service, "write_work_links", written)
    work, links = MagicMock(id=uuid4()), [object()]
    session = _session(log)

    persist._store_series_links(session, work, {"work_series": links})

    written.assert_called_once_with(session, work.id, links)
    assert log == ["savepoint", "released"]


@pytest.mark.parametrize("value", [None, [], (), float("nan"), "Discworld", 7])
def test_persist_touches_nothing_when_the_row_plans_no_links(monkeypatch, value):
    """The deep pass, the ETL and every row scouted before #300 carry no such key (or pandas
    filled it with NaN): no savepoint, no statement."""
    monkeypatch.setattr(series_service, "write_work_links", lambda *a: pytest.fail("wrote"))
    session = MagicMock()

    persist._store_series_links(session, MagicMock(id=uuid4()), {"work_series": value})
    persist._store_series_links(session, MagicMock(id=uuid4()), {})

    session.begin_nested.assert_not_called()
    session.execute.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    [ProgrammingError("INSERT INTO series", {}, Exception('relation "series" does not exist')), RuntimeError("bug")],
)
def test_a_failed_series_write_is_rolled_back_to_its_savepoint_and_the_book_is_kept(monkeypatch, caplog, failure):
    """No failed add: whatever goes wrong while storing the links is undone to the savepoint
    and logged, and persist carries on with the transaction it had."""
    log: list = []
    monkeypatch.setattr(series_service, "write_work_links", MagicMock(side_effect=failure))
    work = MagicMock(id=uuid4())

    persist._store_series_links(_session(log), work, {"work_series": [object()]})  # does not raise

    assert log == ["savepoint", "rolled back"]
    assert f"series links not stored for work {work.id}" in caplog.text


def test_a_lock_on_the_series_tables_costs_the_book_its_links_and_one_warning_names_the_work(monkeypatch, caplog):
    """The links backfill's apply holds both tables. The writer gives up after a few seconds
    (`service.SERIES_LOCK_WAIT`): the book is stored, without its links, and ONE warning says
    which work (an id: catalog data) and why. No traceback: nothing is broken."""
    from sqlalchemy.exc import OperationalError

    log: list = []
    timeout = Exception("canceling statement due to lock timeout")
    timeout.pgcode = "55P03"
    monkeypatch.setattr(
        series_service,
        "write_work_links",
        MagicMock(side_effect=OperationalError("INSERT INTO work_series", {}, timeout)),
    )
    work = MagicMock(id=uuid4())

    with caplog.at_level("WARNING", logger=persist.logger.name):
        persist._store_series_links(_session(log), work, {"work_series": [object()]})  # does not raise

    assert log == ["savepoint", "rolled back"]
    [record] = [r for r in caplog.records if "series links" in r.getMessage()]
    assert record.levelname == "WARNING"
    assert record.exc_info is None
    assert record.getMessage() == (
        f"series links not stored for work {work.id}: the series tables were locked for more than "
        f"{series_service.SERIES_LOCK_WAIT} (a links backfill apply is running); the book is kept and the next "
        "links backfill links it"
    )


def test_a_sqlalchemy_warning_from_the_writer_is_never_swallowed(monkeypatch):
    """Suite policy: SAWarning is an error (it has found a real bug twice). Raised inside the
    writer it must fail the test that provoked it, not turn into a log line: the catch-all
    above would otherwise hide every warning this path can produce (PR #317 review)."""
    log: list = []
    monkeypatch.setattr(series_service, "write_work_links", MagicMock(side_effect=SAWarning("relationship X")))

    with pytest.raises(SAWarning, match="relationship X"):
        persist._store_series_links(_session(log), MagicMock(id=uuid4()), {"work_series": [object()]})

    assert log == ["savepoint", "rolled back"]


def test_the_books_own_pending_rows_are_flushed_before_the_savepoint_and_fail_as_themselves(monkeypatch, caplog):
    """`begin_nested()` flushes pending ORM state before it issues the SAVEPOINT. Inside the
    `try`, a flush error on the BOOK'S OWN rows was caught, logged as a series failure, and
    left the outer transaction rolled back: the caller then met PendingRollbackError instead
    of the cause (what GH #137 forbids; PR #317 review). The flush comes first, outside the
    `try`, and its error is the book's."""
    log: list = []
    session = _session(log)
    own_failure = IntegrityError("INSERT INTO work_contributors", {}, Exception("uq_work_contributors"))
    session.flush.side_effect = own_failure
    written = MagicMock()
    monkeypatch.setattr(series_service, "write_work_links", written)

    with pytest.raises(IntegrityError) as raised:
        persist._store_series_links(session, MagicMock(id=uuid4()), {"work_series": [object()]})

    assert raised.value is own_failure
    assert log == []  # no savepoint was opened
    written.assert_not_called()
    assert "series links not stored" not in caplog.text


def test_the_flush_comes_before_the_savepoint_when_all_is_well(monkeypatch):
    order: list = []
    session = _session(order)
    session.flush.side_effect = lambda: order.append("flush")
    monkeypatch.setattr(series_service, "write_work_links", lambda *a: order.append("write"))

    persist._store_series_links(session, MagicMock(id=uuid4()), {"work_series": [object()]})

    assert order == ["flush", "savepoint", "write", "released"]


# --- a later volume titled as its series (PR #319 review; the rule is series/compare.py's) ------------

SAGA_1 = {"series_id": 77, "name": "Saga", "position": 1, "details": "1", "compilation": False}


def test_a_later_volume_titled_as_its_series_stores_nothing_though_both_sources_say_volume_one(subjects, caplog):
    """An import row "Saga (Saga, #2)": the scouts search for "Saga" and both find volume 1.
    Before, Open Library "outvoted" the label and the book was stored as Saga #1."""
    record = {"work_key": "/works/OL1W", "work": [{"name": "Saga", "position": "1"}], "editions": []}
    row = _row("Saga (Saga, #2)", series_links=[SAGA_1], open_library_series=record)

    with caplog.at_level("WARNING", logger=two_phase.logger.name):
        two_phase._plan_series(row)

    assert row["work_series"] == []
    assert subjects["calls"] == []
    assert "1 series dispute(s) left open for 'Saga (Saga, #2)'" in caplog.text


def test_every_other_disputed_position_is_voted_on_as_before(subjects):
    """The first volume of a self-titled series, and a volume with a title of its own."""
    record = {"work_key": "/works/OL1W", "work": [{"name": "Saga", "position": "2"}], "editions": []}
    first = _row(
        "Saga (Saga, #1)", series_links=[{**SAGA_1, "position": 2, "details": "2"}], open_library_series=record
    )
    two_phase._plan_series(first)
    assert _stored(first) == [("Saga", Decimal("2"), HARDCOVER, None, 77)]

    cradle = {"work_key": "/works/OL2W", "work": [{"name": "Cradle", "position": "4"}], "editions": []}
    named = _row("Blackflame (Cradle, #3)", series_links=[CRADLE_4], open_library_series=cradle)
    two_phase._plan_series(named)
    assert _stored(named) == [("Cradle", Decimal("4"), HARDCOVER, None, 2001)]
