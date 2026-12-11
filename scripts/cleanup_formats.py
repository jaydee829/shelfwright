"""Operator CLI: collapse stored book formats to the four canonical values (GH #81).

Dry run (writes the report, changes nothing):

  python scripts/cleanup_formats.py --dry-run --report <report.json>

Apply exactly the plan in a reviewed report, refusing on any drift:

  python scripts/cleanup_formats.py --apply --report <report.json>

Reads DATABASE_URL. See agentic_librarian/etl/format_cleanup.py for what is planned and the
gate, and docs/runbooks/format-cleanup-81.md for the procedure.
"""

import sys

from agentic_librarian.etl.format_cleanup import main

if __name__ == "__main__":
    sys.exit(main())
