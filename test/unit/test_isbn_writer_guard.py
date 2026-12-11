"""GH #145: an ISBN is kept only when the record it came from is the book that was asked for.

Every writer of `editions.isbn_13` (the fast pass and the Flow-1 ETL through
persist_enriched_work, the format-completion pass through merge_edition_and_narrators) takes
its ISBN from ScoutManager.enrich, so the guard lives there. These tests cover the rule, the
two result selections that used to hand back the wrong book, and each writer driven through a
real ScoutManager."""

import logging
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

import agentic_librarian.scouts.metadata_scout as md_scout
from agentic_librarian.enrichment import two_phase

ISBN = "9780000000145"
OTHER_ISBN = "9780000000999"


class _FakeScout(md_scout.BaseScout):
    def __init__(self, data: dict):
        super().__init__()
        self.data = data

    def search(self, title, author, **kwargs):
        return dict(self.data)


def _manager(*results: dict) -> md_scout.ScoutManager:
    manager = md_scout.ScoutManager()
    for priority, data in enumerate(results, start=1):
        manager.register_scout(_FakeScout(data), priority=priority)
    return manager


def _record(title, authors=("Ann Author",), **extra) -> dict:
    return {
        "title": title,
        "contributors": [{"name": name, "role": "Author"} for name in authors],
        "isbn_13": ISBN,
        **extra,
    }


# --- the rule -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("record", "title", "author", "agrees"),
    [
        pytest.param(_record("Ender's Shadow"), "Ender's Shadow", "Ann Author", True, id="same_title"),
        pytest.param(_record("ENDER’S SHADOW"), "Ender's Shadow", "Ann Author", True, id="case_and_apostrophe"),
        pytest.param(_record("Cress"), "Cress (The Lunar Chronicles, #3)", "Ann Author", True, id="series_bracket"),
        pytest.param(
            _record("Babel", subtitle="An Arcane History"),
            "Babel: An Arcane History",
            "Ann Author",
            True,
            id="record_subtitle_completes_the_title",
        ),
        pytest.param(_record("Ender's Game"), "Ender's Shadow", "Ann Author", False, id="another_book_same_author"),
        pytest.param(_record("Beware of Chicken"), "Beware of Chicken 2", "Ann Author", False, id="sequel_gets_book_1"),
        pytest.param(_record("Of Dawn and Darkness"), "Of Darkness and Dawn", "Ann Author", False, id="mirrored"),
        pytest.param(_record("Dune"), "Dune: House Atreides", "Ann Author", False, id="series_name_before_colon"),
        pytest.param(_record("Dune: House Atreides"), "Dune", "Ann Author", False, id="volume_for_series_opener"),
        pytest.param(_record(None), "Ender's Shadow", "Ann Author", False, id="record_has_no_title"),
        pytest.param(_record(""), "Ender's Shadow", "Ann Author", False, id="record_title_blank"),
        pytest.param(
            _record("Relentless", authors=("Somebody Else",)),
            "Relentless",
            "Ann Author",
            False,
            id="same_title_other_author",
        ),
        pytest.param(
            _record("Relentless", authors=("Ann B. Author",)), "Relentless", "Ann Author", True, id="middle_initial"
        ),
        pytest.param(
            _record("Relentless", authors=("A. N. Author",)), "Relentless", "A.N. Author", True, id="initials_spacing"
        ),
        pytest.param(
            _record("Relentless", authors=("Ánn Author",)), "Relentless", "Ann Author", True, id="accented_name"
        ),
        pytest.param(
            _record("Relentless", authors=("Somebody Else", "Ann Author")),
            "Relentless",
            "Ann Author",
            True,
            id="co_author",
        ),
        pytest.param(_record("Relentless", authors=()), "Relentless", "Ann Author", True, id="record_lists_no_author"),
        pytest.param(_record("Relentless", authors=("",)), "Relentless", "Ann Author", True, id="record_author_blank"),
    ],
)
def test_isbn_source_agreement(record, title, author, agrees):
    assert md_scout.isbn_source_agrees(record, title=title, author=author) is agrees


# --- ScoutManager.enrich: the single place an ISBN enters a row -----------------------------


