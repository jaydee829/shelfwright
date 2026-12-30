"""GH #145: a catalog source's record reaches a work only when it is the book asked for.

Every writer of `editions.isbn_13` (the fast pass and the Flow-1 ETL through
persist_enriched_work, the format-completion pass through merge_edition_and_narrators) takes
its metadata from ScoutManager.enrich, so the guard lives there. These tests cover the merge
(a record for another book is discarded whole, each source on its own), the two result
selections that used to hand back the wrong book and what they tell the guard, and each
writer driven through a real ScoutManager. The rule itself is in test_record_guard.py."""

import logging
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

import agentic_librarian.scouts.metadata_scout as md_scout
from agentic_librarian.enrichment import two_phase
from agentic_librarian.scouts import record_guard

ISBN = "9780000000145"
OTHER_ISBN = "9780000000999"


class _FakeScout(md_scout.BaseScout):
    def __init__(self, data: dict):
        super().__init__()
        self.data = data

    def search(self, title, author, **kwargs):
        return dict(self.data)


class Hardcover(_FakeScout):
    """Stands in for a catalog source; the class name is the source name in the log."""

    catalog_record = True


class GoogleBooks(_FakeScout):
    catalog_record = True


class LLMTrope(_FakeScout):
    """Stands in for an LLM scout: its record is not a catalog record of one book."""


def _manager(*scouts: md_scout.BaseScout) -> md_scout.ScoutManager:
    manager = md_scout.ScoutManager()
    for priority, scout in enumerate(scouts, start=1):
        manager.register_scout(scout, priority=priority)
    return manager


# --- ScoutManager.enrich: the single place a scout record enters a row -----------------------

# Every field a catalog source can supply, so "nothing of it reached the merge" is checkable.
BOOK_1 = {
    "title": "Ender's Game",
    "contributors": [{"name": "Ann Author", "role": "Author"}, {"name": "Nora Narrator", "role": "Narrator"}],
    "isbn_13": ISBN,
    "page_count": 324,
    "description": "Book one.",
    "genres": {"book-one-genre"},
    "moods": {"book-one-mood"},
    "average_rating": 4.3,
    "thumbnail": "https://example.test/book-one.jpg",
    "audio_minutes": 710,
    "publication_date": "1985-01-15",
    "original_publication_date": "1985-01-15",
}
THE_BOOK = {
    "title": "Ender's Shadow",
    "contributors": [{"name": "Ann Author", "role": "Author"}],
    "isbn_13": OTHER_ISBN,
    "page_count": 379,
    "description": "The parallel novel.",
    "genres": {"shadow-genre"},
    "moods": {"shadow-mood"},
    "publication_date": "1999-09-01",
    "original_publication_date": "1999-09-01",
}
SAME_TITLE_OTHER_AUTHOR = {**BOOK_1, "title": "Ender's Shadow", "contributors": [{"name": "Somebody Else"}]}


def _merged_from_the_book(source: str) -> dict:
    """What enrich returns when THE_BOOK is the only record merged."""
    return {
        "title": "Ender's Shadow",
        "contributors": [{"name": "Ann Author", "role": "Author"}],
        "genres": ["shadow-genre"],
        "moods": ["shadow-mood"],
        "source_priority": [source],
        "narrator_names": [],
        "narrator_source": None,
        "enriched_tropes": [],
        "isbn_13": OTHER_ISBN,
        "page_count": 379,
        "description": "The parallel novel.",
        "publication_date": "1999-09-01",
        "original_publication_year": 1999,
    }


def _discards(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == md_scout.logger.name and r.levelno == logging.WARNING]


SUBTITLE_ONLY = {**BOOK_1, "title": "Ender's Shadow: The Graphic Retelling", "direct_candidate": True}


