"""GH #322: one countable `scout_request_failed` line per catalog request that got no usable
answer, so a refused key can be told from a rate limit and alerted on (the Hardcover key
expired unnoticed from 2026-12-20 to 2026-12-23).

The line's shape on stdout is the contract a log-based metric reads: one JSON object with
`message`, `source`, `kind` and, when the source answered, `status`. The status cases run
against a real HTTP server on the loopback interface, through the scout's own session and
retry rule, so the kinds are read from what `requests` really raises and not from
exceptions built by hand."""

from __future__ import annotations

import json
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests
from requests.adapters import HTTPAdapter

from agentic_librarian.core import search_log
from agentic_librarian.scouts import errors
from agentic_librarian.scouts import metadata_scout as md_scout

KEY = "sekrit-hardcover-key-0123456789"
TITLE = "The Secret Title A Reader Added"
AUTHOR = "Someone Private"

GRAPHQL_NO_HIT = json.dumps({"data": {"search": {"results": {"hits": []}}}})
BODIES = {
    "/ok": (200, GRAPHQL_NO_HIT),
    "/not-json": (200, "<html>upstream</html>"),
    "/no-data": (200, json.dumps({"message": "upstream"})),
    "/a-list": (200, "[]"),
}


class _Handler(BaseHTTPRequestHandler):
    """Answers `/<status>` with that status and the paths in BODIES with their body. `/hang`
    is accepted and never answered."""

    def _answer(self) -> None:
        path = self.path.partition("?")[0]
        self.server.seen[path] += 1
        if path == "/hang":
            self.server.release.wait(30)
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        status, body = BODIES.get(path) or (int(path.lstrip("/")), '{"error": "refused"}')
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        # A server-dictated wait the retry rule must go on ignoring, or these tests would sleep.
        self.send_header("Retry-After", "30")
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
    httpd.release = threading.Event()
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.release.set()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _url(server: ThreadingHTTPServer, path: str) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}{path}"


def _without_backoff(scout: md_scout.APIScout) -> None:
    """The scout's own retry rule (tries, statuses, methods), minus its 2 s and 4 s waits."""
    # A proxy named in the environment must not be asked for a loopback address.
    scout._session.trust_env = False
    scout._session.mount("http://", HTTPAdapter(max_retries=md_scout._API_RETRY.new(backoff_factor=0)))


def _hardcover_at(monkeypatch, server: ThreadingHTTPServer, path: str) -> md_scout.HardcoverScout:
    """The real Hardcover scout, its requests sent to the local server in place of Hardcover."""
    scout = md_scout.HardcoverScout(api_key=KEY)
    _without_backoff(scout)
    real = scout._session.request
    monkeypatch.setattr(
        scout._session, "request", lambda method, url, **kwargs: real(method, _url(server, path), **kwargs)
    )
    return scout


def _failure_lines(out: str) -> list[dict]:
    lines = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    return [line for line in lines if line.get("message") == search_log.SCOUT_REQUEST_FAILED]


def _line(kind: str, status: int | None = None, source: str = "HardcoverScout") -> dict:
    line = {"severity": "WARNING", "message": "scout_request_failed", "source": source, "kind": kind}
    if status is not None:
        line["status"] = status
    return line


# --- a status Hardcover answered with ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "kind", "status", "sends"),
    [
        pytest.param("/401", "auth_refused", 401, 1, id="expired_key_401"),
        pytest.param("/403", "auth_refused", 403, 1, id="forbidden_403"),
        pytest.param("/429", "rate_limited", 429, 4, id="rate_limited_429"),
        pytest.param("/500", "server_error", 500, 4, id="server_error_500"),
        pytest.param("/503", "server_error", 503, 4, id="server_error_503"),
        pytest.param("/501", "server_error", 501, 1, id="server_error_not_retried_501"),
        pytest.param("/404", "http_error", 404, 1, id="other_status_404"),
        pytest.param("/not-json", "bad_body", 200, 1, id="body_not_json"),
    ],
)
def test_a_hardcover_request_that_fails_writes_one_line_with_its_kind_and_status(
    monkeypatch, capsys, server, path, kind, status, sends
):
    """The whole path a fill takes: search -> _graphql -> _make_request -> the session with the
    scout's retry rule. A 401 is sent once; a 429 or a retried 5xx four times, then one line."""
    scout = _hardcover_at(monkeypatch, server, path)

    with pytest.raises(errors.SourceUnavailableError):
        scout.search(TITLE, AUTHOR)

    assert server.seen[path] == sends
    assert _failure_lines(capsys.readouterr().out) == [_line(kind, status)]


