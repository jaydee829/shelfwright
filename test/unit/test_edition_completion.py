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


def _work_double(title="T", author="A"):
    work = MagicMock()
    work.title = title
    contrib = MagicMock(role="Author")
    contrib.author.name = author
    work.contributors = [contrib]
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
    state, scout_mgr = _wire(monkeypatch, work=_work_double(), edition=MagicMock(), enriched={})
    seen = {}
    scout_mgr.enrich.side_effect = lambda **kw: seen.setdefault("open_during_scout", state["open"]) or {}
    assert two_phase.complete_edition(uuid4(), "ebook") == "empty"
    assert seen["open_during_scout"] == 0  # THE #94 assertion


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
