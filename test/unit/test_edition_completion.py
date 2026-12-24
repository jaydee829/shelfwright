"""complete_edition (history-format-edit): targeted format-completion pass.

Session discipline (#94), status contract, and what is merged. No style is scouted in the
pass itself (GH #72): for an audiobook the evidence style scout is requested afterwards."""

from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from agentic_librarian.enrichment import style_scout, two_phase
from agentic_librarian.scouts import metadata_scout


class _FakeSession:
    """Counting session double (the house #94 pattern, test_two_phase_sessions.py)."""

    def __init__(self, state, work, edition):
        self._state = state
        self._work = work
        self._edition = edition

    def __enter__(self):
        self._state["open"] += 1
        m = MagicMock()
        m.get.return_value = self._work
        m.query.return_value.filter_by.return_value.first.return_value = self._edition
        return m

    def __exit__(self, *a):
        self._state["open"] -= 1
        return False


def _credit(name, role="Author"):
    contrib = MagicMock(role=role)
    contrib.author.name = name
    return contrib


def _work_double(title="T", authors=("A",)):
    work = MagicMock()
    work.title = title
    work.contributors = [_credit(name) for name in authors]
    return work


def _wire(monkeypatch, *, work, edition, enriched, state=None):
    state = state if state is not None else {"open": 0}
    fake_manager = MagicMock()
    fake_manager.get_session = lambda: _FakeSession(state, work, edition)
    monkeypatch.setattr(two_phase, "db_manager", fake_manager)
    scout_mgr = MagicMock()
    scout_mgr.enrich.return_value = enriched
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: scout_mgr)
    return state, scout_mgr


def test_scouts_run_outside_any_session(monkeypatch):
    # Two Author credits: the scouts are asked once for each (GH #304), every time with no
    # session open.
    work = _work_double(authors=("A", "B"))
    state, scout_mgr = _wire(monkeypatch, work=work, edition=MagicMock(), enriched={})
    seen = []
    scout_mgr.enrich.side_effect = lambda **kw: seen.append(state["open"]) or {}
    assert two_phase.complete_edition(uuid4(), "ebook") == "empty"
    assert seen == [0, 0]  # THE #94 assertion, for each scout call


@pytest.mark.parametrize(
    ("work", "edition"),
    [
        pytest.param(None, MagicMock(), id="work_gone"),
        pytest.param(_work_double(), None, id="edition_gone"),
        pytest.param(MagicMock(title="T", contributors=[]), MagicMock(), id="no_author"),
    ],
)
def test_missing_paths(monkeypatch, work, edition):
    _wire(monkeypatch, work=work, edition=edition, enriched={})
    assert two_phase.complete_edition(uuid4(), "ebook") == "missing"


def test_empty_scouts_is_final(monkeypatch):
    _wire(monkeypatch, work=_work_double(), edition=MagicMock(), enriched={})
    assert two_phase.complete_edition(uuid4(), "audiobook") == "empty"


@pytest.fixture
def merged(monkeypatch):
    """Every merge_edition_and_narrators call's keyword arguments."""
    calls = []
    monkeypatch.setattr(two_phase, "merge_edition_and_narrators", lambda session, **kw: calls.append(kw) or MagicMock())
    return calls


@pytest.fixture
def side_calls(monkeypatch):
    """Embedding calls and style-scout requests the pass makes."""
    calls = {"embedded": [], "requested": []}
    monkeypatch.setattr(two_phase, "get_cached_embedding", lambda model, text: calls["embedded"].append(text))
    monkeypatch.setattr(
        style_scout, "request", lambda work_id, *, db_manager, user_id=None: calls["requested"].append(work_id)
    )
    return calls