def test_enrich_drops_the_isbn_of_a_record_for_another_book_and_keeps_the_rest(caplog):
    wrong = _record("Ender's Game", page_count=324, description="Book one.", genres=["Sci-Fi"])

    with caplog.at_level(logging.WARNING, logger=md_scout.logger.name):
        result = _manager(wrong).enrich("Ender's Shadow", "Ann Author")

    assert "isbn_13" not in result
    assert result["page_count"] == 324
    assert result["description"] == "Book one."
    assert result["genres"] == ["Sci-Fi"]
    assert result["source_priority"] == ["_FakeScout"]
    refusals = [r.getMessage() for r in caplog.records if ISBN in r.getMessage()]
    assert len(refusals) == 1
    assert "Ender's Game" in refusals[0] and "Ender's Shadow" in refusals[0]


def test_enrich_keeps_the_isbn_of_the_matching_record_without_logging(caplog):
    with caplog.at_level(logging.WARNING, logger=md_scout.logger.name):
        result = _manager(_record("Ender's Shadow")).enrich("Ender's Shadow", "Ann Author")

    assert result["isbn_13"] == ISBN
    assert caplog.records == []


def test_enrich_takes_the_next_scouts_isbn_when_the_first_record_is_another_book():
    wrong = _record("Ender's Game")
    right = {**_record("Ender's Shadow"), "isbn_13": OTHER_ISBN}

    result = _manager(wrong, right).enrich("Ender's Shadow", "Ann Author")

    assert result["isbn_13"] == OTHER_ISBN


def test_enrich_first_matching_isbn_still_wins_over_a_later_one():
    first = _record("Ender's Shadow")
    later = {**_record("Ender's Shadow"), "isbn_13": OTHER_ISBN}

    assert _manager(first, later).enrich("Ender's Shadow", "Ann Author")["isbn_13"] == ISBN


# --- result selection: the two places the wrong book came from ------------------------------


def _hit(book_id, title, reads, authors=("Ann Author",)) -> dict:
    return {"document": {"id": str(book_id), "title": title, "author_names": list(authors), "users_read_count": reads}}


@pytest.mark.parametrize(
    ("hits", "title", "expected"),
    [
        pytest.param(
            [_hit(1, "Ender's Game", 90000), _hit(2, "Ender's Shadow", 20000)],
            "Ender's Shadow",
            2,
            id="sequel_beats_the_more_read_book_1",
        ),
        pytest.param(
            [_hit(1, "Beware of Chicken", 5000), _hit(2, "Beware of Chicken 2", 900)],
            "Beware of Chicken 2",
            2,
            id="numbered_sequel",
        ),
        pytest.param(
            [_hit(1, "The Shadow of the Gods", 30000, authors=("Somebody Else",)), _hit(2, "Shadow", 10)],
            "Shadow",
            2,
            id="title_match_beats_reads_when_no_author_matches",
        ),
        pytest.param(
            [_hit(1, "Ender's Game", 90000), _hit(2, "Speaker for the Dead", 40000)],
            "Ender's Shadow",
            1,
            id="no_title_match_falls_back_to_most_read",
        ),
        pytest.param(
            [_hit(1, "Ender's Shadow", 10), _hit(2, "Ender's Shadow", 20000)],
            "Ender's Shadow",
            2,
            id="reads_break_a_title_tie",
        ),
    ],
)
def test_hardcover_select_hit_prefers_the_asked_for_title(hits, title, expected):
    assert md_scout.HardcoverScout._select_hit(hits, "Ann Author", title) == expected


def _volume(volume_id, title, isbn, authors=("Ann Author",), subtitle=None) -> dict:
    info = {
        "title": title,
        "authors": list(authors),
        "industryIdentifiers": [{"type": "ISBN_13", "identifier": isbn}],
    }
    if subtitle:
        info["subtitle"] = subtitle
    return {"id": volume_id, "volumeInfo": info}