@pytest.mark.parametrize(
    ("record", "reason"),
    [
        pytest.param(BOOK_1, "title", id="another_title"),
        pytest.param(SAME_TITLE_OTHER_AUTHOR, "author", id="another_author"),
        pytest.param(SUBTITLE_ONLY, "subtitle match", id="subtitle_match_with_a_direct_candidate"),
    ],
)
def test_enrich_discards_a_catalog_record_for_another_book_whole(caplog, record, reason):
    """No source contributed, so enrich reports nothing found: not one field of the record."""
    with caplog.at_level(logging.WARNING, logger=md_scout.logger.name):
        result = _manager(Hardcover(record)).enrich("Ender's Shadow", "Ann Author")

    assert result == {}
    (message,) = _discards(caplog)
    assert message.startswith(f"Hardcover record discarded ({reason}:")
    assert repr(record["title"]) in message and repr("Ender's Shadow") in message
    assert record["contributors"][0]["name"] in message and "Ann Author" in message


@pytest.mark.parametrize(
    ("scouts", "kept_source", "discarded_source"),
    [
        pytest.param((Hardcover(BOOK_1), GoogleBooks(THE_BOOK)), "GoogleBooks", "Hardcover", id="first_source_wrong"),
        pytest.param((Hardcover(THE_BOOK), GoogleBooks(BOOK_1)), "Hardcover", "GoogleBooks", id="second_source_wrong"),
    ],
)
def test_each_source_is_judged_on_its_own(caplog, scouts, kept_source, discarded_source):
    with caplog.at_level(logging.WARNING, logger=md_scout.logger.name):
        result = _manager(*scouts).enrich("Ender's Shadow", "Ann Author")

    # The whole merged record: any field of BOOK_1 that leaked in would make this differ.
    assert result == _merged_from_the_book(kept_source)
    (message,) = _discards(caplog)
    assert message.startswith(f"{discarded_source} record discarded")


def test_a_discarded_record_with_malformed_contributors_does_not_break_the_merge(caplog):
    malformed = {**BOOK_1, "contributors": 7}

    with caplog.at_level(logging.WARNING, logger=md_scout.logger.name):
        result = _manager(Hardcover(malformed), GoogleBooks(THE_BOOK)).enrich("Ender's Shadow", "Ann Author")

    assert result == _merged_from_the_book("GoogleBooks")
    assert len(_discards(caplog)) == 1


def test_two_wrong_records_are_each_discarded_and_each_logged(caplog):
    scouts = (Hardcover(BOOK_1), GoogleBooks(SAME_TITLE_OTHER_AUTHOR))

    with caplog.at_level(logging.WARNING, logger=md_scout.logger.name):
        result = _manager(*scouts).enrich("Ender's Shadow", "Ann Author")

    assert result == {}
    assert [message.split(" ")[0] for message in _discards(caplog)] == ["Hardcover", "GoogleBooks"]


def test_a_matching_record_is_merged_without_a_warning(caplog):
    with caplog.at_level(logging.WARNING, logger=md_scout.logger.name):
        result = _manager(Hardcover(THE_BOOK)).enrich("Ender's Shadow", "Ann Author")

    assert result == _merged_from_the_book("Hardcover")
    assert _discards(caplog) == []


def test_first_matching_isbn_still_wins_over_a_later_one():
    later = {**THE_BOOK, "isbn_13": ISBN}

    result = _manager(Hardcover(THE_BOOK), GoogleBooks(later)).enrich("Ender's Shadow", "Ann Author")

    assert result["isbn_13"] == OTHER_ISBN
    assert result["source_priority"] == ["Hardcover", "GoogleBooks"]


def test_llm_scout_records_still_merge_when_the_catalog_record_is_discarded():
    """The deep pass's trope records carry no title; they are not catalog records."""
    tropes = {"tropes": [{"trope_name": "Child Prodigy"}]}

    result = _manager(Hardcover(BOOK_1), LLMTrope(tropes)).enrich("Ender's Shadow", "Ann Author")

    assert result["source_priority"] == ["LLMTrope"]
    assert result["enriched_tropes"] == [{"trope_name": "Child Prodigy"}]
    assert result["contributors"] == [{"name": "Ann Author", "role": "Author"}]
    assert result["genres"] == [] and result["moods"] == []
    assert not {"isbn_13", "page_count", "description", "audio_minutes", "publication_date"} & set(result)


