"""Operator CLI: proposed tropes, the trope discriminator and the trope digest (GH #204, ADR-088).

  python scripts/trope_vocabulary.py list
  python scripts/trope_vocabulary.py run --dry-run                 # what would be screened and tried; no call
  python scripts/trope_vocabulary.py run --max-grounded-calls 50   # paid: grounded calls
  python scripts/trope_vocabulary.py trial --existing 20 --out r.json   # read-only; paid unless --estimate
  python scripts/trope_vocabulary.py trial --proposed --estimate        # read-only; no call
  python scripts/trope_vocabulary.py trial --input names.json
  python scripts/trope_vocabulary.py decide --name "Chosen Family" accept \
      --definition "Unrelated people become a family of their own." --reason "..."
  python scripts/trope_vocabulary.py decide --name "Found-Family" alias --alias-to "Found Family" --reason "..."
  python scripts/trope_vocabulary.py remove --name "Chosen Family" --reason "..." [--alias-to "Found Family"]
  python scripts/trope_vocabulary.py digest --dry-run

`trial` writes nothing to the database: every session it opens is READ ONLY. `decide accept` on
a removed trope re-approves it. The production image has no scripts/ directory: the Cloud Run
jobs run `python -m agentic_librarian.etl.trope_vocabulary` (infra/13-trope-vocabulary-jobs.sh).

Reads DATABASE_URL and GEMINI_API_KEY (else GOOGLE_SEARCH_API_KEY); the models are the style discriminator's
(STYLE_RESEARCH_MODEL and STYLE_CLASSIFY_MODEL). See agentic_librarian/etl/trope_vocabulary.py
and docs/runbooks/trope-vocabulary.md.
"""

import sys

from agentic_librarian.etl.trope_vocabulary import main

if __name__ == "__main__":
    sys.exit(main())
