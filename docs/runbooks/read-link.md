# Reading a pasted link by hand (GH #56 slice 1, ADR-137)

`scripts/read_link.py` runs the chat's future link check and reading helper on one address. Nothing in the chat uses
them yet. Our machine never opens the page: Google's URL context reads it.

```bash
uv run python scripts/read_link.py "https://example.com/anticipated-2027"          # the check alone: free, asks nobody
uv run python scripts/read_link.py "https://example.com/anticipated-2027" --read   # the read: one paid Gemini call
uv run python scripts/read_link.py URL --read --start-at 31                        # "show me the rest"
uv run python scripts/read_link.py URL --read --json --seconds 30                  # longer limit, JSON entries
```

- **Needs** `GEMINI_API_KEY` in the environment for `--read` only; `GROUNDING_MODEL` picks the model as in the app.
- **Costs** about 1 to 1.5 cents a read by the design's estimate (not measured). The usage row has no reader here and
  is dropped; nothing is written to a database.
- **Prints** the decision and the domain, never the full address; with `--read`, each entry on one cleaned line
  (title, author, the page's sentence), then how many the page has, and one `page_read` JSON log line.
- **Exit status**: 0 allowed (and read); 2 refused by the check, with the rule and why; 3 not read (the provider
  failed, or did not report reading exactly that page: `unreadable:paywall`, `unreadable:other_url`, ...).
- A refusal is the design's: not http/https, credentials, an IP address in any spelling, a non-default port, over
  2,048 characters, a name that is never public, a PDF, or a site on `ideas/page.REFUSED_SITES`.
