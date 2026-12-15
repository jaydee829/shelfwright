"""GH #201 part 3: the fast pass's web-search fallback, every branch, without a database.

`reserve` and `finish` (the cap and the bookkeeping) are replaced by recorders, and the search
by a fake; what each branch hands back and records is asserted whole. The real cap, the real
writes and the fast pass end to end are in test/integration/test_web_fallback_db.py."""

from __future__ import annotations

from uuid import uuid4

import pytest

from agentic_librarian.db import models
from agentic_librarian.enrichment import web_fallback as wf
from agentic_librarian.scouts import web_identify as wi

TYPED = ("Projct Hail Mery", "Andy Wier")
FOUND = ("Project Hail Mary", "Andy Weir")
SEARCH_ID = uuid4()
NOTE = "Project Hail Mary is a 2021 science fiction novel by Andy Weir.\nVERIFIED: true"


def _evidence(**changes) -> wi.WebEvidence:
    base = {
        "text": NOTE,
        "queries": ("Projct Hail Mery Andy Wier",),
        "sources": (wi.WebSource(None, "goodreads.com"), wi.WebSource(None, "penguinrandomhouse.com")),
        "record": "present",
    }
    return wi.WebEvidence(**{**base, **changes})


EXTRACTION = (
    '{"found": true, "title": "Project Hail Mary", "author": "Andy Weir", "first_published_year": 2021, '
    '"genres": ["Science Fiction"], "description": "An astronaut wakes alone."}'
)


class Searcher:
    def __init__(
        self, evidence: wi.WebEvidence | None = None, extraction: str = EXTRACTION, error: Exception | None = None
    ):
        self.evidence = evidence or _evidence()
        self.extraction = extraction
        self.error = error
        self.calls = 0

    def search(self, prompt):
        self.calls += 1
        if self.error:
            raise self.error
        return self.evidence

    def extract(self, prompt):
        return self.extraction


@pytest.fixture
def world(monkeypatch):
    """The switch on, budget allowed, a free cap; records what was reserved and finished."""
    state = {"reserved": 0, "finished": [], "existing": None, "scouted": [], "scout_row": None}
    monkeypatch.setenv(wf.MODE_ENV, "on")
    monkeypatch.setattr(wf.budgets, "enrichment_allowed", lambda user_id: (True, ""))

    def reserve(db_manager):
        state["reserved"] += 1
        return SEARCH_ID

    monkeypatch.setattr(wf, "reserve", reserve)
    monkeypatch.setattr(
        wf, "finish", lambda db, sid, outcome, work_id=None: state["finished"].append((sid, outcome, work_id))
    )
    return state


def _rescue(state, searcher, typed=TYPED):
    def run_scouts(title, author):
        state["scouted"].append((title, author))
        return state["scout_row"]

    return wf.rescue(
        *typed,
        "ebook",
        db_manager=object(),
        find_existing=lambda t, a: state["existing"],
        run_scouts=run_scouts,
        searcher=searcher,
    )


def test_off_by_default_nothing_is_searched_or_counted(world, monkeypatch):
    monkeypatch.delenv(wf.MODE_ENV)
    searcher = Searcher()

    assert _rescue(world, searcher) is None
    assert (searcher.calls, world["reserved"], world["finished"]) == (0, 0, [])


def test_over_the_shared_grounded_budget_nothing_is_searched(world, monkeypatch):
    monkeypatch.setattr(
        wf.budgets, "enrichment_allowed", lambda user_id: (False, "global grounded-call governor reached")
    )
    searcher = Searcher()

    assert _rescue(world, searcher) is None
    assert (searcher.calls, world["reserved"]) == (0, 0)


def test_past_the_daily_cap_nothing_is_searched(world, monkeypatch):
    monkeypatch.setattr(wf, "reserve", lambda db_manager: None)
    searcher = Searcher()

    assert _rescue(world, searcher) is None
    assert (searcher.calls, world["finished"]) == (0, [])


