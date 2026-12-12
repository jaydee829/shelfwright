"""Operator CLI: undo the style scouts stored in a time window (GH #72).

Dry run (writes the report, deletes nothing):

  python scripts/rollback_style_tags.py --report <report.json> --since 2027-01-05T00:00:00+00:00 --until 2027-01-06T00:00:00+00:00

Delete exactly the entities in the reviewed report:

  python scripts/rollback_style_tags.py --apply --report <report.json>

Reads DATABASE_URL. See agentic_librarian/etl/style_rollback.py and
docs/runbooks/style-rescout.md (Rollback). Destructive: the owner approves the report.
"""

import sys

from agentic_librarian.etl.style_rollback import main

if __name__ == "__main__":
    sys.exit(main())