def test_a_refused_key_and_a_rate_limit_are_told_apart():
    """The alert on a dead key stands on this: a rate limit must never read as a refused key."""
    assert md_scout.AUTH_REFUSED != md_scout.RATE_LIMITED
    assert {md_scout._status_kind(401), md_scout._status_kind(403)} == {md_scout.AUTH_REFUSED}
    assert md_scout._status_kind(429) == md_scout.RATE_LIMITED


def test_the_line_carries_no_key_no_url_and_nothing_about_the_book(monkeypatch, capsys, server):
    scout = _hardcover_at(monkeypatch, server, "/401")

    with pytest.raises(errors.SourceUnavailableError):
        scout.search(TITLE, AUTHOR)

    out = capsys.readouterr().out
    (line,) = [text for text in out.splitlines() if text.startswith("{")]
    assert set(json.loads(line)) == {"severity", "message", "source", "kind", "status"}
    for secret in (KEY, "Bearer", "http", "127.0.0.1", "graphql", "Secret Title", "Someone Private"):
        assert secret not in line
    # The older text line beside it never carried the key either (it is sent in a header).
    assert KEY not in out


def test_a_google_books_failure_names_its_own_source_and_never_its_key(monkeypatch, capsys, server):
    """Google Books sends its key in the URL, so the line must not be built from the error's
    text. The Hardcover metric's filter tells the two sources apart by `source`."""
    scout = md_scout.GoogleBooksScout(api_key=KEY)
    _without_backoff(scout)

    assert scout._make_request("GET", _url(server, "/429"), params={"q": f"intitle:{TITLE}", "key": KEY}) == {}

    assert server.seen["/429"] == 4
    (line,) = [text for text in capsys.readouterr().out.splitlines() if text.startswith("{")]
    assert json.loads(line) == _line("rate_limited", 429, source="GoogleBooksScout")
    assert KEY not in line and "Secret Title" not in line


def test_a_request_that_is_answered_writes_no_line(monkeypatch, capsys, server):
    scout = _hardcover_at(monkeypatch, server, "/ok")

    assert scout.search(TITLE, AUTHOR) == {}

    assert server.seen["/ok"] == 1
    assert _failure_lines(capsys.readouterr().out) == []


# --- no answer at all -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        # A ConnectTimeout is also a ConnectionError: it must still read as a timeout. (A read
        # timeout is not built by hand: see the test below.)
        pytest.param(requests.exceptions.ConnectTimeout("connect timed out"), "timeout", id="connect_timeout"),
        pytest.param(requests.exceptions.ConnectionError("connection refused"), "connection", id="refused"),
        pytest.param(requests.exceptions.SSLError("certificate verify failed"), "connection", id="tls"),
        pytest.param(requests.exceptions.ChunkedEncodingError("cut off"), "other", id="anything_else"),
    ],
)
def test_a_request_that_got_no_answer_writes_its_kind_and_no_status(monkeypatch, capsys, error, kind):
    scout = md_scout.HardcoverScout(api_key=KEY)

    def _raise(method, url, **kwargs):
        raise error

    monkeypatch.setattr(scout._session, "request", _raise)

    with pytest.raises(errors.SourceUnavailableError):
        scout.search(TITLE, AUTHOR)

    assert _failure_lines(capsys.readouterr().out) == [_line(kind)]


