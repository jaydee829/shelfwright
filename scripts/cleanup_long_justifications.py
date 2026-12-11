"""Operator CLI: blank the pre-fix group justifications on active picks (GH #128).

Dry run (writes the report, changes nothing), selecting by a reviewed list of ids or by length:

  python scripts/cleanup_long_justifications.py --dry-run --ids-file <ids.txt> --report <report.json>
  python scripts/cleanup_long_justifications.py --dry-run --report <report.json>

Apply exactly the rows in a reviewed report, refusing on any drift:

  python scripts/cleanup_long_justifications.py --apply --report <report.json>

Reads DATABASE_URL. See agentic_librarian/etl/justification_cleanup.py for the selections and
the gate, and docs/runbooks/justification-cleanup-128.md for the procedure.
"""

import sys

from agentic_librarian.etl.justification_cleanup import main

if __name__ == "__main__":
    sys.exit(main())
