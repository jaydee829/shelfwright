"""Operator trial of the web identification (GH #201, ADR-084): LIVE, read-only, never CI.

Runs a short list of titles through `web_identify.identify` with the Gemini search provider,
exactly the search and extraction the fast pass's fallback makes, and prints and stores for
each: whether it identified the book and whether it verified it (with the reasons), the
corrected title and author, the search queries, every grounding source AS THE SDK RETURNED IT
(uri, page title, domain) next to the domain derived from it, the derived sites and
book-specific sites, the research note and the extraction.

No database, no daily cap, no catalog retry, no writes beyond --out. Each title costs one
grounded search (two when the provider records no search for the first question and the
retry fits under the stop) and, when the search answered, one ungrounded extraction (two when
the first answer does not fit the schema); the run stops hard after --max-searches searches
(default 6), retries included.

  python scripts/web_fallback_trial.py --input titles.json --out result.json [--max-searches N]

The input is a JSON list of {"title", "author", "kind"}. The Gemini key is read from
GEMINI_API_KEY (else GOOGLE_SEARCH_API_KEY, the pre-split key) in the environment and is
never printed or written.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

from agentic_librarian.scouts import web_identify

DEFAULT_MAX_SEARCHES = 6
# core/api_keys.gemini_api_key's order, inlined: this script imports nothing but web_identify.
KEY_ENVS = ("GEMINI_API_KEY", "GOOGLE_SEARCH_API_KEY")


class _Recording:
    """Wraps the searcher: counts searches and keeps the raw answers for the report."""

    def __init__(self, searcher: web_identify.WebSearcher):
        self.searcher = searcher
        self.searches = 0
        self.extraction: str | None = None

    def search(self, prompt: str) -> web_identify.WebEvidence:
        self.searches += 1
        return self.searcher.search(prompt)

    def extract(self, prompt: str) -> str:
        self.extraction = self.searcher.extract(prompt)
        return self.extraction


def _row(case: dict, found: web_identify.Identification, extraction: str | None) -> dict:
    evidence, record = found.evidence, found.record
    return {
        "typed": {key: case.get(key) for key in ("title", "author", "kind")},
        "attempts": found.attempts,
        "identified": found.identified,
        "not_identified_because": list(found.not_identified_because),
        "verified": found.verified,
        "not_verified_because": list(found.not_verified_because),
        "corrected": {"title": record.title, "author": record.author},
        "queries": list(evidence.queries),
        "grounding_record": evidence.record,
        "raw_sources": [
            {"uri": s.uri, "title": s.title, "sdk_domain": s.sdk_domain, "derived_domain": s.domain}
            for s in evidence.sources
        ],
        "domains": list(found.domains),
        "book_domains": list(found.book_domains),
        "research_note": evidence.text,
        "extraction_raw": extraction,
        "record": {
            "found": record.found,
            "title": record.title,
            "author": record.author,
            "year": record.year,
            "genres": list(record.genres),
            "description": record.description,
        },
    }


def _print(row: dict) -> None:
    typed = row["typed"]
    print(f"\n[{typed.get('kind')}] {typed.get('title')!r} by {typed.get('author')!r}")
    if "skipped" in row or "error" in row:
        print(f"  {row.get('skipped') or row.get('error')}")
        return
    print(f"  attempts={row['attempts']} identified={row['identified']} {row['not_identified_because'] or ''}")
    print(f"  verified={row['verified']} {row['not_verified_because'] or ''}")
    print(f"  corrected: {row['corrected']['title']!r} by {row['corrected']['author']!r}")
    print(f"  grounding record: {row['grounding_record']}; queries: {row['queries']}")
    for source in row["raw_sources"]:
        print(
            f"    source title={source['title']!r} sdk_domain={source['sdk_domain']!r} "
            f"-> derived={source['derived_domain']!r}  uri={source['uri']}"
        )
    print(f"  sites: {row['domains']}  book sites: {row['book_domains']}")
    print(f"  record: {row['record']}")


def run(cases: list[dict], searcher: web_identify.WebSearcher, max_searches: int) -> tuple[list[dict], int]:
    """Identify each case until the search budget is spent. Returns (rows, searches used)."""
    recording = _Recording(searcher)
    rows = []
    for case in cases:
        typed = {key: case.get(key) for key in ("title", "author", "kind")}
        if recording.searches >= max_searches:
            rows.append({"typed": typed, "skipped": f"max searches reached ({max_searches})"})
            continue
        recording.extraction = None
        try:
            found = web_identify.identify(
                str(case.get("title") or ""),
                str(case.get("author") or ""),
                recording,
                # The retry is a search too: it is allowed only within --max-searches.
                retry_allowed=lambda: recording.searches < max_searches,
            )
        except Exception as error:  # noqa: BLE001 - a trial reports a failed call and goes on
            rows.append({"typed": typed, "error": f"{type(error).__name__}: {error}"})
            continue
        rows.append(_row(case, found, recording.extraction))
    return rows, recording.searches


def main(argv: list[str] | None = None, searcher_factory: Callable[[], web_identify.WebSearcher] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Live, read-only trial of the web identification (GH #201).")
    parser.add_argument("--input", type=Path, required=True, help='JSON list of {"title", "author", "kind"}.')
    parser.add_argument("--out", type=Path, required=True, help="Where to write the results (JSON).")
    parser.add_argument("--max-searches", type=int, default=DEFAULT_MAX_SEARCHES, help="Hard stop (default 6).")
    args = parser.parse_args(argv)

    if not any(os.environ.get(name) for name in KEY_ENVS):
        print(f"{' or '.join(KEY_ENVS)} is not set in the environment; nothing was called.", file=sys.stderr)
        return 2
    cases = json.loads(args.input.read_text(encoding="utf-8"))
    searcher = (searcher_factory or web_identify.GeminiWebSearch)()
    rows, used = run(cases, searcher, max(args.max_searches, 0))
    for row in rows:
        _print(row)
    payload = {"searches_used": used, "max_searches": args.max_searches, "results": rows}
    args.out.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\n{used} search(es) used of {args.max_searches}; results in {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
