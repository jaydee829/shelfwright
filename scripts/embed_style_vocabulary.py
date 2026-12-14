"""Operator CLI: embed the style vocabulary's tags (GH #72; ADR-076).

Report what would be embedded (changes nothing, calls no model):

  python scripts/embed_style_vocabulary.py

Embed every approved tag that has no embedding and store the vectors:

  python scripts/embed_style_vocabulary.py --apply

Reads DATABASE_URL and GEMINI_API_KEY (else GOOGLE_SEARCH_API_KEY). Idempotent: a tag that already has an
embedding is never re-embedded or overwritten, so it is safe to run again after a tag is
accepted into the vocabulary. See agentic_librarian/style_vocab/tag_embeddings.py and
docs/runbooks/style-tags-rollout.md.
"""

import sys

from agentic_librarian.style_vocab.tag_embeddings import main

if __name__ == "__main__":
    sys.exit(main())
