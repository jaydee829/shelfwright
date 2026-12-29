"""Hardcover's requests counted for one search, by who sent them (GH #360, ADR-131): the measure of the shared limit."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import requests

from agentic_librarian.core import background, request_tally
from agentic_librarian.core.request_tally import Tally
from agentic_librarian.scouts.metadata_scout import GoogleBooksScout, HardcoverScout


def _answer(status: int) -> SimpleNamespace:
    def raise_for_status() -> None:
        if status >= 400:
            raise requests.HTTPError(f"{status}", response=answer)

    answer = SimpleNamespace(status_code=status, raise_for_status=raise_for_status, json=lambda: {"data": {}})
    return answer


def _scout_answering(monkeypatch: pytest.MonkeyPatch, scout, *statuses: int):
    answers = iter(statuses)

    def request(*_args, **_kwargs):
        status = next(answers)
        if status == 0:
            raise requests.ConnectTimeout("slow")
        return _answer(status)

    session = SimpleNamespace(request=request)
    monkeypatch.setattr(scout, "_session", session)
    monkeypatch.setattr(scout, "_single_try_session", lambda: session)
    return scout


def test_each_hardcover_request_is_counted_for_whoever_sent_it_with_its_refusals_and_failures(monkeypatch) -> None:
    scout = _scout_answering(monkeypatch, HardcoverScout(api_key="k"), 200, 429, 200, 0, 500)
    tally = Tally()

    with request_tally.counting(tally):
        scout._make_request("POST", "https://api.hardcover.app/v1/graphql")
        scout._make_request("POST", "https://api.hardcover.app/v1/graphql")
        with request_tally.as_role("scouts"):
            scout._make_request("POST", "https://api.hardcover.app/v1/graphql", light=True)
            scout._make_request("POST", "https://api.hardcover.app/v1/graphql", light=True)
        background.start(lambda: scout._make_request("POST", "x"), "t").result()  # a thread of the search counts too

    assert tally.counts() == {
        "look_ups": {"sent": 3, "refused": 1, "failed": 1},
        "scouts": {"sent": 2, "refused": 0, "failed": 1},
    }


def test_a_request_counts_as_sent_before_its_answer_comes(monkeypatch) -> None:
    """A slow request has used the key's capacity already; a search that answers before it must still count it."""
    tally = Tally()
    seen: list[dict] = []
    scout = HardcoverScout(api_key="k")

    def request(*_args, **_kwargs):
        seen.append(tally.counts()["scouts"])
        return _answer(200)

    monkeypatch.setattr(scout, "_single_try_session", lambda: SimpleNamespace(request=request))
    with request_tally.counting(tally), request_tally.as_role("scouts"):
        scout._make_request("POST", "x", light=True)

    assert seen == [{"sent": 1, "refused": 0, "failed": 0}] and tally.counts()["scouts"]["sent"] == 1


def test_outside_a_search_or_from_another_source_nothing_is_counted(monkeypatch) -> None:
    scout = _scout_answering(monkeypatch, HardcoverScout(api_key="k"), 429)
    books = _scout_answering(monkeypatch, GoogleBooksScout(api_key="k"), 200)
    tally = Tally()

    scout._make_request("POST", "x")
    with request_tally.counting(tally):
        books._make_request("GET", "y")

    assert tally.counts() == {
        "look_ups": {"sent": 0, "refused": 0, "failed": 0},
        "scouts": {"sent": 0, "refused": 0, "failed": 0},
    }


def test_a_count_that_breaks_never_stops_the_request(monkeypatch) -> None:
    scout = _scout_answering(monkeypatch, HardcoverScout(api_key="k"), 200, 429)

    def broken(*_args, **_kwargs):
        raise RuntimeError("the count broke")

    monkeypatch.setattr(request_tally, "sent", broken)
    monkeypatch.setattr(request_tally, "went_wrong", broken)
    with request_tally.counting(Tally()):
        assert scout._make_request("POST", "x") == {"data": {}}
        assert scout._make_request("POST", "x") == {}
