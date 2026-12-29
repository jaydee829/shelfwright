# Runbook: take tropes out of use as one reviewed list (GH #377, ADR-135)

Genre and mood words stored as tropes ("Romance", "Dark", "Fantasy") are removed: status `rejected`, no alias, links
kept. Readers stop seeing them at once; re-approving one brings it back with every link it had.

Operator-run. It writes `tropes` (status and the decision columns) and `trope_decisions` in prod, and nothing else:
no link is added, moved or deleted. The owner reads the whole list and approves the report by its SHA-256 before any
apply.

- Tool: `scripts/trope_cleanup.py` (in the image: `python -m agentic_librarian.etl.trope_cleanup`). Rules, gate and
  limits: `src/agentic_librarian/etl/trope_cleanup.py`.
- It needs `DATABASE_URL` and nothing else. It asks no model and no embedder, costs nothing, and takes seconds.
- No migration.

> **NOT REHEARSED on a database that was written to.** The plan was run on 2026-12-29 on the local copy of the catalog
> (`eval_base_20261229`), read-only: 46 tropes, 771 links, 0 works left without an approved trope; the same 46 as the
> measurement on issue 377. The apply and the undo run in CI against Postgres (`test/integration/test_trope_cleanup_db.py`),
> the way sections 3 and 5 do it. Neither has been run by hand.

## What a removal does where tropes are read

| Where | After the apply |
|---|---|
| Book chips (History, To Read, works), Analysis page, reader profile, chat tools, vector search | Gone on the next request: every one reads approved tropes only. Nothing stores trope names for display. |
| The Analyst's list of names (`ideas/names.py`) | Gone after the names cache's next reload: up to five minutes in each running process. |
| A found book's check against the reader's refusals (`ideas/search.py`) | Mended in this change: it read every justified link, so a removed name could still refuse a book. |
| The fallback writer and the scout lookup (`TropeManager`) | Find the removed row by its exact name and link it, unread. Neither re-approves it nor makes a new row of that name. A scout trope near it in meaning is never matched onto it (rejected rows are skipped), so the misfiled links stop growing. |
| The trope discriminator | Mended in this change: a proposal spelled like a removed trope ("romance") is rejected without a model call, where before the genre screens approved it. |
| `clean_catalog.py` fallback prune | Mended in this change: it no longer deletes a removed trope's links (an undo would bring fewer back). |

Not changed, and true after the apply: a catalog tag spelled another way ("urbanfantasy" cleans to "Urbanfantasy") still
makes the fallback writer create a new approved trope of that spelling for a work with no real trope, as it does today.
Two such spellings exist in the local copy ("Urbanfantasy", "Youngadult"); neither row exists yet. A work whose only
real tropes were removed would show none and is not re-enriched; the plan counts such works (0 in the local copy).

## The order

1. **Deploy the code first** (the three mends above ride with the tool).
2. Plan, the owner's reading, backup, apply, read-back.

## 1. Set up

As the other prod data tools (`retitle-works.md`, section 1): a WSL shell at `~/agentic_librarian` with the Cloud SQL
proxy running and `PROD_DB_URL` set, from a checkout that holds the tool.

```bash
ADC="$HOME/.config/gcloud/application_default_credentials.json"
RUN='docker run --rm -v '"$PWD"':/app -w /app --add-host=host.docker.internal:host-gateway -v '"$ADC"':/home/appuser/.config/gcloud/application_default_credentials.json:ro -e GOOGLE_CLOUD_PROJECT=agentic-librarian-prod -e PYTHONPATH=/app/src -e PYTHONIOENCODING=utf-8 -e DATABASE_URL='"$PROD_DB_URL"' agentic_librarian-app:latest'
R=gs://agentic-librarian-prod-style-reports/trope-cleanup/$(date -u +%Y%m%dT%H%M%SZ).json
```

Never echo `PROD_DB_URL`.

## 2. Plan

The genre and mood words (the word is a genre or mood on ten or more works):

```bash
$RUN python scripts/trope_cleanup.py plan --rule genre-mood-words --report "$R"
```

Or a list the owner wrote (the rarer words, the joined slash tropes): one trope id or exact name a line, `#` lines
skipped. An unknown name, a name that differs only in case or punctuation, a name two tropes share, an entry listed
twice or a trope that is not approved refuses the whole plan, naming each.

```bash
$RUN python scripts/trope_cleanup.py plan --list <file> --report "$R"
```

It reads in one read-only transaction and writes two files: the report, and beside it the same as a table to read
(`.md` for `.json`). It prints every trope with its links and id, `Works left with no approved trope`, and the report's
SHA-256. A report name is never reused: a second plan to the same name refuses and leaves the first as it was.

**The owner reads the table, all of it.** Per trope: how many works link it, how many of those links have a
justification, how many sit on works that carry the word as a genre or mood (the trope adds nothing there), and how
many justified links sit on works that do not (a real, more specific trope that landed on the genre row; removing the
row hides it, and its original name is not stored). `Works left with no approved trope` must be 0, or you know which.

## 3. Apply

With the owner's go-ahead for this report's SHA-256.

- Take a backup and note its id (`rollback.md` section 5):

  ```bash
  gcloud sql backups create --instance=librarian-sql --description="pre trope clean-up (#377)"
  gcloud sql backups list --instance=librarian-sql --limit=3   # the new one is SUCCESSFUL; its ID is the backup id
  ```

- Apply:

  ```bash
  $RUN python scripts/trope_cleanup.py apply --report "$R" --expect-report-sha256 <the SHA-256> --backup-id <the ID>
  ```

One transaction. It takes its own lock and the trope decision lock, keeps writers off `works`, `tropes` and
`work_tropes`, makes every row again from the database and runs the rule (or the list) again. It refuses unless both
are exactly the reviewed ones: a trope gone, renamed, its status, alias, description or a link count changed, a trope
already rejected, a trope the rule now selects or no longer selects. Then it removes each trope through the service
(one `remove` decision a trope, its reason naming the report), reads back, and writes `<report>.applied.json` with the
backup id beside the report. Expect `APPLIED, and read back as written: N tropes removed, their links kept.`

`REFUSED: the database has drifted` names what moved. Nothing was changed: make a new plan and read what is new. A
book imported between the plan and the apply can be enough (a new link to a genre row); keep the two close.

## 4. Read back

- The same plan again, with a new report name: `Tropes to remove: 0`.
- Read-only, through the proxy (pre-approved):

  ```sql
  BEGIN READ ONLY;
  SELECT count(*) FROM tropes WHERE status = 'rejected' AND decided_by = 'owner' AND reason LIKE 'GH #377%';
  SELECT count(*) FROM trope_decisions WHERE decision = 'remove' AND reason LIKE 'GH #377%';
  ROLLBACK;
  ```

  Both equal the report's number of tropes; `work_tropes` has the count it had (the report's `catalog.links`, plus
  books added since).
- In the app: a romance in History shows its real tropes and not "Romance"; the Analysis page lists no genre word.

## 5. Undo

```bash
$RUN python scripts/trope_cleanup.py undo --report "$R" --expect-report-sha256 <the SHA-256>
```

Re-approves every trope of the report (the owner's `decide accept`), in one transaction, with every link it had. It
refuses unless each trope is exactly as the apply left it and its last decision is this report's removal: a trope
approved again by hand, or a link added since (a new book's fallback link to a removed genre row) refuses the whole
undo. Then bring one back at a time:

```bash
$RUN python scripts/trope_vocabulary.py decide --name "<trope>" accept --reason "<why>"
```

Anything larger: restore the backup from section 3 (`rollback.md` section 5).
