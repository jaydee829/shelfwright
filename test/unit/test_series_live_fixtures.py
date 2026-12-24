"""GH #300: the scouts replayed against series answers recorded from the live sources.

test/data/series_live/*.json hold what Hardcover and Open Library answered on 2026-12-24 to
the requests the scouts send since #300 (the book request with its `book_series` block; the
search with the work's series fields; the editions; one work record), recorded by running the
scouts themselves and trimmed to the fields they read (descriptions and tags cut, no request
headers, no keys). They pin the field names the code relies on to real data, and they show
the cases the design was built on: a book in two series and one in three, a compilation, a
half position, a duplicate series row, a `canonical_id` that points at no series, and Open
Library's three shapes. They do not show what the sources answer today."""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

import pytest

from agentic_librarian.scouts import metadata_scout as md_scout
from agentic_librarian.scouts import open_library, record_guard
from agentic_librarian.scouts.open_library import OpenLibraryScout, _Gate
from agentic_librarian.series import compare, names
from agentic_librarian.series.names import SeriesClaim

FIXTURES = Path(__file__).resolve().parents[1] / "data" / "series_live"
NAMES = sorted(path.stem for path in FIXTURES.glob("*.json"))


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _hardcover_record(name: str) -> dict:
    fixture = _fixture(f"hardcover_{name}")
    scout = md_scout.HardcoverScout(api_key="replayed")
    queue = list(fixture["hardcover_responses"])
    scout._make_request = lambda method, url, **kwargs: queue.pop(0)
    asked = fixture["asked"]
    record = scout.search(asked["title"], asked["author"], format=asked["format"])
    assert queue == []  # the search and the book request, and nothing else
    return record


class _Response:
    def __init__(self, status_code: int, body: dict):
        self.status_code = status_code
        self._body = body
        self.headers: dict = {}

    def json(self):
        return self._body


def _open_library_scout(name: str) -> tuple[OpenLibraryScout, dict, list]:
    """The scout, what was asked, and the recorded requests still to be made. Each request
    must be the one recorded, parameters included."""
    fixture = _fixture(f"open_library_{name}")
    scout = OpenLibraryScout(gate=_Gate(who=open_library.identity({}), min_interval=0.0))
    queue = list(fixture["responses"])

    def send(method, url, **kwargs):
        expected = queue.pop(0)
        path = url.replace(open_library.BASE_URL, "")
        assert (method, path, kwargs.get("params")) == ("GET", expected["url"], expected["params"])
        return _Response(expected["status"], expected["body"])

    scout._send = send
    return scout, fixture["asked"], queue


def test_the_recordings_are_the_ones_these_tests_expect():
    assert NAMES == [
        "hardcover_dungeon_crawler_carl_collection_set",
        "hardcover_enders_shadow",
        "hardcover_guards_guards",
        "hardcover_queens_peril",
        "hardcover_the_assassin_and_the_pirate_lord",
        "hardcover_the_perfect_marriage",
        "open_library_fourth_wing",
        "open_library_the_final_empire",
        "open_library_unsouled",
    ]


@pytest.mark.parametrize("name", NAMES)
def test_a_recording_holds_no_credentials_or_addresses(name):
    text = (FIXTURES / f"{name}.json").read_text(encoding="utf-8")

    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)
    for word in ("authorization", "bearer", "user-agent", "api_key", "apikey"):
        assert word not in text.lower()


# --- Hardcover ------------------------------------------------------------------------------------


def _places(record: dict) -> list[tuple]:
    return [
        (link.hardcover_series_id, link.name, link.position, link.position_end, link.is_compilation)
        for link in names.hardcover_links(record["series_links"])
    ]


def test_a_book_in_a_series_and_its_sub_series_keeps_both_links():
    record = _hardcover_record("guards_guards")

    assert _places(record) == [
        (1018, "Discworld", Decimal("8"), None, False),
        (11094, "Discworld - Ankh-Morpork City Watch", Decimal("1"), None, False),
    ]
    sizes = {link.hardcover_series_id: link.main_books_count for link in names.hardcover_links(record["series_links"])}
    assert sizes == {1018: 41, 11094: 8}
    # Hardcover's "featured" mark is on the universe list here, and on the plot line for
    # "Ender's Shadow" below: it is recorded and no rule reads it.
    assert [link["featured"] for link in record["series_links"]] == [True, False]
    assert record_guard.judge_record(record, title="Guards! Guards!", author="Terry Pratchett") is None


def test_a_book_in_three_series_keeps_all_three_each_with_its_own_position():
    record = _hardcover_record("enders_shadow")

    assert _places(record) == [
        (1051, "The Shadow Series", Decimal("1"), None, False),
        (5616, "Enderverse:  Publication Order", Decimal("5"), None, False),
        (10000, "The Enderverse", Decimal("7"), None, False),
    ]
    assert [link["featured"] for link in record["series_links"]] == [True, False, False]


def test_a_compilation_sits_at_its_first_book_with_the_range_in_the_details():
    record = _hardcover_record("dungeon_crawler_carl_collection_set")

    assert record["series_links"][0]["details"] == "1-3"
    assert _places(record) == [(12717, "Dungeon Crawler Carl", Decimal("1"), Decimal("3"), True)]


def test_hardcover_gives_positions_that_are_not_whole_numbers():
    """The design had seen no half position in a recorded answer; this novella is at 0.1."""
    record = _hardcover_record("the_assassin_and_the_pirate_lord")

    assert record["series_links"][0]["position"] == 0.1
    assert _places(record) == [(5509, "Throne of Glass", Decimal("0.1"), None, False)]


