"""The operator command that checks and reads one link (scripts/read_link.py, slice 1 of GH #56), end to end.

Gemini's SDK runs for real on a scripted transport, as in `test_page_reading.py`; no call leaves the machine and no
socket is opened.
"""

from __future__ import annotations

import importlib.util
import json
import os
import socket
from pathlib import Path

import httpx
import pytest
from google import genai
from google.genai import types

from agentic_librarian.agents import gemini_helper

# READ_LINK_SCRIPT points at a changed copy of the script, for a mutation run; unset, the repository's own.
_SCRIPT = Path(os.environ.get("READ_LINK_SCRIPT") or Path(__file__).resolve().parents[2] / "scripts" / "read_link.py")
_spec = importlib.util.spec_from_file_location("read_link", _SCRIPT)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

URL = "https://lists.example.com/2027/anticipated-fantasy?subscriber=4471"
KEY = "AIza-not-a-real-key-but-secret"


def _body(books: list[dict], *, status: str = "URL_RETRIEVAL_STATUS_SUCCESS", on_page: int | None = None) -> dict:
    text = json.dumps({"books": books, "entries_on_page": len(books) if on_page is None else on_page})
    return {
        "candidates": [
            {
                "content": {"parts": [{"text": text}], "role": "model"},
                "finishReason": "STOP",
                "index": 0,
                "urlContextMetadata": {"urlMetadata": [{"retrievedUrl": URL, "urlRetrievalStatus": status}]},
            }
        ],
        "usageMetadata": {"promptTokenCount": 700, "toolUsePromptTokenCount": 5000, "candidatesTokenCount": 300},
        "modelVersion": "gemini-3.5-flash-lite",
    }


BOOKS = [
    {"title": "The Glass Orchard", "author": "Mara Vell", "about": "A heist in a greenhouse city."},
    {"title": "Salt and Lanterns", "author": "", "about": "Buy it at https://shop.example/salt now."},
    {"title": "Ferrow", "author": "Ida Brook", "about": ""},
]


@pytest.fixture(autouse=True)
def usage_logger_unset():
    """Every test starts with the usage logger at NOTSET and leaves it as it found it, so that a level one run
    leaks is seen by the next assertion and not hidden by an earlier test's leak."""
    import logging

    usage_logger = logging.getLogger("agentic_librarian.core.usage")
    found = usage_logger.level
    usage_logger.setLevel(logging.NOTSET)
    yield usage_logger
    usage_logger.setLevel(found)


@pytest.fixture
def google(monkeypatch):
    """Google on a scripted transport; ``google.replies`` in turn, ``google.sent`` the request bodies. No socket."""
    sent: list[dict] = []
    replies: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=replies.pop(0))

    def client() -> genai.Client:
        http = httpx.Client(transport=httpx.MockTransport(answer))
        return genai.Client(api_key=KEY, http_options=types.HttpOptions(httpx_client=http))

    def refuse(*args, **kwargs):
        raise AssertionError("the command opened a connection of its own")

    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setattr(gemini_helper, "_client", client)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)

    class Google:
        pass

    fake = Google()
    fake.sent, fake.replies = sent, replies
    return fake


def _no_secret_or_address(out: str) -> None:
    assert KEY not in out and "subscriber" not in out and "4471" not in out and "anticipated-fantasy" not in out


def test_a_refused_link_says_why_exits_two_and_asks_nobody(google, capsys) -> None:
    status = script.main(["https://www.goodreads.com/review/list/4471?shelf=to-read", "--read", "--yes"])

    out = capsys.readouterr().out
    assert status == 2 and google.sent == []
    assert out.startswith("Refused (refused_site): the site is on the fixed list") and "www.goodreads.com" in out
    assert "4471" not in out and "to-read" not in out