@pytest.mark.parametrize(
    ("mode", "requested"),
    [pytest.param("tags", True, id="tags"), pytest.param("off", False, id="off")],
)
def test_done_merges_scouted_values_for_audiobook(monkeypatch, merged, side_calls, mode, requested):
    monkeypatch.setenv("STYLE_SCOUT_MODE", mode)
    enriched = {
        "isbn_13": "9780000000000",
        "page_count": 300,
        "audio_minutes": 600,
        "publication_date": "2020-01-01",
        "narrator_names": ["Ray Porter", "", None],
        "narrator_source": "catalog",
        "source_priority": ["Hardcover"],
    }
    _wire(monkeypatch, work=_work_double(), edition=MagicMock(), enriched=enriched)
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "audiobook") == "done"
    # Exactly the edition's values and its narrators: no narrator style is scouted or merged.
    assert merged == [
        {
            "work_id": work_id,
            "fmt": "audiobook",
            "isbn_13": "9780000000000",
            "page_count": 300,
            "audio_minutes": 600,
            "publication_date": "2020-01-01",
            "narrator_names": ["Ray Porter"],
            # GH #193: persist adds a model's narrators only to an edition that has none.
            "narrator_source": "catalog",
            # PR #307 review: the pass only ever meets an existing edition, whose date the
            # merge does not touch unless asked. It asks, and names the book and the sources
            # for the warning an implausible date gets.
            "fill_missing_publication_date": True,
            "metadata_sources": ["Hardcover"],
            "work_title": "T",
        }
    ]
    assert side_calls["embedded"] == []  # nothing left to warm: persist standardizes no style
    assert side_calls["requested"] == ([work_id] if requested else [])


def test_the_legacy_narrator_style_scout_is_gone():
    assert not hasattr(metadata_scout, "StyleScout")
    assert not hasattr(two_phase, "StyleScout")


def test_non_audiobook_requests_no_style_scout(monkeypatch, merged, side_calls):
    monkeypatch.setenv("STYLE_SCOUT_MODE", "tags")
    enriched = {"isbn_13": "9780000000001", "narrator_names": [], "source_priority": ["Hardcover"]}
    _wire(monkeypatch, work=_work_double(), edition=MagicMock(), enriched=enriched)
    work_id = uuid4()
    assert two_phase.complete_edition(work_id, "paperback") == "done"
    assert merged == [
        {
            "work_id": work_id,
            "fmt": "paperback",
            "isbn_13": "9780000000001",
            "page_count": None,
            "audio_minutes": None,
            "publication_date": None,
            "narrator_names": [],
            "narrator_source": None,
            "fill_missing_publication_date": True,
            "metadata_sources": ["Hardcover"],
            "work_title": "T",
        }
    ]
    assert side_calls == {"embedded": [], "requested": []}


def test_work_deleted_mid_pass_returns_missing(monkeypatch):
    """The write session re-checks existence (same honesty rule as enrich_deep)."""
    enriched = {"isbn_13": "9780000000002", "narrator_names": [], "source_priority": ["Hardcover"]}
    state = {"open": 0, "calls": 0}

    work = _work_double()

    class _VanishingSession(_FakeSession):
        def __enter__(self):
            self._state["open"] += 1
            self._state["calls"] += 1
            m = MagicMock()
            # First (read) session sees the work; second (write) session finds it gone.
            m.get.return_value = work if self._state["calls"] == 1 else None
            m.query.return_value.filter_by.return_value.first.return_value = MagicMock()
            return m

    fake_manager = MagicMock()
    fake_manager.get_session = lambda: _VanishingSession(state, work, MagicMock())
    monkeypatch.setattr(two_phase, "db_manager", fake_manager)
    scout_mgr = MagicMock()
    scout_mgr.enrich.return_value = enriched
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: scout_mgr)
    assert two_phase.complete_edition(uuid4(), "ebook") == "missing"


def test_edition_deleted_mid_pass_returns_missing_without_merge(monkeypatch):
    """The write session re-checks the EDITION too: the read session sees it, but an operator
    edition delete mid-pass makes the write session's edition query return None → "missing",
    and merge_edition_and_narrators must never run (it would silently recreate the edition)."""
    enriched = {"isbn_13": "9780000000003", "narrator_names": [], "source_priority": ["Hardcover"]}
    state = {"open": 0, "calls": 0}
    work = _work_double()

    class _EditionVanishesSession(_FakeSession):
        def __enter__(self):
            self._state["open"] += 1
            self._state["calls"] += 1
            m = MagicMock()
            m.get.return_value = work  # the Work survives both sessions
            # First (read) session sees the edition; second (write) session finds it gone.
            edition = MagicMock() if self._state["calls"] == 1 else None
            m.query.return_value.filter_by.return_value.first.return_value = edition
            return m

    fake_manager = MagicMock()
    fake_manager.get_session = lambda: _EditionVanishesSession(state, work, MagicMock())
    monkeypatch.setattr(two_phase, "db_manager", fake_manager)
    scout_mgr = MagicMock()
    scout_mgr.enrich.return_value = enriched
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: scout_mgr)
    merge_calls = []
    monkeypatch.setattr(
        two_phase, "merge_edition_and_narrators", lambda session, **kw: merge_calls.append(kw) or MagicMock()
    )
    assert two_phase.complete_edition(uuid4(), "ebook") == "missing"
    assert merge_calls == []  # the edition re-check short-circuits before any merge


