"""Operator command (slice 1 of GH #56, ADR-137): may this link be read, and what books does the page list?

It runs the link check of `ideas/page.py` on one address, as if a reader had pasted it, and prints what was decided.
With `--read` it then has Gemini read the page with its own page reader (a paid call, about 1 to 1.5 cents by the
design's estimate, not measured) and prints the entries it gave back. Our machine never opens the page: Google does.

    python scripts/read_link.py https://example.com/anticipated-2027                 # the check alone; asks nobody
    python scripts/read_link.py https://example.com/anticipated-2027 --read --yes    # and the read (paid)
    python scripts/read_link.py URL --read --yes --start-at 31 --seconds 30 --json
    python scripts/read_link.py URL --read --yes --show-metadata                     # our own trial pages only

GEMINI_API_KEY comes from the environment (only `--read` needs it); GROUNDING_MODEL chooses the model as in the app.
Nothing is written to a database: the usage row the read would make has no reader here and is dropped, so the token
counts are printed from the response itself, the page Google read (`tool_use_prompt_token_count`) apart. What the page
says is printed as data, one cleaned line per field; no address from the page is printed, and of the reader's link
only its domain. `--show-metadata` prints Google's record of what it read, addresses as Google reported them: for the
trial's own pages, which are no reader's.

Exit status: 0 when the link may be read (and, with `--read --yes`, was read); 2 when the check refuses it; 3 when the
read failed or the provider did not report reading exactly that page; 4 when `--read` came without `--yes`.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import sys
import time
import unicodedata
from collections.abc import Iterator
from typing import Any

from agentic_librarian.agents import gemini_helper
from agentic_librarian.agents.helpers import HelperAnswer
from agentic_librarian.ideas import page
from agentic_librarian.ideas.page import PageBooks

ALLOWED, REFUSED, UNREAD, NOT_CONFIRMED = 0, 2, 3, 4
PAID = "Paid call: one Gemini read, about 1 to 1.5 cents (the design's estimate, not measured)."

WHY = {
    "too_long": f"the address is longer than {page.MAX_LINK_CHARS} characters",
    "malformed": "the address could be read two ways (a space, a control character, a backslash or an odd host)",
    "not_web": "only http and https addresses are read",
    "credentials": "the address carries a user name or password",
    "ip_address": "the address is an IP address, in one spelling or another",
    "not_public": "the name is never a public site (localhost, .internal, a single word...)",
    "port": "the address names a port other than its scheme's default",
    "pdf": "PDFs are left out for now",
    "refused_site": "the site is on the fixed list of refused sites (shops, social networks, video, Goodreads, StoryGraph)",
    "shortener": "a short link hides where it leads: paste the full address",
    "embedded_link": "the address carries inside it a listed site or a private place, which the provider might read instead",
    "not_pasted": "the address is not word for word in the reader's message",
}


def main(argv: list[str] | None = None) -> int:
    """Check one address, and read it with ``--read``.

    Args:
        argv: The command line, without the program's name.

    Returns:
        The exit status.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("url", help="the address, as a reader would paste it")
    parser.add_argument(
        "--read", action="store_true", help="have Gemini read the page (paid); without it, the check alone"
    )
    parser.add_argument("--start-at", type=int, default=1, help="the page's entry to begin at (default 1)")
    parser.add_argument("--seconds", type=float, default=page.READ_SECONDS, help="how long the read may take")
    parser.add_argument("--yes", action="store_true", help="go on with the paid call that --read makes")
    parser.add_argument("--json", action="store_true", help="print the entries as JSON")
    parser.add_argument(
        "--show-metadata",
        action="store_true",
        help="print the addresses Google reports it read: for our own trial pages only",
    )
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):  # a title in another script must not end the run on a narrow console
        sys.stdout.reconfigure(errors="replace")

    checked = page.check_link(args.url, [args.url])
    if not checked.allowed:
        print(f"Refused ({checked.refusal}): {WHY[checked.refusal]}. Domain: {checked.domain or '-'}")
        return REFUSED
    print(f"Allowed. Domain: {checked.domain}")
    if not args.read:
        print("Not read: add --read to have Gemini read it (a paid call).")
        return ALLOWED

    print(PAID)
    if not args.yes:
        print("Not read: add --yes to make it.")
        return NOT_CONFIRMED

    began = time.monotonic()
    with _keeping_responses() as responses:
        answer = page.read_page(args.url, [args.url], seconds=args.seconds, start_at=args.start_at)
    took = time.monotonic() - began
    if answer.data is None:
        print(f"Not read ({answer.problem}: {answer.detail}) after {took:.1f} s")
    else:
        _show(answer, took, args.start_at, as_json=args.json)
    _report(responses, show_metadata=args.show_metadata)
    return UNREAD if answer.data is None else ALLOWED