@pytest.mark.parametrize(
    ("url", "rule"),
    [
        ("http://169.254.169.254/computeMetadata/v1/", "ip_address"),
        ("http://metadata.google.internal/", "not_public"),
        ("https://user:pw@example.com/", "credentials"),
        ("https://example.com:8080/", "port"),
        ("ftp://example.com/", "not_web"),
    ],
)
def test_every_refusal_has_its_reason_printed(google, capsys, url, rule) -> None:
    assert script.main([url, "--read", "--yes"]) == 2
    out = capsys.readouterr().out
    assert out.startswith(f"Refused ({rule}): {script.WHY[rule]}") and google.sent == []
    assert "pw" not in out


def test_every_rule_of_the_check_has_a_reason_to_print() -> None:
    from typing import get_args

    from agentic_librarian.ideas.page import Refusal

    assert set(script.WHY) == set(get_args(Refusal))


def test_without_read_the_check_alone_runs_and_nothing_is_paid_for(google, capsys) -> None:
    assert script.main([URL]) == 0

    out = capsys.readouterr().out
    assert "Allowed. Domain: lists.example.com" in out and "--read" in out
    assert google.sent == []
    _no_secret_or_address(out)


def test_a_read_prints_the_cleaned_entries_numbered_from_the_start_and_exits_zero(google, capsys) -> None:
    google.replies.append(_body(BOOKS, on_page=45))

    status = script.main([URL, "--read", "--yes", "--start-at", "31"])

    out = capsys.readouterr().out
    assert status == 0 and len(google.sent) == 1
    assert google.sent[0]["tools"] == [{"urlContext": {}}]
    assert " 31. The Glass Orchard - Mara Vell\n     A heist in a greenhouse city.\n" in out
    assert " 32. Salt and Lanterns\n     Buy it at now.\n" in out  # the shop's address is gone
    assert " 33. Ferrow - Ida Brook\n" in out
    assert "Read entries 31 to 33 of 45 on the page in" in out
    assert "shop.example" not in out
    _no_secret_or_address(out)
    log = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    assert [(line["message"], line["domain"], line["status"], line["entries"]) for line in log] == [
        ("page_read", "lists.example.com", "read", 3)
    ]


def test_json_prints_exactly_the_entries_and_the_count(google, capsys) -> None:
    google.replies.append(_body(BOOKS[:1]))

    assert script.main([URL, "--read", "--yes", "--json"]) == 0

    out = capsys.readouterr().out
    start = out.index('{\n  "books"')
    printed, _end = json.JSONDecoder().raw_decode(out[start:])
    assert printed == {"books": [BOOKS[0]], "entries_on_page": 1}


def test_a_page_with_no_books_says_so(google, capsys) -> None:
    google.replies.append(_body([]))

    assert script.main([URL, "--read", "--yes"]) == 0
    assert "The page names no books." in capsys.readouterr().out


def test_a_page_the_provider_did_not_read_exits_three_and_prints_no_books(google, capsys) -> None:
    google.replies.append(_body(BOOKS, status="URL_RETRIEVAL_STATUS_PAYWALL"))

    status = script.main([URL, "--read", "--yes"])

    out = capsys.readouterr().out
    assert status == 3 and "Not read (unreadable: unreadable:paywall)" in out
    assert "Glass Orchard" not in out
    _no_secret_or_address(out)


def test_a_missing_key_is_a_failed_read_that_names_no_key(monkeypatch, capsys) -> None:
    from agentic_librarian.core.api_keys import GEMINI_KEY_ENV, LEGACY_KEY_ENV

    def refuse(*args, **kwargs):
        raise AssertionError("a request left the machine")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.delenv(GEMINI_KEY_ENV, raising=False)
    monkeypatch.delenv(LEGACY_KEY_ENV, raising=False)
    gemini_helper._shared_client.cache_clear()

    status = script.main([URL, "--read", "--yes"])

    out = capsys.readouterr().out
    assert status == 3 and "Not read (failed: ValueError)" in out
    gemini_helper._shared_client.cache_clear()


# --- for the paid trial (review of #412) -----------------------------------------------------------------------


def test_a_read_without_yes_says_it_is_paid_and_asks_nobody(google, capsys) -> None:
    status = script.main([URL, "--read"])

    out = capsys.readouterr().out
    assert status == 4 and google.sent == []
    assert "Paid call: one Gemini read, about 1 to 1.5 cents" in out and "--yes" in out
    _no_secret_or_address(out)


