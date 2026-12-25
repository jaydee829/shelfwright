"""Operator CLI: rebuild the details of works that hold another book's details (GH #230).

Dry run (read-only; asks Hardcover, Google Books and Open Library under each work's Author
credits; no model; writes the report):

  python scripts/rebuild_work_details.py --works <file> --checkpoint <answers.jsonl> --report <report.json | gs://...>

Apply exactly a reviewed report, refusing on any drift (no request to any source):

  python scripts/rebuild_work_details.py --apply --report <report> --expect-report-sha256 <sha>

Queue the edition fills, then the deep passes, for what the apply cleared:

  python scripts/rebuild_work_details.py --queue --report <report> --expect-report-sha256 <sha>

Reads DATABASE_URL. `--help` lists every option. The rules are in
agentic_librarian/etl/work_rebuild.py; the procedure in docs/runbooks/work-rebuild-230.md.
"""

import sys

from agentic_librarian.etl.work_rebuild import main

if __name__ == "__main__":
    sys.exit(main())
