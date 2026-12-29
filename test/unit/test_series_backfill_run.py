"""GH #300: how the links backfill asks its sources, keeps their answers and runs (ADR-105).

No network and no database: the real scouts replay answers recorded live on 2026-12-24
(test/data/series_live, the files test_series_live_fixtures.py describes), and the command
line is driven against a manager that counts open sessions. What must hold:

* which book: every Author credit is asked under, the guard judges every record, two
  different accepted books are "ambiguous", and a failure is never "no record";
* bounded and resumable: the pace, the request budget, the stop after repeated failures,
  and a checkpoint that survives a crash and never trusts a failed or stale answer;
* no database session is open during any request (ADR-059, the house counting probe);
* the apply builds no scout.

CI runs the same command line against Postgres in test_series_backfill_db.py."""

from __future__ import annotations

import copy
import json
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from agentic_librarian.etl import report_store
from agentic_librarian.etl import series_backfill as sb
from agentic_librarian.etl.merge_repair import RepairRefusedError
from agentic_librarian.scouts import metadata_scout as md_scout
from agentic_librarian.scouts import open_library
from agentic_librarian.scouts.errors import SourceSkippedError, SourceUnavailableError
from agentic_librarian.scouts.open_library import OpenLibraryScout, _Gate
from agentic_librarian.series import compare, service
from agentic_librarian.series.service import SeriesRow

FIXTURES = Path(__file__).resolve().parents[1] / "data" / "series_live"
NOW = "2026-12-24T12:00:00+00:00"


def uid(n: int) -> str:
    return str(UUID(int=n))


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _replaying_hardcover(responses: list) -> tuple[md_scout.HardcoverScout, list]:
    """The real scout, answering from `responses` in order; what is left is returned too."""
    scout = md_scout.HardcoverScout(api_key="replayed")
    queue = list(responses)
    scout._make_request = lambda method, url, **kwargs: queue.pop(0)
    return scout, queue


NO_HITS = {"data": {"search": {"results": {"hits": []}}}}


def _about(work: sb.WorkRow, scout) -> sb.HardcoverAnswer:
    watch = sb._Paced(scout, 0.0, lambda seconds: None, lambda: 0.0)
    return sb.ask_hardcover_about(work, scout, watch, now=lambda: NOW)


# --- which book -------------------------------------------------------------------------------------


def test_a_recorded_book_in_two_series_is_found_with_hardcovers_own_id_and_both_links():
    fixture = _fixture("hardcover_guards_guards")
    scout, queue = _replaying_hardcover(fixture["hardcover_responses"])

    answer = _about(sb.WorkRow("Guards! Guards! (Discworld, #8)", ("Terry Pratchett",)), scout)

    assert queue == []  # the search and the book request, as the write path makes them
    assert (answer.status, answer.asked_author, answer.credits_asked) == (
        sb.FOUND,
        "Terry Pratchett",
        ("Terry Pratchett",),
    )
    assert answer.book_id == 446212
    assert answer.record_title == "Guards! Guards!"
    assert answer.contributors == ("Terry Pratchett",)
    assert [(link["series_id"], link["name"], link["position"]) for link in answer.series_links] == [
        (1018, "Discworld", 8),
        (11094, "Discworld - Ankh-Morpork City Watch", 1),
    ]
    assert answer.asked_at == NOW
    # Recorded as the scout gave it: it round-trips through the report unchanged.
    assert sb.HardcoverAnswer.from_json(json.loads(json.dumps(answer.to_json()))) == answer


def test_a_wrong_first_credit_does_not_starve_the_lookup_and_the_guard_still_judges_every_record():
    """GH #304: a publisher credited as Author. Asked under it alone, Hardcover's title
    search finds the book, which does not list that credit: since GH #230 the scout declines
    the hit (the guard would refuse it whole) and asks again with the credit's name, which
    no book of that title carries (answered here with no hits). Under the real author the
    first search holds the book and it is accepted."""
    fixture = _fixture("hardcover_the_perfect_marriage")
    search, book = fixture["hardcover_responses"]
    scout, queue = _replaying_hardcover([search, NO_HITS, search, book])
    work = sb.WorkRow("The Perfect Marriage", ("A Publishing Corporation", "Jeneva Rose"))

    answer = _about(work, scout)

    assert queue == []
    assert (answer.status, answer.asked_author, answer.book_id) == (sb.FOUND, "Jeneva Rose", 526732)
    assert answer.credits_asked == ("A Publishing Corporation", "Jeneva Rose")
    assert answer.detail == "A Publishing Corporation: no record"

    # With the wrong credit only, the work is not found, never linked.
    scout, queue = _replaying_hardcover([search, NO_HITS])
    alone = _about(sb.WorkRow("The Perfect Marriage", ("A Publishing Corporation",)), scout)
    assert queue == []
    assert (alone.status, alone.series_links, alone.book_id) == (sb.NO_RECORD, None, None)


def test_two_credits_that_lead_to_two_accepted_books_are_ambiguous_and_nothing_is_linked():
    """Hardcover holds "The Perfect Marriage" by Jeneva Rose and another book of that title
    by Adam Mitzner (both in the recorded search). A work credited to both names cannot be
    told to be either."""
    fixture = _fixture("hardcover_the_perfect_marriage")
    search, rose = fixture["hardcover_responses"]
    mitzner = copy.deepcopy(rose)
    mitzner["data"]["books"][0]["contributions"] = [{"author": {"name": "Adam Mitzner"}, "contribution": "Author"}]
    mitzner["data"]["books"][0]["book_series"] = []
    scout, queue = _replaying_hardcover([search, mitzner, search, rose])
    work = sb.WorkRow("The Perfect Marriage", ("Adam Mitzner", "Jeneva Rose"))

    answer = _about(work, scout)

    assert queue == []
    assert (answer.status, answer.series_links, answer.book_id, answer.asked_author) == (sb.AMBIGUOUS, None, None, "")
    assert answer.detail == (
        "the credits lead to different books (Adam Mitzner: book 537831, Jeneva Rose: book 526732)"
    )
    plan = sb.plan_backfill(
        sb.Catalog({uid(1): work}), sb.PlanInputs((sb.Answer(uid(1), work.title, work.authors, answer),))
    )
    assert plan.operations() == []
    assert [entry["status"] for entry in plan.report_only["hardcover_not_found"]] == [sb.AMBIGUOUS]


def test_co_authors_who_lead_to_the_same_book_are_one_answer():
    fixture = _fixture("hardcover_guards_guards")
    search, book = copy.deepcopy(fixture["hardcover_responses"])
    search["data"]["search"]["results"]["hits"][0]["document"]["author_names"] = ["Terry Pratchett", "Neil Gaiman"]
    book["data"]["books"][0]["contributions"] = [
        {"author": {"name": "Terry Pratchett"}, "contribution": "Author"},
        {"author": {"name": "Neil Gaiman"}, "contribution": "Author"},
    ]
    scout, queue = _replaying_hardcover([search, book, search, book])

    answer = _about(sb.WorkRow("Guards! Guards!", ("Neil Gaiman", "Terry Pratchett")), scout)

    assert queue == []
    assert (answer.status, answer.book_id, answer.asked_author) == (sb.FOUND, 446212, "Neil Gaiman")


def test_at_most_three_credits_are_asked_under():
    scout, queue = _replaying_hardcover([{"data": {"search": {"results": {"hits": []}}}}] * 3)
    work = sb.WorkRow("An Anthology", ("A", "B", "C", "D", "E"))

    answer = _about(work, scout)

    assert queue == []
    assert (answer.status, answer.credits_asked) == (sb.NO_RECORD, ("A", "B", "C"))
    assert answer.detail == "A: no record; B: no record; C: no record"


def _hit(book_id: int, title: str, authors: list[str], readers: int) -> dict:
    return {"document": {"id": book_id, "title": title, "author_names": authors, "users_read_count": readers}}


def _series_book(title: str, authors: list[str], series_id: int, series: str, position: int) -> dict:
    """A book answer in the shape Hardcover gives, in one series."""
    link = {
        "position": position,
        "details": str(position),
        "featured": True,
        "compilation": False,
        "series": {
            "id": series_id,
            "name": series,
            "books_count": 6,
            "primary_books_count": 6,
            "is_completed": True,
            "canonical_id": None,
            "canonical": None,
        },
    }
    contributions = [{"author": {"name": name}, "contribution": "Author"} for name in authors]
    return {
        "data": {"books": [{"title": title, "contributions": contributions, "editions": [], "book_series": [link]}]}
    }


def test_a_same_titled_record_that_lists_no_contributor_is_refused_and_nothing_is_linked():
    """PR #319 review, the high finding. Hardcover holds "Legacy" by Nora Roberts, by James
    Kerr, and one "Legacy" that lists NO contributor and sits at #4 of another author's
    series. Asked under an author Hardcover does not list, the scout picks the record with no
    contributor (nobody listed ranks above somebody else), and the guard accepts a direct
    title match when no contributor is there to contradict it. For a book a reader has just
    looked up that leniency finds the book; for a backfill it writes another book's series."""
    hits = [
        _hit(11, "Legacy", ["Nora Roberts"], 9000),
        _hit(12, "Legacy", [], 3),
        _hit(13, "Legacy", ["James Kerr"], 500),
    ]
    # `found`: the page holds every match, so the scout asks no second search (GH #230).
    search = {"data": {"search": {"results": {"hits": hits, "found": len(hits)}}}}
    scout, queue = _replaying_hardcover([search, _series_book("Legacy", [], 900, "Someone Else's Saga", 4)])
    work = sb.WorkRow("Legacy", ("An Indie Author",))

    answer = _about(work, scout)

    assert queue == []
    assert (answer.status, answer.series_links, answer.book_id, answer.contributors) == (sb.REFUSED, None, None, ())
    assert answer.detail == (
        "An Indie Author: author: the record lists no contributor, so nothing confirms it is this author's book"
    )
    plan = sb.plan_backfill(
        sb.Catalog({uid(1): work}), sb.PlanInputs((sb.Answer(uid(1), work.title, work.authors, answer),))
    )
    assert plan.operations() == []
    assert [entry["status"] for entry in plan.report_only["hardcover_not_found"]] == [sb.REFUSED]


