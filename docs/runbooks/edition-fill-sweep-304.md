# Runbook: fill the empty editions readers chose (GH #304)

Operator-run, after the PR that adds the tool is merged and deployed (step 4 reads a log
line that PR adds). The apply queues tasks on prod's enrichment queue, so it needs the
owner's go-ahead for the reviewed report. The tool itself does not write to the database.
The tasks it queues do: each runs the same fill the app queues for a new edition since PR
#307, and an audiobook's fill also starts the style scout of its work (see "What a fill
does and costs").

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
narrators, so an edition that holds just a date or a narrator is still `empty`. Each planned
row shows `has_date` and `narrators` (a count): an audiobook that already has a narrator can
come out of its fill with a second one beside it.

"Missing" means NULL. An edition whose ISBN is an empty string, or whose page count or
length is 0, counts as detailed and is never planned.

Why the last class is not fixed here: the fill needs the edition row, and this tool does not
write to the database. The row is created, and its fill queued, when that reader logs the
read; or the reader can put the book back and start it again in that format.

The summary also counts `detailed_with_gaps_not_planned`: editions with some details and
something missing (a date, a page count). They are left alone for the same reason.

## What a fill does and costs

- **Every fill** asks the catalog sources (Hardcover first, then Google Books and Open
  Library) and writes what they return onto the edition: ISBN, page count or length, a
  publication date if it has none. The page count is only ever one of an edition in that
  medium (print, ebook or audio; a paperback's fill can store a hardcover's count): when no
  source has such an edition, none is stored (the book's own count is another edition's).
  A work with ONE Author credit is filled in one round, as before. A work with several has
  its credit chosen first: the catalog sources alone are asked under each, in name order, at
  most three, until two of them stand behind one; each is another round of requests to the
  catalog sources and no model call. A credit can be left unasked: the rounds so far took
  more than 60 seconds, or the work has more than three Author credits. The fill then goes
  on under the best credit so far when a catalog source stands behind it; when none does,
  it stores nothing and its line says `empty`.
- **A fill redelivered more than five times is given up.** The queue redelivers a fill that
  answered an error or outran the request. On its sixth redelivery the service does not run
  it: it answers 200, and the line says `gave_up`. The edition is as the last attempt left
  it; if it is still empty, the next dry run plans it. See step 0 for how fast six
  deliveries can pass.
- **An audiobook's fill** also asks the grounded model for the narrators and the length
  (one call, two if the first answer has to be asked for again) and links the narrators,
  creating narrator rows that do not exist yet.
- **An audiobook's fill that got an answer from any source then queues the style scout for the work**
  (`two_phase.complete_edition`, when the service runs with `STYLE_SCOUT_MODE=tags`, the
  default). That is a second task, `POST /internal/style-scout/<work_id>`. It scouts every
  subject of the work that has no scout record yet: the work, its audiobook edition, each
  author, each narrator (the ones the fill just added included). One subject is up to eight
  model calls. It writes style tags and scout records for those subjects. This is intended:
  a narrator with no style is the gap GH #304 started from. The scout takes up to three
  requests to get through a work's subjects and never repeats one that has a record; a
  request that dies mid-subject is redelivered at most twice and can repeat that subject.
- **Worst case, from the dry run's "Planned audiobooks" line.** One planned audiobook with
  one author and one narrator is at most 4 subjects: 4 × 8 = 32 style calls, plus the
  fill's own 1 or 2. Call it 34 per audiobook, 8 more for each further author or narrator.
  Three planned audiobooks: at most about 100 model calls. Usually it is less, because the
  work and its author already have a scout record and only the new edition and a new
  narrator are scouted (2 subjects, up to 16 calls). Ebooks, paperbacks and hardcovers make
  no model call.
- **Budget and metering.** The tasks carry no reader. Before running one (a fill or its
  style scout) the service checks only its global daily budget, and puts a task that arrives
  over it back on the queue for the next day. With no reader, a model call writes no usage
  row (`core/usage.record_llm_call` drops it with a warning): the sweep's calls are not
  counted toward the budget readers' own enrichment draws on, and they are not in the usage
  table. The arithmetic above is the only record of what a sweep can spend.

**Where it runs:** as the other prod data tools (`phase6-3-schema-rollout.md` step 2): a WSL
shell at `~/agentic_librarian`, the Cloud SQL proxy running, `PROD_DB_URL` set, docker-wrapped
Python, a checkout that contains this tool. The apply also needs the queue settings and
Google credentials (step 3).

## 0. Before you start