def test_an_unjudged_record_for_another_book_never_supplies_the_isbn():
    """An LLM scout's record merges as before, but an ISBN needs the book to agree."""
    record = {**BOOK_1, "narrator_names": ["Nora Narrator"]}

    result = _manager(LLMTrope(record)).enrich("Ender's Shadow", "Ann Author")

    assert "isbn_13" not in result
    assert result["narrator_names"] == ["Nora Narrator"]
    assert result["audio_minutes"] == 710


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
            None,
            id="no_title_match_picks_nothing",  # GH #230: once the most-read hit, which the guard refused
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


# --- selection feeds the guard: the title shapes readers and sources actually use -------------


def _doc(book_id, title, reads=100, authors=("Ann Author",), **extra) -> dict:
    return {
        "document": {
            "id": str(book_id),
            "title": title,
            "author_names": list(authors),
            "users_read_count": reads,
            **extra,
        }
    }


OTHER = ("Somebody Else",)
DUNE_SERIES = {"series_names": ["Dune"], "featured_series_position": 1}
ACCEPT = None

# (hits, title asked for, id picked, direct candidate among the hits, the guard's verdict on the pick).
# GH #230: a pick of None is a hit the guard would refuse ("title:", "author:"): the scout asks
# for no book and answers {}, and the verdict is the guard's on that hit, which still holds.
HARDCOVER_CASES = [
    pytest.param(
        [_doc(1, "Carl's Doomsday Scenario", 9000), _doc(2, "Dungeon Crawler Carl: A LitRPG/Gamelit Adventure")],
        "Dungeon Crawler Carl",
        2,
        True,
        ACCEPT,
        id="dcc_descriptor_in_the_record_title",
    ),
    pytest.param(
        [_doc(1, "Project Hail Mary", subtitle="A Novel")],
        "Project Hail Mary",
        1,
        True,
        ACCEPT,
        id="phm_subtitle_field",
    ),
    pytest.param(
        [_doc(1, "Project Hail Mary")], "Project Hail Mary: A Novel", 1, True, ACCEPT, id="phm_asked_with_descriptor"
    ),
    pytest.param(
        [_doc(1, "Beware of Chicken", 9000), _doc(2, "Beware of Chicken 2: A Xianxia Cultivation Novel")],
        "Beware of Chicken 2",
        2,
        True,
        ACCEPT,
        id="boc2_beats_the_more_read_opener",
    ),
    pytest.param(
        [_doc(1, "Beware of Chicken", 9000)], "Beware of Chicken 2", None, False, "title:", id="boc2_only_the_opener"
    ),
    pytest.param(
        [_doc(1, "The Hobbit, or There and Back Again"), _doc(2, "The Hobbit Companion", 5, authors=OTHER)],
        "The Hobbit",
        1,
        False,
        ACCEPT,
        id="hobbit_or_subtitle",
    ),
    pytest.param(
        [_doc(1, "Cress", 9000), _doc(2, "Cinder")],
        "Cinder (The Lunar Chronicles, #1)",
        2,
        True,
        ACCEPT,
        id="cinder_bracket",
    ),
    pytest.param([_doc(1, "Cinder", 9000)], "Cress", None, False, "title:", id="cress_only_cinder"),
    pytest.param(
        [_doc(1, "Dune: House Atreides", 9000), _doc(2, "Dune", 10, **DUNE_SERIES)],
        "Dune",
        2,
        True,
        ACCEPT,
        id="dune_takes_dune_not_the_more_read_volume",
    ),
    pytest.param(
        [_doc(1, "Dune", 9000, **DUNE_SERIES), _doc(2, "Dune: House Atreides", 10)],
        "Dune: House Atreides",
        2,
        True,
        ACCEPT,
        id="house_atreides_takes_the_volume_not_the_opener",
    ),
    pytest.param(
        [_doc(1, "Dune", 9000, **DUNE_SERIES)],
        "Dune: House Atreides",
        1,
        False,
        "subtitle match: the record names its series",
        id="house_atreides_only_the_opener",
    ),
    pytest.param(
        [_doc(1, "Dune: House Atreides", authors=("Brian Herbert", "Kevin J. Anderson"))],
        "Dune",
        None,
        False,
        "author:",
        id="dune_only_the_volume_by_its_real_authors",
    ),
    pytest.param(
        [_doc(1, "Relentless", 9000, authors=OTHER), _doc(2, "Relentless: The Long Road Home")],
        "Relentless",
        2,
        False,
        ACCEPT,
        id="a_direct_title_by_another_author_is_not_a_candidate",
    ),
    pytest.param(
        [_doc(1, "Babel", series_names=[])],
        "Babel: An Arcane History",
        1,
        False,
        ACCEPT,
        id="real_subtitle_asked_and_the_record_is_in_no_series",
    ),
    pytest.param(
        [_doc(1, "Babel")],
        "Babel: An Arcane History",
        1,
        False,
        "subtitle match: the title asked for is the longer one and the source gives no series",
        id="real_subtitle_asked_and_the_hit_has_no_series_data",
    ),
    # A same-titled hit that lists nobody still counts as a direct match among the results (the
    # rule of #145); only a title whose subtitle begins with "or" is the same work regardless.
    pytest.param(
        [_doc(1, "Cast Away", 400, authors=()), _doc(2, "Cast Away: or, the Surprising Adventures of a Castaway", 5)],
        "Cast Away",
        2,
        True,
        ACCEPT,
        id="an_or_alternative_title_beside_a_same_titled_one_that_lists_nobody",
    ),
    pytest.param(
        [
            _doc(1, "Mistborn", 400, authors=()),
            _doc(2, "Mistborn: The Well of Ascension", series_names=["Mistborn"], featured_series_position=2),
        ],
        "Mistborn",
        2,
        True,
        "subtitle match: the source had a direct title match",
        id="nobody_listed_direct_and_the_authors_later_volume",
    ),
    pytest.param(
        [_doc(1, "Saga", 400, authors=()), _doc(2, "Saga: Volume 2")],
        "Saga",
        2,
        True,
        "subtitle match: the source had a direct title match",
        id="nobody_listed_direct_and_the_authors_numbered_volume",
    ),
    pytest.param(
        [_doc(1, "Cast Away", 400, authors=()), _doc(2, "Cast Away: The Omnibus", 900)],
        "Cast Away",
        1,
        True,
        ACCEPT,
        id="nobody_listed_direct_beats_the_authors_omnibus",
    ),
    pytest.param(
        [_doc(1, "Cast Away", 0), _doc(2, "Cast Away: or, the Surprising Adventures of a Castaway", 5)],
        "Cast Away",
        2,
        False,
        ACCEPT,
        id="an_empty_duplicate_by_the_author_still_does_not_count",
    ),
    pytest.param(
        [_doc(1, "Frankenstein", 400, authors=()), _doc(2, "Frankenstein; or, The Modern Prometheus", 5)],
        "Frankenstein",
        2,
        True,
        ACCEPT,
        id="an_or_alternative_title_after_a_semicolon",
    ),
    pytest.param(
        [_doc(1, "Orphans", 400, authors=()), _doc(2, "Orphans: Origins of the Clan", 5)],
        "Orphans",
        2,
        True,
        "subtitle match: the source had a direct title match",
        id="a_subtitle_beginning_with_or_letters_is_no_alternative",
    ),
]