def test_the_records_contributors_are_kept_and_the_credit_asked_under_is_among_them():
    hits = [_hit(11, "Legacy", ["Nora Roberts"], 9000), _hit(13, "Legacy", ["James Kerr", "A Co-Author"], 500)]
    search = {"data": {"search": {"results": {"hits": hits}}}}
    book = _series_book("Legacy", ["James Kerr", "A Co-Author"], 901, "Winning Teams", 1)
    scout, _queue = _replaying_hardcover([search, book])

    answer = _about(sb.WorkRow("Legacy", ("James Kerr",)), scout)

    assert (answer.status, answer.book_id, answer.asked_author) == (sb.FOUND, 13, "James Kerr")
    assert answer.contributors == ("James Kerr", "A Co-Author")
    assert sb.HardcoverAnswer.from_json(json.loads(json.dumps(answer.to_json()))) == answer


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"data": {"search": {"results": {"hits": []}}}}, sb.NO_RECORD),  # an answered search that found nothing
        ({"data": {"search": None}}, sb.FAILED),
        ({"data": {"search": {"results": None}}}, sb.FAILED),
        ({"data": {"search": {"results": {"error": "search unavailable"}}}}, sb.FAILED),
        ({"data": {"search": {"results": {"hits": None}}}}, sb.FAILED),
    ],
    ids=["no_hits", "search_null", "results_null", "results_error", "hits_null"],
)
def test_a_search_that_answers_without_a_list_of_hits_is_failed_never_no_record(body, status):
    """PR #319 review: while Hardcover's search is degraded it can answer HTTP 200 with no
    `errors` and no hits list. Kept as `no_record`, a labelled work would be linked from its
    label alone and never asked about again."""
    scout, _queue = _replaying_hardcover([body])

    answer = _about(sb.WorkRow("Unsouled (Cradle, #1)", ("Will Wight",)), scout)

    assert answer.status == status
    if status == sb.FAILED:
        assert answer.detail == "Hardcover refused a request (the search answered without a list of hits)"


class _RecoveringScout:
    """A scout whose book request is refused once and whose own retry then succeeds WITH the
    series links (what the Hardcover scout does when only a newer part of its query is
    refused, PR #318)."""

    catalog_record = True
    source_name = "HardcoverScout"

    def __init__(self, book_answers: list[dict], record: dict):
        self._book_answers = list(book_answers)
        self._record = record

    def _make_request(self, method, url, **kwargs):
        if "search(" in kwargs["json"]["query"]:
            return {
                "data": {"search": {"results": {"hits": [_hit(446212, "Guards! Guards!", ["Terry Pratchett"], 9)]}}}
            }
        return self._book_answers.pop(0)

    def search(self, title, author, *, format):
        self._make_request("POST", "graphql", json={"query": "query { search(query: $q) { results } }"})
        while self._book_answers:
            answer = self._make_request("POST", "graphql", json={"query": "query { books(where: {}) { title } }"})
            if isinstance(answer.get("data", {}).get("books"), list):
                return dict(self._record)
        return {}


def test_a_refused_part_of_the_book_request_does_not_fail_an_answer_the_scout_recovered_whole():
    record = {
        "title": "Guards! Guards!",
        "contributors": [{"name": "Terry Pratchett", "role": "Author"}],
        "series_links": [_link(1018, "Discworld", 8)],
        "hardcover_book_id": 446212,
        "direct_candidate": True,
    }
    work = sb.WorkRow("Guards! Guards!", ("Terry Pratchett",))
    refused = {"errors": [{"message": "field 'unlabelled_editions' not found in type: 'books'"}]}

    recovered = _about(work, _RecoveringScout([refused, {"data": {"books": [{}]}}], record))

    assert (recovered.status, recovered.book_id) == (sb.FOUND, 446212)
    assert [link["name"] for link in recovered.series_links] == ["Discworld"]
    assert recovered.detail == (
        "Terry Pratchett: a part of the book request was refused and the scout's retry answered "
        "(field 'unlabelled_editions' not found in type: 'books')"
    )

    # The same refusal with a retry that comes back WITHOUT the series links is no answer.
    without = _about(work, _RecoveringScout([refused, {"data": {"books": [{}]}}], {**record, "series_links": None}))
    assert (without.status, without.series_links) == (sb.FAILED, None)
    # And one the scout could not recover at all is no answer either, never "no record".
    lost = _about(work, _RecoveringScout([refused, refused], record))
    assert (lost.status, lost.detail[:27]) == (sb.FAILED, "Hardcover refused a request")


def test_a_request_that_fails_is_failed_never_no_record():
    scout, _queue = _replaying_hardcover([{}])  # what the scout's request seam returns for a 401, a 5xx, a timeout

    answer = _about(sb.WorkRow("Unsouled (Cradle, #1)", ("Will Wight",)), scout)

    assert (answer.status, answer.series_links) == (sb.FAILED, None)
    assert answer.detail.startswith("SourceUnavailableError: Hardcover did not answer")


GRAPHQL_ERROR = {"errors": [{"message": "query execution timed out"}]}


@pytest.mark.parametrize(
    "responses",
    [
        [GRAPHQL_ERROR],  # the search itself
        [{"data": None, "errors": [{"message": "query execution timed out"}]}],
        ["search", GRAPHQL_ERROR, GRAPHQL_ERROR, GRAPHQL_ERROR],  # the book request and both of its retries
        [{"data": None}],  # an answer with no data and no reason
    ],
    ids=["the_search", "the_search_with_null_data", "the_book_request_twice", "null_data"],
)
def test_a_request_hardcover_answers_with_errors_is_failed_never_no_record(responses):
    """Hardcover answers a query it could not run with HTTP 200 and `errors`. The scout logs
    that and carries on with no data, which a lookup reads as "no such book" (PR #319 review).
    Here that would link the work from its label alone, without Hardcover's vote, and keep
    the wrong answer in the checkpoint for good."""
    search = _fixture("hardcover_guards_guards")["hardcover_responses"][0]
    scout, queue = _replaying_hardcover([search if response == "search" else response for response in responses])

    answer = _about(sb.WorkRow("Guards! Guards! (Discworld, #8)", ("Terry Pratchett",)), scout)

    assert queue == []
    assert (answer.status, answer.series_links, answer.book_id) == (sb.FAILED, None, None)
    assert answer.detail.startswith("Hardcover refused a request")
    if any(isinstance(response, dict) and response.get("errors") for response in responses):
        assert "query execution timed out" in answer.detail


def test_an_error_under_a_later_credit_fails_the_whole_answer():
    """The first credit's record was accepted; the second credit's lookup errored. Whether
    the two would have been one book is not known, so the work is not linked on the first."""
    fixture = _fixture("hardcover_the_perfect_marriage")
    scout, queue = _replaying_hardcover([*fixture["hardcover_responses"], GRAPHQL_ERROR])

    answer = _about(sb.WorkRow("The Perfect Marriage", ("Jeneva Rose", "Zed Coauthor")), scout)

    assert queue == []
    assert (answer.status, answer.asked_author, answer.series_links) == (sb.FAILED, "", None)


def _refusing(part: str | None, *, title_only_as_alias: bool = False) -> tuple[md_scout.HardcoverScout, list[str]]:
    """The real scout against a Hardcover that refuses every book request whose query asks
    for `part` (None: refuses none; "": refuses all) and answers the rest from the recording
    of "Guards! Guards!". `title_only_as_alias`: the hit carries that title only among its
    alternative titles. Returns the scout and the queries it sent."""
    search, book = _fixture("hardcover_guards_guards")["hardcover_responses"]
    if title_only_as_alias:
        search = copy.deepcopy(search)
        for hit in search["data"]["search"]["results"]["hits"]:
            if hit["document"]["title"] == "Guards! Guards!":
                hit["document"]["title"] = "Guards! Guards! The Play"
                hit["document"]["alternative_titles"] = ["Guards! Guards!"]
    scout = md_scout.HardcoverScout(api_key="replayed")
    sent: list[str] = []

    def answer(method, url, **kwargs):
        query = kwargs["json"]["query"]
        sent.append(query)
        if "search(" in query:
            return search
        if part is not None and part in query:
            return {"errors": [{"message": f"field '{part or 'books'}' not found in type: 'books'"}]}
        if "book_series" not in query:
            without = copy.deepcopy(book)
            del without["data"]["books"][0]["book_series"]
            return without
        return book

    scout._make_request = answer
    return scout, sent


def test_hardcover_refusing_only_the_newest_part_of_the_book_request_fails_no_work():
    """PR #318 added a part to the book request (the editions with no language) and a retry
    without it. If Hardcover ever refuses that part, the scout's own retry still brings the
    record back with its series links: that is an answer. Read as a failure, every work in
    the catalog would fail and no report could be written."""
    scout, sent = _refusing("unlabelled_editions")

    answer = _about(sb.WorkRow("Guards! Guards!", ("Terry Pratchett",)), scout)

    assert (answer.status, answer.book_id) == (sb.FOUND, 446212)
    assert [link["name"] for link in answer.series_links] == ["Discworld", "Discworld - Ankh-Morpork City Watch"]
    assert len(sent) == 3  # the search, the refused request, the retry without that part
    assert "unlabelled_editions" in sent[1] and "unlabelled_editions" not in sent[2] and "book_series" in sent[2]
    assert answer.detail.startswith(
        "Terry Pratchett: a part of the book request was refused and the scout's retry answered"
    )


