"""Operator CLI: give existing works their series links, and correct one work's link (GH #300).

Dry run (asks Hardcover, and Open Library about the books whose label disagrees; writes the
report; changes nothing). The answers are kept in the checkpoint, so the same command
continues a run that stopped:

  python scripts/backfill_series_links.py --report <report.json | gs://bucket/object> \
      --checkpoint data/reports/series-links-answers.jsonl [--corrections <file>] [--limit N]

Correct or remove one work's link (asks no source):

  python scripts/backfill_series_links.py --report <report> --corrections <file> --corrections-only

Apply exactly a reviewed report, refusing on any drift (makes no network request):

  python scripts/backfill_series_links.py --apply --report <report> --expect-report-sha256 <sha>

Reads DATABASE_URL and, for a dry run that asks, HARDCOVER_API_KEY. See
agentic_librarian/etl/series_backfill.py for the rules and the gate, and
docs/runbooks/series-links-backfill.md for the procedure.
"""

import sys

from agentic_librarian.etl.series_backfill import main

if __name__ == "__main__":
    sys.exit(main())