def test_a_cap_that_cannot_be_read_searches_nothing_and_never_raises(world, monkeypatch):
    """Switched on before its migration (no web_fallback_searches table): fail closed to
    "not found", never a 500 from the add-a-book request."""

    def broken(db_manager):
        raise RuntimeError('relation "web_fallback_searches" does not exist')

    monkeypatch.setattr(wf, "reserve", broken)
    searcher = Searcher()

    assert _rescue(world, searcher) is None
    assert (searcher.calls, world["finished"]) == (0, [])


def test_a_search_that_fails_is_recorded_and_not_found(world):
    assert _rescue(world, Searcher(error=RuntimeError("503 from the model"))) is None
    assert world["finished"] == [(SEARCH_ID, wf.ERROR, None)]
    assert world["scouted"] == []


def test_not_identified_is_recorded_and_not_found(world):
    assert _rescue(world, Searcher(extraction='{"found": false}')) is None
    assert world["finished"] == [(SEARCH_ID, wf.NOT_IDENTIFIED, None)]
    assert world["scouted"] == []


def test_the_corrected_book_already_in_the_catalog_is_returned(world):
    world["existing"] = existing = uuid4()

    rescued = _rescue(world, Searcher())

    assert rescued == wf.Rescue(*FOUND, SEARCH_ID, wf.EXISTING, existing_id=existing)
    assert world["finished"] == [(SEARCH_ID, wf.EXISTING, existing)]
    assert world["scouted"] == []


def test_the_spelling_fix_retries_the_catalog_sources_with_the_found_names(world):
    world["scout_row"] = row = {"Title": "Project Hail Mary", "isbn_13": "9780593135204"}

    rescued = _rescue(world, Searcher(evidence=_evidence(sources=())))  # not verified: irrelevant here

    assert rescued == wf.Rescue(*FOUND, SEARCH_ID, wf.CORRECTED, row=row)
    assert world["scouted"] == [FOUND]
    assert world["finished"] == []  # the fast pass records CORRECTED with the work it writes


def test_a_verified_record_is_created_when_the_retry_misses(world):
    rescued = _rescue(world, Searcher())

    assert rescued == wf.Rescue(
        *FOUND,
        SEARCH_ID,
        wf.CREATED,
        row={
            "Title": "Project Hail Mary",
            "Author_1": "Andy Weir",
            "format": "ebook",
            "skip_enrichment": False,
            "date_completed": None,
            "title": "Project Hail Mary",
            "contributors": [{"name": "Andy Weir", "role": "Author"}],
            "description": "An astronaut wakes alone.",
            "genres": ["Science Fiction"],
            "moods": [],
            "original_publication_year": 2021,
            "source_priority": ["WebSearch"],
            "write_fallback_tropes": False,
            "metadata_source": "web_search",
        },
    )
    assert world["scouted"] == [FOUND]
    assert "isbn_13" not in rescued.row and "page_count" not in rescued.row


def test_too_little_evidence_is_recorded_and_not_found(world):
    assert _rescue(world, Searcher(evidence=_evidence(sources=(wi.WebSource(None, "reddit.com"),)))) is None
    assert world["scouted"] == [FOUND]
    assert world["finished"] == [(SEARCH_ID, wf.INSUFFICIENT, None)]


def test_unchanged_names_do_not_retry_the_sources_that_just_missed(world):
    typed = FOUND
    evidence = _evidence(queries=("Project Hail Mary Andy Weir",))

    rescued = _rescue(world, Searcher(evidence=evidence), typed=typed)

    assert world["scouted"] == []
    assert rescued.outcome == wf.CREATED


def test_another_book_found_for_a_typo_is_not_used(world):
    """The model swaps the typed book for a famous one: not a spelling fix, so the catalog is
    never retried with it and nothing is created."""
    extraction = '{"found": true, "title": "The Martian", "author": "Andy Weir"}'

    assert _rescue(world, Searcher(extraction=extraction)) is None
    assert world["scouted"] == []
    assert world["finished"] == [(SEARCH_ID, wf.NOT_IDENTIFIED, None)]