@pytest.mark.parametrize(("hits", "asked", "picked", "direct_candidate", "verdict"), HARDCOVER_CASES)
def test_hardcover_selection_and_what_the_guard_makes_of_it(
    monkeypatch, hits, asked, picked, direct_candidate, verdict
):
    """The whole scout: search hits in, record out, judged as ScoutManager judges it."""
    scout = md_scout.HardcoverScout(api_key="key")
    by_id = {int(hit["document"]["id"]): hit["document"] for hit in hits}

    def fake_request(method, url, **kwargs):
        variables = kwargs["json"]["variables"]
        if "q" in variables:
            return {"data": {"search": {"results": {"hits": hits}}}}
        doc = by_id[variables["id"]]
        contributions = [{"author": {"name": name}, "contribution": "Author"} for name in doc["author_names"]]
        return {"data": {"books": [{"title": doc["title"], "contributions": contributions, "editions": []}]}}

    monkeypatch.setattr(scout, "_make_request", fake_request)

    record = scout.search(asked, "Ann Author")

    assert md_scout.HardcoverScout._select_hit(hits, "Ann Author", asked) == picked
    if picked is None:
        assert record == {}
        (only,) = by_id.values()
        record = {"title": only["title"], "contributors": [{"name": name} for name in only["author_names"]]}
    else:
        assert record["title"] == by_id[picked]["title"]
        assert record["direct_candidate"] is direct_candidate
    refusal = record_guard.judge_record(record, title=asked, author="Ann Author")
    assert (refusal is None) if verdict is ACCEPT else (refusal or "").startswith(verdict)


