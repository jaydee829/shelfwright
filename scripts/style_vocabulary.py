"""Operator CLI: the style vocabulary's proposed tags, the discriminator and the digest (GH #72, ADR-085).

  python scripts/style_vocabulary.py list
  python scripts/style_vocabulary.py run --dry-run                 # what would be tried; no call
  python scripts/style_vocabulary.py run --max-grounded-calls 50   # paid: grounded calls
  python scripts/style_vocabulary.py trial --input proposals.json [--legacy-field tone] [--estimate] [--out r.json]
  python scripts/style_vocabulary.py decide --scope book --field tone --name Cozy accept \\
      --definition "Comfortable, safe and gentle." --reason "..."
  python scripts/style_vocabulary.py decide --scope book --field tone --name "Emotional Intense" alias \\
      --alias-to "Emotionally Intense" --reason "..."
  python scripts/style_vocabulary.py remove --scope book --field tone --name Cozy --reason "..." [--alias-to Playful]
  python scripts/style_vocabulary.py digest --dry-run

`trial` writes nothing to the database (with --from-db it reads the live vocabulary in a
read-only transaction); it makes model calls unless --estimate is given. `decide accept` on a
removed tag re-approves it. The production image has no scripts/ directory: the Cloud Run jobs
run `python -m agentic_librarian.etl.style_vocabulary` (infra/12-style-vocabulary-jobs.sh).

Reads DATABASE_URL and GEMINI_API_KEY (else GOOGLE_SEARCH_API_KEY); the models are STYLE_RESEARCH_MODEL and
STYLE_CLASSIFY_MODEL. See agentic_librarian/etl/style_vocabulary.py and
docs/runbooks/style-rescout.md section 9.
"""

import sys

from agentic_librarian.etl.style_vocabulary import main

if __name__ == "__main__":
    sys.exit(main())
