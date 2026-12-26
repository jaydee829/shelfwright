"""GH #230: Hardcover answered a title shared by several books with the more-read one.

test/data/hardcover_same_title.json holds what Hardcover's search answered on 2026-12-25 for
five books the series-links rehearsal looked up with the right title and author, trimmed to
catalog fields: the scout's own title-only search, and a search for the title and the author
together. In every case the asked book was missing from the title-only answer (more popular
books of the same title, or 35 issues of a comic adaptation, filled the page), so the scout
picked a book by another author or the sequel "Killer Instinct", which the guard refused,
or the adaptation, which it accepted. These tests replay those answers through the whole scout and pin which record comes
back, that no other author's book does, and how many requests it took."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentic_librarian.scouts import metadata_scout as md_scout
from agentic_librarian.scouts import record_guard
from agentic_librarian.scouts.errors import SourceUnavailableError

FIXTURE = json.loads(
    (Path(__file__).resolve().parents[1] / "data" / "hardcover_same_title.json").read_text(encoding="utf-8")
)
CASES = FIXTURE["cases"]


class Replayed:
    """Hardcover's GraphQL endpoint, answering from the recorded searches. A book request is
    answered with the book of that id from the hits, credited to the hit's names."""

    def __init__(self, case: dict, *, author_search: dict | None | str = "recorded") -> None:
        self.case = case
        self.author_search = case["author_search"] if author_search == "recorded" else author_search
        self.sent: list[dict] = []
        docs = [hit["document"] for hit in case["title_search"]["hits"]]
        if self.author_search:
            docs += [hit["document"] for hit in self.author_search["hits"]]
        self.books = {int(doc["id"]): doc for doc in docs}

    def __call__(self, method: str, url: str, **kwargs) -> dict:
        body = kwargs["json"]
        self.sent.append(body)
        if "search(" in body["query"]:
            if 'sort: "users_count:desc"' in body["query"]:
                if self.author_search is None:
                    return {"data": {"search": {"results": {"hits": []}}}}
                return {"data": {"search": {"results": {"hits": self.author_search["hits"]}}}}
            return {"data": {"search": {"results": {"hits": self.case["title_search"]["hits"]}}}}
        doc = self.books[body["variables"]["id"]]
        contributions = [{"author": {"name": name}, "contribution": "Author"} for name in doc["author_names"]]
        return {"data": {"books": [{"title": doc["title"], "contributions": contributions, "editions": []}]}}

    @property
    def searches(self) -> list[str]:
        return [body["variables"]["q"] for body in self.sent if "search(" in body["query"]]

    @property
    def books_asked(self) -> list[int]:
        return [body["variables"]["id"] for body in self.sent if "search(" not in body["query"]]


def _look_up(name: str, **replay) -> tuple[dict, Replayed]:
    case = CASES[name]
    scout = md_scout.HardcoverScout(api_key="replayed")
    endpoint = Replayed(case, **replay)
    scout._make_request = endpoint
    return scout.search(case["title"], case["author"], format="ebook"), endpoint


def _other_authors_ids(case: dict) -> set[int]:
    """Every recorded hit that does not list the asked author."""
    docs = [hit["document"] for hit in case["title_search"]["hits"]]
    docs += [hit["document"] for hit in (case["author_search"] or {}).get("hits", [])]
    return {
        int(doc["id"]) for doc in docs if not record_guard.author_listed(case["author"], doc.get("author_names") or [])
    }


# (case, the Hardcover book chosen, its title)
FOUND = [
    pytest.param("relentless", 794820, "Relentless: A Drizzt Novel", id="relentless_salvatore_not_jack_campbell"),
    pytest.param("whirlwind", 933297, "Whirlwind", id="whirlwind_ferling_not_clavell"),
    # Hardcover files it under its US title and lists "Instinct" among its alternative titles.
    pytest.param("instinct", 1654146, "Murder Games", id="instinct_by_its_us_title_not_killer_instinct"),
    pytest.param(
        "the_beginning", 1776247, "Orris and Timble: The Beginning", id="the_beginning_dicamillo_not_animorphs"
    ),
    pytest.param("the_eye_of_the_world", 77104, "The Eye of the World", id="eye_of_the_world_the_novel_not_the_comic"),
]


@pytest.mark.parametrize(("name", "book_id", "title"), FOUND)
def test_the_asked_authors_book_is_found_when_a_more_read_book_shares_its_title(name, book_id, title):
    case = CASES[name]

    record, endpoint = _look_up(name)

    assert record["hardcover_book_id"] == book_id
    assert record["title"] == title
    assert endpoint.books_asked == [book_id]  # no other book was fetched
    assert book_id not in _other_authors_ids(case)
    assert record_guard.author_listed(case["author"], record_guard.contributor_names(record)) is True
    assert record_guard.judge_record(record, title=case["title"], author=case["author"]) is None
    # The title alone, then the title and the author: three requests with the book's.
    assert endpoint.searches == [case["title"], f"{case['title']} {case['author']}"]
    assert len(endpoint.sent) == 3


