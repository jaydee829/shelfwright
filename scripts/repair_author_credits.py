"""Operator CLI: split combined author credits, merge near-duplicate authors on one work and
remove operator-named wrong contributor links (GH #203).

Audit and dry run (writes the report, changes nothing):

  python scripts/repair_author_credits.py --report <report.json | gs://bucket/object>

Plan again with the links judged wrong (and authors to leave alone):

  python scripts/repair_author_credits.py --report <new report> --remove-links <file> [--exclude-authors <file>]

Apply exactly a reviewed report, refusing on any drift:

  python scripts/repair_author_credits.py --apply --report <report> --expect-report-sha256 <sha>

Reads DATABASE_URL. See agentic_librarian/etl/author_credit_repair.py for the classes and the
gate, and docs/runbooks/author-credit-repair-203.md for the procedure.
"""

import sys

from agentic_librarian.etl.author_credit_repair import main

if __name__ == "__main__":
    sys.exit(main())
