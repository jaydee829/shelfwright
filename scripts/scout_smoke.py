"""Operator smoke test for the fast scouts: LIVE, never CI.

Runs a short list of titles through the fast scout tier (Hardcover, Google Books, then Open
Library; GH #201) exactly as `enrich_fast` does, ISBN cross-check included, against the real APIs, and prints for each title what every source
returned, whether the record guard accepted or discarded it and why, and what the merge would
store. Nothing is written anywhere: no database, no files unless --json is given.

  python scripts/scout_smoke.py                      # the built-in list (GH #145 titles and more)
  python scripts/scout_smoke.py --format audiobook   # the built-in list in another format
  python scripts/scout_smoke.py --titles my.txt      # one "Title | Author | format" per line
  python scripts/scout_smoke.py --json out.json      # also write the rows as JSON

Needs HARDCOVER_API_KEY and GOOGLE_BOOKS_API_KEY in the environment, and GEMINI_API_KEY (or
GOOGLE_SEARCH_API_KEY) set as it is for the app (the guard's title matcher imports the enrichment module, which builds
the LLM scouts; the smoke test never calls them). It makes about five
requests per title (two of them to Open Library, which paces itself at one a second, plus up to
two ISBN lookups) and pauses between titles; keep the list short (Hardcover rate-limits: a
burst of quick requests gets a 429). Use it after any change to scouts/metadata_scout.py or scouts/record_guard.py: the
unit tests replay recorded responses, and only this shows what the sources answer today.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

from agentic_librarian.scouts.metadata_scout import BaseScout, GoogleBooksScout, HardcoverScout, ScoutManager
from agentic_librarian.scouts.open_library import OpenLibraryScout
from agentic_librarian.scouts.record_guard import judge_record

DEFAULT_FORMAT = "ebook"

# (title, author). The first block is the titles of GH #145 and its review; the last ten are
# ordinary popular books, three of them in the Goodreads "Title (Series, #n)" shape.
TITLES: list[tuple[str, str]] = [
    ("Cinder (The Lunar Chronicles, #1)", "Marissa Meyer"),
    ("Harry Potter and the Sorcerer's Stone", "J.K. Rowling"),
    ("Babel: An Arcane History", "R.F. Kuang"),
    ("Dungeon Crawler Carl", "Matt Dinniman"),
    ("Ender's Shadow", "Orson Scott Card"),
    ("Mistborn", "Brandon Sanderson"),
    ("Harrow the Ninth", "Tamsyn Muir"),
    ("Beware of Chicken 2", "Casualfarmer"),
    ("Project Hail Mary", "Andy Weir"),
    ("Cress", "Marissa Meyer"),
    ("The Hobbit", "J.R.R. Tolkien"),
    ("Dune: House Atreides", "Brian Herbert"),
    ("The Well of Ascension", "Brandon Sanderson"),
    ("The Fall of Crazy House", "James Patterson"),
    ("Of Darkness and Dawn", "Will Wight"),
    ("This Vicious Cure", "Emily Suvada"),
    ("Ender's Game", "Orson Scott Card"),
    ("The Shadow of the Gods", "John Gwynne"),
    ("Dungeon Crawler Carl Book 4", "Matt Dinniman"),
    ("The Shadow Cabinet", "Juno Dawson"),
    ("Crazy House", "James Patterson"),
    ("Of Dawn and Darkness", "Will Wight"),
    ("Of Sea and Shadow", "Will Wight"),
    ("Of Shadow and Sea", "Will Wight"),
    ("This Mortal Coil", "Emily Suvada"),
    ("The Martian", "Andy Weir"),
    ("Pride and Prejudice", "Jane Austen"),
    ("The Name of the Wind (The Kingkiller Chronicle, #1)", "Patrick Rothfuss"),
    ("The Hunger Games (The Hunger Games, #1)", "Suzanne Collins"),
    ("Fourth Wing (The Empyrean, #1)", "Rebecca Yarros"),
    ("Piranesi", "Susanna Clarke"),
    ("The Way of Kings", "Brandon Sanderson"),
    ("Legends & Lattes", "Travis Baldree"),
    ("A Court of Thorns and Roses", "Sarah J. Maas"),
    ("The Midnight Library", "Matt Haig"),
]


def fast_scouts() -> list[tuple[BaseScout, int]]:
    """The fast tier, as orchestration.definitions.create_fast_scout_manager registers it.
    Built here because importing that module also builds the LLM scouts, which need more keys."""
    return [(HardcoverScout(), 1), (GoogleBooksScout(), 2), (OpenLibraryScout(), 3)]


class _Replay(BaseScout):
    """Hands the merge a result that was already fetched, so each source is asked once. ISBN
    lookups for the cross-check go to the real source."""

    def __init__(self, source: BaseScout, result: dict):
        super().__init__()
        self.source_name = source.source_name
        self.catalog_record = source.catalog_record
        self.isbn_lookup_order = source.isbn_lookup_order
        self.isbn_lookup_skips_audio = source.isbn_lookup_skips_audio
        self._source = source
        self._result = result

    def search(self, title: str, author: str, **kwargs) -> dict:
        return self._result

    def lookup_isbn(self, isbn: str) -> dict | None:
        return self._source.lookup_isbn(isbn)


def _full_title(record: dict) -> str | None:
    title, subtitle = record.get("title"), record.get("subtitle")
    return f"{title}: {subtitle}" if title and subtitle else title


def run_one(title: str, author: str, fmt: str) -> dict:
    """Ask each fast scout once, judge its record, and merge as ScoutManager would."""
    replay = ScoutManager()
    sources = []
    for scout, priority in fast_scouts():
        try:
            record = scout.search(title, author, format=fmt) or {}
        except Exception as error:  # noqa: BLE001 - a smoke test reports a failing source and goes on
            record = {}
            sources.append({"source": scout.source_name, "outcome": f"error: {error}"})
        else:
            refusal = judge_record(record, title=title, author=author) if record else "the source returned nothing"
            sources.append(
                {
                    "source": scout.source_name,
                    "outcome": "accepted" if refusal is None else f"discarded ({refusal})",
                    "record_title": _full_title(record),
                    "record_authors": [c.get("name") for c in record.get("contributors") or []],
                    "isbn_13": record.get("isbn_13") or None,
                    "page_count": record.get("page_count"),
                }
            )
        replay.register_scout(_Replay(scout, record), priority=priority)
    merged = replay.enrich(title, author, format=fmt)
    return {
        "title": title,
        "author": author,
        "format": fmt,
        "sources": sources,
        "found": bool(merged),
        "accepted_from": merged.get("source_priority", []),
        "isbn_13": merged.get("isbn_13"),
        "page_count": merged.get("page_count"),
        "publication_date": merged.get("publication_date"),
        "has_description": bool(merged.get("description")),
        "genres": len(merged.get("genres") or []),
    }


def _read_titles(path: Path) -> list[tuple[str, str, str]]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = [part.strip() for part in line.split("#", 1)[0].split("|")]
        if len(parts) >= 2 and parts[0] and parts[1]:
            rows.append((parts[0], parts[1], parts[2] if len(parts) > 2 and parts[2] else DEFAULT_FORMAT))
    return rows


def main(argv: list[str] | None = None) -> int:
    """Run the list and print one block per title. Returns 0 always: it reports, it does not judge."""
    parser = argparse.ArgumentParser(description="Live smoke test of the fast scouts and the record guard (GH #145).")
    parser.add_argument("--titles", type=Path, help='File of "Title | Author | format" lines (# comments).')
    parser.add_argument("--json", type=Path, help="Also write the rows to this JSON file.")
    parser.add_argument(
        "--format",
        default=DEFAULT_FORMAT,
        help="Format for the built-in list: ebook, audiobook, paperback or hardcover (default ebook).",
    )
    parser.add_argument("--pause", type=float, default=2.5, help="Seconds between titles (default 2.5).")
    args = parser.parse_args(argv)
    # The record guard's discards and the ISBN cross-check's decisions are log lines.
    logging.basicConfig(level=logging.WARNING, format="  log: %(message)s")
    logging.getLogger("agentic_librarian.scouts.isbn_check").setLevel(logging.INFO)

    titles = _read_titles(args.titles) if args.titles else [(title, author, args.format) for title, author in TITLES]
    rows = []
    for index, (title, author, fmt) in enumerate(titles):
        if index:
            time.sleep(args.pause)
        row = run_one(title, author, fmt)
        rows.append(row)
        verdict = "FOUND" if row["found"] else "NOT FOUND"
        print(f"\n{verdict}: {title!r} by {author} [{fmt}]")
        for source in row["sources"]:
            print(f"  {source['source']}: {source['outcome']}")
            if source.get("record_title"):
                print(
                    f"      {source['record_title']!r} by {source['record_authors']} "
                    f"isbn={source['isbn_13']} pages={source['page_count']}"
                )
        if row["found"]:
            print(
                f"  stored: isbn={row['isbn_13']} pages={row['page_count']} published={row['publication_date']} "
                f"description={'yes' if row['has_description'] else 'no'} genres={row['genres']}"
            )
    found = sum(row["found"] for row in rows)
    with_isbn = [row["isbn_13"] for row in rows if row["isbn_13"]]
    other_group = [isbn for isbn in with_isbn if not isbn.startswith(("9780", "9781", "9798"))]
    print(
        f"\n{found} of {len(rows)} found; {len(with_isbn)} with an ISBN, {found - len(with_isbn)} found without one; "
        f"{len(other_group)} ISBN(s) outside the English-language groups{': ' + ', '.join(other_group) if other_group else ''}."
    )
    if args.json:
        args.json.write_text(json.dumps(rows, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
