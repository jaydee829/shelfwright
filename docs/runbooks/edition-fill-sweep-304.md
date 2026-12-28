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
- **A fill whose Hardcover does not answer stores nothing and is delivered again** (since the
  sweep of 2026-12-25, when Hardcover answered 429 to nine requests and about ten fills were
  completed from the other sources alone). "Does not answer" is a rate limit, a timeout, a
  refused connection, a server error or a refused key. The fill stops at Hardcover: Google
  Books, Open Library and an audiobook's model call are not made on that delivery. The
  service answers 503 and its line says `source_unavailable` with
  `reason: hardcover_unavailable`. The queue delivers the task again 10, 20, 40, 80 and
  160 seconds after the delivery before, at the soonest (Cloud Tasks documents a harder
  backoff after a 503; how much was not measured). If Hardcover still does not answer on the sixth
  run, the fill is given up: the line says `gave_up` with the same reason, the edition is
  as it was, and the next dry run plans it. A Hardcover that answers "no such book" is not
  an outage: that fill is completed from the other sources, as before.
- **A fill redelivered more than five times is given up.** The queue redelivers a fill that
  answered an error or outran the request. On its sixth redelivery the service does not run
  it: it answers 200, and the line says `gave_up` (with no reason: the service does not
  know what the earlier deliveries failed on). The edition is as the last attempt left
  it; if it is still empty, the next dry run plans it. See step 0 for how fast six
  deliveries can pass.
- **The apply spaces the fills.** It gives each task a start time, one every 30 seconds
  unless `--interval-seconds` says otherwise, and Cloud Tasks holds each task until then.
  Hardcover allows 60 requests a minute on a key the app shares. A fill asks it twice as a
  rule (18 times at the very worst: three Author credits, an audiobook, every query
  refused and asked again thinner), so at 30 seconds the sweep sends about 4 requests a
  minute and at the worst 36. The apply and the dry run print these numbers for the
  interval in use. 35 fills take 17 minutes from the first to the last.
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
  on 2026-12-20 and for three days fills fell back to the other sources. A fill no longer
  does that: while Hardcover does not answer it stores nothing, and after six runs it is
  given up (`gave_up`, `reason: hardcover_unavailable`). So a sweep run while Hardcover is
  down no longer fixes editions with second-best details; it fills nothing, and has to be
  run again. Look for its failure line in the service log for the last
  day (not run by the author; the text is what `scouts/metadata_scout.py` prints):

  ```bash
  gcloud logging read 'resource.type="cloud_run_revision"
    AND resource.labels.service_name="librarian-api"
    AND "HardcoverScout request failed"' --freshness=1d --limit=20 \
    --format='value(timestamp,textPayload,jsonPayload.message)'
  ```

  No lines: go on. Any line with `401`: stop and fix the key first. Since GH #322 the same
  failures are also written as countable `scout_request_failed` lines, and a refused key
  sends an alert (`monitoring-alerts.md`, `hardcover-key-refused`, which has the steps to
  replace it).
- **Check the queue's minimum backoff.** The service gives a fill up after five
  redeliveries. With the 10-second minimum the six runs take about five minutes
  (10 + 20 + 40 + 80 + 160 s between them), which is the time a rate-limited Hardcover has
  to recover in. The owner's session set it on the live queue on 2026-12-25 (GH #304; the
  queue had `minBackoff: 0.100s` and `maxAttempts: 100` on 2026-12-24, and at 0.1 s six
  failed deliveries pass in about three seconds). Read it before a sweep (not run by the
  author):

  ```bash
  gcloud tasks queues describe librarian-enrich --location=us-central1 \
    --format='value(retryConfig.minBackoff,retryConfig.maxAttempts,rateLimits.maxConcurrentDispatches)'
  ```

  Expect `10s`, `12` and `4`. If the backoff is lower (a queue recreated without
  `infra/08-cloud-tasks.sh`), raising it is a prod change that needs the owner's go-ahead:

  ```bash
  gcloud tasks queues update librarian-enrich --location=us-central1 --min-backoff=10s
  ```

  It applies to every task on that queue: a redelivered deep enrichment or style scout also
  waits at least 10 seconds. As far as is known, the redelivery count also includes
  deliveries that failed before reaching the service; that was not verified.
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

