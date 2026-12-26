"""complete_edition (history-format-edit): targeted format-completion pass.

Session discipline (#94), status contract, and what is merged. No style is scouted in the
pass itself (GH #72): for an audiobook the evidence style scout is requested afterwards."""

from unittest.mock import MagicMock, call
from uuid import uuid4

import pytest

from agentic_librarian.enrichment import style_scout, two_phase
from agentic_librarian.scouts import metadata_scout
from agentic_librarian.scouts.errors import SourceUnavailableError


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


# --- which Author credit the scouts are asked under (GH #304) -----------------------------------
#
# The Cinder canary: the work is credited to its author and, wrongly, to a publisher. The pass
# asked under whichever credit the database returned first; under the publisher the catalog
# sources' records are refused (another author's) and the fill kept no ISBN and no date.
#
# A work with ONE Author credit is filled as it always was: one full pass. A work with several
# has its credit chosen first, by the catalog sources alone, and then the model scouts are
# asked once, under the chosen credit (review of PR #318).
PUBLISHER = "Aardvark Learning Corporation"  # sorts before the author: the unlucky order
REAL_AUTHOR = "Marissa Meyer"
BOOK = "Cinder"


def test_a_work_with_one_author_credit_is_one_full_pass_and_no_choosing(monkeypatch, merged):
    enriched = {"isbn_13": "9780000000001", "narrator_names": [], "source_priority": ["HardcoverScout"]}
    _state, scout_mgr = _wire(
        monkeypatch, work=_work_double(BOOK, (REAL_AUTHOR,)), edition=MagicMock(), enriched=enriched
    )
    monkeypatch.setattr(two_phase, "_clock", lambda: pytest.fail("a one-credit fill keeps no time"))
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "ebook") == "done"

    # Exactly the call the pass made before it knew about several credits, plus the keyword
    # that keeps another edition's page count out, the source the fill cannot do without, and
    # no Hardcover lookup by another source's ISBN (GH #230: the sweep's paced arithmetic).
    assert scout_mgr.method_calls == [
        call.enrich(
            title=BOOK,
            author=REAL_AUTHOR,
            format="ebook",
            edition_only=True,
            must_answer=("HardcoverScout",),
            bounce=False,
        )
    ]
    assert [kwargs["isbn_13"] for kwargs in merged] == ["9780000000001"]


def test_only_author_credits_count_and_each_name_once(monkeypatch, merged):
    work = _work_double(BOOK, (REAL_AUTHOR,))
    work.contributors += [_credit("Ivy Illustrator", role="Illustrator"), _credit(REAL_AUTHOR)]
    _state, scout_mgr = _wire(monkeypatch, work=work, edition=MagicMock(), enriched={})

    assert two_phase.complete_edition(uuid4(), "ebook") == "empty"

    # One name: the one-credit path, under that name.
    assert scout_mgr.method_calls == [
        call.enrich(
            title=BOOK,
            author=REAL_AUTHOR,
            format="ebook",
            edition_only=True,
            must_answer=("HardcoverScout",),
            bounce=False,
        )
    ]
    assert merged == []


class _Source(metadata_scout.BaseScout):
    """A scout that answers by the author asked under and records every call."""

    def __init__(self, name: str, answers: dict, *, catalog: bool = True, on_call=None):
        super().__init__(api_key=None)
        self.source_name = name
        self.catalog_record = catalog
        self._answers = answers
        self._on_call = on_call
        self.asked: list[str] = []
        self.kwargs: list[dict] = []

    def search(self, title: str, author: str, **kwargs) -> dict:
        assert title == BOOK
        self.asked.append(author)
        self.kwargs.append(kwargs)
        if self._on_call:
            self._on_call()
        answer = self._answers.get(author, {})
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)


def _by(author: str, **details) -> dict:
    """A catalog record of the book that lists `author`."""
    return {"title": BOOK, "contributors": [{"name": author, "role": "Author"}], **details}


MODEL_ANSWER = {"narrator_names": ["Rebecca Soler"], "audio_minutes": 606}