@pytest.mark.parametrize(
    ("value", "on"), [(None, False), ("off", False), ("", False), ("ON", True), (" on ", True), ("yes", False)]
)
def test_the_switch(monkeypatch, value, on):
    if value is None:
        monkeypatch.delenv(wf.MODE_ENV, raising=False)
    else:
        monkeypatch.setenv(wf.MODE_ENV, value)

    assert wf.enabled() is on


@pytest.mark.parametrize(("value", "cap"), [(None, 25), ("", 25), ("10", 10), (" 40 ", 40), ("-3", 0), ("many", 25)])
def test_the_daily_cap(monkeypatch, value, cap):
    if value is None:
        monkeypatch.delenv(wf.CAP_ENV, raising=False)
    else:
        monkeypatch.setenv(wf.CAP_ENV, value)

    assert wf.daily_cap() == cap


@pytest.mark.parametrize(
    ("backend", "key_env", "provider"),
    [
        ("adk", "GEMINI_API_KEY", True),
        ("adk", "GOOGLE_SEARCH_API_KEY", True),  # the pre-split key still works during rollout
        ("", "GEMINI_API_KEY", True),
        ("claude", "GEMINI_API_KEY", False),
        ("adk", None, False),
    ],
)
def test_the_default_provider_needs_one_that_reports_its_searches(monkeypatch, backend, key_env, provider):
    monkeypatch.setenv("AGENT_BACKEND", backend)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_SEARCH_API_KEY", raising=False)
    if key_env:
        monkeypatch.setenv(key_env, "k")
    monkeypatch.setattr(wi, "GeminiWebSearch", lambda: "gemini")

    assert (wf.default_searcher() == "gemini") is provider


def test_the_outcomes_are_the_ones_the_database_allows():
    assert wf.OUTCOMES == models.WEB_FALLBACK_OUTCOMES
    assert wf.WEB_SEARCH in models.WORK_METADATA_SOURCE_CHECK_SQL


# --- the retry takes its own cap slot (live trial 2026-12-13) -------------------------------------------

UNRECORDED = wi.WebEvidence(text="From memory.\nVERIFIED: true", queries=(), sources=(), record="absent")


class SequenceSearcher(Searcher):
    def __init__(self, *evidence):
        super().__init__()
        self.queue = list(evidence)

    def search(self, prompt):
        self.calls += 1
        return self.queue.pop(0)


def _two_slots(world, monkeypatch, slots):
    ids = iter(slots)

    def reserve(db_manager):
        world["reserved"] += 1
        return next(ids)

    monkeypatch.setattr(wf, "reserve", reserve)


def test_miss_then_hit_proceeds_on_the_second_slot(world, monkeypatch):
    first, second = uuid4(), uuid4()
    _two_slots(world, monkeypatch, [first, second])
    searcher = SequenceSearcher(UNRECORDED, _evidence())

    rescued = _rescue(world, searcher)

    assert (searcher.calls, world["reserved"]) == (2, 2)
    assert world["finished"] == [(first, wf.RETRIED, None)]
    assert (rescued.outcome, rescued.search_id) == (wf.CREATED, second)


def test_miss_then_miss_is_not_found_with_two_cap_units_used(world, monkeypatch):
    first, second = uuid4(), uuid4()
    _two_slots(world, monkeypatch, [first, second])
    searcher = SequenceSearcher(UNRECORDED, UNRECORDED)

    assert _rescue(world, searcher) is None

    assert (searcher.calls, world["reserved"]) == (2, 2)
    assert world["finished"] == [(first, wf.RETRIED, None), (second, wf.NOT_IDENTIFIED, None)]
    assert world["scouted"] == []


def test_no_retry_when_the_cap_has_no_second_slot(world, monkeypatch):
    first = uuid4()
    _two_slots(world, monkeypatch, [first, None])
    searcher = SequenceSearcher(UNRECORDED, _evidence())

    assert _rescue(world, searcher) is None

    assert (searcher.calls, world["reserved"]) == (1, 2)
    assert world["finished"] == [(first, wf.NOT_IDENTIFIED, None)]