@pytest.mark.parametrize("part", ["book_series", ""], ids=["the_series_part", "every_book_request"])
def test_a_refusal_the_scout_cannot_recover_the_series_links_from_is_still_a_failure(part):
    scout, sent = _refusing(part)

    answer = _about(sb.WorkRow("Guards! Guards!", ("Terry Pratchett",)), scout)

    assert (answer.status, answer.series_links, answer.book_id) == (sb.FAILED, None, None)
    assert answer.detail.startswith("Hardcover refused a request (field ")
    # The scout's whole chain was tried: with every part, without the newest, without series.
    assert len(sent) == 1 + 3


def test_the_request_budget_counts_a_credit_at_the_scouts_real_worst_case():
    """The budget stops BEFORE a work whose worst case would pass it. The worst case is the
    scout's own chain: two searches (GH #230: the first page does not hold the book by its
    own title, here only by an alternative title) and the book request with its two retries.
    This fails when that chain grows and the constant does not."""
    scout, sent = _refusing("", title_only_as_alias=True)
    _about(sb.WorkRow("Guards! Guards!", ("Terry Pratchett",)), scout)
    assert sum("search(" in query for query in sent) == 2
    assert len(sent) == sb.WORST_REQUESTS_PER_CREDIT == 5


def test_a_source_stands_behind_a_credit_by_the_write_paths_own_rule():
    """One rule, in one place: `ScoutManager.supporting` (GH #304). A record stands behind a
    credit when the guard accepts it AND it lists that name."""
    scout = md_scout.HardcoverScout(api_key="replayed")
    listed = {"title": "Legacy", "contributors": [{"name": "James Kerr", "role": "Author"}]}
    nobody = {"title": "Legacy", "contributors": []}
    another = {"title": "Another Book", "contributors": [{"name": "James Kerr", "role": "Author"}]}

    assert sb.why_not_this_book(scout, listed, title="Legacy", credit="James Kerr") is None
    assert sb.why_not_this_book(scout, nobody, title="Legacy", credit="James Kerr") == sb.NOBODY_LISTED
    assert sb.why_not_this_book(scout, another, title="Legacy", credit="James Kerr") == "title: it is another book's"
    assert sb.why_not_this_book(scout, listed, title="Legacy", credit="Nora Roberts") == (
        "author: the title matches but none of the record's contributors is the author"
    )
    manager = md_scout.ScoutManager()
    for record, stands in ((listed, True), (nobody, False), (another, False)):
        assert bool(manager.supporting([(scout, record)], title="Legacy", author="James Kerr")) is stands


@pytest.mark.parametrize(
    ("book_answer", "status"),
    [
        ({"data": {"books": []}}, sb.NO_RECORD),  # an answered request: Hardcover has no such book
        ({"data": {}}, sb.FAILED),
        ({"data": {"books": None}}, sb.FAILED),
        ({"data": {"books": {"error": "unavailable"}}}, sb.FAILED),
    ],
    ids=["no_books", "no_books_key", "books_null", "books_not_a_list"],
)
def test_a_book_request_that_answers_without_a_list_of_books_is_failed_never_no_record(book_answer, status):
    """PR #319's second review: the book request's side of the degraded-search rule. With no
    `errors` and no list of books, the scout tries its thinner requests and then answers
    "nothing", which was kept as `no_record` for good."""
    search = _fixture("hardcover_guards_guards")["hardcover_responses"][0]
    scout = md_scout.HardcoverScout(api_key="replayed")
    scout._make_request = lambda method, url, **kwargs: search if "search(" in kwargs["json"]["query"] else book_answer

    answer = _about(sb.WorkRow("Guards! Guards! (Discworld, #8)", ("Terry Pratchett",)), scout)

    assert answer.status == status
    if status == sb.FAILED and not isinstance(book_answer["data"].get("books"), dict):
        assert answer.detail == "Hardcover refused a request (the book request answered without a list of books)"
    # (For a `books` that is some other object the scout itself raises; that is a failure too.)


def test_a_credit_written_with_other_initials_is_the_same_author_to_the_backfill():
    """The guard's author rule now knows persist's author-row spelling rule (GH #285), so a
    stored "C.G. Drews" is behind Hardcover's "CG Drews"; "Jo Walton" is still not behind
    "J. O. Walton"."""
    scout = md_scout.HardcoverScout(api_key="replayed")

    def record(name: str) -> dict:
        return {"title": "The Boy Who Steals Houses", "contributors": [{"name": name, "role": "Author"}]}

    title = "The Boy Who Steals Houses"
    assert sb.why_not_this_book(scout, record("CG Drews"), title=title, credit="C.G. Drews") is None
    assert sb.why_not_this_book(scout, record("J. O. Walton"), title=title, credit="Jo Walton") == (
        "author: the title matches but none of the record's contributors is the author"
    )


def test_an_answer_without_the_series_part_is_failed_not_a_record_that_lists_no_series():
    """Hardcover refuses the series part of the book request, and the scout asks again
    without it: the record then says nothing about series. Read as "lists none", every
    labelled work would be linked from its label alone."""
    fixture = _fixture("hardcover_guards_guards")
    search, book = copy.deepcopy(fixture["hardcover_responses"])
    del book["data"]["books"][0]["book_series"]
    refused = {"errors": [{"message": "field 'book_series' not found in type: 'books'"}]}
    scout, queue = _replaying_hardcover([search, refused, book])

    answer = _about(sb.WorkRow("Guards! Guards!", ("Terry Pratchett",)), scout)

    assert queue == []
    assert answer.status == sb.FAILED
    assert answer.detail == ("Hardcover refused a request (field 'book_series' not found in type: 'books')")

    # The same record with no error to explain it (the block simply missing): still no answer.
    scout, queue = _replaying_hardcover([search, book])
    silent = _about(sb.WorkRow("Guards! Guards!", ("Terry Pratchett",)), scout)
    assert (silent.status, silent.detail) == (sb.FAILED, "Hardcover answered without the series part of the request")


# --- bounded -----------------------------------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 3))
        self.now += seconds


class FakeHardcover:
    """Answers like `HardcoverScout.search`: two requests a credit, and a record the guard
    accepts for a title it knows. `answers` maps a title to (book id, [series links]), to
    None for no record, or to an exception to raise."""

    catalog_record = True
    source_name = "HardcoverScout"

    def __init__(self, answers: dict, probe=None) -> None:
        self.answers = answers
        self.asked: list[tuple[str, str, str]] = []
        self.requests = 0
        self._probe = probe or (lambda: None)

    def _make_request(self, method, url, **kwargs):
        self._probe()
        self.requests += 1
        return {}

    def search(self, title, author, *, format):
        self._make_request("POST", "search")
        self.asked.append((title, author, format))
        given = self.answers.get(title)
        if isinstance(given, Exception):
            raise given
        if given is None:
            return {}
        self._make_request("POST", "book")
        book_id, links = given
        return {
            "title": title.split(" (")[0],
            "contributors": [{"name": author, "role": "Author"}],
            "series_links": links,
            "hardcover_book_id": book_id,
            "direct_candidate": True,
        }


def _link(series_id: int, name: str, position) -> dict:
    return {
        "series_id": series_id,
        "name": name,
        "position": position,
        "details": None if position is None else str(position),
        "compilation": False,
        "featured": False,
        "books_count": None,
        "primary_books_count": None,
        "is_completed": None,
    }


WORKS = {
    uid(1): sb.WorkRow("Unsouled (Cradle, #1)", ("Will Wight",)),
    uid(2): sb.WorkRow("Soulsmith (Cradle, #3)", ("Will Wight",)),  # the label disagrees: Hardcover says 2
    uid(3): sb.WorkRow("Guards! Guards!", ("Terry Pratchett",)),
    uid(4): sb.WorkRow("A Web Serial (Tide Tales, #2)", ("Mara Ellison",)),  # Hardcover does not know it
    uid(5): sb.WorkRow("An Anthology", ()),  # no Author credit: never asked about
}
HARDCOVER = {
    "Unsouled (Cradle, #1)": (501, [_link(2001, "Cradle", 1)]),
    "Soulsmith (Cradle, #3)": (502, [_link(2001, "Cradle", 2)]),
    "Guards! Guards!": (446212, [_link(1018, "Discworld", 8), _link(11094, "Discworld - Ankh-Morpork City Watch", 1)]),
    "A Web Serial (Tide Tales, #2)": None,
}


def _ask(works, scout, **kwargs):
    clock = _Clock()
    answers: dict[str, sb.HardcoverAnswer] = {}
    outcome = sb.ask_hardcover(
        works,
        scout,
        on_answer=lambda work_id, work, answer: answers.__setitem__(work_id, answer),
        sleep=clock.sleep,
        clock=clock,
        progress=lambda line: None,
        **kwargs,
    )
    return outcome, answers, clock


def test_hardcover_is_asked_in_work_order_paced_counted_and_every_answer_handed_on_at_once():
    askable = {work_id: work for work_id, work in WORKS.items() if work.authors}
    scout = FakeHardcover(HARDCOVER)

    outcome, answers, clock = _ask(askable, scout, interval=1.2)

    assert [title for title, _author, _format in scout.asked] == [askable[w].title for w in sorted(askable)]
    assert {fmt for _title, _author, fmt in scout.asked} == {"ebook"}
    assert outcome == sb.AskOutcome(asked=4, requests=7, stopped=None)  # two a found work, one for no record
    assert clock.slept == [1.2] * 6  # every request but the first waits its turn
    assert {work_id: answer.status for work_id, answer in answers.items()} == {
        uid(1): sb.FOUND,
        uid(2): sb.FOUND,
        uid(3): sb.FOUND,
        uid(4): sb.NO_RECORD,
    }


def test_the_run_stops_before_a_work_whose_worst_case_would_pass_the_request_budget():
    askable = {work_id: work for work_id, work in WORKS.items() if work.authors}
    scout = FakeHardcover(HARDCOVER)

    # Two works cost four requests; a third could cost five more (two searches, the book
    # request and its two retries): 9 would pass 7.
    outcome, answers, _clock = _ask(askable, scout, interval=0, max_requests=7)

    assert sorted(answers) == [uid(1), uid(2)]
    assert (outcome.asked, outcome.requests) == (2, 4)
    assert outcome.stopped == "the request budget (--max-requests 7) is used up"
    assert scout.requests == 4  # nothing was sent past the stop


