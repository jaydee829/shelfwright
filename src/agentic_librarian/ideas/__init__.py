"""From a reader's request to books, by way of ideas (GH #347, ADR-122, ADR-124).

The Analyst thinks up three ideas for books (`analyst`, in the format of `answer`), and the catalog is
searched for each by itself, saying honestly whether it holds a good match (`search`; the rule is `match`,
and `phrases` reads what was asked for and what to avoid). `names` is what the catalog calls things.

`cycle.find_books` runs all of it for the Librarian, with `CHAT_IDEAS` on: the ideas, the catalog and, side by side,
the web for every idea (`web`), the look-up of what the web named (`finds`), and one answer (`reply`). `turn_state`
keeps the limits of a turn, and `record` what a search did. The design is slice 1 of
docs/superpowers/specs/2026-12-28-agent-jobs-design.md.

No module here imports ADK or knows which provider answers (`agents/helpers.py`).
"""
