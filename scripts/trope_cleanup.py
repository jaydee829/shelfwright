"""Operator CLI: take tropes out of use as one reviewed list (GH #377, ADR-135).

Plan (changes nothing; writes the report and, beside it, the same as a table to read):

  python scripts/trope_cleanup.py plan --rule genre-mood-words [--min-works 10] --report <report.json | gs://...>
  python scripts/trope_cleanup.py plan --list <file of trope ids or exact names> --report <report>

Apply exactly a reviewed report, refusing on any drift:

  python scripts/trope_cleanup.py apply --report <report> --expect-report-sha256 <sha> --backup-id <id>

Re-approve what an applied report removed:

  python scripts/trope_cleanup.py undo --report <report> --expect-report-sha256 <sha>

Reads DATABASE_URL and nothing else; calls no model and no embedder. The production image has no scripts/
directory: run `python -m agentic_librarian.etl.trope_cleanup` there. See agentic_librarian/etl/trope_cleanup.py
for the rules and the gate, and docs/runbooks/trope-cleanup.md for the procedure.
"""

import sys

from agentic_librarian.etl.trope_cleanup import main

if __name__ == "__main__":
    # Trope names hold dashes and arrows, and a Windows pipe takes few characters.
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