def test_the_run_stops_after_failures_in_a_row_and_a_success_starts_the_count_again():
    down = SourceUnavailableError("Hardcover did not answer (request failed, timed out or was refused)")
    works = {uid(n): sb.WorkRow(f"Book {n}", ("An Author",)) for n in range(1, 8)}
    answers_by_title = {f"Book {n}": down for n in range(1, 8)}
    answers_by_title["Book 2"] = (2, [])  # one success between failures
    scout = FakeHardcover(answers_by_title)

    outcome, answers, _clock = _ask(works, scout, interval=0, stop_after_failures=3)

    assert [answers[w].status for w in sorted(answers)] == [sb.FAILED, sb.FOUND, sb.FAILED, sb.FAILED, sb.FAILED]
    assert outcome.asked == 5
    assert outcome.stopped.startswith("Hardcover failed for 3 works in a row (last: SourceUnavailableError")
    assert len(scout.asked) == 5  # works 6 and 7 were never asked about


# --- Open Library: only for a disputed work ------------------------------------------------------------


class _Response:
    def __init__(self, status_code: int, body: dict):
        self.status_code = status_code
        self._body = body
        self.headers: dict = {}

    def json(self):
        return self._body


def _replaying_open_library(name: str) -> tuple[OpenLibraryScout, list]:
    """The real scout, answering from a recording; each request must be the recorded one."""
    scout = OpenLibraryScout(gate=_Gate(who=open_library.identity({}), min_interval=0.0))
    queue = list(_fixture(f"open_library_{name}")["responses"])

    def send(method, url, **kwargs):
        expected = queue.pop(0)
        assert (method, url.replace(open_library.BASE_URL, ""), kwargs.get("params")) == (
            "GET",
            expected["url"],
            expected["params"],
        )
        return _Response(expected["status"], expected["body"])

    scout._send = send
    return scout, queue


def _found(*links, author: str) -> sb.HardcoverAnswer:
    return sb.HardcoverAnswer(
        sb.FOUND, asked_author=author, credits_asked=(author,), book_id=1, series_links=tuple(links), asked_at=NOW
    )


def test_open_librarys_recorded_edition_text_settles_a_disputed_position():
    """The label says Cradle #3, Hardcover says #1; Open Library's edition reads "Cradle,
    Volume 1": two of three, the label is outvoted."""
    work = sb.WorkRow("Unsouled (Cradle, #3)", ("Will Wight",))
    hardcover = _found(_link(2001, "Cradle", 1), author="Will Wight")
    scout, queue = _replaying_open_library("unsouled")
    watch = sb._Watched(scout)

    answer = sb.ask_open_library_about(work, hardcover, scout, watch, now=lambda: NOW)

    assert queue == []
    assert (watch.requests, watch.failures) == (2, 0)  # the search and the editions; no subjects
    assert answer == sb.OpenLibraryAnswer(
        sb.FOUND,
        asked_author="Will Wight",
        record={"work_key": "/works/OL20781727W", "work": [], "editions": ["Cradle, Volume 1"]},
        subjects=None,
        failed_requests=0,
        asked_at=NOW,
    )
    assert sb.OpenLibraryAnswer.from_json(json.loads(json.dumps(answer.to_json()))) == answer
    decided, claims = sb.series_plan(sb.Answer(uid(1), work.title, work.authors, hardcover, answer))
    assert [ruling.outcome for ruling in decided.rulings] == [compare.LABEL_OUTVOTED]
    assert [(link.hardcover_series_id, link.position, link.source) for link in decided.links] == [
        (2001, Decimal("1"), "hardcover")
    ]
    assert [(claim.key, claim.position) for claim in claims] == [("cradle", Decimal("1"))]


def test_the_works_subjects_are_fetched_only_when_the_vote_wants_them():
    """The recorded work: its editions say "Mistborn", its subjects also "Mistborn Original
    Trilogy". The Hardcover answer here is made up (one series, another name) so that the
    label names a series nothing but the subjects speak to."""
    work = sb.WorkRow("The Final Empire (Mistborn Original Trilogy, #1)", ("Brandon Sanderson",))
    hardcover = _found(_link(7001, "The Cosmere", 4), author="Brandon Sanderson")
    scout, queue = _replaying_open_library("the_final_empire")
    watch = sb._Watched(scout)

    answer = sb.ask_open_library_about(work, hardcover, scout, watch, now=lambda: NOW)

    assert queue == []
    assert watch.requests == 3  # the search, the editions and the one work record
    assert [subject for subject in answer.subjects if subject.startswith("series:")] == [
        "series:The Mistborn Saga",
        "series:Mistborn Original Trilogy",
    ]
    decided, _claims = sb.series_plan(sb.Answer(uid(1), work.title, work.authors, hardcover, answer))
    assert [ruling.outcome for ruling in decided.rulings] == [compare.SECOND_NAME]
    assert [(link.name, link.source, link.agreed_with) for link in decided.links] == [
        ("The Cosmere", "hardcover", None),
        ("Mistborn Original Trilogy", "title_label", "open_library"),
    ]

    # The same work with a label its editions DO speak to: no third request.
    scout, queue = _replaying_open_library("the_final_empire")
    watch = sb._Watched(scout)
    labelled = sb.WorkRow("The Final Empire (Mistborn, #1)", ("Brandon Sanderson",))
    again = sb.ask_open_library_about(labelled, hardcover, scout, watch, now=lambda: NOW)
    assert (watch.requests, again.subjects, len(queue)) == (2, None, 1)


class FakeOpenLibrary:
    """Answers like `OpenLibraryScout`: its search swallows a failed request and returns
    nothing. `answers` maps a title to an `open_library_series` record, to None for no
    record, or to an exception its request seam raises."""

    catalog_record = True
    source_name = "OpenLibraryScout"

    def __init__(self, answers: dict, probe=None) -> None:
        self.answers = answers
        self.asked: list[tuple[str, str]] = []
        self.subjects_asked: list[str] = []
        self._probe = probe or (lambda: None)

    def _fetch_json(self, method, url, **kwargs):
        self._probe()
        given = self.answers.get(url)
        if isinstance(given, Exception):
            raise given
        return given

    def search(self, title, author, *, format):
        self.asked.append((title, author))
        try:
            record = self._fetch_json("GET", title)
        except SourceUnavailableError:
            return {}
        if record is None:
            return {}
        return {
            "title": title.split(" (")[0],
            "contributors": [{"name": author, "role": "Author"}],
            "open_library_series": record,
            "direct_candidate": True,
        }

    def work_subjects(self, work_key):
        self.subjects_asked.append(work_key)
        return list(self._fetch_json("GET", work_key) or [])


def _ask_open_library(disputed: dict, scout):
    clock = _Clock()
    answers: dict[str, sb.OpenLibraryAnswer] = {}
    outcome = sb.ask_open_library(
        disputed,
        scout,
        on_answer=lambda work_id, work, answer: answers.__setitem__(work_id, answer),
        sleep=clock.sleep,
        progress=lambda line: None,
    )
    return outcome, answers, clock


def _disputed(*numbers: int) -> dict:
    return {
        uid(n): (
            sb.WorkRow(f"Book {n} (Cradle, #9)", ("Will Wight",)),
            _found(_link(2001, "Cradle", n), author="Will Wight"),
        )
        for n in numbers
    }


@pytest.mark.parametrize(
    ("given", "status", "failed"),
    [
        ({"work_key": "/works/OL1W", "work": [], "editions": []}, sb.FOUND, 0),
        (None, sb.NO_RECORD, 0),
        (SourceUnavailableError("OpenLibraryScout: HTTP 503"), sb.FAILED, 1),
        (SourceSkippedError("OpenLibraryScout: paused for 20s more"), sb.FAILED, 1),
    ],
    ids=["found", "no_record", "failed", "not_sent"],
)
def test_a_failed_or_unsent_open_library_request_is_failed_never_no_record(given, status, failed):
    disputed = _disputed(1)
    scout = FakeOpenLibrary({"Book 1 (Cradle, #9)": given})

    _outcome, answers, _clock = _ask_open_library(disputed, scout)

    assert (answers[uid(1)].status, answers[uid(1)].failed_requests) == (status, failed)
    assert scout.asked == [("Book 1 (Cradle, #9)", "Will Wight")]  # under the credit Hardcover's record was found under


def test_open_library_is_given_time_after_a_failure_and_left_alone_after_three_in_a_row():
    disputed = _disputed(1, 2, 3, 4, 5, 6)
    down = SourceUnavailableError("OpenLibraryScout: HTTP 503")
    record = {"work_key": "/works/OL1W", "work": [{"name": "Cradle", "position": "9"}], "editions": []}
    scout = FakeOpenLibrary(
        {
            "Book 1 (Cradle, #9)": down,
            "Book 2 (Cradle, #9)": record,
            **{f"Book {n} (Cradle, #9)": down for n in (3, 4, 5, 6)},
        }
    )

    outcome, answers, clock = _ask_open_library(disputed, scout)

    assert sorted(answers) == [uid(1), uid(2), uid(3), uid(4), uid(5)]  # the sixth was never asked about
    assert outcome.stopped == "Open Library failed for 3 works in a row"
    # The scout's gate pauses itself after a failure; the run waits that out, except before stopping.
    assert clock.slept == [open_library.FAILURE_PAUSE_SECONDS + 1] * 3