def test_a_duplicate_series_row_becomes_its_canonical_series_and_one_series_is_one_link():
    """ "Queen's Peril" is linked to "Star Wars Disney Canon Novel" (6706) and to its duplicate
    row "Star Wars Canon Books" (9148, canonical 6706), both with no position."""
    record = _hardcover_record("queens_peril")

    assert [(link["series_id"], link["name"], link["position"]) for link in record["series_links"]] == [
        (6706, "Star Wars Disney Canon Novel", None),
        (6706, "Star Wars Disney Canon Novel", None),
        (31065, "Star Wars: The Padmé Trilogy", 2),
    ]
    assert _places(record) == [
        (6706, "Star Wars Disney Canon Novel", None, None, False),
        (31065, "Star Wars: The Padmé Trilogy", Decimal("2"), None, False),
    ]


def test_a_canonical_id_that_points_at_no_series_keeps_the_series_own_id():
    fixture = _fixture("hardcover_the_perfect_marriage")
    (raw,) = fixture["hardcover_responses"][1]["data"]["books"][0]["book_series"]
    assert (raw["series"]["id"], raw["series"]["canonical_id"], raw["series"]["canonical"]) == (132709, 404820, None)

    assert _places(_hardcover_record("the_perfect_marriage")) == [
        (132709, "The Perfect Marriage", Decimal("1"), None, False)
    ]


# --- Open Library ---------------------------------------------------------------------------------


def test_shape_one_the_works_own_series_link_arrives_with_the_search():
    scout, asked, queue = _open_library_scout("fourth_wing")

    record = scout.search(asked["title"], asked["author"], format=asked["format"])

    assert queue == []  # the search and the editions: no request was added
    assert record["open_library_series"] == {
        "work_key": "/works/OL29226517W",
        "work": [{"name": "The Empyrean", "position": "1"}],
        "editions": ["Painted Edges Paperback", "The Empyrean (#1)"],
    }
    assert names.open_library_claims(record["open_library_series"]) == (SeriesClaim("empyrean", Decimal("1")),)
    assert names.subjects_work_key(record["open_library_series"]) is None
    assert record_guard.judge_record(record, title=asked["title"], author=asked["author"]) is None


def test_shape_two_an_editions_free_text_when_the_work_has_no_link():
    scout, asked, queue = _open_library_scout("unsouled")

    record = scout.search(asked["title"], asked["author"], format=asked["format"])

    assert queue == []
    assert record["open_library_series"] == {
        "work_key": "/works/OL20781727W",
        "work": [],
        "editions": ["Cradle, Volume 1"],
    }
    assert names.open_library_claims(record["open_library_series"]) == (SeriesClaim("cradle", Decimal("1")),)


def test_shape_three_the_works_series_subjects():
    scout, asked, queue = _open_library_scout("the_final_empire")

    record = scout.search(asked["title"], asked["author"], format=asked["format"])
    subjects = scout.work_subjects(record["open_library_key"])

    assert queue == []
    assert [subject for subject in subjects if subject.startswith("series:")] == [
        "series:The Mistborn Saga",
        "series:Mistborn Original Trilogy",
    ]
    # This work's editions name a series too, so its subjects would not be asked for; read
    # alone they give the series and never a position.
    assert names.open_library_claims({"work_key": "/works/OL5738148W", "work": [], "editions": []}, subjects) == (
        SeriesClaim("mistborn", None),
        SeriesClaim("mistborn original", None),
    )
    assert record["open_library_series"]["editions"] == ["Mistborn", "Mistborn #1"]
    assert names.open_library_claims(record["open_library_series"]) == (
        SeriesClaim("mistborn", None),
        SeriesClaim("mistborn", Decimal("1")),
    )


# --- the sources together -------------------------------------------------------------------------


def test_a_label_that_names_only_the_universe_list_stores_both_of_hardcovers_links():
    """The design's first "not a disagreement": label "(Discworld, #8)", Hardcover Discworld #8
    and City Watch #1."""
    hardcover = names.hardcover_links(_hardcover_record("guards_guards")["series_links"])

    plan = compare.plan_links(names.label_links("Guards! Guards! (Discworld, #8)"), hardcover)

    assert [(link.hardcover_series_id, link.position, link.source) for link in plan.links] == [
        (1018, Decimal("8"), "hardcover"),
        (11094, Decimal("1"), "hardcover"),
    ]
    assert plan.rulings == ()


def test_a_label_with_the_short_sub_series_name_is_another_series_for_the_vote():
    """ "(City Watch, #1)" does not match "Discworld - Ankh-Morpork City Watch" by key (a named
    limit of the design), so it goes to the second opinion; with none it is not settled, and
    Hardcover's links are kept because the label's other entry agrees."""
    hardcover = names.hardcover_links(_hardcover_record("guards_guards")["series_links"])
    label = names.label_links("Guards! Guards! (Discworld, #8; City Watch, #1)")

    plan = compare.plan_links(label, hardcover, None)

    assert [link.hardcover_series_id for link in plan.links] == [1018, 11094]
    assert [(r.dispute.kind, r.dispute.label.name, r.outcome) for r in plan.rulings] == [
        (compare.ANOTHER_SERIES, "City Watch", compare.NOT_SETTLED)
    ]