def test_a_failure_reserving_the_retry_slot_is_no_retry(world, monkeypatch):
    first = uuid4()
    calls = []

    def reserve(db_manager):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("database went away")
        return first

    monkeypatch.setattr(wf, "reserve", reserve)
    searcher = SequenceSearcher(UNRECORDED, _evidence())

    assert _rescue(world, searcher) is None
    assert searcher.calls == 1
    assert world["finished"] == [(first, wf.NOT_IDENTIFIED, None)]


# --- a failure after the search is "not found", recorded (Claude review, PR #221) ----------------------


def test_a_catalog_lookup_that_raises_is_recorded_and_not_found(world):
    def boom(title, author):
        raise RuntimeError("could not connect to server")

    rescued = wf.rescue(
        *TYPED,
        "ebook",
        db_manager=object(),
        find_existing=boom,
        run_scouts=lambda t, a: world["scouted"].append((t, a)),
        searcher=Searcher(),
    )

    assert rescued is None
    assert world["finished"] == [(SEARCH_ID, wf.ERROR, None)]
    assert world["scouted"] == []


def test_a_catalog_retry_that_raises_counts_as_a_miss_and_the_bar_decides(world):
    def boom(title, author):
        raise RuntimeError("Hardcover 503")

    verified = wf.rescue(
        *TYPED, "ebook", db_manager=object(), find_existing=lambda t, a: None, run_scouts=boom, searcher=Searcher()
    )
    thin = wf.rescue(
        *TYPED,
        "ebook",
        db_manager=object(),
        find_existing=lambda t, a: None,
        run_scouts=boom,
        searcher=Searcher(evidence=_evidence(sources=(wi.WebSource(None, "reddit.com"),))),
    )

    assert verified.outcome == wf.CREATED
    assert thin is None
    assert world["finished"] == [(SEARCH_ID, wf.INSUFFICIENT, None)]


# --- the deep pass's marker read before the migration (Claude and Codex review, PR #221) ----------------


class _PgError(Exception):
    def __init__(self, pgcode):
        super().__init__(f"pgcode {pgcode}")
        self.pgcode = pgcode


class _Manager:
    def __init__(self, error):
        self.error = error

    def get_session(self):
        manager = self

        class _Session:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, *args, **kwargs):
                raise manager.error

        return _Session()


def test_the_marker_read_treats_a_missing_column_as_not_web_identified(monkeypatch):
    from sqlalchemy.exc import ProgrammingError

    from agentic_librarian.api import internal

    monkeypatch.setattr(internal.two_phase, "db_manager", _Manager(ProgrammingError("SELECT", {}, _PgError("42703"))))

    assert internal._is_web_identified(uuid4()) is False


def test_the_marker_read_never_hides_any_other_database_error(monkeypatch):
    from sqlalchemy.exc import OperationalError, ProgrammingError

    from agentic_librarian.api import internal

    for error in (ProgrammingError("SELECT", {}, _PgError("42P01")), OperationalError("SELECT", {}, _PgError("08006"))):
        monkeypatch.setattr(internal.two_phase, "db_manager", _Manager(error))
        with pytest.raises(type(error)):
            internal._is_web_identified(uuid4())


def test_a_mistyped_transport_setting_is_not_found_not_a_500(world, monkeypatch, caplog):
    """GeminiWebSearch builds the grounded provider, which refuses an unknown
    GROUNDED_TRANSPORT; rescue must turn that into "not found", logged at error level."""
    from google import genai

    monkeypatch.setenv("AGENT_BACKEND", "adk")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("GROUNDED_TRANSPORT", "interactons")
    monkeypatch.setattr(genai, "Client", lambda **_kwargs: object())

    with caplog.at_level("ERROR", logger=wf.logger.name):
        assert _rescue(world, None) is None

    assert (world["reserved"], world["finished"], world["scouted"]) == (0, [], [])
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert errors and "GROUNDED_TRANSPORT" in errors[0].exc_text
