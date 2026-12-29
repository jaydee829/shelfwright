"""A book source asked while a reader waits gives up when their time does (GH #347, ADR-124).

Hardcover allows 60 requests a minute on one key, which the imports share. Refused, a request is tried again after 0, 2
and 4 seconds, which alone would fill the seven that a look-up has. Without a time limit, which is so for imports and
every other caller, nothing changes.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import requests
from urllib3.exceptions import MaxRetryError
from urllib3.response import HTTPResponse

from agentic_librarian.core.background import TimeLeft, seconds_left_here, within
from agentic_librarian.scouts import metadata_scout
from agentic_librarian.scouts.errors import SourceUnavailableError
from agentic_librarian.scouts.metadata_scout import _API_RETRY, RATE_LIMITED, HardcoverScout, _request_failure


def _tries() -> tuple[int, MaxRetryError]:
    """How many tries a request gets that is refused each time, and how it ends."""
    retries, tries = _API_RETRY, 1
    while True:
        try:
            retries = retries.increment("GET", "/", response=HTTPResponse(status=429))
        except MaxRetryError as spent:
            return tries, spent
        tries += 1


def test_without_a_time_limit_a_refused_request_is_tried_four_times() -> None:
    assert seconds_left_here() is None and _tries()[0] == 4


@pytest.mark.parametrize(("left", "tries"), [(60, 4), (3, 3), (1, 2), (0, 1)])
def test_a_try_that_would_begin_too_late_is_not_made(left, tries) -> None:
    """The second comes at once, the third after two seconds, the fourth after four."""
    with within(TimeLeft(left)):
        made, spent = _tries()

    assert made == tries
    # It ends as it does when the tries are spent, so the alert on refused requests still reads the kind.
    assert _request_failure(requests.exceptions.RetryError(spent), None) == (RATE_LIMITED, 429)


@pytest.fixture
def scout(monkeypatch):
    """A Hardcover scout whose connection notes what it is asked. ``scout.timeouts`` holds each request's limit."""
    monkeypatch.setenv("HARDCOVER_API_KEY", "not-a-key")
    made = HardcoverScout()
    made.timeouts = []

    def request(_method, _url, *, timeout, **_kwargs):
        made.timeouts.append(timeout)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": {}})

    monkeypatch.setattr(made, "_session", SimpleNamespace(request=request))
    return made


def test_a_request_has_no_longer_than_the_reader_waits(scout) -> None:
    scout._make_request("POST", "https://example.test")
    with within(TimeLeft(4)):
        scout._make_request("POST", "https://example.test")

    usual, short = scout.timeouts
    assert usual == 10 and 3 < short <= 4


def test_with_no_time_left_no_source_is_asked_any_more(scout, monkeypatch) -> None:
    """A reader who has left: the look-up that is running goes on to no further source."""
    failures = []
    monkeypatch.setattr(metadata_scout, "log_scout_request_failed", lambda **fields: failures.append(fields))
    monkeypatch.setattr(scout, "_send", lambda *_args, **_kwargs: pytest.fail("a light request was sent"))

    with within(TimeLeft(0)):
        assert scout._make_request("POST", "https://example.test") == {}
        with pytest.raises(SourceUnavailableError, match="no time is left"):
            scout._fetch_json("GET", "https://example.test")

    assert scout.timeouts == [] and failures == []  # the source did not fail: it was not asked
