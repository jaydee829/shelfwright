"""Sample trial of the two-step style scout (GH #72, #82, #178). Operator tool.

For each sampled work, author, narrator and audiobook edition: one grounded RESEARCH call
that must search the web, then several ungrounded CLASSIFY runs of that one evidence note
against the style vocabulary. An item whose search did not fire, or which could not be
verified, is recorded as "not enough evidence" and is not classified. Writes a Markdown
and a JSON report. Reads a JSON file; writes to no database.

    python scripts/style_trial.py sample.json --dry-run          # no API calls
    python scripts/style_trial.py sample.json --limit 2          # small paid smoke test
    python scripts/style_trial.py sample.json --radar-a          # the full run

Input format, the SQL that produces it, and how to read the report:
docs/superpowers/specs/2026-12-11-style-vocabulary-design.md
"""

import sys

from agentic_librarian.style_vocab.trial import main

if __name__ == "__main__":
    sys.exit(main())