class _Sources:
    """The completion manager's four scouts, as stubs, behind a real ScoutManager."""

    def __init__(self, monkeypatch, *, hardcover=None, google=None, open_library=None, model=None, on_hardcover=None):
        self.hardcover = _Source("HardcoverScout", hardcover or {}, on_call=on_hardcover)
        self.google = _Source("GoogleBooksScout", google or {})
        self.open_library = _Source("OpenLibraryScout", open_library or {})
        self.model = _Source("DirectKnowledgeScout", model or {}, catalog=False)
        manager = metadata_scout.ScoutManager()
        for priority, scout in enumerate((self.hardcover, self.google, self.open_library, self.model), start=1):
            manager.register_scout(scout, priority=priority)
        monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: manager)

    @property
    def catalog(self) -> tuple[_Source, _Source, _Source]:
        return self.hardcover, self.google, self.open_library

    def asked(self) -> dict[str, list[str]]:
        return {scout.source_name: scout.asked for scout in (*self.catalog, self.model)}


def _multi(monkeypatch, authors, **sources) -> _Sources:
    work = _work_double(BOOK, authors)
    state = {"open": 0}
    fake_manager = MagicMock()
    fake_manager.get_session = lambda: _FakeSession(state, work, MagicMock())
    monkeypatch.setattr(two_phase, "db_manager", fake_manager)
    wired = _Sources(monkeypatch, **sources)
    wired.state = state
    return wired


def _merge_of(work_id, fmt, **values) -> dict:
    return {
        "work_id": work_id,
        "fmt": fmt,
        "isbn_13": None,
        "page_count": None,
        "audio_minutes": None,
        "publication_date": None,
        "narrator_names": [],
        "narrator_source": None,
        "fill_missing_publication_date": True,
        "work_title": BOOK,
        **values,
    }


THREE_SOURCES = {
    "hardcover": {REAL_AUTHOR: _by(REAL_AUTHOR, isbn_13="9781427215000", publication_date="2012-01-01")},
    "google": {REAL_AUTHOR: _by(REAL_AUTHOR, page_count=400)},
    "open_library": {REAL_AUTHOR: _by(REAL_AUTHOR, isbn_13="9781427215000")},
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
    # The model answers under any name: it repeats what it is asked.
    sources = _multi(
        monkeypatch, stored_order, **THREE_SOURCES, model={PUBLISHER: MODEL_ANSWER, REAL_AUTHOR: MODEL_ANSWER}
    )
    caplog.set_level("WARNING", logger=two_phase.__name__)
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "audiobook") == "done"

    # The catalog sources are asked under each credit in name order, whatever order the
    # database returned them in, and not again for the credit chosen. The model is asked ONCE.
    assert sources.asked() == {
        "HardcoverScout": [PUBLISHER, REAL_AUTHOR],
        "GoogleBooksScout": [PUBLISHER, REAL_AUTHOR],
        "OpenLibraryScout": [PUBLISHER, REAL_AUTHOR],
        "DirectKnowledgeScout": [REAL_AUTHOR],
    }
    # Every call is for the one edition being filled.
    for scout in (*sources.catalog, sources.model):
        assert scout.kwargs == [{"format": "audiobook", "edition_only": True}] * len(scout.asked)
    # What is stored is the real author's answer, whole.
    assert merged == [
        _merge_of(
            work_id,
            "audiobook",
            isbn_13="9781427215000",
            page_count=400,
            audio_minutes=606,
            publication_date="2012-01-01",
            narrator_names=["Rebecca Soler"],
            narrator_source="model",
            metadata_sources=["HardcoverScout", "GoogleBooksScout", "OpenLibraryScout", "DirectKnowledgeScout"],
        )
    ]
    assert side_calls["requested"] == [work_id]
    # The credit no catalog source stands behind is named, so an operator can find it.
    warning = " ".join(record.getMessage() for record in caplog.records)
    assert PUBLISHER in warning and REAL_AUTHOR in warning and str(work_id) in warning