def _vol(volume_id, title, authors=("Ann Author",), subtitle=None) -> dict:
    info = {"title": title, "authors": list(authors)}
    if subtitle:
        info["subtitle"] = subtitle
    return {"id": volume_id, "volumeInfo": info}


GOOGLE_CASES = [
    pytest.param(
        [
            _vol("g1", "Carl's Doomsday Scenario"),
            _vol("g2", "Dungeon Crawler Carl", subtitle="A LitRPG/Gamelit Adventure"),
        ],
        "Dungeon Crawler Carl",
        "g2",
        True,
        ACCEPT,
        id="dcc_descriptor_subtitle",
    ),
    pytest.param([_vol("g1", "Project Hail Mary: A Novel")], "Project Hail Mary", "g1", True, ACCEPT, id="phm"),
    pytest.param(
        [_vol("g1", "Project Hail Mary")], "Project Hail Mary: A Novel", "g1", True, ACCEPT, id="phm_reversed"
    ),
    pytest.param(
        [_vol("g1", "Beware of Chicken"), _vol("g2", "Beware of Chicken 2", subtitle="A Xianxia Cultivation Novel")],
        "Beware of Chicken 2",
        "g2",
        True,
        ACCEPT,
        id="boc2",
    ),
    pytest.param(
        [_vol("g1", "Beware of Chicken")], "Beware of Chicken 2", "g1", False, "title:", id="boc2_only_the_opener"
    ),
    pytest.param([_vol("g1", "The Hobbit, or There and Back Again")], "The Hobbit", "g1", False, ACCEPT, id="hobbit"),
    pytest.param(
        [_vol("g1", "The Hobbit", subtitle="Or, There and Back Again")],
        "The Hobbit",
        "g1",
        False,
        ACCEPT,
        id="hobbit_subtitle_field",
    ),
    pytest.param(
        [_vol("g1", "Cress"), _vol("g2", "Cinder")],
        "Cinder (The Lunar Chronicles, #1)",
        "g2",
        True,
        ACCEPT,
        id="cinder",
    ),
    pytest.param([_vol("g1", "Cinder")], "Cress", "g1", False, "title:", id="cress_only_cinder"),
    pytest.param(
        [_vol("g1", "Dune", subtitle="House Atreides"), _vol("g2", "Dune")],
        "Dune",
        "g2",
        True,
        ACCEPT,
        id="dune_takes_dune",
    ),
    pytest.param(
        [_vol("g1", "Dune"), _vol("g2", "Dune", subtitle="House Atreides")],
        "Dune: House Atreides",
        "g2",
        True,
        ACCEPT,
        id="house_atreides_takes_the_volume",
    ),
    pytest.param(
        [_vol("g1", "Dune")],
        "Dune: House Atreides",
        "g1",
        False,
        "subtitle match: the title asked for is the longer one",
        id="house_atreides_only_the_opener",
    ),
    pytest.param(
        [_vol("g1", "Dune", authors=("Brian Herbert", "Kevin J. Anderson"), subtitle="House Atreides")],
        "Dune",
        "g1",
        False,
        "author:",
        id="dune_only_the_volume_by_its_real_authors",
    ),
    pytest.param(
        [_vol("g1", "The Hobbit, or There and Back Again", authors=())],
        "The Hobbit",
        "g1",
        False,
        "subtitle match: the record lists no author",
        id="subtitle_match_without_an_author",
    ),
    pytest.param(
        [_vol("g1", "Cast Away", authors=()), _vol("g2", "Cast Away", subtitle="Or, the Surprising Adventures")],
        "Cast Away",
        "g2",
        True,
        ACCEPT,
        id="an_or_alternative_volume_beside_a_same_titled_one_that_lists_nobody",
    ),
]