@contextlib.contextmanager
def _keeping_responses() -> Iterator[list[Any]]:
    """Gemini's responses to this run, kept as they are metered: the usage row itself is dropped without a reader."""
    kept: list[Any] = []
    meter = gemini_helper._meter

    def keep(request: Any, response: Any) -> None:
        kept.append(response)
        meter(request, response)

    # A usage row needs a reader; this command has none, and the row is dropped. Its warning is not the operator's
    # news. Both changes are undone afterwards: a process that goes on (a test run) must find them as they were.
    usage_logger = logging.getLogger("agentic_librarian.core.usage")
    level = usage_logger.level
    usage_logger.setLevel(logging.ERROR)
    gemini_helper._meter = keep
    try:
        yield kept
    finally:
        gemini_helper._meter = meter
        usage_logger.setLevel(level)


def _report(responses: list[Any], *, show_metadata: bool) -> None:
    if not responses:
        # The helper's thread runs on after the read gives up: a late answer is billed but never reaches this run.
        print("Tokens: no response came")
        print("No response came in time: the call may still be billed; the provider's console has the count.")
        return
    for response in responses:
        usage = response.usage_metadata

        def count(name: str, usage: Any = usage) -> int:
            return int(getattr(usage, name, 0) or 0)

        print(
            f"Tokens: prompt {count('prompt_token_count')}, page read by the tool {count('tool_use_prompt_token_count')},"
            f" output {count('candidates_token_count')}, thinking {count('thoughts_token_count')}"
            f" (model {response.model_version or '-'})"
        )
        if show_metadata:
            candidate = (response.candidates or [None])[0]
            record = candidate.url_context_metadata if candidate is not None else None
            entries = (record.url_metadata if record is not None else None) or []
            if not entries:
                print("Provider reported: no record of any address")
            for entry in entries:
                status = getattr(entry.url_retrieval_status, "value", entry.url_retrieval_status)
                print(f"Provider reported: {_printable(entry.retrieved_url)} {_printable(status)}")


def _printable(value: object) -> str:
    """Text from a provider, without the control characters that could drive the operator's terminal."""
    return "".join(c for c in str(value or "-") if unicodedata.category(c)[0] != "C")


def _show(answer: HelperAnswer[PageBooks], took: float, start_at: int, *, as_json: bool) -> None:
    read = answer.data
    assert read is not None
    if as_json:
        print(json.dumps(read.model_dump(), indent=2, ensure_ascii=False))
    else:
        for number, book in enumerate(read.books, start=start_at):
            print(f"{number:3}. {book.title}" + (f" - {book.author}" if book.author else ""))
            if book.about:
                print(f"     {book.about}")
    if not read.books:
        print(f"The page names no books. Read in {took:.1f} s")
        return
    last = start_at - 1 + len(read.books)
    print(f"Read entries {start_at} to {last} of {read.entries_on_page} on the page in {took:.1f} s")


if __name__ == "__main__":
    sys.exit(main())