def test_a_record_the_guard_refuses_is_refused_and_says_nothing():
    disputed = {
        uid(1): (
            sb.WorkRow("Soulsmith (Cradle, #3)", ("Will Wight",)),
            _found(_link(2001, "Cradle", 2), author="Will Wight"),
        )
    }

    class AnotherBook(FakeOpenLibrary):
        def search(self, title, author, *, format):
            return {"title": "A Different Book", "contributors": [{"name": author}], "open_library_series": {}}

    _outcome, answers, _clock = _ask_open_library(disputed, AnotherBook({}))

    assert (answers[uid(1)].status, answers[uid(1)].record) == (sb.REFUSED, None)
    assert answers[uid(1)].detail == "title: it is another book's"


def test_an_open_library_record_that_lists_no_author_is_refused_and_casts_no_vote():
    """The third voice of the vote is held to the same rule as Hardcover's record: a title
    match with nobody listed confirms nothing."""
    disputed = {
        uid(1): (
            sb.WorkRow("Soulsmith (Cradle, #3)", ("Will Wight",)),
            _found(_link(2001, "Cradle", 2), author="Will Wight"),
        )
    }

    class Anonymous(FakeOpenLibrary):
        def search(self, title, author, *, format):
            record = {"work_key": "/works/OL2W", "work": [{"name": "Cradle", "position": "3"}], "editions": []}
            return {"title": "Soulsmith", "contributors": [], "open_library_series": record, "direct_candidate": True}

    _outcome, answers, _clock = _ask_open_library(disputed, Anonymous({}))

    assert (answers[uid(1)].status, answers[uid(1)].record) == (sb.REFUSED, None)
    assert answers[uid(1)].detail == (
        "author: the record lists no contributor, so nothing confirms it is this author's book"
    )


# --- the checkpoint --------------------------------------------------------------------------------------

DATABASE = "localhost:5432/catalog"


def test_answers_are_kept_line_by_line_and_read_back_by_a_later_run(tmp_path):
    path = tmp_path / "reports" / "answers.jsonl"
    work = WORKS[uid(1)]
    answer = _found(_link(2001, "Cradle", 1), author="Will Wight")
    second = sb.OpenLibraryAnswer(sb.NO_RECORD, asked_author="Will Wight", asked_at=NOW)

    first = sb.Checkpoint.open(str(path), DATABASE)
    first.add_hardcover(uid(1), work, answer)
    first.add_open_library(uid(1), work, second)

    lines = path.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0]) == {"tool": sb.TOOL_NAME, "checkpoint_version": 1, "database": DATABASE}
    assert [json.loads(line)["source"] for line in lines[1:]] == ["hardcover", "open_library"]
    assert json.loads(lines[1])["title"] == work.title
    later = sb.Checkpoint.open(str(path), DATABASE)
    assert later.hardcover(uid(1), work) == answer
    assert later.open_library(uid(1), work, answer) == second
    assert later.hardcover(uid(2), WORKS[uid(2)]) is None


def test_a_kept_answer_is_used_only_for_the_question_it_answered(tmp_path):
    checkpoint = sb.Checkpoint.open(str(tmp_path / "answers.jsonl"), DATABASE)
    work = WORKS[uid(1)]
    answer = _found(_link(2001, "Cradle", 1), author="Will Wight")
    checkpoint.add_hardcover(uid(1), work, answer)
    checkpoint.add_open_library(uid(1), work, sb.OpenLibraryAnswer(sb.NO_RECORD, asked_author="Will Wight"))

    retitled = sb.WorkRow("Soulsmith", work.authors)
    recredited = sb.WorkRow(work.title, ("Will Wight", "A New Credit"))
    assert checkpoint.hardcover(uid(1), retitled) is None
    assert checkpoint.hardcover(uid(1), recredited) is None
    # Open Library was asked under the credit Hardcover's record was found under.
    other_credit = _found(_link(2001, "Cradle", 1), author="A New Credit")
    assert checkpoint.open_library(uid(1), work, other_credit) is None
    assert checkpoint.open_library_as_kept(uid(1), work, other_credit) is None
    assert checkpoint.open_library(uid(1), retitled, answer) is None


def test_a_kept_answer_outlives_the_series_label_of_the_title_it_was_asked_for(tmp_path):
    """The retitle (ADR-129) changes a quarter of the catalog's titles. Every source is searched without the
    label, so each answer is still the answer: asked again, they would cost 40 minutes of requests."""
    checkpoint = sb.Checkpoint.open(str(tmp_path / "answers.jsonl"), DATABASE)
    authors = ("Will Wight",)
    answer = _found(_link(2001, "Cradle", 1), author="Will Wight")
    second = sb.OpenLibraryAnswer(sb.NO_RECORD, asked_author="Will Wight")

    def kept(asked: str, now: str) -> bool:
        checkpoint.add_hardcover(uid(1), sb.WorkRow(asked, authors), answer)
        checkpoint.add_open_library(uid(1), sb.WorkRow(asked, authors), second)
        work = sb.WorkRow(now, authors)
        found = checkpoint.hardcover(uid(1), work)
        assert (found is None) == (checkpoint.open_library(uid(1), work, answer) is None)
        return found == answer

    assert kept("Unsouled  (Cradle, #1)", "Unsouled")
    assert kept("Un\u2122souled (Cradle, #1)", "Un\u2122souled")  # the label is read from a form with "TM"
    assert kept("Unsouled ", "Unsouled")
    assert not kept("Unsouled", "Unsouled (Cradle, #1)")  # a label nobody has asked about
    assert not kept("Unsouled (Cradle, #1)", "Unsouled (Cradle, #2)")
    assert not kept("Mistborn (Mistborn, #1)", "The Final Empire")  # another title is another question
    assert not kept("Saga (Saga, #2)", "Saga")


def test_a_failure_is_kept_for_the_record_and_never_as_the_answer(tmp_path):
    checkpoint = sb.Checkpoint.open(str(tmp_path / "answers.jsonl"), DATABASE)
    work = sb.WorkRow("Midnight Riot (Rivers of London, #1)", ("Ben Aaronovitch",))
    failed = sb.HardcoverAnswer(sb.FAILED, credits_asked=("Ben Aaronovitch",), detail="no answer")
    checkpoint.add_hardcover(uid(1), work, failed)
    assert checkpoint.hardcover(uid(1), work) is None
    assert checkpoint.hardcover_as_kept(uid(1), work) == failed

    # Asked again, the later line is the answer.
    answer = _found(_link(3001, "Peter Grant", 1), author="Ben Aaronovitch")
    checkpoint.add_hardcover(uid(1), work, answer)
    reopened = sb.Checkpoint.open(str(checkpoint.path), DATABASE)
    assert reopened.hardcover(uid(1), work) == answer

    silent = {"work_key": "/works/OL1W", "work": [], "editions": []}
    for unfinished in (
        sb.OpenLibraryAnswer(sb.FAILED, asked_author="Ben Aaronovitch", failed_requests=1),
        sb.OpenLibraryAnswer(
            sb.FOUND, asked_author="Ben Aaronovitch", record={**silent, "editions": None}, failed_requests=1
        ),
        # Its subjects are wanted (the label names a series nothing else speaks to) and were not read.
        sb.OpenLibraryAnswer(sb.FOUND, asked_author="Ben Aaronovitch", record=silent, subjects=None),
    ):
        reopened.add_open_library(uid(1), work, unfinished)
        assert reopened.open_library(uid(1), work, answer) is None
        assert reopened.open_library_as_kept(uid(1), work, answer) == unfinished
    read = sb.OpenLibraryAnswer(sb.FOUND, asked_author="Ben Aaronovitch", record=silent, subjects=("Fiction",))
    reopened.add_open_library(uid(1), work, read)
    assert reopened.open_library(uid(1), work, answer) == read


def test_a_line_torn_by_a_crash_is_cut_off_and_the_next_answer_starts_clean(tmp_path):
    path = tmp_path / "answers.jsonl"
    checkpoint = sb.Checkpoint.open(str(path), DATABASE)
    answer = _found(_link(2001, "Cradle", 1), author="Will Wight")
    checkpoint.add_hardcover(uid(1), WORKS[uid(1)], answer)
    whole = path.read_bytes()
    path.write_bytes(whole + b'{"source": "hardcover", "work_id": "0000')  # the process died mid-write

    reopened = sb.Checkpoint.open(str(path), DATABASE)

    assert path.read_bytes() == whole
    assert reopened.hardcover(uid(1), WORKS[uid(1)]) == answer
    reopened.add_hardcover(uid(2), WORKS[uid(2)], answer)
    assert sb.Checkpoint.open(str(path), DATABASE).hardcover(uid(2), WORKS[uid(2)]) == answer


@pytest.mark.parametrize(
    "content",
    [
        '{"tool": "narrator-repair-193-236"}\n',
        json.dumps({"tool": sb.TOOL_NAME, "checkpoint_version": 1, "database": "prod:5432/librarian"}) + "\n",
        "not json at all\n",
        '{"tool": "series-links-backfill-300", "checkpoint_version": 1',  # one torn line and nothing else
        "",
    ],
    ids=["another_tools_file", "another_database", "not_json", "a_torn_header", "empty"],
)
def test_a_file_that_is_not_this_runs_checkpoint_is_refused_and_left_untouched(tmp_path, content):
    path = tmp_path / "answers.jsonl"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(RepairRefusedError, match="is not this tool's checkpoint for"):
        sb.Checkpoint.open(str(path), DATABASE)

    assert path.read_text(encoding="utf-8") == content


def test_a_crash_inside_a_multibyte_character_leaves_a_checkpoint_that_still_opens(tmp_path):
    """PR #319 review: the torn tail was cut after decoding the whole file, so a write that
    died between the two bytes of an accented letter made the file undecodable and every
    kept answer unusable."""
    path = tmp_path / "answers.jsonl"
    checkpoint = sb.Checkpoint.open(str(path), DATABASE)
    work = sb.WorkRow("Pokémon Adventures", ("Hidenori Kusaka",))
    kept = sb.HardcoverAnswer(sb.NO_RECORD, credits_asked=work.authors)
    checkpoint.add_hardcover(uid(1), work, kept)
    whole = path.read_bytes()
    line = json.dumps({"source": "hardcover", "work_id": uid(2), "title": "Pokémon"}, ensure_ascii=False).encode(
        "utf-8"
    )
    accent = "é".encode()
    path.write_bytes(whole + line[: line.index(accent) + 1])  # the first byte of the two

    reopened = sb.Checkpoint.open(str(path), DATABASE)

    assert path.read_bytes() == whole
    assert reopened.hardcover(uid(1), work) == kept