def test_no_session_is_open_while_any_source_is_asked_about_any_credit(monkeypatch, merged):
    seen = []
    sources = _multi(monkeypatch, (PUBLISHER, REAL_AUTHOR), **THREE_SOURCES, model={REAL_AUTHOR: MODEL_ANSWER})
    for scout in (*sources.catalog, sources.model):
        scout._on_call = lambda: seen.append(sources.state["open"])

    assert two_phase.complete_edition(uuid4(), "audiobook") == "done"

    assert seen == [0] * 7  # THE #94 assertion: three catalog sources twice, the model once


def test_two_catalog_sources_under_the_first_credit_end_the_asking(monkeypatch, merged):
    # A co-written book: the second author is never asked about.
    first, second = "Neil Gaiman", "Terry Pratchett"
    sources = _multi(
        monkeypatch,
        (second, first),
        hardcover={first: _by(first, isbn_13="9780060853983"), second: _by(second, isbn_13="9780000000028")},
        open_library={first: _by(first, page_count=412)},
        model={first: MODEL_ANSWER, second: MODEL_ANSWER},
    )
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "audiobook") == "done"

    assert sources.asked() == {
        "HardcoverScout": [first],
        "GoogleBooksScout": [first],
        "OpenLibraryScout": [first],
        "DirectKnowledgeScout": [first],
    }
    assert [(kw["isbn_13"], kw["page_count"], kw["audio_minutes"]) for kw in merged] == [("9780060853983", 412, 606)]


@pytest.mark.parametrize(
    "authors",
    [
        pytest.param((PUBLISHER, REAL_AUTHOR), id="wrong_credit_first_by_name"),
        pytest.param(("Zebra Learning Corporation", REAL_AUTHOR), id="wrong_credit_second_by_name"),
    ],
)
def test_on_a_tie_the_credit_the_higher_priority_source_stands_behind_is_chosen(monkeypatch, merged, authors):
    """Review of PR #318, case D6b: Google Books files the book under the publisher (recorded
    live), and only Hardcover knows it under its author. One source each: Hardcover decides."""
    wrong = authors[0]
    sources = _multi(
        monkeypatch,
        authors,
        hardcover={REAL_AUTHOR: _by(REAL_AUTHOR, isbn_13="9781427215000")},
        google={wrong: _by(wrong, page_count=390)},
        model={wrong: MODEL_ANSWER, REAL_AUTHOR: MODEL_ANSWER},
    )
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "audiobook") == "done"

    assert sources.model.asked == [REAL_AUTHOR]
    assert sorted(sources.hardcover.asked) == sorted(authors)
    assert merged == [
        _merge_of(
            work_id,
            "audiobook",
            isbn_13="9781427215000",
            audio_minutes=606,
            narrator_names=["Rebecca Soler"],
            narrator_source="model",
            metadata_sources=["HardcoverScout", "DirectKnowledgeScout"],
        )
    ]


def test_more_catalog_sources_beat_a_higher_priority_one(monkeypatch, merged):
    # Three credits, none confirmed by two before the last: the count decides before priority.
    first, second, third = "Abe First", "Bea Second", "Cy Third"
    sources = _multi(
        monkeypatch,
        (first, second, third),
        hardcover={first: _by(first, isbn_13="9780000000011")},
        google={third: _by(third, page_count=300)},
        open_library={third: _by(third, isbn_13="9780000000035")},
    )

    assert two_phase.complete_edition(uuid4(), "ebook") == "done"

    assert sources.hardcover.asked == [first, second, third]
    assert [(kw["isbn_13"], kw["page_count"]) for kw in merged] == [("9780000000035", 300)]


def test_between_equal_answers_the_first_credit_by_name_is_chosen(monkeypatch, merged):
    # A book only Hardcover knows, by two authors: both credits get the same single source.
    sources = _multi(
        monkeypatch,
        ("Zed Second", "Abe First"),
        hardcover={
            "Abe First": _by("Abe First", isbn_13="9780000000011"),
            "Zed Second": _by("Zed Second", isbn_13="9780000000028"),
        },
    )

    assert two_phase.complete_edition(uuid4(), "ebook") == "done"

    assert sources.hardcover.asked == ["Abe First", "Zed Second"]
    assert [kw["isbn_13"] for kw in merged] == ["9780000000011"]