@pytest.mark.parametrize(("items", "asked", "picked", "direct_candidate", "verdict"), GOOGLE_CASES)
def test_google_books_selection_and_what_the_guard_makes_of_it(
    monkeypatch, items, asked, picked, direct_candidate, verdict
):
    scout = md_scout.GoogleBooksScout(api_key="key")
    monkeypatch.setattr(scout, "_make_request", lambda *a, **k: {"items": items})

    record = scout.search(asked, "Ann Author")

    assert record["google_id"] == picked
    assert record["direct_candidate"] is direct_candidate
    refusal = record_guard.judge_record(record, title=asked, author="Ann Author")
    assert (refusal is None) if verdict is ACCEPT else (refusal or "").startswith(verdict)


def test_selection_fields_never_reach_the_merged_row():
    """direct_candidate, series and subtitle are for the guard; persist must not see them."""
    record = {
        **THE_BOOK,
        "subtitle": "A Novel",
        "direct_candidate": True,
        "series_names": ["Ender"],
        "series_position": 5,
    }

    result = _manager(Hardcover(record)).enrich("Ender's Shadow", "Ann Author")

    assert result == _merged_from_the_book("Hardcover")


# --- each writer, through a real ScoutManager ------------------------------------------------


def test_persist_row_is_absent_when_the_only_record_is_another_book():
    """enrich_fast and enrich_deep get no row to hand to persist_enriched_work."""
    manager = _manager(Hardcover(BOOK_1))

    assert two_phase._run_scouts(manager, title="Ender's Shadow", author="Ann Author", fmt="ebook") is None


def test_persist_row_holds_only_the_agreeing_sources_record():
    manager = _manager(Hardcover(BOOK_1), GoogleBooks(THE_BOOK))

    row = two_phase._run_scouts(manager, title="Ender's Shadow", author="Ann Author", fmt="ebook")

    assert row == {
        **_merged_from_the_book("GoogleBooks"),
        "Title": "Ender's Shadow",
        "Author_1": "Ann Author",
        "format": "ebook",
        "skip_enrichment": False,
        "date_completed": None,
        "write_fallback_tropes": True,
    }


class _Session:
    def __init__(self, work):
        self._work = work

    def __enter__(self):
        session = MagicMock()
        session.get.return_value = self._work
        return session

    def __exit__(self, *exc):
        return False


def _wire_completion(monkeypatch, *scouts, title: str = "Ender's Shadow", author: str = "Ann Author") -> dict:
    work = MagicMock(title=title)
    contributor = MagicMock(role="Author")
    contributor.author.name = author
    work.contributors = [contributor]
    db = MagicMock()
    db.get_session = lambda: _Session(work)
    monkeypatch.setattr(two_phase, "db_manager", db)
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: _manager(*scouts))
    merged = {}
    monkeypatch.setattr(two_phase, "merge_edition_and_narrators", lambda session, **kwargs: merged.update(kwargs))
    return merged


