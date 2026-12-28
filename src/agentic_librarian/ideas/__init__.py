"""From a reader's request to books, by way of ideas (GH #347, ADR-122).

The Analyst thinks up three ideas for books (`analyst`, in the format of `answer`), and the catalog is
searched for each by itself, saying honestly whether it holds a good match (`search`; the rule is `match`,
and `phrases` reads what was asked for and what to avoid). `names` is what the catalog calls things.

Nothing in the chat calls this yet: the cycle that does is the next pull request (design
docs/superpowers/specs/2026-12-28-agent-jobs-design.md, slice 1).

No module here imports ADK or knows which provider answers (`agents/helpers.py`).
"""
