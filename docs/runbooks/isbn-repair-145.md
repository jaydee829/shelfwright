# Runbook: blank the ISBNs that sit on more than one work (GH #145)

Operator-run, one time, after the PR with the writer guard is merged and deployed. Before
that guard (ADR-075) a scout could return a different book than the one asked for, and that
book's ISBN was stored on the work asked for. The guard now discards such a record whole. An ISBN on N distinct works is wrong on at
least N - 1 of them, and nothing stored says which one is right, so the repair sets all of
them to NULL.

- Tool: `scripts/repair_shared_isbns.py` (logic in `src/agentic_librarian/etl/isbn_repair.py`).
- The only write is `isbn_13 = NULL` on the selected editions. No row is deleted and no
  other column is touched.
- It needs no migration and reads only `editions.id / work_id / isbn_13 / format` and
  `works.id / title`, so it runs whatever other migrations the database has had.
- Selection: every edition whose `isbn_13` is also on an edition of a **different** work.
  An ISBN shared only by two editions of one work (its ebook and its audiobook) is left
  alone. Comparison is exact string equality.

**Deploy the guard first.** If the repair runs while the old writer is still live, the next
enrichment can put a wrong ISBN back.

**Expected size** (read-only census, 2026-12-11): 1234 editions, 1150 with an ISBN, 22 ISBNs
on more than one work (19 on two works, 2 on three, 1 on five), 49 works involved. The dry
run prints the same breakdown; a very different number is a reason to stop and look.

**Where it runs:** same as the other prod data tools (`phase6-3-schema-rollout.md` step 1):
a plain WSL shell at `~/agentic_librarian` with the Cloud SQL proxy running and
`PROD_DB_URL` set, docker-wrapped Python. The checkout in that directory must contain this
tool (pull `main` after the PR merges).

## 0. Smoke the scouts against the live APIs (optional, read-only)

After the deploy and before the repair, check that the sources still answer the way the
guard expects. This calls Hardcover and Google Books only; it does not touch the database.

```bash
docker run --rm -v "$PWD":/app -w /app \
  -e HARDCOVER_API_KEY -e GOOGLE_BOOKS_API_KEY -e GEMINI_API_KEY -e GOOGLE_SEARCH_API_KEY \
  agentic_librarian-app:latest python scripts/scout_smoke.py
```

It runs 35 titles (about a hundred requests, a few minutes) and prints, per title, what each
source returned, `accepted` or `discarded (<which check failed>)`, and the ISBN and page count
that would be stored, and ends with a count line. On 2026-12-11 that line was `35 of 35
found; 29 with an ISBN, 6 found without one; 0 ISBN(s) outside the English-language groups.`
(`--format audiobook`: 26 with an ISBN; `--format paperback`: 35.) A title that
is `NOT FOUND`, a study guide or boxed set shown as `accepted`, or an ISBN that is not an
English edition's is a reason to stop and look before more books are enriched. To try other
titles: `--titles file` with one `Title | Author | format` per line.

## 1. Back up first

Take an on-demand backup and note its ID and time (`rollback.md` section 5 has the commands
and what a restore costs). The report from step 2 also holds every blanked ISBN with its
edition id, so a backup is the second line of recovery, not the only one.

## 2. Dry run

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/repair_shared_isbns.py --dry-run \
  --report "data/reports/isbn-repair-145-$STAMP.json"
```

`--dry-run` is the default; the flag is there to make the command say what it does. The run
uses a READ ONLY transaction, so Postgres itself would reject a write. `data/reports/` is
gitignored.

It refuses (exit code 1, nothing written) if the report path already exists. Pick a new
path; reports are never overwritten.

It prints counts only: ISBNs on more than one work, how many of them sit on two, three, ...
works, works involved, editions selected, editions with an ISBN, and editions with an ISBN
left untouched.

## 3. Review the report

Open the JSON file. Check:

- `database` is the database you meant and `generated_at` is this run.
- Do not assume which member of a group is the wrong one. The issue took 9781039452275 for
  *Beware of Chicken* book 1's ISBN; Google Books files it under book 2. The tool blanks
  every member for that reason.
- `summary.shared_isbns` and `summary.isbns_by_number_of_works` are close to the census
  above (22; `{"2": 19, "3": 2, "5": 1}`). They can be a little higher if books were added
  since.
- Read every entry of `groups`. Each one is an ISBN and the editions that hold it, with
  each edition's `work_title` and `format`. In each group the titles should be different
  books (a sequel and its first volume, two unrelated titles). A group whose works are the
  **same book entered twice** is a duplicate-work pair, not ISBN pollution: note it for the
  works-merge tool (`clean_catalog.py --merge-works`). Blanking its ISBN is still harmless,
  because that tool also finds duplicates by title and author.
- `summary.editions_with_isbn_untouched` is what you expect to be left
  (`editions_with_isbn` minus `editions_selected`).
- Do not edit the file. Apply recomputes the selection and refuses unless it is exactly the
  set of editions in the report, so a report with rows removed is refused.

## 4. Apply

Use the exact report path from step 2.

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/repair_shared_isbns.py --apply \
  --report "data/reports/isbn-repair-145-$STAMP.json"
```

One transaction. It prints the database address it is connected to; a `NOTE:` line appears
if the report was generated against a different address (expected only if the proxy port or
host name changed between the two commands). On success it prints
`APPLIED: set isbn_13 = NULL on N edition(s)` and every edition id; `N` must equal
`summary.editions_selected`.

It refuses, changing nothing (exit code 1, `REFUSED: ...` with every edition id involved),
when:

- an edition in the report no longer exists, already has a NULL ISBN, holds a different
  ISBN, belongs to a different work, or its ISBN is no longer on more than one work;
- an edition shares an ISBN across works now and is not in the report;
- the report is unreadable, is not from this tool, or does not agree with its own counts;
- it cannot lock the `editions` table within 10 seconds. The apply blocks writers of
  `editions` while it compares and writes (milliseconds), so that nothing changes between
  the check and the commit; a long-running write elsewhere makes it give up instead of
  waiting. Run it again.

Any drift refusal means: run a new dry run to a new path, review that report, apply that
one. Imports and enrichment keep writing editions between the two commands, so run them
close together.

Running apply a second time with the same report refuses with "already NULL" for every
edition. That is the expected answer, not a fault.

## 5. Verify

Run the dry run again to a new path. It must print `ISBNs on more than one work: 0`, and
`Editions with an ISBN` must be the earlier number minus `N`.

Nothing in the app shows an ISBN, so there is nothing to look at in the UI. What changes:

- The works-merge dry run (`clean_catalog.py --merge-works`) no longer lists these works
  under `works_same_isbn` or `works_same_isbn_title_mismatch`.
- A blanked edition counts as "needs completion": the next time a reader changes a history
  entry's format to that edition, the completion pass runs for it and fetches an ISBN
  through the guarded writer. Until then it stays blank. It also stays blank if neither
  source returns a record that agrees with the work's title and author: the pass then
  ends `empty` and logs `... record discarded (<which check failed>)` for each source.

## Rollback

- **From the report:** each group holds the ISBN and the `edition_id` of every edition it
  was removed from. Restore by id, only where the edition is still NULL so that nothing
  written since is overwritten:
  `UPDATE editions SET isbn_13 = :isbn WHERE id = :edition_id AND isbn_13 IS NULL`.
  There is no tool for this; it is a short script over the report's `groups`. Restoring
  puts the wrong ISBNs back, so there is rarely a reason to.
- **Anything larger or uncertain:** restore from the backup taken in step 1
  (`rollback.md` section 5).
