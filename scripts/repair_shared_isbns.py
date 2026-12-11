"""Operator CLI: blank every ISBN that sits on more than one work (GH #145).

Dry run (writes the report, changes nothing):

  python scripts/repair_shared_isbns.py --dry-run --report <report.json>

Apply exactly the editions in a reviewed report, refusing on any drift:

  python scripts/repair_shared_isbns.py --apply --report <report.json>

Reads DATABASE_URL. See agentic_librarian/etl/isbn_repair.py for the selection and the gate,
and docs/runbooks/isbn-repair-145.md for the procedure.
"""

import sys

from agentic_librarian.etl.isbn_repair import main

if __name__ == "__main__":
    sys.exit(main())