def test_a_rehearsals_answers_are_used_for_another_database_only_when_the_operator_names_it(tmp_path):
    """The rehearsal runs against a local copy of prod: the same works under the same ids.
    Its answers would cost the same requests again; the operator may carry them over."""
    path = tmp_path / "answers.jsonl"
    answer = _found(_link(2001, "Cradle", 1), author="Will Wight")
    sb.Checkpoint.open(str(path), "localhost:5432/rehearsal").add_hardcover(uid(1), WORKS[uid(1)], answer)
    before = path.read_bytes()

    with pytest.raises(RepairRefusedError, match="--accept-checkpoint-database"):
        sb.Checkpoint.open(str(path), DATABASE)
    with pytest.raises(RepairRefusedError, match="is not this tool's checkpoint"):
        sb.Checkpoint.open(str(path), DATABASE, accept_database="localhost:5432/another")
    assert path.read_bytes() == before

    carried = sb.Checkpoint.open(str(path), DATABASE, accept_database="localhost:5432/rehearsal")
    assert carried.database == "localhost:5432/rehearsal"
    assert carried.hardcover(uid(1), WORKS[uid(1)]) == answer
    # Still only for the same work under the same title and credits.
    assert carried.hardcover(uid(1), sb.WorkRow("Soulsmith", ("Will Wight",))) is None
    assert carried.hardcover(uid(2), WORKS[uid(1)]) is None


def test_a_damaged_line_in_the_middle_refuses_and_names_the_line(tmp_path):
    path = tmp_path / "answers.jsonl"
    checkpoint = sb.Checkpoint.open(str(path), DATABASE)
    checkpoint.add_hardcover(uid(1), WORKS[uid(1)], _found(author="Will Wight"))
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write('{"source": "hardcover"}\n')
    before = path.read_bytes()

    with pytest.raises(RepairRefusedError, match="line 3 of the checkpoint"):
        sb.Checkpoint.open(str(path), DATABASE)
    assert path.read_bytes() == before


def test_the_checkpoint_is_a_local_file():
    with pytest.raises(RepairRefusedError, match="local file"):
        sb.Checkpoint.open("gs://a-bucket/answers.jsonl", DATABASE)


# --- the command line, against a manager that counts open sessions -------------------------------------------


class _CountingManager:
    """`DatabaseManager` for the command line: counts the sessions that are open, so a scout
    can record how many were open when it sent a request."""

    def __init__(self, state: dict):
        self.state = state
        self.engine = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"),
            url=SimpleNamespace(host="localhost", port=5432, database="catalog", query={}),
            dispose=lambda: None,
        )

    @contextmanager
    def get_session(self):
        self.state["open"] += 1
        self.state["opened"] += 1
        try:
            yield SimpleNamespace(
                execute=lambda statement, params=None: SimpleNamespace(scalar=lambda: "on"),
                rollback=lambda: None,
            )
        finally:
            self.state["open"] -= 1


OPEN_LIBRARY = {
    "Soulsmith (Cradle, #3)": {"work_key": "/works/OL2W", "work": [{"name": "Cradle", "position": "2"}], "editions": []}
}


@pytest.fixture
def cli(monkeypatch):
    """The command line with the database and both sources replaced: `run(*args)` returns the
    exit code; `state` holds what the probe saw."""
    state = {"open": 0, "opened": 0, "during_requests": [], "catalog": sb.Catalog(dict(WORKS))}

    def probe():
        state["during_requests"].append(state["open"])

    state["hardcover"] = FakeHardcover(dict(HARDCOVER), probe)
    state["open_library"] = FakeOpenLibrary(dict(OPEN_LIBRARY), probe)
    monkeypatch.setattr(sb, "DatabaseManager", lambda: _CountingManager(state))
    monkeypatch.setattr(sb, "_hardcover_scout", lambda: state["hardcover"])
    monkeypatch.setattr(sb, "_open_library_scout", lambda: state["open_library"])
    monkeypatch.setattr(sb, "load_catalog", lambda session: state["catalog"])
    monkeypatch.setattr(sb, "load_notes", lambda session: {})
    monkeypatch.setattr(service, "tables_exist", lambda session: True)
    monkeypatch.setattr(service, "ruling_columns_exist", lambda session: True)
    monkeypatch.setattr(sb.time, "sleep", lambda seconds: None)
    state["run"] = lambda *args: sb.main([*args])
    return state


def _dry_run(cli, tmp_path, name="report.json", *extra) -> tuple[int, Path]:
    report = tmp_path / name
    told = () if "--corrections" in extra else ("--no-corrections",)
    code = cli["run"](
        "--report",
        str(report),
        "--checkpoint",
        str(tmp_path / "answers.jsonl"),
        "--request-interval",
        "0",
        *told,
        *extra,
    )
    return code, report


def test_no_database_session_is_open_during_any_request(cli, tmp_path):
    code, report = _dry_run(cli, tmp_path)

    assert code == 0
    # Hardcover: two requests each for three found works and one for the unknown one. Open
    # Library: one, for the one work whose label disagrees.
    assert len(cli["during_requests"]) == 7 + 1
    assert set(cli["during_requests"]) == {0}  # THE ADR-059 assertion
    # Two read-only sessions: one closed before the first request, one opened after the last.
    assert cli["opened"] == 2
    assert json.loads(report.read_text(encoding="utf-8"))["summary"]["run"]["hardcover_requests"] == 7


def test_the_plan_is_made_from_the_catalog_as_it_is_after_the_sources_were_asked(cli, tmp_path, monkeypatch):
    """Asking takes the better part of an hour. A book added meanwhile can store a series the
    run would otherwise plan to create, and the report would be refused at the apply."""
    series_id = UUID(uid(70))
    before = cli["catalog"]
    after = sb.Catalog(dict(WORKS), (SeriesRow(series_id, "Cradle", "cradle", (), 2001, frozenset()),))
    reads = iter([before, after])
    monkeypatch.setattr(sb, "load_catalog", lambda session: next(reads))

    code, report = _dry_run(cli, tmp_path)

    written = json.loads(report.read_text(encoding="utf-8"))
    assert code == 0
    assert "Cradle" not in {created["name"] for created in written["series_created"]}
    assert [token[2] for token in written["operations"] if token[0] == "link" and token[1] in (uid(1), uid(2))] == [
        str(series_id),
        str(series_id),
    ]
    assert set(cli["during_requests"]) == {0}


def test_a_report_name_that_is_taken_refuses_before_any_source_is_asked(cli, tmp_path, capsys):
    report = tmp_path / "report.json"
    report.write_text("an earlier report", encoding="utf-8")

    code, _report = _dry_run(cli, tmp_path)

    assert code == 1
    assert "already exists" in capsys.readouterr().out
    assert cli["during_requests"] == []
    assert report.read_text(encoding="utf-8") == "an earlier report"


def test_the_dry_run_asks_open_library_only_about_the_work_that_disagrees_and_writes_the_report(cli, tmp_path, capsys):
    code, path = _dry_run(cli, tmp_path)
    out = capsys.readouterr().out
    report = json.loads(path.read_text(encoding="utf-8"))

    assert code == 0
    assert cli["open_library"].asked == [("Soulsmith (Cradle, #3)", "Will Wight")]
    assert "1 works carry a label that disagrees with Hardcover; Open Library is asked about 1 of them" in out
    assert report["summary"]["works_by_class"] == {
        **dict.fromkeys(sb.WORK_CLASSES, 0),
        sb.HARDCOVER_LINKS: 2,
        sb.DISPUTED: 1,
        sb.LABEL_ONLY: 1,
        sb.NO_AUTHOR_CREDIT: 1,
    }
    assert report["summary"]["disputes_by_outcome"] == {compare.LABEL_OUTVOTED: 1}
    assert report["summary"]["by_operation"]["create_series"] == 4  # Cradle, Discworld, City Watch, Tide Tales
    assert report["summary"]["by_operation"]["link"] == 5
    assert report["summary"]["run"] == {
        "hardcover_requests": 7,
        "open_library_requests": 1,
        "works_asked_this_run": 4,
        "answers_reused": 0,
        "answers_asked_again_older_lookup": 0,
        "checkpoint": str(tmp_path / "answers.jsonl"),
        "checkpoint_database": "localhost:5432/catalog",
        "request_interval": 0.0,
        "limit": None,
        "corrections_file": None,
    }
    assert report["database"] == "localhost:5432/catalog"
    sha = report_store.sha256(path.read_bytes())
    assert f"Report SHA-256: {sha}" in out
    assert "--apply --report <that location> --expect-report-sha256 <that SHA-256>" in out
    # The report parses as what an apply would consume.
    assert len(sb.parse_report(path.read_text(encoding="utf-8")).operations) == 9