It prints counts per class, the number of planned audiobooks on its own line, how long an
apply of this plan takes from its first fill to its last (`Pacing:`, for the default
interval or the `--interval-seconds` you pass), and the SHA-256 of the report. Nothing is
queued. The interval is not written into the report: the same plan has the same SHA-256
whatever interval is named. A report is never overwritten; a second dry run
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
only if it is still `empty` on the same work and format.

**The fills are scheduled, not run together.** Before it queues, the apply prints a
`Schedule:` line: the interval, the time the first fill runs (at once) and the time the
last one is due. **Note the last time.** The first task is the one the app queues itself;
each later one carries a start time, 30 seconds after the one before (add
`--interval-seconds N` to change it; the line under `Schedule:` says how many Hardcover
requests a minute that interval means, against its limit of 60). The apply does not wait
for them: it ends in seconds and the queue holds each task until its time. The tool refuses
an interval under 10 seconds, the one the hand-run of 2026-12-25 went through at.

The times are counted from the later of two clocks: this machine's and the database's. The
container's clock can fall behind when the host has slept, and start times counted from a
slow clock would already be past for Cloud Tasks, which would then run those fills
together. If the two clocks differ by more than 10 seconds the apply prints a `NOTE:` line
with both; the schedule is still right, but fix the machine's clock before the next run
(`wsl --shutdown` and reopen, or `sudo hwclock -s`).

It then prints each edition it queued with the time its fill runs, and:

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
answer was lost, may have been accepted), and the rest as `NOT queued`. The fills it did
queue keep their start times and run. Before running the apply again, look at the queue (a
task that is waiting for its time is listed, with that time):

```bash
gcloud tasks list --queue=librarian-enrich --location=us-central1 \
  --format='value(name,scheduleTime,httpRequest.url)' | grep complete-edition
```

Wait until no `complete-edition` task is left there before the next apply (see "Running the
apply again"). Do not queue the rest by hand from the report: a hand-made task skips the
still-empty check.

**Running the apply again.** It never queues an edition that has details, and an edition is
still empty until its fill has run. With scheduled fills that is no longer a matter of
seconds: **wait until the queue lists no `complete-edition` task** (the `gcloud tasks
list` line above) before another apply or another dry run. That is the last fill's time on
the `Schedule:` line, and more for a fill that is delivered again: about 6 minutes when
Hardcover is rate-limiting, 10 to 15 when it is timing out. After that, a second apply of the same report drops every edition that
was filled. It does queue again:

- every edition whose fill answered `empty` (no source knows the book, or Hardcover has no
  such book and every other source failed at that moment): it is still empty, so each
  re-apply repeats its fill, and for an audiobook its model call;
- every edition whose fill was given up because Hardcover did not answer (`gave_up`,
  `reason: hardcover_unavailable`): it is still empty, and this is the case a re-apply is
  for, once Hardcover answers again (step 0);
- every edition whose task has not run yet, if you re-apply before the schedule has run
  out: the second task repeats the first on the same edition. A dry run made in that time
  plans those editions again too, and its report would queue them twice.

None of these corrupts anything; all cost the sources, and for an audiobook the model,
again. Re-apply only for a reason (a run that stopped, sources that were down).

**What can change between the apply and a scheduled fill.** The still-empty check is made
once, when the apply runs; the last fill runs up to (fills − 1) × interval later. In that
time a reader's history edit can fill the edition, or you can repair it by hand: the
scheduled fill then runs anyway and replaces that ISBN, page count or length with what its
sources return (delete the task first if a hand-made value must stay; see Rollback). A
work that is deleted or merged away answers `missing` and nothing is written. A title or
Author credit corrected in between is the one the fill scouts under. The gate is not
weakened by the wait: it decides which editions get a fill (reviewed, and empty when the
apply ran), and a fill is the app's own, which reads the database again when it runs.

## 4. Verify (read-only)

Wait for the schedule to run out: until the `gcloud tasks list` line above shows no
`complete-edition` task. That is the last fill's time on the apply's `Schedule:` line, and
6 to 15 minutes more for a fill that is delivered again. Each run of a fill leaves one structured line in
the service log, written like the `grounded_search` line (`core/search_log.py`;
`monitoring-alerts.md` reads that one the same way):

```
{"format": "<format>", "message": "edition_completion", "severity": "INFO", "status": "<done|empty|missing|source_unavailable|gave_up>", "work_id": "<work id>"}
```

A `source_unavailable` line, and the `gave_up` line that ends such a fill, also carry
`"reason": "hardcover_unavailable"`.

```bash
gcloud logging read 'jsonPayload.message="edition_completion"' --freshness=2h --limit=200 \
  --format='value(timestamp,jsonPayload.work_id,jsonPayload.format,jsonPayload.status,jsonPayload.reason)'
```

A fill that was delivered again has one line per run: read the last line of each work and
format. A task the service deferred over budget writes no line until it runs, the next day.

The editions a Hardcover outage left unfilled (not run by the author):

```bash
gcloud logging read 'jsonPayload.message="edition_completion" AND jsonPayload.status="gave_up"
  AND jsonPayload.reason="hardcover_unavailable"' --freshness=1d --limit=200 \
  --format='value(timestamp,jsonPayload.work_id,jsonPayload.format)'
```

They are still empty: once Hardcover answers again (step 0), apply the same report again,
or make a new dry run. Any `source_unavailable` line at all means Hardcover was not
answering during the sweep: look at the "HardcoverScout request failed" lines of step 0 for
the cause (`429`: the sweep or the app's own traffic went over the limit, so use a longer
interval; `401`: the key).

`done`: details were stored. `empty`: no source returned anything (or, for a work with
several Author credits, the choosing ran out of time with no catalog source behind a credit);
the edition is as it was. `missing`: the work or edition was gone (merged or deleted since
the apply). `source_unavailable`: Hardcover did not answer on that run; nothing was stored
and the task is delivered again. `gave_up` with a reason: the sixth run still got no answer
from Hardcover; the edition is as it was. `gave_up` with no reason: the task had been
redelivered more than five times and was not run
(look at the service log for the errors of its earlier deliveries). Match the
work ids against the apply's output. After a `--limit` run, also look at two or three of
the filled editions in the app before planning the rest: the right book's ISBN, a sensible
page count or length, the right narrator.

Then run the dry run again to a new path. With no limit, `planned` should hold only the
editions whose last line said `empty` or `gave_up`, and any whose line said `done` while
the sources gave no ISBN, page count or length (a date or a narrator alone leaves an
edition `empty`).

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
  (`gcloud tasks delete <task> --queue=librarian-enrich --location=us-central1`); with
  scheduled fills, every task whose time has not come is one of those (the `gcloud tasks
  list` line of step 3 shows each with its time).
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
  deep pass, a hand repair) can fill the same edition; the task then replaces that ISBN,
  page count or length with its own sources' values. The window is the length of the
  schedule (17 minutes for 35 fills at 30 seconds), and a day more for a task deferred over
  budget.