def test_a_record_with_no_contributors_does_not_choose_a_credit(monkeypatch, merged):
    """Review of PR #318: the record guard accepts a record that lists nobody under any
    author. Asked under the publisher, such a record must not outweigh Hardcover's under the
    author."""
    nameless = {"title": BOOK, "contributors": [], "page_count": 390}
    sources = _multi(
        monkeypatch,
        (PUBLISHER, REAL_AUTHOR),
        hardcover={REAL_AUTHOR: _by(REAL_AUTHOR, isbn_13="9781427215000")},
        google={PUBLISHER: nameless},
        open_library={PUBLISHER: nameless},
    )

    assert two_phase.complete_edition(uuid4(), "ebook") == "done"

    assert sources.hardcover.asked == [PUBLISHER, REAL_AUTHOR]  # two nameless records ended nothing
    assert [(kw["isbn_13"], kw["page_count"]) for kw in merged] == [("9781427215000", None)]


def test_with_no_catalog_source_behind_any_credit_the_first_credit_gets_the_full_pass(monkeypatch, merged):
    # As before #304 for a book no catalog knows: the audiobook model's narrator and length.
    sources = _multi(monkeypatch, (REAL_AUTHOR, PUBLISHER), model={PUBLISHER: MODEL_ANSWER, REAL_AUTHOR: {}})
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "audiobook") == "done"

    assert sources.hardcover.asked == [PUBLISHER, REAL_AUTHOR]
    assert sources.model.asked == [PUBLISHER]
    assert merged == [
        _merge_of(
            work_id,
            "audiobook",
            audio_minutes=606,
            narrator_names=["Rebecca Soler"],
            narrator_source="model",
            metadata_sources=["DirectKnowledgeScout"],
        )
    ]


def test_credits_beyond_the_third_are_not_asked_and_with_no_backing_nothing_is_stored(
    monkeypatch, merged, side_calls, caplog
):
    """Review of PR #318: the real author sorts fourth. The first three are backed by no
    catalog source. Asking the model under the first name would store its narrator and length
    with no ISBN and no date: the original Cinder outcome. Nothing is stored, and it is logged."""
    monkeypatch.setenv("STYLE_SCOUT_MODE", "tags")
    authors = ("Cc Corp", "Bb Books", REAL_AUTHOR, "Aa Press")
    sources = _multi(
        monkeypatch,
        authors,
        hardcover={REAL_AUTHOR: _by(REAL_AUTHOR, isbn_13="9781427215000")},
        model=dict.fromkeys(authors, MODEL_ANSWER),
    )
    caplog.set_level("WARNING", logger=two_phase.__name__)
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "audiobook") == "empty"

    # An anthology with twenty Author credits is three rounds of requests, never twenty.
    assert sources.asked() == {
        "HardcoverScout": ["Aa Press", "Bb Books", "Cc Corp"],
        "GoogleBooksScout": ["Aa Press", "Bb Books", "Cc Corp"],
        "OpenLibraryScout": ["Aa Press", "Bb Books", "Cc Corp"],
        "DirectKnowledgeScout": [],
    }
    assert merged == []
    assert side_calls["requested"] == []
    warning = " ".join(record.getMessage() for record in caplog.records)
    assert str(work_id) in warning and REAL_AUTHOR in warning and "nothing" in warning


def test_with_a_credit_beyond_the_third_the_fill_goes_on_under_a_backed_one(monkeypatch, merged, caplog):
    authors = ("A", "B", "C", "D")
    sources = _multi(monkeypatch, authors, hardcover={"B": _by("B", isbn_13="9780000000011")})
    caplog.set_level("WARNING", logger=two_phase.__name__)
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "ebook") == "done"

    assert sources.hardcover.asked == ["A", "B", "C"]
    assert [kw["isbn_13"] for kw in merged] == ["9780000000011"]
    warning = " ".join(record.getMessage() for record in caplog.records)
    assert str(work_id) in warning and "'D'" in warning and "not asked" in warning


