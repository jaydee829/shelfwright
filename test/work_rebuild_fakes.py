"""Fake catalog sources for the GH #230 work-rebuild tests.

Each one answers through the same request seam the real scout uses, because the tool counts,
paces and watches requests there: Hardcover through `_make_request` (a search, then a book
request; `SourceUnavailableError` when it did not answer), Google Books through its
session's `request` (a failed request is swallowed and answered with nothing), Open Library
through `_fetch_json` (its search swallows a failure). `answers` maps an author, or a
(title, author) pair, to the record the scout would return, an exception to raise, or None."""

from __future__ import annotations

from agentic_librarian.scouts.errors import SourceUnavailableError

HARDCOVER, GOOGLE_BOOKS, OPEN_LIBRARY = "HardcoverScout", "GoogleBooksScout", "OpenLibraryScout"


def _given(answers: dict, title: str, author: str):
    if (title, author) in answers:
        return answers[(title, author)]
    return answers.get(author)


class FakeResponse:
    def __init__(self, status: int):
        self.status_code = status


class FakeHardcover:
    catalog_record = True
    source_name = HARDCOVER

    def __init__(self, answers: dict):
        self.answers = answers
        self.asked: list[tuple[str, str, str]] = []

    def _make_request(self, method, url, **kwargs):
        if "search(" in (kwargs.get("json") or {}).get("query", ""):
            return {"data": {"search": {"results": {"hits": []}}}}
        return {"data": {"books": []}}

    def search(self, title, author, *, format):
        self.asked.append((title, author, format))
        self._make_request("POST", "graphql", json={"query": "search("})
        given = _given(self.answers, title, author)
        if isinstance(given, Exception):
            raise given
        if given is None:
            return {}
        self._make_request("POST", "graphql", json={"query": "books"})
        return dict(given)


class FakeGoogle:
    catalog_record = True
    source_name = GOOGLE_BOOKS

    def __init__(self, answers: dict, status: int = 200):
        self.answers, self.status = answers, status
        self.asked: list[tuple[str, str]] = []
        outer = self

        class _Session:
            def request(self, method, url, **kwargs):
                return FakeResponse(outer.status)

        self._session = _Session()

    def search(self, title, author, *, format):
        self.asked.append((title, author))
        if self._session.request("GET", "volumes").status_code != 200:
            return {}
        given = _given(self.answers, title, author)
        return dict(given) if isinstance(given, dict) else {}


class FakeOpenLibrary:
    catalog_record = True
    source_name = OPEN_LIBRARY

    def __init__(self, answers: dict, fail: bool = False):
        self.answers, self.fail = answers, fail
        self.asked: list[tuple[str, str]] = []

    def _fetch_json(self, method, url, **kwargs):
        if self.fail:
            raise SourceUnavailableError("Open Library: HTTP 503")
        return {}

    def search(self, title, author, *, format):
        self.asked.append((title, author))
        try:
            self._fetch_json("GET", "search.json")
        except SourceUnavailableError:
            return {}
        given = _given(self.answers, title, author)
        return dict(given) if isinstance(given, dict) else {}