- The pacing is arithmetic, not a measurement, and it counts only the sweep. The app's own
  traffic uses the same Hardcover key; a start time is "not before", so a queue that was
  paused or slowed releases the fills that came due together, four at a time; and once
  Hardcover answers 429, the HTTP client sends each request up to four times within six
  seconds (while Hardcover refuses everything, a sweep at 30 seconds sends about 48
  requests a minute: six deliveries of four sends for each of two fills). A fill that is
  rate-limited all the same stores nothing and is delivered again.
- **A sweep run while Hardcover is not answering sets off two alerts**, `run-5xx-ratio` and
  `tasks-attempt-failures` (`monitoring-alerts.md`): each fill answers 503 five times. They
  are true alarms about Hardcover. Do not pause the queue for them: these runs make no
  model call and end by themselves, and a paused queue releases the fills that came due
  together when it is resumed.
- While Hardcover does not answer for longer than about five minutes, a fill (the sweep's,
  and the one the app queues when a reader starts a book) is given up and its edition gets
  no details at all, where it used to get the other sources'. It stays `empty` until this
  sweep is run again.
- A fill still takes second-best details for good when Hardcover ANSWERS that it has no
  such book, or refuses the query, and another source has one.
- A source can return the wrong edition's details; the fill stores them as it does for any
  new edition, and the edition is then no longer `empty`. The ISBN repair
  (`isbn-repair-145.md`) finds an ISBN that ends up on two works.
- A planned work that is merged away or deleted before its task runs answers 404; the queue
  redelivers it five times, each time one short read, and the sixth redelivery is given up
  (`gave_up`).
- A fill that fails six times in a row is given up; with the queue's 10-second minimum
  backoff (step 0) that takes five minutes or more. Its edition stays empty and the next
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