def test_a_confirmed_credit_leaves_no_line_about_the_credits_it_made_unnecessary(monkeypatch, merged, caplog):
    first = "Abe First"
    sources = _multi(
        monkeypatch,
        (first, "B", "C", "D", "E"),
        hardcover={first: _by(first, isbn_13="9780000000011")},
        google={first: _by(first, page_count=300)},
    )
    caplog.set_level("WARNING", logger=two_phase.__name__)

    assert two_phase.complete_edition(uuid4(), "ebook") == "done"

    assert sources.hardcover.asked == [first]
    assert [kw["isbn_13"] for kw in merged] == ["9780000000011"]
    assert [record.getMessage() for record in caplog.records] == []


def test_a_tie_that_name_order_decides_is_logged(monkeypatch, merged, caplog):
    """Review of PR #318: one source behind each of two credits. The earlier name is taken;
    it may be the wrong one, so the choice leaves a line an operator can find."""
    sources = _multi(
        monkeypatch,
        (REAL_AUTHOR, PUBLISHER),
        google={PUBLISHER: _by(PUBLISHER, page_count=390), REAL_AUTHOR: _by(REAL_AUTHOR, page_count=400)},
    )
    caplog.set_level("WARNING", logger=two_phase.__name__)
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "ebook") == "done"

    assert sources.google.asked == [PUBLISHER, REAL_AUTHOR]
    assert [kw["page_count"] for kw in merged] == [390]  # the earlier name, as before
    ties = [record.getMessage() for record in caplog.records if "tie" in record.getMessage()]
    assert len(ties) == 1
    assert str(work_id) in ties[0] and PUBLISHER in ties[0] and REAL_AUTHOR in ties[0] and "GoogleBooksScout" in ties[0]


def test_a_choice_that_is_no_tie_logs_no_tie(monkeypatch, merged, caplog):
    _multi(monkeypatch, (PUBLISHER, REAL_AUTHOR), **THREE_SOURCES)
    caplog.set_level("WARNING", logger=two_phase.__name__)

    assert two_phase.complete_edition(uuid4(), "ebook") == "done"

    assert [record.getMessage() for record in caplog.records if "tie" in record.getMessage()] == []


# --- the time the choosing may cost (PR #318 reviews) -------------------------------------------
#
# One round of the catalog sources can take about 170 s by arithmetic (retries x timeouts), and
# the request has 300 s (Cloud Run). So a further credit is asked about only while the rounds
# so far have been quick.


def _timed(monkeypatch, authors, *, seconds, **sources) -> _Sources:
    """As `_multi`; each round of the catalog sources takes the next of `seconds` on the pass's clock."""
    clock = {"now": 1000.0}
    remaining = list(seconds)
    monkeypatch.setattr(two_phase, "_clock", lambda: clock["now"])

    def a_round() -> None:
        clock["now"] += remaining.pop(0)

    return _multi(monkeypatch, authors, on_hardcover=a_round, **sources)


OVER = two_phase.EXTRA_CREDIT_BUDGET_SECONDS + 5


def test_a_further_credit_is_asked_about_only_within_a_minute():
    # 60 s, then one more round of about 170 s and the ISBN lookups, against the request's 300 s.
    assert two_phase.EXTRA_CREDIT_BUDGET_SECONDS == 60


CO_AUTHORS = ("Ann Author", "Bo Author")
HARDCOVER_ONLY = {name: _by(name, isbn_13="9780000000011", audio_minutes=600) for name in CO_AUTHORS}


def test_out_of_time_the_fill_goes_on_under_the_best_credit_a_catalog_source_stands_behind(monkeypatch, merged, caplog):
    """Review of PR #318, case D3a: two real co-authors, a book only Hardcover knows, a slow
    first round. Hardcover's accepted ISBN and length are stored, not thrown away."""
    sources = _timed(
        monkeypatch, CO_AUTHORS, seconds=[OVER], hardcover=HARDCOVER_ONLY, model={"Ann Author": MODEL_ANSWER}
    )
    caplog.set_level("WARNING", logger=two_phase.__name__)
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "audiobook") == "done"

    assert sources.asked() == {
        "HardcoverScout": ["Ann Author"],
        "GoogleBooksScout": ["Ann Author"],
        "OpenLibraryScout": ["Ann Author"],
        "DirectKnowledgeScout": ["Ann Author"],
    }
    assert merged == [
        _merge_of(
            work_id,
            "audiobook",
            isbn_13="9780000000011",
            audio_minutes=600,
            narrator_names=["Rebecca Soler"],
            narrator_source="model",
            metadata_sources=["HardcoverScout", "DirectKnowledgeScout"],
        )
    ]
    warning = " ".join(record.getMessage() for record in caplog.records)
    assert str(work_id) in warning and "Bo Author" in warning and "not asked" in warning