def test_a_read_timeout_that_outlasts_the_retries_reads_as_a_timeout(monkeypatch, capsys, server):
    """Hardcover accepts the request and never answers. The session's retry rule retries a
    read timeout, so what `requests` raises in the end is not a ReadTimeout: it is a
    ConnectionError around urllib3's MaxRetryError, whose reason is the read timeout. Sent
    four times, then one line that still says `timeout`."""
    scout = _hardcover_at(monkeypatch, server, "/hang")
    scout.timeout = 0.3

    with pytest.raises(errors.SourceUnavailableError):
        scout.search(TITLE, AUTHOR)

    assert server.seen["/hang"] == 4
    assert _failure_lines(capsys.readouterr().out) == [_line("timeout")]


# --- a 2xx body that is no GraphQL answer -----------------------------------------------------------


@pytest.mark.parametrize("path", ["/no-data", "/a-list"])
def test_a_json_body_that_is_no_graphql_answer_writes_one_line(monkeypatch, capsys, server, path):
    """`_graphql` reads such a body as "did not answer" (the fill then stores nothing), so it
    is counted with the other failures; the request layer saw nothing wrong and wrote none."""
    scout = _hardcover_at(monkeypatch, server, path)

    with pytest.raises(errors.SourceUnavailableError):
        scout.search(TITLE, AUTHOR)

    assert _failure_lines(capsys.readouterr().out) == [_line("not_graphql")]


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"data": {"search": {"results": {"hits": []}}}}, id="no_hit"),
        pytest.param({"errors": [{"message": "field not found"}]}, id="query_refused"),
        pytest.param({"data": None}, id="data_null"),
    ],
)
def test_a_graphql_answer_without_the_book_is_not_counted_as_a_failed_request(monkeypatch, capsys, body):
    """Named residual (GH #322): a failure Hardcover reports INSIDE a GraphQL answer is still
    read as "no record" and writes no line, so no alert sees it."""
    scout = md_scout.HardcoverScout(api_key=KEY)
    monkeypatch.setattr(scout, "_make_request", lambda method, url, **kwargs: body)

    assert scout.search(TITLE, AUTHOR) == {}

    assert _failure_lines(capsys.readouterr().out) == []


def test_a_scout_with_no_key_asks_nothing_and_writes_no_line(monkeypatch, capsys):
    """Named residual (GH #322): a deployment with no HARDCOVER_API_KEY is silent."""
    monkeypatch.delenv("HARDCOVER_API_KEY", raising=False)
    scout = md_scout.HardcoverScout()
    monkeypatch.setattr(scout._session, "request", lambda *args, **kwargs: pytest.fail("a request was sent"))

    assert scout.search(TITLE, AUTHOR) == {}

    assert _failure_lines(capsys.readouterr().out) == []


# --- the line never costs the request its answer ----------------------------------------------------


@pytest.mark.parametrize(
    ("module", "name"),
    [(search_log, "_emit"), (md_scout, "_request_failure")],
    ids=["writing_the_line", "naming_the_kind"],
)
def test_a_failure_to_log_never_changes_what_the_request_answers(monkeypatch, server, module, name):
    def broken(*args, **kwargs):
        raise RuntimeError("logging is broken")

    monkeypatch.setattr(module, name, broken)
    scout = md_scout.HardcoverScout(api_key=KEY)
    _without_backoff(scout)

    assert scout._make_request("POST", _url(server, "/401"), json={}) == {}


def test_an_error_after_a_2xx_answer_that_is_no_parse_error_is_not_called_an_http_error():
    """Nothing in `_make_request` raises one today; if something ever does, the 200 it came
    after must not be reported as the failure."""
    answered = type("Response", (), {"status_code": 200})()

    assert md_scout._request_failure(requests.exceptions.ChunkedEncodingError("cut off"), answered) == ("other", 200)


def test_a_status_that_is_no_number_is_left_out_of_the_line(capsys):
    search_log.log_scout_request_failed(source="HardcoverScout", kind="other", status=None)

    assert _failure_lines(capsys.readouterr().out) == [_line("other")]