# --- which Author credit the scouts are asked under (GH #304) -----------------------------------
#
# The Cinder canary: the work is credited to its author and, wrongly, to a publisher. The pass
# asked under whichever credit the database returned first; under the publisher the catalog
# sources' records are refused (another author's) and the fill kept no ISBN and no date.
PUBLISHER = "Aardvark Learning Corporation"  # sorts before the author: the unlucky order
REAL_AUTHOR = "Marissa Meyer"

MODEL_ONLY = {
    "audio_minutes": 606,
    "narrator_names": ["Rebecca Soler"],
    "narrator_source": "model",
    "source_priority": ["DirectKnowledgeScout"],
    "catalog_sources": [],
}
ALL_SOURCES = {
    "isbn_13": "9781427215000",
    "publication_date": "2012-01-01",
    "audio_minutes": 606,
    "narrator_names": ["Rebecca Soler"],
    "narrator_source": "catalog",
    "source_priority": ["HardcoverScout", "GoogleBooksScout", "OpenLibraryScout", "DirectKnowledgeScout"],
    "catalog_sources": ["HardcoverScout", "GoogleBooksScout", "OpenLibraryScout"],
}


def _answers(scout_mgr, by_author: dict) -> list[dict]:
    """Make the scouts answer by the author asked under; returns every call's arguments."""
    calls = []

    def enrich(**kwargs):
        calls.append(kwargs)
        return dict(by_author.get(kwargs["author"], {}))

    scout_mgr.enrich.side_effect = enrich
    return calls


def _asked(calls: list[dict]) -> list[str]:
    return [call["author"] for call in calls]


def _merge_of(work_id, fmt, enriched: dict) -> dict:
    return {
        "work_id": work_id,
        "fmt": fmt,
        "isbn_13": enriched.get("isbn_13"),
        "page_count": enriched.get("page_count"),
        "audio_minutes": enriched.get("audio_minutes"),
        "publication_date": enriched.get("publication_date"),
        "narrator_names": enriched.get("narrator_names", []),
        "narrator_source": enriched.get("narrator_source"),
        "fill_missing_publication_date": True,
        "metadata_sources": enriched.get("source_priority"),
        "work_title": "Cinder",
    }


@pytest.mark.parametrize(
    "stored_order",
    [
        pytest.param((PUBLISHER, REAL_AUTHOR), id="publisher_first"),
        pytest.param((REAL_AUTHOR, PUBLISHER), id="author_first"),
    ],
)
def test_a_wrong_author_credit_does_not_starve_the_fill(monkeypatch, merged, side_calls, caplog, stored_order):
    monkeypatch.setenv("STYLE_SCOUT_MODE", "tags")
    work = _work_double(title="Cinder", authors=stored_order)
    _state, scout_mgr = _wire(monkeypatch, work=work, edition=MagicMock(), enriched={})
    calls = _answers(scout_mgr, {PUBLISHER: MODEL_ONLY, REAL_AUTHOR: ALL_SOURCES})
    caplog.set_level("WARNING", logger=two_phase.__name__)
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "audiobook") == "done"

    # Asked in name order whatever order the database returned the credits in, each time for
    # the details of the one edition being filled.
    assert calls == [
        {"title": "Cinder", "author": PUBLISHER, "format": "audiobook", "edition_only": True},
        {"title": "Cinder", "author": REAL_AUTHOR, "format": "audiobook", "edition_only": True},
    ]
    # What is stored is the answer the catalog sources stood behind, whole: nothing of the
    # other answer is mixed in.
    assert merged == [_merge_of(work_id, "audiobook", ALL_SOURCES)]
    assert side_calls["requested"] == [work_id]
    # The credit no catalog source accepted is named, so an operator can find it.
    warning = " ".join(record.getMessage() for record in caplog.records)
    assert PUBLISHER in warning and REAL_AUTHOR in warning and str(work_id) in warning


