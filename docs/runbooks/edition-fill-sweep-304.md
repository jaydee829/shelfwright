# Runbook: fill the empty editions readers chose (GH #304)

Operator-run. The apply queues tasks on prod's enrichment queue, so it needs the owner's
go-ahead for the reviewed report. It does not write to the database: the tasks do, through
the same fill the app queues for a new edition since PR #307.

- Tool: `scripts/requeue_edition_fills.py` (logic and the reasons for each rule in
  `src/agentic_librarian/etl/edition_fill_sweep.py`).
- What it is for: an edition made for a reader's format before PR #307 was created with no
  ISBN, page count, length, date or narrator, and nothing ever fetched them. The same is
  true of an edition whose fill was lost since (the queue was down, every source failed for
  a moment). This tool finds them and queues the fill for each.
- No migration. Both modes read the database in one `REPEATABLE READ, READ ONLY`
  transaction. Every statement names its columns.

## What is planned and what is only reported

"Reader-chosen" means the edition has reading history, or a reader is reading that work in
that format now. Only those are looked at.

| Class | Meaning | Apply |
| --- | --- | --- |
| `empty` | No ISBN, no page count and no length; the edition has a format and its work has an Author credit. | A fill is queued. |
| `audiobook_without_narrator` | An audiobook with no narrator that has an ISBN, page count or length. | Report only. |
| `empty_unfillable` | Empty, but the fill could not run: no format, or the work has no Author credit. | Report only. |
| `reading_format_without_edition` | A reader is reading the work in a format it has no edition in. | Report only. |

Why only `empty` is queued: the fill replaces a stored ISBN, page count or length with what
its sources return (`persist.merge_edition_and_narrators`; on 2026-12-23 a fill replaced a
filled hardcover's ISBN and page count with Hardcover's). On an edition where all three are
missing it has nothing to replace. It never replaces a publication date and only adds
narrators, so an edition that holds just a date or a narrator is still `empty`.

Why the last class is not fixed here: the fill needs the edition row, and this tool does not
write to the database. The row is created, and its fill queued, when that reader logs the
read; or the reader can put the book back and start it again in that format.

The summary also counts `detailed_with_gaps_not_planned`: editions with some details and
something missing (a date, a page count). They are left alone for the same reason.

**Where it runs:** as the other prod data tools (`phase6-3-schema-rollout.md` step 2): a WSL
shell at `~/agentic_librarian`, the Cloud SQL proxy running, `PROD_DB_URL` set, docker-wrapped
Python, a checkout that contains this tool. The apply also needs the queue settings and
Google credentials (step 3).

## 1. Dry run (read-only)

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/requeue_edition_fills.py --report "data/reports/edition-fill-304-$STAMP.json"
```

It prints counts per class and the SHA-256 of the report. Nothing is queued. A report is
never overwritten; a second dry run needs a new path (`gs://bucket/object` works too).

## 2. What to check in the report

- `classes`: the definitions above, as the code states them.
- `planned`: one row per fill, with the work id, title, format, edition id, what is missing
  and how many readers have it (counts only; the report names no reader). Read the titles.
  Expect about the 36 counted on 2026-12-23 (25 ebook, 6 paperback, 3 audiobook,
  2 hardcover), a few more or fewer: that count required the date to be missing too and did
  not include editions that are only being read now.
- `report_only`: decide whether any of these needs a hand. For an
  `audiobook_without_narrator` the row says which stored values a fill could replace; if the
  owner accepts that for one edition, queue that one by hand, with the four settings of
  step 3 exported:

  ```bash
  gcloud tasks create-http-task --project=agentic-librarian-prod --location=us-central1 \
    --queue=librarian-enrich --method=POST \
    --url="$ENRICH_TARGET_BASE_URL/internal/complete-edition/<work_id>?format=audiobook" \
    --oidc-service-account-email="$ENRICH_INVOKER_SA" --oidc-token-audience="$ENRICH_OIDC_AUDIENCE"
  ```
- A book no source knows stays empty after its fill and comes back in every later dry run.
  If this is not the first sweep, compare with the previous report: a title that is in both
  has already had its fill.

The owner approves the report by its SHA-256. Do not edit the file.

## 3. Apply (owner's go-ahead for this report)

The apply queues through the app's own enqueue, so it needs the four settings the service
runs with. `deploy.yml` sets them from repo Variables: `CLOUD_TASKS_QUEUE`
(`GCP_CLOUD_TASKS_QUEUE`), `ENRICH_INVOKER_SA` (`GCP_ENRICH_INVOKER_SA`), and
`ENRICH_TARGET_BASE_URL` and `ENRICH_OIDC_AUDIENCE` (both `GCP_RUN_BASE_URL`). Read them
from the live service so they cannot differ from it:

```bash
gcloud run services describe librarian-api --region=us-central1 --format=json \
  | python3 -c 'import json,sys
env = {e["name"]: e.get("value") for e in json.load(sys.stdin)["spec"]["template"]["spec"]["containers"][0]["env"]}
for name in ("CLOUD_TASKS_QUEUE", "ENRICH_TARGET_BASE_URL", "ENRICH_INVOKER_SA", "ENRICH_OIDC_AUDIENCE"):
    print(name, "=", env.get(name))'
```

