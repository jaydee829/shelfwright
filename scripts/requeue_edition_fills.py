"""Operator CLI: queue the fill for every empty edition a reader chose (GH #304).

Dry run (reads the database, writes the report, queues nothing):

  python scripts/requeue_edition_fills.py --report <report.json | gs://bucket/object> [--limit N]

Queue the fills of a reviewed report, for the editions that are still empty, one every
--interval-seconds (default 30; each task is given its start time, the tool does not wait):

  python scripts/requeue_edition_fills.py --apply --report <report> --expect-report-sha256 <sha>
      [--interval-seconds N]

Reads DATABASE_URL (read-only in both modes). The apply also needs CLOUD_TASKS_QUEUE,
ENRICH_TARGET_BASE_URL, ENRICH_INVOKER_SA and ENRICH_OIDC_AUDIENCE, and Google credentials
that may create tasks on that queue. A queued fill writes to the catalog, and an
audiobook's fill also starts the style scout of its work. See agentic_librarian/etl/edition_fill_sweep.py for the
classes and the gate, and docs/runbooks/edition-fill-sweep-304.md for the procedure.
"""

import sys

from agentic_librarian.etl.edition_fill_sweep import main

if __name__ == "__main__":
    sys.exit(main())