def test_complete_edition_merges_nothing_when_the_only_record_is_another_book(monkeypatch):
    merged = _wire_completion(monkeypatch, Hardcover(BOOK_1))

    assert two_phase.complete_edition(uuid4(), "ebook") == "empty"

    assert merged == {}


def test_complete_edition_merges_only_the_agreeing_sources_record(monkeypatch):
    merged = _wire_completion(monkeypatch, Hardcover(BOOK_1), GoogleBooks(THE_BOOK))

    assert two_phase.complete_edition(uuid4(), "ebook") == "done"

    scouted = {key: merged[key] for key in ("fmt", "isbn_13", "page_count", "audio_minutes", "publication_date")}
    assert scouted == {
        "fmt": "ebook",
        "isbn_13": OTHER_ISBN,
        "page_count": 379,
        "audio_minutes": None,
        "publication_date": "1999-09-01",
    }
    assert merged["narrator_names"] == []
    assert merged["narrator_source"] is None
    # PR #307 review: the pass asks the merge to date an undated edition, and names the book
    # and the sources for the warning an implausible date gets.
    asked = {key: merged[key] for key in ("fill_missing_publication_date", "work_title", "metadata_sources")}
    assert asked == {
        "fill_missing_publication_date": True,
        "work_title": "Ender's Shadow",
        "metadata_sources": ["GoogleBooks"],  # the agreeing source only
    }
    assert set(merged) == {*scouted, *asked, "work_id", "narrator_names", "narrator_source"}


# --- selection, with the author written in another spelling (GH #300, independent review of PR #320) ---


def test_the_authors_record_in_another_spelling_beats_a_same_titled_record_that_lists_nobody():
    hits = [_hit(1, "Legacy", 5000, authors=()), _hit(2, "Legacy", 3, authors=("C.G. Drews",))]

    best, direct = md_scout.HardcoverScout._select(hits, "CG Drews", "Legacy")

    assert (best["id"], direct) == ("2", True)
    assert md_scout.HardcoverScout._select_hit(hits, "Jo Walton", "Legacy") == 1  # "J. O. Walton" would not be theirs


@pytest.mark.parametrize("asked_author", ["C.G. Drews", "CG Drews"], ids=["as_the_source_spells_it", "respelled"])
def test_known_residual_the_authors_other_book_outranks_the_right_title_that_lists_nobody(asked_author):
    """Authors rank before titles (`candidate_rank`), so a hit BY the author for another book
    ranks above the asked title with no author listed, and the guard would refuse it: the
    lookup gets no Hardcover record. That was so for an author spelled as the source spells
    them; since the guard knows respellings it is so for those too, where the title-only hit
    used to be picked and accepted. Named in ADR-105; not changed here. Since GH #230 the
    scout picks nothing rather than fetch a book the guard would refuse; the outcome, no
    record, is the same."""
    hits = [_hit(1, "Hazelthorn", 5, authors=()), _hit(2, "Don't Let the Forest In", 900, authors=("C.G. Drews",))]

    best, _direct = md_scout.HardcoverScout._select(hits, asked_author, "Hazelthorn")

    assert best is None
    ranked = max(hits, key=lambda hit: md_scout.HardcoverScout._rank(hit["document"], asked_author, "Hazelthorn"))
    top = ranked["document"]
    assert top["title"] == "Don't Let the Forest In"
    record = {"title": top["title"], "contributors": [{"name": name} for name in top["author_names"]]}
    assert record_guard.judge_record(record, title="Hazelthorn", author=asked_author) == "title: it is another book's"


# --- the author's subtitled record beside a same-titled record that lists nobody (eval 2026-12-29) ---
#
# Seen in an evaluation run: the chat's search asked for "Cast Away" by Francesca de Tores.
# Hardcover's pick was the author's own record, titled with its long subtitle; the guard
# refused it because the results held a "Cast Away" that lists nobody, a hit selection ranks
# BELOW the author's record. The book was stored without Hardcover, so without genres.

