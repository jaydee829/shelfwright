"""Operator CLI: re-scout style tags for the catalog under a call budget (GH #72, #82).

Dry run (writes the report, scouts nothing, makes no model call):

  python scripts/rescout_styles.py --dry-run --report <report.json> [--only works authors ...]
      [--reasons never_scouted failed_due thin_due] [--ids <file>] [--limit N]

Scout exactly the entities in a reviewed report, within this run's budgets:

  python scripts/rescout_styles.py --apply --report <report.json> --max-calls N --max-grounded-calls M

Run the same --apply again to continue: entities scouted since the report are skipped.

Thin-book sweep (plan what is due and scout it at once, under the budgets):

  python scripts/rescout_styles.py --sweep --report <report.json> --limit N --max-calls N --max-grounded-calls M

Reads DATABASE_URL and GOOGLE_SEARCH_API_KEY; the models are STYLE_RESEARCH_MODEL and
STYLE_CLASSIFY_MODEL. See agentic_librarian/etl/style_rescout.py for the selection, the
budgets and the gate, and docs/runbooks/style-rescout.md for the procedure. This makes paid
model calls: every apply needs the owner's approval of its report.
"""

import sys

from agentic_librarian.etl.style_rescout import main

if __name__ == "__main__":
    sys.exit(main())
