"""Operator CLI: merge name-variant narrator rows and backfill Hardcover's narrators and length
onto audiobook editions (GH #193, #236).

Dry run (asks Hardcover, writes the report, changes nothing):

  python scripts/repair_narrators.py --report <report.json | gs://bucket/object>

Plan again with the disagreements the owner approved:

  python scripts/repair_narrators.py --report <new report> --approve <file> [--exclude-narrators <file>]

Apply exactly a reviewed report, refusing on any drift:

  python scripts/repair_narrators.py --apply --report <report> --require-report-sha256 <sha>

Reads DATABASE_URL and, for the dry run, HARDCOVER_API_KEY. See
agentic_librarian/etl/narrator_repair.py for the rules and the gate, and
docs/runbooks/narrator-repair.md for the procedure.
"""

import sys

from agentic_librarian.etl.narrator_repair import main

if __name__ == "__main__":
    sys.exit(main())