- **Check that Hardcover is answering.** It is the first source a fill asks. Its key expired
  on 2026-12-20 and for three days fills fell back to the other sources. That matters more
  here than anywhere: an edition that gets any ISBN is no longer `empty` and this sweep
  never looks at it again, so a sweep run while Hardcover is down fixes the editions with
  second-best details for good. Look for its failure line in the service log for the last
  day (not run by the author; the text is what `scouts/metadata_scout.py` prints):

  ```bash
  gcloud logging read 'resource.type="cloud_run_revision"
    AND resource.labels.service_name="librarian-api"
    AND "HardcoverScout request failed"' --freshness=1d --limit=20 \
    --format='value(timestamp,textPayload,jsonPayload.message)'
  ```

  No lines: go on. Any line with `401`: stop and fix the key first.
- **Raise the queue's minimum backoff first. This is a prod change that needs the owner's
  go-ahead, and it has NOT been made (as of 2026-12-24).** The live queue retries a failed
  task after 0.1 s, then 0.2 s, 0.4 s, 0.8 s and 1.6 s (read from the queue on 2026-12-24:
  `minBackoff: 0.100s`, `maxDoublings: 16`, `maxBackoff: 3600s`, `maxAttempts: 100`). The
  service gives a fill up after five redeliveries, so until this is changed a one-second
  blip (a Cloud SQL restart, a deploy window: the fill answers 500) can spend all six
  deliveries in about three seconds, and that fill is lost until the next sweep. With a
  10-second minimum they take about five minutes. As far as is known, the count also
  includes deliveries that failed before reaching the service; that was not verified. The
  one-off command (not run by the author; `infra/08-cloud-tasks.sh` now sets the same flag
  when it creates or updates the queue):

  ```bash
  gcloud tasks queues update librarian-enrich --location=us-central1 --min-backoff=10s
  ```

  It applies to every task on that queue: a redelivered deep enrichment or style scout also
  waits at least 10 seconds.
- **Know what the service will do with an audiobook**: step 3 prints `STYLE_SCOUT_MODE`
  with the queue settings. `tags` (or not set) means the style scout runs as described above.
- **Nothing in the tool ties the database to the service.** `DATABASE_URL` says which
  catalog is read; `ENRICH_TARGET_BASE_URL` says which service runs the tasks. Both must be
  prod's. The apply prints both before it queues; read them.
- A full undo of what the fills write is a database restore (see Rollback). Take an
  on-demand backup first if you want that option (`rollback.md` section 5).

## 1. Dry run (read-only)

