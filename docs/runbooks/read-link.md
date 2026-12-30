# Reading a pasted link by hand (GH #56 slice 1, ADR-137)

`scripts/read_link.py` runs the chat's future link check and reading helper on one address. Nothing in the chat uses
them yet. Our machine never opens the page: Google's URL context reads it.

```bash
uv run python scripts/read_link.py "https://example.com/anticipated-2027"          # the check alone: free, asks nobody
uv run python scripts/read_link.py "https://example.com/anticipated-2027" --read --yes   # one paid Gemini call
uv run python scripts/read_link.py URL --read --yes --start-at 31                        # "show me the rest"
uv run python scripts/read_link.py URL --read --yes --json --seconds 30                  # longer limit, JSON
uv run python scripts/read_link.py URL --read --yes --show-metadata                      # OUR trial pages only
```

- **`--read` alone** prints that the call is paid and the estimate, and stops (exit 4): `--yes` makes the call.
- **Needs** `GEMINI_API_KEY` in the environment for `--read` only; `GROUNDING_MODEL` picks the model as in the app.
- **Costs** about 1 to 1.5 cents a read by the design's estimate (not measured). The usage row has no reader here and
  is dropped; nothing is written to a database.
- **Prints** the decision and the domain, never the full address; with `--read`, each entry on one cleaned line
  (title, author, the page's sentence), then how many the page has, one `page_read` JSON log line, and the token
  counts from the response (prompt, the page read by the tool, output, thinking, model).
- **A read that times out** prints "No response came in time": the call may still be billed (the helper's thread runs
  on and a late answer is paid for), and its tokens are then only in the provider's console.
- **`--show-metadata`** also prints Google's record of the addresses it read, as Google wrote them. Use it only on our
  own trial pages: on a reader's link it would print the full address.
- **Exit status**: 0 allowed (and read); 2 refused by the check, with the rule and why; 3 not read (the provider
  failed, or did not report reading exactly that page: `unreadable:paywall`, `unreadable:other_url`, ...); 4 `--read`
  without `--yes`.
- A refusal is the design's: not http/https, credentials, an IP address in any spelling, a non-default port, over
  2,048 characters, a name that is never public, a generic shortener (`core/links.SHORTENERS`: paste the full
  address), a PDF, an address inside the link leading to a listed site or a private place, or a site on
  `core/links.REFUSED_SITES`.