def test_two_catalog_sources_under_the_first_credit_end_the_asking(monkeypatch, merged):
    # A co-written book costs what it did before: one round of scouts.
    work = _work_double(title="Cinder", authors=("Terry Pratchett", "Neil Gaiman"))
    _state, scout_mgr = _wire(monkeypatch, work=work, edition=MagicMock(), enriched={})
    confirmed = {**ALL_SOURCES, "catalog_sources": ["HardcoverScout", "OpenLibraryScout"]}
    calls = _answers(scout_mgr, {"Neil Gaiman": confirmed, "Terry Pratchett": ALL_SOURCES})
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "audiobook") == "done"

    assert _asked(calls) == ["Neil Gaiman"]
    assert merged == [_merge_of(work_id, "audiobook", confirmed)]


def test_one_catalog_source_does_not_end_the_asking_and_the_better_supported_answer_wins(monkeypatch, merged):
    # Recorded live (test_scout_live_fixtures.py): Google Books accepts "Cinder" under the
    # publisher's name. One source is not proof of a credit.
    one_source = {"page_count": 390, "source_priority": ["GoogleBooksScout"], "catalog_sources": ["GoogleBooksScout"]}
    work = _work_double(title="Cinder", authors=(REAL_AUTHOR, PUBLISHER))
    _state, scout_mgr = _wire(monkeypatch, work=work, edition=MagicMock(), enriched={})
    calls = _answers(scout_mgr, {PUBLISHER: one_source, REAL_AUTHOR: ALL_SOURCES})
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "ebook") == "done"

    assert _asked(calls) == [PUBLISHER, REAL_AUTHOR]
    assert merged == [_merge_of(work_id, "ebook", ALL_SOURCES)]


def test_between_equally_supported_answers_the_first_credits_is_kept(monkeypatch, merged):
    # A book only Hardcover knows, by two authors: both credits get the same single source.
    first = {"isbn_13": "9780000000011", "source_priority": ["HardcoverScout"], "catalog_sources": ["HardcoverScout"]}
    second = {"isbn_13": "9780000000028", "source_priority": ["HardcoverScout"], "catalog_sources": ["HardcoverScout"]}
    work = _work_double(title="Cinder", authors=("Zed Second", "Abe First"))
    _state, scout_mgr = _wire(monkeypatch, work=work, edition=MagicMock(), enriched={})
    calls = _answers(scout_mgr, {"Abe First": first, "Zed Second": second})
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "ebook") == "done"

    assert _asked(calls) == ["Abe First", "Zed Second"]
    assert merged == [_merge_of(work_id, "ebook", first)]


def test_with_no_catalog_source_under_any_credit_a_models_answer_is_still_stored(monkeypatch, merged):
    # As before #304 for a book no catalog knows: the audiobook model's narrator and length.
    work = _work_double(title="Cinder", authors=(REAL_AUTHOR, PUBLISHER))
    _state, scout_mgr = _wire(monkeypatch, work=work, edition=MagicMock(), enriched={})
    calls = _answers(scout_mgr, {REAL_AUTHOR: MODEL_ONLY})
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "audiobook") == "done"

    assert _asked(calls) == [PUBLISHER, REAL_AUTHOR]
    assert merged == [_merge_of(work_id, "audiobook", MODEL_ONLY)]


def test_at_most_three_author_credits_are_asked_about(monkeypatch, merged):
    # An anthology with twenty Author credits must not become twenty rounds of scouts (and,
    # for an audiobook, twenty model calls) inside one task.
    work = _work_double(title="Cinder", authors=("E", "D", "C", "B", "A"))
    _state, scout_mgr = _wire(monkeypatch, work=work, edition=MagicMock(), enriched={})
    calls = _answers(scout_mgr, {"D": ALL_SOURCES})

    assert two_phase.complete_edition(uuid4(), "audiobook") == "empty"

    assert _asked(calls) == ["A", "B", "C"]
    assert merged == []


def test_only_author_credits_are_asked_about_and_each_name_once(monkeypatch, merged):
    work = _work_double(title="Cinder", authors=(REAL_AUTHOR,))
    work.contributors += [_credit("Ivy Illustrator", role="Illustrator"), _credit(REAL_AUTHOR)]
    _state, scout_mgr = _wire(monkeypatch, work=work, edition=MagicMock(), enriched={})
    calls = _answers(scout_mgr, {})

    assert two_phase.complete_edition(uuid4(), "ebook") == "empty"

    assert _asked(calls) == [REAL_AUTHOR]
    assert merged == []


