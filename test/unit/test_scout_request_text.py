"""The text line a failed catalog request prints never holds the request URL.

`APIScout._make_request` used to print the error's own text. `requests` and urllib3 put the
request URL in that text, and Google Books carries its API key (and the title asked for) in
the URL, so a failed Google Books request printed the key into the service log.

The status cases run against a real HTTP server on the loopback interface, through the
scout's own session and retry rule, so the text checked is what `requests` really raises."""

from __future__ import annotations

import json
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests
from requests.adapters import HTTPAdapter

from agentic_librarian.scouts import errors
from agentic_librarian.scouts import metadata_scout as md_scout

KEY = "sekrit-google-books-key-0123456789"
TITLE = "Secret Title A Reader Added"
AUTHOR = "Someone Private"


def _split(out: str, source: str) -> list[str]:
    """The text lines of stdout. A failed request also prints exactly one structured
    `scout_request_failed` line beside the text one (GH #322, test_scout_request_log.py)."""
    text, records = [], []
    for line in out.splitlines():
        (records if line.startswith("{") else text).append(line)
    assert [(r["message"], r["source"]) for r in map(json.loads, records)] == [("scout_request_failed", source)]
    return text


class _Handler(BaseHTTPRequestHandler):
    """Answers every request with the status the server was told to give."""

    def _answer(self) -> None:
        self.server.seen[self.path.partition("?")[0]] += 1
        self.server.queries.append(self.path.partition("?")[2])
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        payload = b'{"error": "refused"}'
        self.send_response(self.server.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    # The names http.server looks up for each method.
    do_GET = _answer  # noqa: N815
    do_POST = _answer  # noqa: N815

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.seen = Counter()
    httpd.queries = []
    httpd.status = 200
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _sent_to(monkeypatch, scout: md_scout.APIScout, server: ThreadingHTTPServer) -> None:
    """The scout's own requests (its path, its query, its headers), sent to the local server.
    Its retry rule is kept (tries, statuses, methods), minus the 2 s and 4 s waits."""
    # A proxy named in the environment must not be asked for a loopback address.
    scout._session.trust_env = False
    scout._session.mount("http://", HTTPAdapter(max_retries=md_scout._API_RETRY.new(backoff_factor=0)))
    real = scout._session.request
    local = f"http://127.0.0.1:{server.server_address[1]}"

    def _request(method, url, **kwargs):
        return real(method, local + "/" + url.split("/", 3)[3], **kwargs)

    monkeypatch.setattr(scout._session, "request", _request)


@pytest.mark.parametrize(
    ("status", "sends", "line"),
    [
        pytest.param(403, 1, "Warning: GoogleBooksScout request failed: HTTP 403 (HTTPError)", id="refused_403"),
        pytest.param(429, 4, "Warning: GoogleBooksScout request failed: HTTP 429 (RetryError)", id="rate_limited_429"),
    ],
)
def test_a_failed_google_books_request_prints_no_key_and_nothing_about_the_book(
    monkeypatch, capsys, caplog, server, status, sends, line
):
    """The real search: the scout itself puts the key and the title in the query."""
    # WARNING and above is what reaches the service log: the app configures no logging.
    caplog.set_level("WARNING")
    server.status = status
    scout = md_scout.GoogleBooksScout(api_key=KEY)
    _sent_to(monkeypatch, scout, server)

    assert scout.search(TITLE, AUTHOR) == {}

    assert server.seen["/books/v1/volumes"] == sends
    # The test is only worth something if the key and the title really were in the URL.
    assert all(f"key={KEY}" in query and "Secret+Title" in query for query in server.queries)
    captured = capsys.readouterr()
    assert _split(captured.out, "GoogleBooksScout") == [line]
    written = captured.out + captured.err + caplog.text
    for secret in (KEY, "Secret", "Private", "127.0.0.1", "volumes", "key="):
        assert secret not in written, secret


@pytest.mark.parametrize(
    ("status", "sends", "wanted"),
    [
        pytest.param(401, 1, "401", id="expired_key_401"),
        pytest.param(429, 4, "429", id="rate_limited_429"),
    ],
)
def test_a_failed_hardcover_request_still_prints_what_the_runbooks_search_for(
    monkeypatch, capsys, server, status, sends, wanted
):
    """docs/runbooks/edition-fill-sweep-304.md and monitoring-alerts.md find these lines by
    "HardcoverScout request failed" and read the cause from `401` or `429` in them."""
    server.status = status
    scout = md_scout.HardcoverScout(api_key=KEY)
    _sent_to(monkeypatch, scout, server)

    with pytest.raises(errors.SourceUnavailableError):
        scout.search(TITLE, AUTHOR)

    assert server.seen["/v1/graphql"] == sends
    out = capsys.readouterr().out
    (line,) = _split(out, "HardcoverScout")
    assert line.startswith("Warning: HardcoverScout request failed: ")
    assert wanted in line
    assert KEY not in out and "graphql" not in out


LEAKY = (
    "HTTPSConnectionPool(host='www.googleapis.com', port=443): Max retries exceeded with url: "
    f"/books/v1/volumes?q=intitle%3A{TITLE}&key={KEY} (Caused by NewConnectionError('refused'))"
)


@pytest.mark.parametrize(
    ("error", "text"),
    [
        pytest.param(requests.exceptions.ConnectionError(LEAKY), "ConnectionError", id="refused"),
        pytest.param(requests.exceptions.ReadTimeout(LEAKY), "ReadTimeout", id="timeout"),
        pytest.param(requests.exceptions.InvalidURL(LEAKY), "InvalidURL", id="an_error_nobody_planned_for"),
    ],
)
def test_whatever_the_errors_text_holds_only_its_class_is_printed(monkeypatch, capsys, error, text):
    """The line is built from the error's class and status, not by removing things from its
    text, so a wording nobody planned for cannot carry the URL into the log."""
    scout = md_scout.GoogleBooksScout(api_key=KEY)

    def _raise(method, url, **kwargs):
        raise error

    monkeypatch.setattr(scout._session, "request", _raise)

    assert scout.search(TITLE, AUTHOR) == {}

    out = capsys.readouterr().out
    assert _split(out, "GoogleBooksScout") == [f"Warning: GoogleBooksScout request failed: {text}"]
    for secret in (KEY, "Secret", "volumes", "key="):
        assert secret not in out, secret


def test_a_request_that_is_answered_prints_nothing(monkeypatch, capsys, server):
    scout = md_scout.GoogleBooksScout(api_key=KEY)
    _sent_to(monkeypatch, scout, server)

    assert scout.search(TITLE, AUTHOR) == {}

    assert server.seen["/books/v1/volumes"] == 1
    assert capsys.readouterr().out == ""