def test_a_run_that_stops_keeps_its_answers_and_the_same_command_asks_only_what_is_missing(cli, tmp_path, capsys):
    """A crash at minute 35 must not cost the first 35."""
    down = SourceUnavailableError("Hardcover did not answer (request failed, timed out or was refused)")
    cli["hardcover"].answers["Guards! Guards!"] = down
    cli["hardcover"].answers["A Web Serial (Tide Tales, #2)"] = down

    code, report = _dry_run(cli, tmp_path, "report.json", "--stop-after-failures", "2")

    out = capsys.readouterr().out
    assert code == 1
    assert "the dry run stopped: Hardcover failed for 2 works in a row" in out
    assert "run the same command again to continue from there. No report was written." in out
    assert not report.exists()
    assert len(cli["hardcover"].asked) == 4

    # Hardcover is back. The two answered works are not asked about again; the two failed ones are.
    cli["hardcover"].answers.update(HARDCOVER)
    cli["hardcover"].asked.clear()
    code, report = _dry_run(cli, tmp_path, "report.json")

    assert code == 0
    assert [title for title, _a, _f in cli["hardcover"].asked] == ["Guards! Guards!", "A Web Serial (Tide Tales, #2)"]
    run = json.loads(report.read_text(encoding="utf-8"))["summary"]["run"]
    assert (run["works_asked_this_run"], run["answers_reused"], run["hardcover_requests"]) == (2, 2, 3)

    # A third run asks nothing at all: a new report after a drift refusal costs no request.
    cli["hardcover"].asked.clear()
    cli["open_library"].asked.clear()
    code, again = _dry_run(cli, tmp_path, "again.json")
    assert (code, cli["hardcover"].asked, cli["open_library"].asked) == (0, [], [])
    first, second = (json.loads(p.read_text(encoding="utf-8")) for p in (report, again))
    assert first["operations"] == second["operations"]
    assert first["plan_sha256"] == second["plan_sha256"]


def test_a_failed_work_refuses_the_report_unless_told_to_plan_without_it(cli, tmp_path, capsys):
    cli["hardcover"].answers["Unsouled (Cradle, #1)"] = SourceUnavailableError("Hardcover did not answer")

    code, report = _dry_run(cli, tmp_path)

    out = capsys.readouterr().out
    assert code == 1
    assert "Hardcover failed for 1 of 4 works; no report was written." in out
    assert not report.exists()

    code, report = _dry_run(cli, tmp_path, "allowed.json", "--allow-failed", "1")
    written = json.loads(report.read_text(encoding="utf-8"))
    assert code == 0
    assert written["summary"]["works_by_class"][sb.HARDCOVER_FAILED] == 1
    assert [entry["title"] for entry in written["report_only"]["hardcover_failed"]] == ["Unsouled (Cradle, #1)"]
    # Its label was NOT used in Hardcover's place.
    assert all(uid(1) not in token for token in written["operations"])


def test_a_work_hardcover_answered_with_errors_is_asked_again_and_never_linked_from_its_label(cli, tmp_path, capsys):
    """The real scout, replaying: Hardcover answers the search for a labelled work with
    GraphQL errors. No report; the failure is kept as one; the next run asks again and plans
    Hardcover's link, not the label's."""
    work = sb.WorkRow("Guards! Guards! (Discworld, #7)", ("Terry Pratchett",))  # the label is wrong: it is #8
    cli["catalog"] = sb.Catalog({uid(1): work})
    recorded = _fixture("hardcover_guards_guards")["hardcover_responses"]
    scout, queue = _replaying_hardcover([GRAPHQL_ERROR])
    cli["hardcover"] = scout
    cli["open_library"] = FakeOpenLibrary(
        {work.title: {"work_key": "/works/OL1W", "work": [{"name": "Discworld", "position": "8"}], "editions": []}}
    )

    code, report = _dry_run(cli, tmp_path)

    assert code == 1
    assert "Hardcover failed for 1 of 1 works; no report was written." in capsys.readouterr().out
    assert not report.exists()
    kept = sb.Checkpoint.open(str(tmp_path / "answers.jsonl"), "localhost:5432/catalog")
    assert kept.hardcover(uid(1), work) is None
    assert kept.hardcover_as_kept(uid(1), work).status == sb.FAILED

    scout, queue = _replaying_hardcover(recorded)
    cli["hardcover"] = scout
    code, report = _dry_run(cli, tmp_path)

    written = json.loads(report.read_text(encoding="utf-8"))
    assert (code, queue) == (0, [])
    assert written["summary"]["disputes_by_outcome"] == {compare.LABEL_OUTVOTED: 1}
    assert sorted(token[4] for token in written["operations"] if token[0] == "link") == [
        "1|-|1|single|hardcover|-",
        "8|-|8|single|hardcover|-",
    ]


def test_a_trial_asks_about_the_first_works_only_and_the_full_run_reuses_them(cli, tmp_path):
    code, report = _dry_run(cli, tmp_path, "trial.json", "--limit", "2")
    trial = json.loads(report.read_text(encoding="utf-8"))

    assert code == 0
    assert len(cli["hardcover"].asked) == 2
    assert trial["report_only"]["not_asked"] == [uid(3), uid(4)]
    assert trial["summary"]["works_by_class"][sb.NOT_ASKED] == 2

    cli["hardcover"].asked.clear()
    code, _report = _dry_run(cli, tmp_path, "full.json")
    assert (code, len(cli["hardcover"].asked)) == (0, 2)


def test_a_report_is_never_overwritten(cli, tmp_path, capsys):
    code, report = _dry_run(cli, tmp_path)
    before = report.read_bytes()

    again, _same = _dry_run(cli, tmp_path)

    assert (code, again) == (0, 1)
    assert "already exists" in capsys.readouterr().out
    assert report.read_bytes() == before


def test_a_links_dry_run_must_be_told_about_the_corrections_file_or_that_there_is_none(cli, tmp_path, capsys):
    """PR #319 review: the database cannot record "not in this series", so a links dry run
    that is not given the corrections file plans every removed link again, silently. The
    operator has to say which it is."""
    report = tmp_path / "report.json"
    checkpoint = str(tmp_path / "answers.jsonl")

    assert cli["run"]("--report", str(report), "--checkpoint", checkpoint) == 1
    assert "needs --corrections <file> or --no-corrections" in capsys.readouterr().out
    assert (
        cli["run"]("--report", str(report), "--checkpoint", checkpoint, "--corrections", "c.txt", "--no-corrections")
        == 1
    )
    assert "not both" in capsys.readouterr().out
    assert cli["during_requests"] == [] and cli["opened"] == 0 and not report.exists()


def test_the_report_and_the_summary_say_which_corrections_file_was_used(cli, tmp_path, capsys):
    code, without = _dry_run(cli, tmp_path, "without.json")
    assert code == 0
    assert "Corrections file: none (--no-corrections)" in capsys.readouterr().out
    assert json.loads(without.read_text(encoding="utf-8"))["summary"]["run"]["corrections_file"] is None

    corrections = tmp_path / "corrections.txt"
    corrections.write_text("# nothing yet", encoding="utf-8")
    code, with_file = _dry_run(cli, tmp_path, "with.json", "--corrections", str(corrections))
    assert code == 0
    assert f"Corrections file: {corrections}" in capsys.readouterr().out
    assert json.loads(with_file.read_text(encoding="utf-8"))["summary"]["run"]["corrections_file"] == str(corrections)


def test_no_session_is_open_during_open_librarys_subjects_request_either(cli, tmp_path):
    """The probe must see every kind of request: the Hardcover search and book request, the
    Open Library search, and the one work record the vote asks for."""
    work = sb.WorkRow("Midnight Riot (Rivers of London, #1)", ("Ben Aaronovitch",))
    cli["catalog"] = sb.Catalog({uid(1): work})
    probe = lambda: cli["during_requests"].append(cli["open"])  # noqa: E731
    cli["hardcover"] = FakeHardcover({work.title: (601, [_link(3001, "Peter Grant", 1)])}, probe)
    silent = {"work_key": "/works/OL9W", "work": [], "editions": []}
    cli["open_library"] = FakeOpenLibrary(
        {work.title: silent, "/works/OL9W": ["Fiction", "series:Rivers of London"]}, probe
    )

    code, report = _dry_run(cli, tmp_path)

    written = json.loads(report.read_text(encoding="utf-8"))
    assert code == 0
    assert cli["open_library"].subjects_asked == ["/works/OL9W"]
    assert len(cli["during_requests"]) == 2 + 2  # Hardcover's two, Open Library's search and its subjects
    assert set(cli["during_requests"]) == {0}
    assert written["summary"]["run"]["open_library_requests"] == 2
    assert written["summary"]["disputes_by_outcome"] == {compare.SECOND_NAME: 1}


def test_corrections_only_asks_no_source_and_needs_no_checkpoint(cli, tmp_path):
    series_id = uid(70)
    cli["catalog"] = sb.Catalog(
        dict(WORKS),
        (SeriesRow(UUID(series_id), "Cradle", "cradle", (), 2001, frozenset()),),
        {uid(2): (sb.LinkRow(UUID(series_id), Decimal("3"), None, "3", False, "hardcover", None),)},
    )
    corrections = tmp_path / "corrections.txt"
    corrections.write_text(f"set {uid(2)} {series_id} 2  # the publisher's page says book 2\n", encoding="utf-8")
    report = tmp_path / "correction.json"

    code = cli["run"]("--report", str(report), "--corrections", str(corrections), "--corrections-only")

    written = json.loads(report.read_text(encoding="utf-8"))
    assert code == 0
    assert cli["during_requests"] == []  # no request of any kind
    assert written["summary"]["scope"] == sb.CORRECTIONS_ONLY
    assert written["operations"] == [
        [
            "correct_link",
            uid(2),
            series_id,
            "2001|cradle|Cradle",
            "3|-|3|single|hardcover|-",
            "2|-|2|single|operator|-",
            "Soulsmith (Cradle, #3)|Will Wight",
        ]
    ]
    assert written["inputs"]["answers"] == []