CAST_AWAY = "Cast Away"
DE_TORES = "Francesca de Tores"
CAST_AWAY_HITS = [
    _hit(1, CAST_AWAY, 300, authors=()),
    _hit(2, "Cast Away: or, the Surprising Adventures of Alexander Selkirk", 12, authors=("Francesca De Tores",)),
]


def _cast_away_hardcover(hits: list = CAST_AWAY_HITS) -> md_scout.HardcoverScout:
    """The real Hardcover scout answering from `hits`; a book request is answered with the hit's
    title and names, a genre and a mood."""
    by_id = {int(hit["document"]["id"]): hit["document"] for hit in hits}
    scout = md_scout.HardcoverScout(api_key="replayed")

    def answer(method, url, **kwargs):
        body = kwargs["json"]
        if "search(" in body["query"]:
            return {"data": {"search": {"results": {"hits": hits, "found": len(hits)}}}}
        doc = by_id[body["variables"]["id"]]
        contributions = [{"author": {"name": name}, "contribution": "Author"} for name in doc["author_names"]]
        book = {
            "title": doc["title"],
            "contributions": contributions,
            "editions": [],
            "genres": [{"tagSlug": "historical-fiction"}],
            "moods": [{"tagSlug": "adventurous"}],
        }
        return {"data": {"books": [book]}}

    scout._make_request = answer
    return scout


@pytest.mark.parametrize("at_once", [False, True], ids=["import_and_fast_pass", "chat_look_up"])
def test_the_authors_subtitled_record_is_stored_with_its_genres(caplog, at_once):
    manager = _manager(_cast_away_hardcover())

    with caplog.at_level(logging.WARNING):
        row = two_phase._run_scouts(manager, title=CAST_AWAY, author=DE_TORES, fmt="ebook", at_once=at_once)

    assert "record discarded" not in caplog.text
    assert row is not None
    assert row["source_priority"] == ["HardcoverScout"]
    assert row["genres"] == ["historical-fiction"]
    assert row["moods"] == ["adventurous"]
    assert row["Title"] == CAST_AWAY
    assert "direct_candidate" not in row


def test_the_edition_fill_takes_the_authors_subtitled_record(monkeypatch):
    merged = _wire_completion(monkeypatch, _cast_away_hardcover(), title=CAST_AWAY, author=DE_TORES)

    assert two_phase.complete_edition(uuid4(), "ebook") == "done"

    assert merged["metadata_sources"] == ["HardcoverScout"]


@pytest.mark.parametrize(
    "hits",
    [
        # The same-titled record that lists nobody outranks another author's subtitled one.
        pytest.param(
            [CAST_AWAY_HITS[0], _hit(2, CAST_AWAY_HITS[1]["document"]["title"], 12, authors=("Somebody Else",))],
            id="subtitled_record_by_another_author",
        ),
        # The author's own direct match outranks the author's subtitled record.
        pytest.param(
            [_hit(1, CAST_AWAY, 300, authors=("Francesca De Tores",)), CAST_AWAY_HITS[1]],
            id="the_author_also_has_the_bare_title",
        ),
    ],
)
def test_the_subtitled_record_is_not_the_pick_when_a_better_hit_is_there(hits):
    record = _cast_away_hardcover(hits).search(CAST_AWAY, DE_TORES, format="ebook")

    assert record["title"] == CAST_AWAY
    assert record_guard.judge_record(record, title=CAST_AWAY, author=DE_TORES) is None


def test_a_subtitled_record_by_another_author_alone_is_refused():
    other = {
        "title": "Cast Away: or, the Surprising Adventures of Alexander Selkirk",
        "contributors": [{"name": "Somebody Else", "role": "Author"}],
        "direct_candidate": False,
    }

    assert (record_guard.judge_record(other, title=CAST_AWAY, author=DE_TORES) or "").startswith("author:")