def test_out_of_time_with_no_catalog_source_behind_any_credit_asked_nothing_is_stored(
    monkeypatch, merged, side_calls, caplog
):
    """The credit not asked about could be the real author, and whatever is stored takes the
    edition out of the sweep's `empty` class for good. The model is not asked either."""
    monkeypatch.setenv("STYLE_SCOUT_MODE", "tags")
    sources = _timed(
        monkeypatch,
        (PUBLISHER, REAL_AUTHOR),
        seconds=[OVER],
        **THREE_SOURCES,
        model={PUBLISHER: MODEL_ANSWER, REAL_AUTHOR: MODEL_ANSWER},
    )
    caplog.set_level("WARNING", logger=two_phase.__name__)
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "audiobook") == "empty"

    assert sources.asked() == {
        "HardcoverScout": [PUBLISHER],
        "GoogleBooksScout": [PUBLISHER],
        "OpenLibraryScout": [PUBLISHER],
        "DirectKnowledgeScout": [],
    }
    assert merged == []
    assert side_calls["requested"] == []
    warning = " ".join(record.getMessage() for record in caplog.records)
    assert str(work_id) in warning and REAL_AUTHOR in warning and "nothing" in warning


def test_rounds_that_end_on_the_limit_still_ask_the_next_credit(monkeypatch, merged):
    half = two_phase.EXTRA_CREDIT_BUDGET_SECONDS / 2
    sources = _timed(
        monkeypatch, ("A", "B", "C"), seconds=[half, half, half], hardcover={"C": _by("C", page_count=300)}
    )

    assert two_phase.complete_edition(uuid4(), "ebook") == "done"

    assert sources.hardcover.asked == ["A", "B", "C"]
    assert [kw["page_count"] for kw in merged] == [300]


def test_a_slow_round_that_two_catalog_sources_stand_behind_is_stored(monkeypatch, merged):
    first = "Neil Gaiman"
    sources = _timed(
        monkeypatch,
        (first, "Terry Pratchett"),
        seconds=[500],
        hardcover={first: _by(first, isbn_13="9780060853983")},
        open_library={first: _by(first, page_count=412)},
    )

    assert two_phase.complete_edition(uuid4(), "ebook") == "done"

    assert sources.hardcover.asked == [first]
    assert [(kw["isbn_13"], kw["page_count"]) for kw in merged] == [("9780060853983", 412)]


# --- GH #304, the 2026-12-25 sweep: a Hardcover that did not answer is not a Hardcover with nothing --
#
# Hardcover answered 429 to nine requests of the sweep. The manager reported each as a failed
# scout and left it out, the fills stored what Google Books, Open Library and the model gave,
# and answered "done". An edition with any detail is never planned by the sweep again.

RATE_LIMITED = SourceUnavailableError("Hardcover did not answer (request failed, timed out or was refused)")


def test_hardcover_is_the_one_source_a_fill_cannot_do_without():
    assert two_phase.EDITION_FILL_MUST_ANSWER == ("HardcoverScout",)
    assert two_phase.SOURCE_UNAVAILABLE == "source_unavailable"


