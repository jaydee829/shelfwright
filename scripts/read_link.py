"""Operator command (slice 1 of GH #56, ADR-137): may this link be read, and what books does the page list?

It runs the link check of `ideas/page.py` on one address, as if a reader had pasted it, and prints what was decided.
With `--read` it then has Gemini read the page with its own page reader (a paid call, about 1 to 1.5 cents by the
design's estimate, not measured) and prints the entries it gave back. Our machine never opens the page: Google does.

    python scripts/read_link.py https://example.com/anticipated-2027           # the check alone; asks nobody
    python scripts/read_link.py https://example.com/anticipated-2027 --read    # and the read
    python scripts/read_link.py URL --read --start-at 31 --seconds 30 --json

GEMINI_API_KEY comes from the environment (only `--read` needs it); GROUNDING_MODEL chooses the model as in the app.
Nothing is written to a database: the usage row the read would make has no reader here and is dropped. What the page
says is printed as data, one cleaned line per field; no address from the page is printed.

Exit status: 0 when the link may be read (and, with `--read`, was read); 2 when the check refuses it; 3 when the read
failed or the provider did not report reading exactly that page.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time

from agentic_librarian.agents.helpers import HelperAnswer
from agentic_librarian.ideas import page
from agentic_librarian.ideas.page import PageBooks

ALLOWED, REFUSED, UNREAD = 0, 2, 3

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
    parser.add_argument("--json", action="store_true", help="print the entries as JSON")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):  # a title in another script must not end the run on a narrow console
        sys.stdout.reconfigure(errors="replace")
    # A usage row needs a reader; this command has none, and the row is dropped. Its warning is not the operator's news.
    logging.getLogger("agentic_librarian.core.usage").setLevel(logging.ERROR)

    checked = page.check_link(args.url, [args.url])
    if not checked.allowed:
        print(f"Refused ({checked.refusal}): {WHY[checked.refusal]}. Domain: {checked.domain or '-'}")
        return REFUSED
    print(f"Allowed. Domain: {checked.domain}")
    if not args.read:
        print("Not read: add --read to have Gemini read it (a paid call).")
        return ALLOWED

    began = time.monotonic()
    answer = page.read_page(checked, seconds=args.seconds, start_at=args.start_at)
    took = time.monotonic() - began
    if answer.data is None:
        print(f"Not read ({answer.problem}: {answer.detail}) after {took:.1f} s")
        return UNREAD
    _show(answer, took, args.start_at, as_json=args.json)
    return ALLOWED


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
