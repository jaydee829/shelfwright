"""Operator CLI: store titles without the series that the books' series links carry (GH #300, ADR-129), and give a
book an alternative title it is found under as well (`also` lines of the corrections file, GH #373, ADR-136).

Dry run (changes nothing; writes the report and, beside it, the same as a table to read):

  python scripts/retitle_works.py --report <report.json | gs://bucket/object.json> [--corrections <file>]

Apply exactly a reviewed report, refusing on any drift:

  python scripts/retitle_works.py --apply --report <report> --expect-report-sha256 <sha>

Give the titles of an applied report back:

  python scripts/retitle_works.py --undo --report <report> --expect-report-sha256 <sha>

Reads DATABASE_URL and nothing else. See agentic_librarian/etl/retitle.py for the rules and the gate, and
docs/runbooks/retitle-works.md for the procedure.
"""

import sys

from agentic_librarian.etl.retitle import main

if __name__ == "__main__":
    # It prints titles, and a Windows pipe takes few characters: a "™" must not end a run whose report is written.
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
