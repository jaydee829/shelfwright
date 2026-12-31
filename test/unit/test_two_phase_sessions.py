"""#94: scouts must run with NO session held; persist re-checks dedup in a fresh session."""

from unittest.mock import MagicMock, patch

import pytest

from agentic_librarian.enrichment import two_phase


def test_enrich_fast_runs_scouts_outside_any_session(monkeypatch):
    """The scout call happens between the read session and the write session."""
    session_state = {"open": 0}

    class FakeSession:
        def __enter__(self):
            session_state["open"] += 1
            return MagicMock()

        def __exit__(self, *a):
            session_state["open"] -= 1
            return False

    fake_manager = MagicMock()
    fake_manager.get_session = lambda: FakeSession()
    monkeypatch.setattr(two_phase, "db_manager", fake_manager)
    # No existing work, or enrich_fast returns before ever reaching the scouts.
    monkeypatch.setattr(two_phase, "find_existing_work", lambda session, title, author: None)

    scout_seen = {}

    def fake_run_scouts(manager, **kwargs):
        scout_seen["open_sessions_during_scout"] = session_state["open"]
        return None  # scouts found nothing -> enrich_fast returns None

    monkeypatch.setattr(two_phase, "_run_scouts", fake_run_scouts)
    with patch.object(two_phase, "create_fast_scout_manager", return_value=MagicMock()):
        result = two_phase.enrich_fast("New Book", "New Author")
    assert result is None
    assert scout_seen["open_sessions_during_scout"] == 0  # THE #94 assertion


def test_enrich_deep_runs_scouts_outside_any_session(monkeypatch):
    session_state = {"open": 0}

    class FakeSession:
        def __init__(self, work):
            self._work = work

        def __enter__(self):
            session_state["open"] += 1
            m = MagicMock()
            m.get.return_value = self._work
            return m

        def __exit__(self, *a):
            session_state["open"] -= 1
            return False

    work = MagicMock()
    work.title = "T"
    work.contributors = [MagicMock(role="Author", author=MagicMock(name="A"))]
    work.contributors[0].author.name = "A"
    work.editions = []
    fake_manager = MagicMock()
    fake_manager.get_session = lambda: FakeSession(work)
    monkeypatch.setattr(two_phase, "db_manager", fake_manager)

    scout_seen = {}

    def fake_run_scouts(manager, **kwargs):
        scout_seen["open_sessions_during_scout"] = session_state["open"]
        return None

    monkeypatch.setattr(two_phase, "_run_scouts", fake_run_scouts)
    with patch.object(two_phase, "create_deep_scout_manager", return_value=MagicMock()):
        assert two_phase.enrich_deep(work_id=MagicMock()) == "empty"
    assert scout_seen["open_sessions_during_scout"] == 0


def test_enrich_deep_empty_path_returns_missing_if_work_vanished(monkeypatch):
    """PR #126 review: the empty-path stamp session re-fetches the Work after the scouts ran
    with no session held. If the Work was deleted in the meantime, session.get returns None --
    falling through to "empty" would make the internal endpoint 503 and buy a pointless Cloud
    Tasks retry before the next pass 404s anyway. It must report "missing" instead, same
    honesty rule as the other non-retryable cases."""

    class FakeReadSession:
        def __init__(self, work):
            self._work = work

        def __enter__(self):
            m = MagicMock()
            m.get.return_value = self._work
            return m

        def __exit__(self, *a):
            return False

    class FakeStampSession:
        def __enter__(self):
            m = MagicMock()
            m.get.return_value = None  # work vanished mid-scouts
            return m

        def __exit__(self, *a):
            return False

    work = MagicMock()
    work.title = "T"
    work.contributors = [MagicMock(role="Author", author=MagicMock(name="A"))]
    work.contributors[0].author.name = "A"
    work.editions = []

    sessions = [FakeReadSession(work), FakeStampSession()]
    fake_manager = MagicMock()
    fake_manager.get_session = lambda: sessions.pop(0)
    monkeypatch.setattr(two_phase, "db_manager", fake_manager)
    monkeypatch.setattr(two_phase, "_run_scouts", lambda manager, **kwargs: None)

    with patch.object(two_phase, "create_deep_scout_manager", return_value=MagicMock()):
        assert two_phase.enrich_deep(work_id=MagicMock()) == "missing"


# --- formats (GH #81) ---


@pytest.mark.parametrize(
    ("given", "expected"),
    [("e-book", "ebook"), ("Trade Paperback", "paperback"), ("audiobook", "audiobook")],
)
def test_add_read_event_logs_against_the_canonical_format_edition(monkeypatch, given, expected):
    """The edition a read is attached to is looked up (and created) by the collapsed format."""
    import contextlib
    from uuid import uuid4

    seen = {}

    class _StopError(Exception):
        pass

    def _get_or_create(session, model, **keys):
        seen.update(model=model, **keys)
        raise _StopError

    class _Manager:
        @contextlib.contextmanager
        def get_session(self):
            session = MagicMock()
            session.query.return_value.join.return_value.filter.return_value.all.return_value = []
            yield session

    work_id = uuid4()
    monkeypatch.setattr(two_phase, "db_manager", _Manager())
    monkeypatch.setattr(two_phase.toread, "mark_finished", lambda s, **k: False)
    monkeypatch.setattr(two_phase, "_resolve_active_pick", lambda s, **k: False)
    monkeypatch.setattr(two_phase, "get_or_create", _get_or_create)

    with pytest.raises(_StopError):
        two_phase.add_read_event(work_id, completed=None, rating=None, notes=None, fmt=given)

    assert seen == {"model": two_phase.Edition, "work_id": work_id, "format": expected}