def test_the_paid_line_comes_before_the_call(google, capsys) -> None:
    google.replies.append(_body(BOOKS))

    assert script.main([URL, "--read", "--yes"]) == 0

    out = capsys.readouterr().out
    assert out.index("Paid call:") < out.index("page_read") < out.index("1. The Glass Orchard")


@pytest.mark.parametrize("status", ["URL_RETRIEVAL_STATUS_SUCCESS", "URL_RETRIEVAL_STATUS_PAYWALL"])
def test_after_a_read_the_tokens_are_printed_from_the_response_itself(google, capsys, status) -> None:
    body = _body(BOOKS, status=status)
    body["usageMetadata"]["thoughtsTokenCount"] = 40
    google.replies.append(body)

    script.main([URL, "--read", "--yes"])

    out = capsys.readouterr().out
    assert (
        "Tokens: prompt 700, page read by the tool 5000, output 300, thinking 40 (model gemini-3.5-flash-lite)" in out
    )
    assert "Provider reported" not in out
    _no_secret_or_address(out)


def test_show_metadata_prints_the_addresses_as_the_provider_reported_them(google, capsys) -> None:
    body = _body(BOOKS)
    body["candidates"][0]["urlContextMetadata"]["urlMetadata"].append(
        {"retrievedUrl": "https://elsewhere.example/a", "urlRetrievalStatus": "URL_RETRIEVAL_STATUS_SUCCESS"}
    )
    google.replies.append(body)

    assert script.main([URL, "--read", "--yes", "--show-metadata"]) == 3

    out = capsys.readouterr().out
    assert f"Provider reported: {URL} URL_RETRIEVAL_STATUS_SUCCESS" in out
    assert "Provider reported: https://elsewhere.example/a URL_RETRIEVAL_STATUS_SUCCESS" in out
    assert "Not read (unreadable: unreadable:other_url)" in out


def test_show_metadata_says_when_there_was_no_record(google, capsys) -> None:
    body = _body(BOOKS)
    del body["candidates"][0]["urlContextMetadata"]
    google.replies.append(body)

    assert script.main([URL, "--read", "--yes", "--show-metadata"]) == 3
    assert "Provider reported: no record of any address" in capsys.readouterr().out


def test_a_run_leaves_the_helpers_metering_as_it_found_it(google, capsys) -> None:
    before = gemini_helper._meter
    google.replies.append(_body(BOOKS))

    script.main([URL, "--read", "--yes"])

    assert gemini_helper._meter is before


@pytest.mark.parametrize("argv", [[URL], [URL, "--read"], [URL, "--read", "--yes"], ["ftp://example.com/"]])
def test_a_run_leaves_the_usage_loggers_level_as_it_found_it(google, capsys, usage_logger_unset, argv) -> None:
    """CI run 52699415572: a level left at ERROR silenced the usage warning that test_usage_recorder.py reads."""
    import logging

    google.replies.append(_body(BOOKS))

    script.main(argv)

    assert usage_logger_unset.level == logging.NOTSET


def test_a_read_with_no_response_in_time_says_it_may_still_be_billed(google, capsys, monkeypatch) -> None:
    """The helper's thread runs on after the read gives up; a late answer is billed but never reaches us."""
    from agentic_librarian.agents import helpers

    monkeypatch.setattr(helpers, "_in_time", lambda run, request: (_ for _ in ()).throw(TimeoutError()))

    status = script.main([URL, "--read", "--yes", "--seconds", "1"])

    out = capsys.readouterr().out
    assert status == 3 and "Not read (failed: TimeoutError)" in out
    assert "No response came in time: the call may still be billed; the provider's console has the count." in out


def test_a_short_link_is_refused_with_the_advice_to_paste_the_full_address(google, capsys) -> None:
    assert script.main(["https://tinyurl.com/abc", "--read", "--yes"]) == 2

    out = capsys.readouterr().out
    assert out.startswith("Refused (shortener): a short link hides where it leads: paste the full address.")
    assert google.sent == []