Export the four values in the shell. Credentials: the Cloud Tasks client uses application
default credentials (`gcloud auth application-default login`), mounted into the container
as in `lift1-multi-user-rollout.md`. The account must be allowed to create tasks on the
queue and to act as the invoker service account (the account that queued tasks by hand on
2026-12-23 is).

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -v "$HOME/.config/gcloud:/home/appuser/.config/gcloud" -e GOOGLE_CLOUD_PROJECT=agentic-librarian-prod \
  -e DATABASE_URL="$PROD_DB_URL" \
  -e CLOUD_TASKS_QUEUE -e ENRICH_TARGET_BASE_URL -e ENRICH_INVOKER_SA -e ENRICH_OIDC_AUDIENCE \
  agentic_librarian-app:latest \
  python scripts/requeue_edition_fills.py --apply \
  --report "data/reports/edition-fill-304-$STAMP.json" --expect-report-sha256 <the SHA-256>
```

What it does: checks the report against the approved SHA-256, reads the database again, and
queues a fill for a planned edition only if it is still `empty` on the same work and format.
It prints the queue and target it used, each edition it queued, and:

- **Dropped as stale**: planned editions that are no longer `empty` (filled since, moved by
  a works merge, deleted, history gone). Not queued. Expected when time passed.
- **Empty now but not in the report**: not queued, because nobody reviewed them. An edition
  a reader made a moment ago is in this list until its own fill has run. Run a new dry run
  if any should be swept.

It refuses, queueing nothing (exit 1, `REFUSED:`), when the report is not byte for byte the
approved one, was edited, was written for another database (pass
`--accept-report-database '<value>'` if it is this database under another address), or when
any of the four settings is missing.

If an enqueue fails (credentials, permissions) the apply **stops** at that edition (exit 1,
`STOPPED`) and prints what it queued before it and what it did not. Fix the cause and run the
same command again. Do not queue the rest by hand from the report: a hand-made task skips the
still-empty check.

Running the apply twice is safe. Once the first run's tasks have finished, the second finds
those editions filled and drops them as stale. Run again before they finish, it queues them
a second time; the second fill repeats the first on the same edition.

Cost and budget. Each fill asks the catalog sources (Hardcover, Google Books, Open
Library); only an audiobook's fill also makes one grounded model call, for its narrators and
length. Tasks carry no reader, so the service checks only its global daily budget before
running one, and puts a task that arrives over it back on the queue for the next day. With
no reader, the model call writes no usage row (`core/usage.record_llm_call` drops it with a
warning): the sweep does not use up the budget readers' own enrichment draws on, and its
few model calls are not in the usage table. Count the audiobooks under `planned` to know
how many there will be.

## 4. Verify (read-only)

Wait for the queue to drain (`gcloud tasks list --queue=librarian-enrich
--location=us-central1` shows none of the `complete-edition` tasks), then run the dry run
again to a new path. `planned` should hold only books no source knows (their fills answered
`empty`; in the service log, `POST /internal/complete-edition/...` with status `empty`).

The count, for a quick look in a read-only session (`BEGIN TRANSACTION READ ONLY; ...
ROLLBACK;`). It is the `empty` class without the Author-credit check:

```sql
SELECT e.format, count(*)
FROM editions e
WHERE e.isbn_13 IS NULL AND e.page_count IS NULL AND e.audio_minutes IS NULL
  AND (EXISTS (SELECT 1 FROM reading_history h WHERE h.edition_id = e.id)
       OR EXISTS (SELECT 1 FROM to_read t
                  WHERE t.work_id = e.work_id AND t.format = e.format AND t.state = 'reading'))
GROUP BY e.format
ORDER BY e.format;
```

GH #304 closes when this count is down to the books no source knows and the owner has
looked at the report-only rows.

## Rollback and residuals

- There is nothing of this tool's to roll back in the database: it only reads. A queued task
  that has not run yet can be deleted (`gcloud tasks delete <task> --queue=librarian-enrich
  --location=us-central1`).
- A fill that has run cannot be undone by this tool. It wrote onto an edition that had no
  ISBN, page count or length, so undoing it by hand is setting those back to NULL; the
  report lists every edition id.
- Between the apply's check and a task's run, another writer (a reader's history edit, the
  deep pass) can fill the same edition; the task then replaces that ISBN, page count or
  length with its own sources' values. The window is seconds, or a day for a task deferred
  over budget.
- A source can return the wrong edition's details; the fill stores them as it does for any
  new edition. The ISBN repair (`isbn-repair-145.md`) finds an ISBN that ends up on two works.
- A planned work that is merged away or deleted before its task runs answers 404; the queue
  redelivers it up to its attempt limit, each time one short read.
- The enqueue from an operator's shell was not run against Google before this runbook's
  first use. The first apply proves the credentials; it queues nothing if they are wrong.
