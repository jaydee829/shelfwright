"""Operator CLI: blank the pre-fix multi-book justifications on active picks (GH #128).

  python scripts/cleanup_long_justifications.py --report data/reports/justification-cleanup-<stamp>.json
  python scripts/cleanup_long_justifications.py --apply --report data/reports/justification-cleanup-<stamp>.json

The first form is a dry run: it writes the report and changes nothing. The second applies
exactly the rows in that report and refuses on any drift. Reads DATABASE_URL. See
agentic_librarian/etl/justification_cleanup.py for the selection and the gate, and
docs/runbooks/justification-cleanup-128.md for the procedure.
"""

import sys

from agentic_librarian.etl.justification_cleanup import main

if __name__ == "__main__":
    sys.exit(main())