def test_a_corrections_file_that_cannot_be_planned_refuses_before_any_source_is_asked(cli, tmp_path, capsys):
    corrections = tmp_path / "corrections.txt"
    corrections.write_text(f"remove {uid(99)} {uid(70)}\n", encoding="utf-8")  # a work that is gone

    code, report = _dry_run(cli, tmp_path, "report.json", "--corrections", str(corrections))

    assert code == 1
    assert "no such work" in capsys.readouterr().out
    assert cli["during_requests"] == []
    assert not report.exists()


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--report", "r.json", "--no-corrections"], "needs --checkpoint"),
        (["--report", "r.json", "--corrections", "c.txt", "--corrections-only", "--no-corrections"], "not both"),
        (["--apply", "--report", "r.json", "--no-corrections"], "dry-run inputs"),
        (["--report", "r.json", "--corrections-only"], "--corrections-only needs --corrections"),
        (
            ["--report", "r.json", "--corrections", "c.txt", "--corrections-only", "--checkpoint", "a.jsonl"],
            "--corrections-only asks no source",
        ),
        (["--report", "r.json", "--checkpoint", "a.jsonl", "--expect-report-sha256", "0" * 64], "for --apply only"),
        (["--report", "r.json", "--checkpoint", "a.jsonl", "--no-corrections", "--limit", "0"], ">= 1"),
        (["--report", "r.json", "--checkpoint", "a.jsonl", "--no-corrections", "--max-requests", "0"], ">= 1"),
        (["--report", "r.json", "--checkpoint", "a.jsonl", "--no-corrections", "--request-interval", "-1"], ">= 0"),
        (["--apply", "--report", "r.json", "--checkpoint", "a.jsonl"], "dry-run inputs"),
        (["--apply", "--report", "r.json", "--corrections", "c.txt"], "dry-run inputs"),
        (["--apply", "--report", "r.json", "--accept-checkpoint-database", "x"], "dry-run inputs"),
        (["--apply", "--report", "r.json"], "--apply needs --expect-report-sha256"),
        (["--apply", "--report", "ftp://x/r.json", "--expect-report-sha256", "0" * 64], "cannot use"),
    ],
)
def test_arguments_that_do_not_fit_the_mode_refuse_before_anything_is_read(cli, capsys, arguments, message):
    assert cli["run"](*arguments) == 1
    assert message in capsys.readouterr().out
    assert cli["opened"] == 0
    assert cli["during_requests"] == []


def test_without_the_series_tables_the_dry_run_refuses_before_it_asks_anything(cli, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(service, "tables_exist", lambda session: False)

    code, report = _dry_run(cli, tmp_path)

    assert code == 1
    assert "migration e1f2a3b4c5d6 is not applied" in capsys.readouterr().out
    assert cli["during_requests"] == []
    assert not report.exists()


def test_without_a_hardcover_key_nothing_is_asked_and_no_checkpoint_is_made(tmp_path, monkeypatch):
    """A scout with no key answers every search with "no record": every work would read as
    unknown to Hardcover and be linked from its label alone."""
    monkeypatch.delenv("HARDCOVER_API_KEY", raising=False)
    with pytest.raises(RepairRefusedError, match="HARDCOVER_API_KEY is not set"):
        sb._hardcover_scout()


def test_the_apply_builds_no_scout_and_sends_no_request(cli, tmp_path, monkeypatch, capsys):
    """The apply writes exactly what the reviewed report says. It is given scouts that raise
    when built and a request seam that raises when used."""
    code, report = _dry_run(cli, tmp_path)
    assert code == 0
    requests_before = list(cli["during_requests"])

    def no_scout():
        raise AssertionError("the apply built a scout")

    def no_request(self, *args, **kwargs):
        raise AssertionError("the apply sent a request")

    monkeypatch.setattr(sb, "_hardcover_scout", no_scout)
    monkeypatch.setattr(sb, "_open_library_scout", no_scout)
    monkeypatch.setattr(md_scout.APIScout, "_make_request", no_request)
    monkeypatch.setattr(md_scout.APIScout, "_send", no_request)
    applied: list[sb.Report] = []
    monkeypatch.setattr(
        sb, "apply_report", lambda session, parsed: applied.append(parsed) or (None, {"link": len(parsed.operations)})
    )
    sha = report_store.sha256(report.read_bytes())

    code = cli["run"]("--apply", "--report", str(report), "--expect-report-sha256", sha)

    assert code == 0, capsys.readouterr().out
    assert cli["during_requests"] == requests_before
    assert len(applied) == 1
    assert list(applied[0].operations) == sorted(
        tuple(token) for token in json.loads(report.read_text(encoding="utf-8"))["operations"]
    )


def test_the_apply_needs_the_reviewed_reports_exact_bytes_and_its_database(cli, tmp_path, monkeypatch, capsys):
    code, report = _dry_run(cli, tmp_path)
    assert code == 0
    monkeypatch.setattr(sb, "apply_report", lambda session, parsed: pytest.fail("applied"))
    sha = report_store.sha256(report.read_bytes())

    assert cli["run"]("--apply", "--report", str(report), "--expect-report-sha256", "0" * 64) == 1
    assert "not the approved" in capsys.readouterr().out

    edited = tmp_path / "edited.json"
    payload = json.loads(report.read_text(encoding="utf-8"))
    payload["operations"][0][1] = uid(99)  # the same number of operations, one of them on another row
    edited.write_text(json.dumps(payload), encoding="utf-8")
    edited_sha = report_store.sha256(edited.read_bytes())
    assert cli["run"]("--apply", "--report", str(edited), "--expect-report-sha256", edited_sha) == 1
    assert "edited after it was written" in capsys.readouterr().out

    # A report made against another database is refused unless the operator names it.
    elsewhere = _CountingManager(cli)
    elsewhere.engine.url.database = "another"
    monkeypatch.setattr(sb, "DatabaseManager", lambda: elsewhere)
    assert cli["run"]("--apply", "--report", str(report), "--expect-report-sha256", sha) == 1
    assert "was generated against localhost:5432/catalog, not localhost:5432/another" in capsys.readouterr().out


# --- answers from an older Hardcover lookup (GH #230, review of PR #331) ----------------------------


def _old_line(path, work_id: str, work: sb.WorkRow, answer: sb.HardcoverAnswer, **stamp) -> None:
    """A Hardcover line as a checkpoint written before the lookup was versioned holds it."""
    entry = {"source": "hardcover", "work_id": work_id, "title": work.title, "authors": list(work.authors)}
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps({**entry, **stamp, "answer": answer.to_json()}) + "\n")


def test_a_hardcover_answer_from_an_older_lookup_loads_and_is_asked_again(tmp_path):
    """An answer the scout gave before GH #230 (a refused same-titled book, an accepted
    comic) must not stand: it is asked again and overwritten. The file still opens, and Open
    Library's answers, whose lookup did not change, are still used."""
    path = tmp_path / "answers.jsonl"
    work = WORKS[uid(1)]
    old = _found(_link(2001, "Cradle", 1), author="Will Wight")
    sb.Checkpoint.open(str(path), DATABASE)  # writes the header
    _old_line(path, uid(1), work, old)
    _old_line(path, uid(2), WORKS[uid(2)], old, lookup_version=1)

    reopened = sb.Checkpoint.open(str(path), DATABASE)

    assert reopened.hardcover(uid(1), work) is None
    assert reopened.hardcover(uid(2), WORKS[uid(2)]) is None
    assert reopened.older_lookup(uid(1), work) and reopened.older_lookup(uid(2), WORKS[uid(2)])
    second = sb.OpenLibraryAnswer(sb.NO_RECORD, asked_author="Will Wight", asked_at=NOW)
    reopened.add_open_library(uid(1), work, second)
    assert reopened.open_library(uid(1), work, old) == second

    fresh = _found(_link(2001, "Cradle", 1), author="Will Wight")
    reopened.add_hardcover(uid(1), work, fresh)
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[-1])["lookup_version"] == (
        md_scout.HARDCOVER_LOOKUP_VERSION
    )
    again = sb.Checkpoint.open(str(path), DATABASE)
    assert again.hardcover(uid(1), work) == fresh
    assert not again.older_lookup(uid(1), work)
    assert not again.older_lookup(uid(3), WORKS[uid(3)])  # nothing kept is not "older"


def test_the_lookup_version_is_bumped_by_the_same_title_fix():
    assert md_scout.HARDCOVER_LOOKUP_VERSION == 2


def test_the_dry_run_asks_again_every_answer_of_an_older_lookup_and_says_how_many(cli, tmp_path, capsys):
    """A checkpoint written before GH #230 holds no lookup stamp. The next run opens it, asks
    Hardcover again about every work in it, and the summary says how many."""
    code, _report = _dry_run(cli, tmp_path, "first.json")
    assert code == 0
    checkpoint = tmp_path / "answers.jsonl"
    lines = checkpoint.read_text(encoding="utf-8").splitlines()
    unstamped = [lines[0]]
    for line in lines[1:]:
        entry = json.loads(line)
        entry.pop("lookup_version", None)
        unstamped.append(json.dumps(entry))
    checkpoint.write_text("\n".join(unstamped) + "\n", encoding="utf-8")
    cli["hardcover"].asked.clear()
    capsys.readouterr()

    code, report = _dry_run(cli, tmp_path, "second.json")

    out = capsys.readouterr().out
    assert code == 0
    assert len(cli["hardcover"].asked) == 4
    run = json.loads(report.read_text(encoding="utf-8"))["summary"]["run"]
    assert (run["answers_reused"], run["answers_asked_again_older_lookup"], run["works_asked_this_run"]) == (0, 4, 4)
    assert "4 kept answers predate the current Hardcover lookup and are asked again" in out
    assert "asked again because they predate the current Hardcover lookup: 4" in out


def test_a_hardcover_record_whose_lookup_did_not_finish_fails_the_work():
    """PR #331 review (Codex): the scout keeps page 1's pick when its second search gets no
    answer (`lookup_incomplete`). The backfill must not keep that as the work's answer."""
    fixture = _fixture("hardcover_guards_guards")
    search, book = fixture["hardcover_responses"]
    scout, _queue = _replaying_hardcover([search, book])
    real_search = scout.search

    def partial(title, author, **kwargs):
        return {**real_search(title, author, **kwargs), "lookup_incomplete": True}

    scout.search = partial

    answer = _about(sb.WorkRow("Guards! Guards!", ("Terry Pratchett",)), scout)

    assert (answer.status, answer.series_links, answer.book_id) == (sb.FAILED, None, None)
    assert "did not finish" in answer.detail
