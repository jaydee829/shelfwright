"""Sample trial of the style vocabulary (GH #72, #82, #178). Operator tool.

Scouts each sampled work, author, narrator and audiobook edition with the new vocabulary
prompts (twice by default), validates the answers and writes a Markdown and a JSON report.
Reads a JSON file; writes to no database.

    python scripts/style_trial.py sample.json --dry-run          # no API calls
    python scripts/style_trial.py sample.json --limit 3          # small paid smoke test
    python scripts/style_trial.py sample.json --grounded --radar-a
    python scripts/style_trial.py sample.json --ungrounded

Input format, the SQL that produces it, and how to read the report:
docs/superpowers/specs/2026-12-11-style-vocabulary-design.md
"""

import sys

from agentic_librarian.style_vocab.trial import main

if __name__ == "__main__":
    sys.exit(main())