# --- the time the extra credits may cost (PR #318 review) ---------------------------------------
#
# One round of the catalog sources can take about 170 s by arithmetic (retries x timeouts), and
# the request has 300 s (Cloud Run). So a further credit is asked about only while the rounds
# so far have been quick.


def _slow_answers(monkeypatch, scout_mgr, by_author: dict, *, seconds: float) -> list[dict]:
    """As `_answers`, with each round of scouts taking `seconds` on the pass's clock."""
    clock = {"now": 1000.0}
    monkeypatch.setattr(two_phase, "_clock", lambda: clock["now"])
    calls = []

    def enrich(**kwargs):
        calls.append(kwargs)
        clock["now"] += seconds
        return dict(by_author.get(kwargs["author"], {}))

    scout_mgr.enrich.side_effect = enrich
    return calls


ONE_SOURCE = {"isbn_13": "9780000000011", "source_priority": ["HardcoverScout"], "catalog_sources": ["HardcoverScout"]}


def test_after_a_slow_round_no_further_credit_is_asked_and_nothing_is_stored(monkeypatch, merged, side_calls, caplog):
    """The credit not asked about could be the real author, and whatever is stored takes the
    edition out of the sweep's `empty` class for good. Unfinished asking stores nothing: the
    edition stays `empty` and the next sweep plans it again."""
    monkeypatch.setenv("STYLE_SCOUT_MODE", "tags")
    work = _work_double(title="Cinder", authors=(REAL_AUTHOR, PUBLISHER))
    _state, scout_mgr = _wire(monkeypatch, work=work, edition=MagicMock(), enriched={})
    calls = _slow_answers(
        monkeypatch,
        scout_mgr,
        {PUBLISHER: ONE_SOURCE, REAL_AUTHOR: ALL_SOURCES},
        seconds=two_phase.EXTRA_CREDIT_BUDGET_SECONDS + 1,
    )
    caplog.set_level("WARNING", logger=two_phase.__name__)
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "audiobook") == "empty"

    assert _asked(calls) == [PUBLISHER]
    assert merged == []
    assert side_calls["requested"] == []
    warning = " ".join(record.getMessage() for record in caplog.records)
    assert str(work_id) in warning and REAL_AUTHOR in warning and "nothing" in warning


def test_rounds_within_the_time_allowed_ask_every_credit(monkeypatch, merged):
    work = _work_double(title="Cinder", authors=(REAL_AUTHOR, PUBLISHER, "Zed Third"))
    _state, scout_mgr = _wire(monkeypatch, work=work, edition=MagicMock(), enriched={})
    # Two rounds end exactly on the limit: the third credit is still asked about.
    calls = _slow_answers(
        monkeypatch, scout_mgr, {PUBLISHER: ONE_SOURCE}, seconds=two_phase.EXTRA_CREDIT_BUDGET_SECONDS / 2
    )
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "ebook") == "done"

    assert _asked(calls) == [PUBLISHER, REAL_AUTHOR, "Zed Third"]
    assert merged == [_merge_of(work_id, "ebook", ONE_SOURCE)]


def test_a_slow_round_under_a_works_only_credit_is_stored_as_before(monkeypatch, merged):
    work = _work_double(title="Cinder", authors=(REAL_AUTHOR,))
    _state, scout_mgr = _wire(monkeypatch, work=work, edition=MagicMock(), enriched={})
    calls = _slow_answers(monkeypatch, scout_mgr, {REAL_AUTHOR: ONE_SOURCE}, seconds=500)
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "ebook") == "done"

    assert _asked(calls) == [REAL_AUTHOR]
    assert merged == [_merge_of(work_id, "ebook", ONE_SOURCE)]


def test_a_slow_round_that_two_catalog_sources_stand_behind_is_stored(monkeypatch, merged):
    work = _work_double(title="Cinder", authors=("Neil Gaiman", "Terry Pratchett"))
    _state, scout_mgr = _wire(monkeypatch, work=work, edition=MagicMock(), enriched={})
    calls = _slow_answers(monkeypatch, scout_mgr, {"Neil Gaiman": ALL_SOURCES}, seconds=500)
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "audiobook") == "done"

    assert _asked(calls) == ["Neil Gaiman"]
    assert merged == [_merge_of(work_id, "audiobook", ALL_SOURCES)]