def test_the_novel_is_chosen_over_the_adaptation_that_lists_the_author_and_has_the_title_as_an_alias():
    """The comic adaptation (Robert Jordan AND Chuck Dixon, genres Comics) carries the novel's
    title among its alternative titles, so the guard accepts it as a direct match. It must not
    be what the lookup settles for while the novel is to be found: a match by an alternative
    title does not end the search, and a match by the book's own title outranks it."""
    record, endpoint = _look_up("the_eye_of_the_world")

    assert record["hardcover_book_id"] == 77104
    assert [c["name"] for c in record["contributors"]] == ["Robert Jordan"]
    assert 706485 not in endpoint.books_asked  # "Robert Jordan's Wheel of Time: Eye of the World #1"


@pytest.mark.parametrize("name", ["relentless", "whirlwind", "the_beginning", "instinct"])
def test_with_only_the_title_search_no_other_authors_book_is_returned(name):
    """When the second search finds nothing, the lookup answers "no record", never the more
    popular same-titled book of another author that the first search ranked first."""
    record, endpoint = _look_up(name, author_search=None)

    assert record == {}
    assert endpoint.books_asked == []
    assert len(endpoint.sent) == 2


def test_a_book_found_by_its_own_title_and_author_costs_one_search():
    record, endpoint = _look_up("the_name_of_the_wind")

    assert record["hardcover_book_id"] == 379217
    assert endpoint.searches == ["The Name of the Wind"]
    assert len(endpoint.sent) == 2


def test_the_second_search_asks_for_the_title_and_author_by_readers():
    _record, endpoint = _look_up("relentless")

    second = endpoint.sent[1]
    assert second["variables"] == {"q": "Relentless R. A. Salvatore"}
    assert 'sort: "users_count:desc"' in second["query"] and "per_page: 25" in second["query"]


def test_the_second_search_drops_a_goodreads_series_parenthetical_like_the_first():
    case = {**CASES["relentless"], "title": "Relentless (Generations, #3)"}
    scout = md_scout.HardcoverScout(api_key="replayed")
    endpoint = Replayed(case)
    scout._make_request = endpoint

    record = scout.search(case["title"], case["author"], format="ebook")

    assert record["hardcover_book_id"] == 794820
    assert endpoint.searches == ["Relentless", "Relentless R. A. Salvatore"]


def test_no_second_search_without_an_author():
    case = CASES["relentless"]
    scout = md_scout.HardcoverScout(api_key="replayed")
    endpoint = Replayed(case)
    scout._make_request = endpoint

    scout.search(case["title"], "", format="ebook")

    assert endpoint.searches == ["Relentless"]


def test_a_second_search_that_gets_no_answer_is_raised_not_read_as_no_record():
    """The completion pass and the series backfill keep "did not answer" apart from "has
    nothing" (GH #304): a lookup whose second search failed did not finish."""
    case = CASES["relentless"]
    scout = md_scout.HardcoverScout(api_key="replayed")
    endpoint = Replayed(case)

    def failing_second(method, url, **kwargs):
        if 'sort: "users_count:desc"' in kwargs["json"]["query"]:
            return {}
        return endpoint(method, url, **kwargs)

    scout._make_request = failing_second

    with pytest.raises(SourceUnavailableError):
        scout.search(case["title"], case["author"], format="ebook")


def test_no_second_search_when_the_first_page_holds_every_match():
    """Every word of the title must match in both searches, so when Hardcover says the first
    page holds all it found, a second search could only find some of the same books."""
    case = CASES["relentless"]
    every_match = {"data": {"search": {"results": {"hits": case["title_search"]["hits"], "found": 10}}}}
    scout = md_scout.HardcoverScout(api_key="replayed")
    sent = []

    def answer(method, url, **kwargs):
        sent.append(kwargs["json"])
        return every_match

    scout._make_request = answer

    assert scout.search(case["title"], case["author"], format="ebook") == {}
    assert len(sent) == 1


def test_a_second_search_when_hardcover_found_more_than_the_page_holds():
    case = CASES["relentless"]
    endpoint = Replayed(case)
    page = {"data": {"search": {"results": {"hits": case["title_search"]["hits"], "found": 340}}}}
    scout = md_scout.HardcoverScout(api_key="replayed")

    def answer(method, url, **kwargs):
        query = kwargs["json"]["query"]
        if "search(" in query and "users_count" not in query:
            endpoint.sent.append(kwargs["json"])
            return page
        return endpoint(method, url, **kwargs)

    scout._make_request = answer

    assert scout.search(case["title"], case["author"], format="ebook")["hardcover_book_id"] == 794820
    assert len(endpoint.sent) == 3