@pytest.mark.parametrize(
    ("given", "expected"),
    [("e-book", "ebook"), ("Audio Drama", "audiobook"), (None, "ebook"), ("paperback", "paperback")],
)
def test_enrich_fast_scouts_and_persists_the_canonical_format(monkeypatch, given, expected):
    class FakeSession:
        def __enter__(self):
            return MagicMock()

        def __exit__(self, *a):
            return False

    fake_manager = MagicMock()
    fake_manager.get_session = lambda: FakeSession()
    monkeypatch.setattr(two_phase, "db_manager", fake_manager)
    monkeypatch.setattr(two_phase, "find_existing_work", lambda session, title, author: None)
    seen = {}
    monkeypatch.setattr(two_phase, "_run_scouts", lambda manager, **kwargs: seen.update(kwargs))
    with patch.object(two_phase, "create_fast_scout_manager", return_value=MagicMock()):
        two_phase.enrich_fast("New Book", "New Author", given)

    assert seen["fmt"] == expected


class _UntouchableManager:
    """Any use of the database fails the test: the refusal has to come first."""

    def get_session(self):
        raise AssertionError("a session was opened for a format the catalog does not store")


# None is a read with no format, logged (GH #429): test_finished_read_format.py.
@pytest.mark.parametrize("fmt", ["Unknown", "graphic novel", "", 7])
def test_add_read_event_refuses_an_unrecognised_format_before_any_session(monkeypatch, fmt):
    from uuid import uuid4

    from agentic_librarian.core.formats import UnknownFormatError

    resolved = []
    monkeypatch.setattr(two_phase, "db_manager", _UntouchableManager())
    monkeypatch.setattr(two_phase.toread, "mark_finished", lambda s, **k: resolved.append("entry"))
    monkeypatch.setattr(two_phase, "_resolve_active_pick", lambda s, **k: resolved.append("pick"))

    with pytest.raises(UnknownFormatError, match="format must be one of ebook, audiobook, paperback, hardcover"):
        two_phase.add_read_event(uuid4(), completed=None, rating=None, notes=None, fmt=fmt)

    assert resolved == []


@pytest.mark.parametrize("fmt", ["Unknown", "graphic novel", "vinyl", 7])
def test_enrich_fast_refuses_an_unrecognised_format_before_any_session_or_scout(monkeypatch, fmt):
    from agentic_librarian.core.formats import UnknownFormatError

    scouted = []
    monkeypatch.setattr(two_phase, "db_manager", _UntouchableManager())
    monkeypatch.setattr(two_phase, "_run_scouts", lambda manager, **kwargs: scouted.append(kwargs))
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: scouted.append("manager"))

    with pytest.raises(UnknownFormatError):
        two_phase.enrich_fast("New Book", "New Author", fmt)

    assert scouted == []


# --- a caller that may refuse a new book (GH #347) ---


@pytest.fixture
def new_book(monkeypatch):
    """A title the catalog lacks and the sources know. ``steps`` holds what the look-up did, in order, and with
    how many sessions open."""
    state = {"open": 0, "steps": []}

    class FakeSession:
        def __enter__(self):
            state["open"] += 1
            session = MagicMock()
            session.get_bind.return_value.dialect.name = "sqlite"
            return session

        def __exit__(self, *_exc):
            state["open"] -= 1
            return False

    def step(name, answer=None):
        def run(*_args, **_kwargs):
            state["steps"].append((name, state["open"]))
            return answer

        return run

    manager = MagicMock()
    manager.get_session = FakeSession
    work = MagicMock(id="new-work")
    monkeypatch.setattr(two_phase, "db_manager", manager)
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", MagicMock)
    monkeypatch.setattr(two_phase, "find_existing_work", lambda *_args: None)
    monkeypatch.setattr(two_phase, "_run_scouts", step("sources", {"genres": ["Romance"]}))
    monkeypatch.setattr(two_phase, "_warm_embeddings", step("embeddings"))
    monkeypatch.setattr(two_phase, "_plan_series", step("series"))
    monkeypatch.setattr(two_phase, "_persist_row", step("write", work))
    monkeypatch.setattr(two_phase.web_fallback, "rescue", step("web search"))
    return state["steps"]


def test_a_new_book_that_may_be_stored_is_and_the_caller_is_asked_without_a_session(new_book):
    def may_store(row):
        new_book.append(("asked", 0))
        assert row["genres"] == ["Romance"]
        return True

    assert two_phase.enrich_fast("New", "Author", may_store=may_store) == ("new-work", True)
    assert [name for name, _open in new_book] == [
        "sources", "asked", "embeddings", "series", "asked", "write",
    ]  # fmt: skip
    assert [name for name, sessions in new_book if sessions] == ["write"]


@pytest.mark.parametrize(
    ("answers", "done"), [([False], ["sources"]), ([True, False], ["sources", "embeddings", "series"])]
)
def test_a_refused_book_is_never_written(new_book, answers, done):
    """The first no costs nothing more; the second comes when the reader has gone while the series were read."""
    assert two_phase.enrich_fast("New", "Author", may_store=lambda _row: answers.pop(0)) is None
    assert [name for name, _open in new_book] == done and answers == []


def test_a_title_no_source_knows_is_searched_on_the_web_for_everybody_else(new_book, monkeypatch):
    monkeypatch.setattr(two_phase, "_run_scouts", lambda *_args, **_kwargs: None)

    assert two_phase.enrich_fast("Invented", "Author", may_store=lambda _row: True) is None
    assert new_book == []
    assert two_phase.enrich_fast("Invented", "Author") is None
    assert new_book == [("web search", 0)]