Start with a small one: `--limit 5` plans only the first five `empty` editions (in the
report's order: title, then work, format and edition id) and lists the rest under
`not_planned_this_run`. Apply it (step 3), read what the five fills did (step 4), then run
the dry run again without `--limit` for the rest.

```bash
: "${PROD_DB_URL:?not set}"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/requeue_edition_fills.py --limit 5 \
  --report "data/reports/edition-fill-304-$STAMP.json"
```

It prints counts per class, the number of planned audiobooks on its own line, and the
SHA-256 of the report. Nothing is queued. A report is never overwritten; a second dry run
needs a new path (`gs://bucket/object` works too).

Check the `Database:` line. The checkout is mounted at `/app` and the code loads a `.env`
file from there: if `PROD_DB_URL` were empty, the tool would fall back to the database that
file describes. The first line of the command stops that; the `Database:` line shows it.

## 2. What to check in the report

- `classes`: the definitions above, as the code states them.
- `limit` and `not_planned_this_run`: what this run leaves for the next dry run.
- `planned`: one row per fill, with the work id, title, format, edition id, what is missing,
  `narrators` and `has_date` (what it already holds) and how many readers have it (counts
  only; the report names no reader). Read the titles. Without a limit, expect about the 36
  counted on 2026-12-23 (25 ebook, 6 paperback, 3 audiobook, 2 hardcover), a few more or
  fewer: that count required the date to be missing too and did not include editions that
  are only being read now.
- `summary.planned_audiobooks`: multiply by 34 for the worst-case number of model calls
  (see "What a fill does and costs").
- `report_only`: decide whether any of these needs a hand. For an
  `audiobook_without_narrator` the row says which stored values a fill could replace; if the
  owner accepts that for one edition, queue that one by hand, with the four settings of
  step 3 exported (it starts the style scout like any audiobook fill):

  ```bash
  gcloud tasks create-http-task --project=agentic-librarian-prod --location=us-central1 \
    --queue=librarian-enrich --method=POST \
    --url="$ENRICH_TARGET_BASE_URL/internal/complete-edition/<work_id>?format=audiobook" \
    --oidc-service-account-email="$ENRICH_INVOKER_SA" --oidc-token-audience="$ENRICH_OIDC_AUDIENCE"
  ```
- A book no source knows stays empty after its fill and comes back in every later dry run.
  If this is not the first sweep, compare with the previous report: a title that is in both
  has already had its fill, and queueing it again buys the same answer.

The owner approves the report by its SHA-256. Do not edit the file.

## 3. Apply (owner's go-ahead for this report)

The apply queues through the app's own enqueue, so it needs the four settings the service
runs with. `deploy.yml` sets them from repo Variables: `CLOUD_TASKS_QUEUE`
(`GCP_CLOUD_TASKS_QUEUE`), `ENRICH_INVOKER_SA` (`GCP_ENRICH_INVOKER_SA`), and
`ENRICH_TARGET_BASE_URL` and `ENRICH_OIDC_AUDIENCE` (both `GCP_RUN_BASE_URL`). Read them
from the live service so they cannot differ from it (not run by the author):

```bash
gcloud run services describe librarian-api --region=us-central1 --format=json \
  | python3 -c 'import json,sys
env = {e["name"]: e.get("value") for e in json.load(sys.stdin)["spec"]["template"]["spec"]["containers"][0]["env"]}
for name in ("CLOUD_TASKS_QUEUE", "ENRICH_TARGET_BASE_URL", "ENRICH_INVOKER_SA", "ENRICH_OIDC_AUDIENCE",
             "STYLE_SCOUT_MODE"):
    print(name, "=", env.get(name))'
```

Export the first four in the shell (`STYLE_SCOUT_MODE` is only for you to read: the service
decides, not this tool). Credentials: the Cloud Tasks client uses application default
credentials (`gcloud auth application-default login`). Only that one file is mounted, read
only. The account must be allowed to create tasks on the queue and to act as the invoker
service account (the account that queued tasks by hand on 2026-12-23 is). This step has not
been run by the author: the first apply is where the credentials are proven.

```bash
: "${PROD_DB_URL:?not set}"
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -v "$HOME/.config/gcloud/application_default_credentials.json:/home/appuser/.config/gcloud/application_default_credentials.json:ro" \
  -e GOOGLE_CLOUD_PROJECT=agentic-librarian-prod \
  -e DATABASE_URL="$PROD_DB_URL" \
  -e CLOUD_TASKS_QUEUE="$CLOUD_TASKS_QUEUE" -e ENRICH_TARGET_BASE_URL="$ENRICH_TARGET_BASE_URL" \
  -e ENRICH_INVOKER_SA="$ENRICH_INVOKER_SA" -e ENRICH_OIDC_AUDIENCE="$ENRICH_OIDC_AUDIENCE" \
  agentic_librarian-app:latest \
  python scripts/requeue_edition_fills.py --apply \
  --report "data/reports/edition-fill-304-$STAMP.json" --expect-report-sha256 <the SHA-256>
```

Each setting is passed as `-e NAME="$NAME"` on purpose. A setting you did not export then
arrives empty and the tool refuses. With a bare `-e NAME` it would be absent, and the `.env`
file in the mounted checkout could supply a value you never looked at.

What it does: checks the report against the approved SHA-256, prints the database and all
four settings it will use (**read them**: queue, target, invoker and audience must be the
values printed above), reads the database again, and queues a fill for a planned edition
only if it is still `empty` on the same work and format. It then prints each edition it
queued, and:

- **Dropped as stale**: planned editions that are no longer `empty` (filled since, moved by
  a works merge, deleted, history gone). Not queued. Expected when time passed.
- **Empty now but not in the report**: not queued, because nobody reviewed them. After a
  `--limit` run these are the editions left for the next dry run. An edition a reader made a
  moment ago is in this list too, until its own fill has run.

It refuses, queueing nothing (exit 1, `REFUSED:`), when the report is not byte for byte the
approved one, was edited, was written for another database (pass
`--accept-report-database '<the report's database value>'` if it is this database under
another address), or when any of the four settings is missing or empty.

If an enqueue fails (credentials, permissions, a timeout) the apply **stops** at that
edition (exit 1, `STOPPED`). It prints what it queued before it, the edition it stopped on
as `MAY OR MAY NOT have been queued` (a request that timed out after its 5 seconds, or whose
answer was lost, may have been accepted), and the rest as `NOT queued`. Before running the
apply again, look at the queue:

```bash
gcloud tasks list --queue=librarian-enrich --location=us-central1 \
  --format='value(name,httpRequest.url)' | grep complete-edition
```

If the edition it stopped on has a task there, wait for it to run before the next apply, or
that edition is queued twice. Do not queue the rest by hand from the report: a hand-made
task skips the still-empty check.

**Running the apply again.** It never queues an edition that has details. So once the first
run's tasks have finished, a second apply of the same report drops every edition that was
filled. It does queue again:

- every edition whose fill answered `empty` (no source knows the book, or every source
  failed at that moment): it is still empty, so each re-apply repeats its fill, and for an
  audiobook its model call;
- every edition whose task has not run yet, if you re-apply before the queue has drained:
  the second task repeats the first on the same edition.

Neither corrupts anything; both cost the sources and the model again. Re-apply only for a
reason (a run that stopped, sources that were down).

## 4. Verify (read-only)

Wait for the queue to drain (the `gcloud tasks list` line above shows no `complete-edition`
task). Each fill that ran leaves one structured line in the service log, written like the
`grounded_search` line (`core/search_log.py`; `monitoring-alerts.md` reads that one the
same way):

```
{"format": "<format>", "message": "edition_completion", "severity": "INFO", "status": "<done|empty|missing|gave_up>", "work_id": "<work id>"}
```

```bash
gcloud logging read 'jsonPayload.message="edition_completion"' --freshness=2h --limit=100 \
  --format='value(timestamp,jsonPayload.work_id,jsonPayload.format,jsonPayload.status)'
```

A task the service deferred over budget writes no line until it runs, the next day.

`done`: details were stored. `empty`: no source returned anything (or, for a work with
several Author credits, the choosing ran out of time with no catalog source behind a credit);
the edition is as it was. `missing`: the work or edition was gone (merged or deleted since
the apply). `gave_up`: the task had been redelivered more than five times and was not run
(look at the service log for the errors of its earlier deliveries). Match the
work ids against the apply's output. After a `--limit` run, also look at two or three of
the filled editions in the app before planning the rest: the right book's ISBN, a sensible
page count or length, the right narrator.

Then run the dry run again to a new path. With no limit, `planned` should hold only the
editions whose line said `empty`, and any whose line said `done` while the sources gave no
ISBN, page count or length (a date or a narrator alone leaves an edition `empty`).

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

## Rollback

- The tool wrote nothing to the database. A queued task that has not run yet can be deleted
  (`gcloud tasks delete <task> --queue=librarian-enrich --location=us-central1`).
- A fill that has run is not undone by any tool. What it wrote, per edition in the report:
  the ISBN, page count or length and the publication date (if it had none); for an
  audiobook, narrator links and any narrator rows it created; and, through the style scout
  it started, style tags and scout records for the work, the edition, its authors and its
  narrators. Undoing one edition by hand means setting those columns back to NULL, removing
  the narrator links it added, and deciding about the style rows. The style rows are meant
  to stay; `scripts/rollback_style_tags.py` (`style-rescout.md`, Rollback) removes the style
  scouts stored in a time window if they must go.
- Undoing a whole sweep is a database restore to before the apply (`rollback.md` section 5),
  which also undoes everything readers did since.

## Residuals

- Nothing checks that the database and the service are the same environment (step 0).
- Only the edition, work and format are compared between dry run and apply. A work whose
  title or author was corrected in between is filled under its new name; the report shows
  the old one.
- Between the apply's check and a task's run, another writer (a reader's history edit, the
  deep pass) can fill the same edition; the task then replaces that ISBN, page count or
  length with its own sources' values. The window is seconds, or a day for a task deferred
  over budget.
- A source can return the wrong edition's details; the fill stores them as it does for any
  new edition, and the edition is then no longer `empty`. The ISBN repair
  (`isbn-repair-145.md`) finds an ISBN that ends up on two works.
- A planned work that is merged away or deleted before its task runs answers 404; the queue
  redelivers it five times, each time one short read, and the sixth redelivery is given up
  (`gave_up`).
- Until the queue's minimum backoff is raised (step 0), a fill that fails six times in a
  row, which can take about three seconds, is given up. Its edition stays empty and the next
  dry run plans it.
- A work with several Author credits is filled under the one the catalog sources stand
  behind. That goes wrong when: two catalog sources file the book under a wrong credit (it
  is chosen); one source backs a wrong credit and none knows the book under its author; or
  one source backs each of two credits and the wrong one's name sorts first (the service
  log has a line with "a tie between Author credits"). A work with more than three Author
  credits whose first three, in name order, are backed by no catalog source is not filled:
  its line says `empty` and the service log names the credits not asked about.
- When a book has no edition Hardcover labels English in the format's medium, an edition
  with no language can be taken (the service log has a line with "took an edition with no
  language"). Such an edition is refused when its title, country or ISBN says it is a
  translation. Still taken: a translation with no country and no ISBN (or an English-group
  one) whose title is the book's, alone or with a bracket that holds the translation's own
  series name or subtitle ("Cinder (Luna-Chroniken, Band 1)"); and an unlabelled large-print
  or library-binding edition, whose page count then differs from the common edition's.
- The sweep's model calls are not metered (see "What a fill does and costs").
- The enqueue from an operator's shell, the credentials mount and the `gcloud` commands
  in this runbook were not run against Google by the author.