@pytest.mark.parametrize("fmt", ["audiobook", "ebook"])
def test_a_fill_whose_hardcover_did_not_answer_stores_nothing_and_asks_no_other_source(
    monkeypatch, merged, side_calls, caplog, fmt
):
    monkeypatch.setenv("STYLE_SCOUT_MODE", "tags")
    sources = _multi(
        monkeypatch,
        (REAL_AUTHOR,),
        hardcover={REAL_AUTHOR: RATE_LIMITED},
        google=THREE_SOURCES["google"],
        open_library=THREE_SOURCES["open_library"],
        model={REAL_AUTHOR: MODEL_ANSWER},
    )
    seen = []
    sources.hardcover._on_call = lambda: seen.append(sources.state["open"])
    caplog.set_level("WARNING", logger=two_phase.__name__)
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, fmt) == "source_unavailable"

    # Hardcover is asked first, with no session open, and nothing after it: not the other
    # catalog sources, and not the model, whose call is paid for on every delivery.
    assert sources.asked() == {
        "HardcoverScout": [REAL_AUTHOR],
        "GoogleBooksScout": [],
        "OpenLibraryScout": [],
        "DirectKnowledgeScout": [],
    }
    assert seen == [0]
    assert merged == []
    assert side_calls["requested"] == []  # no style scout for a fill that did not happen
    assert sources.state["open"] == 0
    warning = " ".join(record.getMessage() for record in caplog.records)
    assert str(work_id) in warning and "HardcoverScout" in warning and fmt in warning


def test_an_outage_while_a_credit_is_being_chosen_stores_nothing_and_never_reaches_the_model(
    monkeypatch, merged, side_calls
):
    """Hardcover answered under the first credit and not under the second: what the first
    round found is not stored either, and the next delivery asks again."""
    monkeypatch.setenv("STYLE_SCOUT_MODE", "tags")
    sources = _multi(
        monkeypatch,
        (PUBLISHER, REAL_AUTHOR),
        hardcover={PUBLISHER: _by(REAL_AUTHOR, isbn_13="9781427215000"), REAL_AUTHOR: RATE_LIMITED},
        google={PUBLISHER: _by(PUBLISHER, page_count=390), REAL_AUTHOR: _by(REAL_AUTHOR, page_count=400)},
        model={PUBLISHER: MODEL_ANSWER, REAL_AUTHOR: MODEL_ANSWER},
    )

    assert two_phase.complete_edition(uuid4(), "audiobook") == "source_unavailable"

    assert sources.asked() == {
        "HardcoverScout": [PUBLISHER, REAL_AUTHOR],
        "GoogleBooksScout": [PUBLISHER],
        "OpenLibraryScout": [PUBLISHER],
        "DirectKnowledgeScout": [],
    }
    assert merged == []
    assert side_calls["requested"] == []


def test_another_sources_outage_still_leaves_the_fill_to_the_sources_that_answered(monkeypatch, merged):
    """Only Hardcover is required: it is the first choice for every field, and the others
    are down or rate-limited often enough (Open Library pauses itself) that a fill waiting
    on all three would rarely finish."""
    down = SourceUnavailableError("did not answer")
    sources = _multi(
        monkeypatch,
        (REAL_AUTHOR,),
        hardcover=THREE_SOURCES["hardcover"],
        google={REAL_AUTHOR: down},
        open_library={REAL_AUTHOR: down},
    )
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "ebook") == "done"

    assert sources.asked()["DirectKnowledgeScout"] == [REAL_AUTHOR]  # the stub is asked for any format
    assert merged == [
        _merge_of(
            work_id,
            "ebook",
            isbn_13="9781427215000",
            publication_date="2012-01-01",
            metadata_sources=["HardcoverScout"],
        )
    ]


@pytest.mark.parametrize(
    "hardcover",
    [
        pytest.param({}, id="no_record"),
        pytest.param({REAL_AUTHOR: KeyError("document")}, id="the_scout_broke_on_an_answer"),
    ],
)
def test_a_hardcover_that_answered_with_nothing_is_filled_from_the_other_sources(monkeypatch, merged, hardcover):
    """A book Hardcover does not hold is filled from the sources that do, as it always was;
    so is a fill whose Hardcover scout broke on the answer it got (asking again breaks again)."""
    _multi(monkeypatch, (REAL_AUTHOR,), hardcover=hardcover, google=THREE_SOURCES["google"])
    work_id = uuid4()

    assert two_phase.complete_edition(work_id, "ebook") == "done"

    assert merged == [_merge_of(work_id, "ebook", page_count=400, metadata_sources=["GoogleBooksScout"])]