@pytest.mark.parametrize(
    ("items", "title", "expected_id"),
    [
        pytest.param(
            [_volume("g1", "Crazy House", ISBN), _volume("g2", "The Fall of Crazy House", OTHER_ISBN)],
            "The Fall of Crazy House",
            "g2",
            id="second_hit_is_the_book",
        ),
        pytest.param(
            [_volume("g1", "Babel", ISBN, authors=("Somebody Else",)), _volume("g2", "Babel", OTHER_ISBN)],
            "Babel",
            "g2",
            id="same_title_prefers_the_author",
        ),
        pytest.param(
            [_volume("g1", "Crazy House", ISBN), _volume("g2", "Crazy House 3", OTHER_ISBN)],
            "The Fall of Crazy House",
            "g1",
            id="no_match_keeps_the_first_hit",
        ),
    ],
)
def test_google_books_picks_the_asked_for_volume(monkeypatch, items, title, expected_id):
    scout = md_scout.GoogleBooksScout(api_key="key")
    seen = {}

    def fake_request(method, url, **kwargs):
        seen.update(kwargs["params"])
        return {"items": items}

    monkeypatch.setattr(scout, "_make_request", fake_request)

    assert scout.search(title, "Ann Author")["google_id"] == expected_id
    assert seen["maxResults"] > 1


@pytest.mark.parametrize("response", [{}, {"totalItems": 0}, {"items": []}], ids=["empty", "no_items", "zero_items"])
def test_google_books_with_no_volume_finds_nothing(monkeypatch, response):
    scout = md_scout.GoogleBooksScout(api_key="key")
    monkeypatch.setattr(scout, "_make_request", lambda *a, **k: response)

    assert scout.search("Babel", "Ann Author") == {}


def test_google_books_reports_the_subtitle_for_the_guard(monkeypatch):
    scout = md_scout.GoogleBooksScout(api_key="key")
    items = [_volume("g1", "Babel", ISBN, subtitle="An Arcane History")]
    monkeypatch.setattr(scout, "_make_request", lambda *a, **k: {"items": items})

    result = scout.search("Babel: An Arcane History", "Ann Author")

    assert (result["title"], result["subtitle"], result["isbn_13"]) == ("Babel", "An Arcane History", ISBN)


# --- each writer, through a real ScoutManager ------------------------------------------------

_WRONG = _record("Ender's Game", page_count=324)
_RIGHT = _record("Ender's Shadow", page_count=379)


@pytest.mark.parametrize(
    ("record", "expected_isbn", "expected_pages"),
    [pytest.param(_WRONG, None, 324, id="another_book"), pytest.param(_RIGHT, ISBN, 379, id="the_book")],
)
def test_persist_row_carries_only_a_guarded_isbn(record, expected_isbn, expected_pages):
    """The row enrich_fast and enrich_deep hand to persist_enriched_work."""
    row = two_phase._run_scouts(_manager(record), title="Ender's Shadow", author="Ann Author", fmt="ebook")

    assert row.get("isbn_13") == expected_isbn
    assert row["page_count"] == expected_pages
    assert row["Title"] == "Ender's Shadow"


class _Session:
    def __init__(self, work):
        self._work = work

    def __enter__(self):
        session = MagicMock()
        session.get.return_value = self._work
        return session

    def __exit__(self, *exc):
        return False


@pytest.mark.parametrize(
    ("record", "expected_isbn", "expected_pages"),
    [pytest.param(_WRONG, None, 324, id="another_book"), pytest.param(_RIGHT, ISBN, 379, id="the_book")],
)
def test_complete_edition_merges_only_a_guarded_isbn(monkeypatch, record, expected_isbn, expected_pages):
    work = MagicMock(title="Ender's Shadow")
    contributor = MagicMock(role="Author")
    contributor.author.name = "Ann Author"
    work.contributors = [contributor]
    db = MagicMock()
    db.get_session = lambda: _Session(work)
    monkeypatch.setattr(two_phase, "db_manager", db)
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: _manager(record))
    merged = {}
    monkeypatch.setattr(two_phase, "merge_edition_and_narrators", lambda session, **kwargs: merged.update(kwargs))

    assert two_phase.complete_edition(uuid4(), "ebook") == "done"

    assert merged["isbn_13"] == expected_isbn
    assert merged["page_count"] == expected_pages
    assert merged["fmt"] == "ebook"
