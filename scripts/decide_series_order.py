"""Operator CLI: decide whether each series' order matters, and record the owner's rulings (GH #300).

Trial on the first N series (asks Hardcover and the scout; writes the report, with the model
usage of the run; changes nothing). The answers are kept in the checkpoint, so the same
command continues a run that stopped and a later full run does not ask (or pay) again:

  python scripts/decide_series_order.py --report <report.json | gs://bucket/object> \
      --checkpoint data/reports/series-order-answers.jsonl --limit 20

The full dry run is the same command without --limit. The owner's rulings (asks nothing):

  python scripts/decide_series_order.py --report <report> --rulings-only \
      --set-order <series_id | hardcover:ID> on|off|clear "<reason>" [--set-order ...] [--rulings <file>]

Apply exactly a reviewed report, refusing on any drift (calls nothing):

  python scripts/decide_series_order.py --apply --report <report> --expect-report-sha256 <sha>

Reads DATABASE_URL and, for a dry run that asks, HARDCOVER_API_KEY and the grounded model's
key (GEMINI_API_KEY, or AGENT_BACKEND=claude). See agentic_librarian/etl/series_order.py for
the rules and the gate, and docs/runbooks/series-order.md for the procedure.
"""

import sys

from agentic_librarian.etl.series_order import main

if __name__ == "__main__":
    sys.exit(main())
