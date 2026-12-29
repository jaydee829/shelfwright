# Runbook: give existing works their series links, and correct one link (GH #300, ADR-105)

Operator-run, after the PR that adds the tool is merged. It writes to prod (`series` and
`work_series` only), so the owner approves the reviewed report, by its SHA-256, before any
apply. The dry run on prod needs the owner's go-ahead too: it spends the day's Hardcover
requests, which production shares.

- Tool: `scripts/backfill_series_links.py` (logic, rules and residuals in
  `src/agentic_librarian/etl/series_backfill.py`). Also runnable as
  `python -m agentic_librarian.etl.series_backfill`.
- What it is for: since PR #317 a book that is ADDED gets its series links. The works that
  were in the catalog before (about 1,175) have none. This tool asks about each of them what
  the write path asks, and writes what the write path would have written. It also holds the
  reviewed way to correct or remove one work's link (section 7).
- No migration (it needs the tables of `e1f2a3b4c5d6`, which prod has, and refuses without
  them). No model is called and nothing is paid for. Only the dry run talks to a source; the
  apply re-plans from the answers recorded in the report and makes no network request.

> **REHEARSED IN PART (2026-12-25, tool at `844e502`).** The tool's rules are covered by unit
> tests, and its dry run and apply run against Postgres in CI with the two sources replaced
> by fakes. Executed once by an operator, on that day:
> - §1 in full, on a local copy made from a catalog snapshot of prod taken the same hour: the
>   dry run of 50 works against the live sources (112 Hardcover requests, 2 Open Library
>   requests), the apply pinned to its SHA-256 (42 series rows and 48 links written to the
>   copy), the works-merge dry run on the linked copy, and a second dry run with the same
>   checkpoint (no request, no operation planned);
> - §6's verify snippet, against that copy from the host (not through `$RUN`, not on prod):
>   every number equalled the report's `summary.after_apply`;
> - §2 the trial dry run on prod (`--limit 20`, read-only, through the container). All 20
>   answers came from the rehearsal's checkpoint, so it made no request to either source.
>
> NOT executed, against prod or anything else:
> - §3 the full dry run, and any dry run that asks Hardcover from inside the container (the
>   rehearsal asked from the host; the trial asked nothing);
> - §5 the apply on prod: its lock, its timings and its drift refusals are still arithmetic
>   and tests;
> - §6 against prod; §7 the corrections (`--corrections`, `--corrections-only`); the undo;
> - a stopped run continued from its checkpoint, `--allow-failed`, and every refusal path.
>
> Figures marked "measured" below come from that one run of 50 works. The others are still
> arithmetic from the design's estimate. Read each command before running it, and stop at
> the first output that is not what the step says to expect.

## What is planned and what is only reported

Every work gets exactly one class. The report repeats these definitions (`classes`).

| Class | Meaning | Apply |
| --- | --- | --- |
| `hardcover_links` | Hardcover has a record the wrong-book guard accepts AND that lists the Author credit it was asked under; the record lists series; the title has no label, or its label agrees. | All of Hardcover's links. |
| `disputed` | As above, but an entry of the title's label disagrees with Hardcover (another position, or a series Hardcover does not list). Open Library is asked; two of three decide. | What the vote says (`disputes` lists each outcome). `no_two_agree` and `not_settled` store nothing for the book. |
| `label_only` | Hardcover does not know the work (no record, a refused record, or two different books for its credits), or its record lists no series; the title ends in a label the parser reads. | The label's entries, source `title_label`. Not when the author has two Hardcover series of that name (`label_between_series`). |
| `title_bracket_not_read` | The title ends in a bracket that is not a readable series label ("(Volume 2)", "(Graphic Novel)", "(Omnibus)"), and Hardcover's record does not carry the same title in full. | Nothing, whatever Hardcover answered. Listed with the record that was found. |
| `no_series_known` | An accepted record that lists no series, and no label. | Nothing. Counted only. |
| `not_found_no_label` | Hardcover does not know the work and the title has no label. | Nothing. Listed. |
| `hardcover_failed` | The request failed, Hardcover refused it (errors, a search with no list of hits, or a book answer with no list of books), or it came back without its series part. | Nothing, the label included. Asked again by the next run. |
| `no_author_credit` | The work has no Author credit. | Nothing. Listed. |
| `stale_answer` | The title (other than by losing its label) or the Author credits changed since the work was asked about, or the work is gone. | Nothing. Asked again by the next run. If it went stale after the report was written, the apply refuses. |
| `not_asked` | No answer recorded (beyond `--limit`, or added since). | Nothing. |

Outcomes of a dispute (`disputes[].outcome`):

- `label_outvoted`: Open Library sides with Hardcover. Hardcover's links are stored, and they
  contradict the reader's own file. **Read every one** (`report_only.label_outvoted`).
- `hardcover_outvoted`: Open Library sides with the label's position. Hardcover's series is
  stored at the label's position (source `title_label`, `agreed_with` `open_library`).
- `possible_second_name`: the label names a series Hardcover does not list and Open Library
  backs it. Both are stored. **Look at these:** when the two are one series under two names
  ("Rivers of London" / "Peter Grant"), they are two rows until a `merge` ruling joins them
  (`series-rulings.md`).
- `no_two_agree`: nothing is stored. **The owner's to rule on** (`report_only.no_two_agree`)
  with a `link` ruling, which creates the series row when none exists (`series-rulings.md`).
  A later volume titled as its series ("Saga (Saga, #2)")
  whose position is disputed always ends here: every source is searched for "Saga" and
  finds volume 1, so nothing they say is about this volume.
- `not_settled`: Open Library gave no usable answer; nothing is stored. `open_library` says
  why: `failed` or `not_asked` are asked again by the next dry run with the same checkpoint;
  `no_record` or `refused` mean Open Library does not know the book, and asking again
  changes nothing.

"The title's label" of a title that has none any more (`retitle-works.md`, ADR-129) is read back from the
work's stored links: the ones whose source is `title_label` or `operator`. So a dry run plans the same before and
after the retitle, and answers kept in the checkpoint for the labelled title are used for the bare one.

How a work is matched to its Hardcover book (the part to read twice):

- It is asked about under EACH of its Author credits, in name order, at most three, with
  the stored title. Each answer goes through the scouts' own wrong-book guard
  (`record_guard.judge_record`), unchanged.
- The record must also LIST the credit it was asked under (`ScoutManager.supporting`, the
  write path's own rule). The guard accepts a title match on a record that names nobody;
  this tool does not. The same holds for Open Library's record in a vote.
- The answers accepted that way must be one Hardcover book. Two credits that lead to two
  different books make the work `ambiguous`: treated as not found.
- A title that ends in a bracket the label reader cannot read is never linked
  (`title_bracket_not_read`): the sources are searched without the bracket and answer with
  the base book's record.
- A wrong match can still happen when Hardcover holds another book with the same title by
  an author of the same name. These exist to catch it; read them before approving:
  - `report_only.same_hardcover_book`: works that resolved to one Hardcover book;
  - `report_only.same_position_candidates`: works by one author at the same whole-number
    position of one series;
  - `works_linked[].hardcover`: Hardcover's own title of the record and the contributors it
    lists, beside the stored title and authors. Sort by eye for pairs that do not look like
    one book.

**Where it runs:** as the other prod data tools (`narrator-repair.md`): a plain WSL shell at
`~/agentic_librarian` with the Cloud SQL proxy running and `PROD_DB_URL` set
(`lift1-multi-user-rollout.md` §3 steps 1 and 2), the tool docker-wrapped, from a checkout
that contains it. With the Hardcover key read into the shell only:

```bash
export HARDCOVER_API_KEY="$(gcloud secrets versions access latest --secret=librarian-hardcover-key --project=agentic-librarian-prod)"
ADC="$HOME/.config/gcloud/application_default_credentials.json"    # gs:// reports and corrections files
RUN='docker run --rm -v '"$PWD"':/app -w /app --add-host=host.docker.internal:host-gateway -v '"$ADC"':/home/appuser/.config/gcloud/application_default_credentials.json:ro -e GOOGLE_CLOUD_PROJECT=agentic-librarian-prod -e DATABASE_URL='"$PROD_DB_URL"' -e HARDCOVER_API_KEY -e OPEN_LIBRARY_CONTACT agentic_librarian-app:latest'
B=gs://agentic-librarian-prod-style-reports
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
CHECKPOINT=data/reports/series-links-answers.jsonl
CORRECTIONS=--no-corrections        # until a corrections file exists (section 7); then:
# CORRECTIONS="--corrections $B/series-links/corrections.txt"
```

Never echo `PROD_DB_URL` or `HARDCOVER_API_KEY`. `OPEN_LIBRARY_CONTACT` is optional (with it
Open Library allows three requests a second instead of one). Reports may be local paths
under `data/reports/` (git-ignored) or `gs://` objects, and are never overwritten. **The
checkpoint is always a local file**: `data/reports/` is inside the mounted checkout, so it
survives the container. It holds catalog data only (titles, authors, series, positions).

**The image holds no Google credentials** (checked in the image on 2026-12-25:
`google.auth.default()` raises `DefaultCredentialsError`). A `gs://` report is written, and
read by the apply, with the operator's application default credentials, mounted read-only as
above (`gcloud auth application-default login` makes the file). Without the mount a dry run
is refused only where it writes the report (`REFUSED: cannot write gs://...`, by the code;
not run), which is after every source was asked. The answers are in the checkpoint by then,
so the same command with the mount, or with a local report path, makes no further request.
What ran on 2026-12-25: the trial, with this mount and `GOOGLE_CLOUD_PROJECT`, plus
`-e PYTHONPATH=/app/src -e PYTHONIOENCODING=utf-8`, and with the Hardcover key loaded by the
tool from the mounted checkout's `.env` instead of `-e HARDCOVER_API_KEY`. That run made no
request, so the key was only checked for being set; the `RUN` line exactly as written above
has not been run.

Beside the lines each step says to expect, a run may print lines of the scouts it calls
(seen: `Hardcover: '<title>' as ebook took an edition with no language, as a fallback: ISBN
... (GH #304)`) and one MLflow `INFO mlflow.agent.hint` line. They are not this tool's and
change nothing in the report.

A links dry run refuses unless it is given `--corrections <file>` or `--no-corrections`: a
link the corrections file removed is planned again by a run that is not given the file. The
summary prints `Corrections file: ...` and the report records it (`summary.run`).

## 0. Before you start

- **The Hardcover key is the app's own, and so are its limits.** Hardcover documents 60
  requests a minute and 5,000 a day on the free plan (read in its docs on 2026-12-24; not
  measured).
  - Per minute: at the default pace (one request every 1.2 seconds) the run takes about 50
    of the 60. Production is left about 10 a minute while it runs: an import that looks up
    many books during the run gets 429s, and those books are added from Google Books and
    Open Library without series links. Run it when no import is expected.
  - Per day: a full dry run is about 2,600 requests, a little over half the allowance (the
    design's arithmetic said 2,400; section 3 has the measured rate it is now worked from).
    `--max-requests` (default 3000) bounds ONE run, not the day: two full runs on one day,
    or a rehearsal and a prod run that does not reuse its answers, can pass 5,000. After
    that every Hardcover request fails until the next day, for this tool and for the app.
- The key expires yearly (the last one expired unnoticed on 2026-12-20). A wrong key shows
  as `Hardcover failed for 3 works in a row` within seconds; nothing is lost.
- Take an on-demand backup before the APPLY and note its ID (`rollback.md` section 5):
  `gcloud sql backups create --instance=librarian-sql --description="pre series links backfill (#300)"`.
- Do not run a works-merge apply at the same time as this tool's apply (one of the two
  would be rolled back by the database; run it again afterwards).

## 1. Rehearsal on a local copy (first; no prod write)

The design asks for the tool to be run, dry run and apply, on a local copy shaped like prod
before prod. The eval suite's catalog snapshot is one (`key_facts.md`, "Running the eval
suite"); it must have been taken AFTER migration `e1f2a3b4c5d6`, so a new `db snapshot`
(the owner's go-ahead: it reads prod) and `db restore` come first. Then, against a throwaway
database made from that template, never against a database a reader's data is used from:

```bash
createdb -T eval_base_<date> series_rehearsal          # a copy; the template is untouched
export DATABASE_URL=postgresql://<local user>@localhost:5432/series_rehearsal
uv run python scripts/backfill_series_links.py --report data/reports/rehearsal-$STAMP.json \
    --checkpoint "$CHECKPOINT" --no-corrections --limit 50
uv run python scripts/backfill_series_links.py --apply --report data/reports/rehearsal-$STAMP.json \
    --expect-report-sha256 <the SHA-256 it printed>
uv run python scripts/clean_catalog.py --merge-works    # the works merge still plans on linked works
dropdb series_rehearsal
dropdb eval_base_<date>                                 # the NEW template only; see below
REHEARSAL_DB="$(head -1 "$CHECKPOINT" | python -c 'import json,sys; print(json.load(sys.stdin)["database"])')"
```

**Drop the new template too, or give it its readers.** `<date>` is the UTC date of the
snapshot. The eval suite works on the newest `eval_base_*` database unless told otherwise,
and a template that was just restored holds no eval reader: left in place, it is what the
next eval run uses. `librarian-eval db drop` refuses a template, so it is a plain `dropdb`.
Drop only the template this rehearsal made, and check that the one before it is again the
newest and has the row counts it had. The snapshot's files stay under
`~/.shelfwright-eval/snapshots/<date>/`; a later `db restore` with no `--snapshot` builds
from the newest of those.

As it was run on 2026-12-25 (a Windows host, local Postgres in the compose container, the
checkout's own venv):
- `createdb` and `dropdb` inside the database container:
  `docker exec agentic_librarian_db sh -c 'createdb -U "$POSTGRES_USER" -T eval_base_<date> series_rehearsal'`.
- No `DATABASE_URL` with a password was typed. The three tools were started with
  `DATABASE_URL= POSTGRES_HOST=localhost POSTGRES_PORT=5432 POSTGRES_DB=series_rehearsal`,
  so the user and password came from the checkout's `.env` (the URL written above carries no
  password; it was not tried). Check where that resolves before
  the first run; the apply also prints `Database: localhost:5432/series_rehearsal` and
  refuses a report made against another database.
- `.venv/Scripts/python` in place of `uv run python`. The Hardcover key was loaded by the
  tool from `.env`.

Measured there: `Hardcover: 50 works to ask about (0 answers kept ...)`, then 112 Hardcover
requests in about 2 minutes 15 seconds (two requests for each Author credit asked under: 56
credits for 50 works) and 2 Open Library requests for the 1 work whose label disagreed.
The apply printed `create_series: 42` and `link: 48`; the stored links equalled the report's
`works_linked` row for row, and no other table's row count changed. The second dry run with
the same checkpoint printed `Hardcover: 0 works to ask about (50 answers kept ...)`, made no
request, left the checkpoint's bytes as they were and planned no operation. Its report also
no longer lists the stored links under `links_without_position` and
`style_note_says_otherwise` (2 and 5 in the first report, none in the second): read those
two lists in the report that is applied.

The rehearsal's requests are real ones on the same key. Its answers are not wasted: the
copy holds the same works under the same ids, so the prod dry runs below use the same
checkpoint with `--accept-checkpoint-database "$REHEARSAL_DB"` (the `database` in the
checkpoint's first line). Without that flag they refuse the file. An answer is used only
for a work with the same id, the same title and the same Author credits. If no rehearsal was
run, leave `REHEARSAL_DB` unset: the commands below then pass no such flag.

## 2. Trial on prod (read-only; about 40 requests, none after a rehearsal), and when it may be applied first

```bash
$RUN python scripts/backfill_series_links.py --report "$B/series-links/plans/trial-$STAMP.json" \
    --checkpoint "$CHECKPOINT" ${REHEARSAL_DB:+--accept-checkpoint-database "$REHEARSAL_DB"} \
    $CORRECTIONS --limit 20
```

Expect: with a rehearsal's checkpoint, first `NOTE: using answers kept for <the rehearsal's
database> (--accept-checkpoint-database).`; then `Hardcover: N works to ask about` (20, less
the answers the rehearsal kept), a count of works whose label disagrees, the summary, the
report location and its SHA-256. Read the report as in section 4, and note
`summary.hardcover_answers`: the share of `no_record` is compared with the full run's in
section 4. The trial's answers stay in the checkpoint; the full run does not ask about those
works again.

After a rehearsal of 50 works N is 0: the trial's 20 works are the first 20 of the
rehearsal's 50, and the trial makes no request (2026-12-25: `Hardcover: 0 works to ask about
(20 answers kept ...)`, `Requests this run: Hardcover 0, Open Library 0`). Such a trial
shows that prod is read, that the copy's answers fit prod's works, and that the report is
written; it does not show a request made from the container. The checkpoint's first line
keeps the rehearsal's database, so every later dry run on prod passes
`--accept-checkpoint-database` as well.

Read three things in the trial before anything else:
- `summary.works_by_class.title_bracket_not_read`: how many of the 20 are held back for the
  way their title ends. If that share is large, expect the same share of the catalog (see
  section 4 for what can be done about each).
- `summary.hardcover_answers`: the `no_record` share, for section 4.
- the last line of the printed summary, `Safe to apply before a full run: yes | NO (...)`
  (`summary.before_a_full_run` in the report).

**A small first apply.** A trial may be applied (section 5) before the full run **when that
line says yes**. Yes means both of these:
- the report plans no link without a Hardcover series id: `works_by_class.label_only` is 0
  and `disputes_by_outcome` has no `possible_second_name`;
- every answer in it is final: `works_by_class.hardcover_failed` and `stale_answer` are 0,
  `disputes_by_outcome` has no `not_settled`, and no disputed work has an Open Library
  answer the checkpoint will ask again (one of its requests failed, say), whatever outcome
  that dispute shows today. Those works are asked about again by a later run. The last of
  these is in no summary count; the line's reason names it.

Why both. A `--limit` trial is a prefix of the works in id order, the same works a full run
starts with. A link that carries a Hardcover series id goes to the row with that id; when
no row has the id yet, it takes over (adopts) its author's row of that name that has no
Hardcover id, and the series that gets there first keeps that row. With final answers the
prefix reaches every row in the order one run does. A work answered only later breaks that:
the review's case is a failed request for work 1 ("Cradle"), so work 2's other series ("The
Cradle Series") adopts the row a label had made, and the label's book ends on the wrong one
of the two. A link from a label alone is placed by what the catalog holds at that moment,
and applied early it can land on a row of its own, or on the one Hardcover series of its
name that existed then.

When the line says NO, do not apply the trial; the reason in brackets names the counts.
(The count of id-less links includes a label's link that is already stored and plans
nothing: the line can say NO for a report with no operation of that kind.) To get a trial
that can be applied, try another `--limit` (the first N works by id), run the dry run
again so a failed request is answered, or read the trial and apply only the full run.

What that rule rests on (measured 2026-12-24 on made-up catalogs, with the same answers in
the trial and in the full run; not a proof): from an EMPTY series catalog, every trial with
no id-less link ended, after the full run, exactly where one run ends (357 of 357 in the
review's probe), and 66 of 665 trials with one did not. Prod's series tables were expected
not to be empty by the time this runs (books added since PR #317 get links): from catalogs a
simulated live path had linked 30% or 60% of first, 135 of 135 trials with no id-less link
equalled one run (400 seeds; 69 of them also have only final answers, which the line now
asks for). Seeded catalogs of both kinds are in the unit tests. (On 2026-12-25 prod held 0
rows in `series` and 0 in `work_series`: the empty case. `db snapshot --dry-run` prints both
counts.)

What a later report shows of an early apply that did go differently: an id-less row beside
another row of its name and author is under `same_key_rows`; a label linked to one of two
Hardcover series of its name is under `label_between_series` with `linked_to` set. In the
review's probe (300 random catalogs, a half applied first) every difference was in one of
those two lists; that is a measurement of those catalogs, not a proof that no other kind
exists.

## 3. Full dry run on prod (read-only)

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
$RUN python scripts/backfill_series_links.py --report "$B/series-links/plans/plan-$STAMP.json" \
    --checkpoint "$CHECKPOINT" ${REHEARSAL_DB:+--accept-checkpoint-database "$REHEARSAL_DB"} \
    $CORRECTIONS
```

- **Cost (a rate measured on 50 works, then arithmetic).** Two Hardcover requests a work and
  two more for each further Author credit (at most three credits are asked under). Measured
  in the rehearsal: 112 requests for 50 works (56 credits), 2.24 a work, in about 2 minutes
  15 seconds at the default pace of one request every 1.2 seconds. At that rate 1,175 works
  are about 2,630 requests (the design's arithmetic said 2,400), and the 1,125 works a
  rehearsal of 50 leaves are about 2,520 requests and 50 minutes. Fifty works are a small
  sample of the credits: if the run reaches `--max-requests` (3000) it stops with every
  answer kept, and the same command continues it. Open Library is asked only about the works
  whose label disagrees with Hardcover: two requests each, three when the work's subjects
  are wanted; the design guessed 50 to 150 such works, and the rehearsal had 1 in 50.
  **Nobody has counted them**: the run prints the number before it asks. No charge.
- **Since GH #230 (arithmetic, not measured).** A credit costs one request more when
  Hardcover's first search page does not hold the book by its own title and the author (the
  second search), and one less when no hit is acceptable (the book is no longer fetched only
  to be refused). The pace is per request, so the rate stays 50 a minute at 1.2 seconds; only
  the run is longer. If every credit of the 50-work sample had needed the second search, 2.24
  requests a work would become 3.36, and 1,175 works about 3,950 requests and 79 minutes:
  past `--max-requests` (3000), so the run stops with its answers kept and the same command
  continues it, and close to the 5,000 a day the app's key shares. The worst case of one
  credit is 5 requests (`WORST_REQUESTS_PER_CREDIT`).
- **The existing checkpoint is asked again for Hardcover, once (PR #331).** Every Hardcover
  answer is now kept with the version of the lookup that gave it (`HARDCOVER_LOOKUP_VERSION`,
  now 2). The checkpoint written before (about 2,600 answers) still opens, but none of its
  Hardcover answers is reused: the next dry run asks Hardcover again about every work in
  scope and overwrites them, and its summary says how many (`asked again because they
  predate the current Hardcover lookup`). Open Library's kept answers are reused (its lookup
  did not change), except where the new Hardcover answer is found under another credit. At
  2.24 to 3.36 requests a work, the 1,175 works are about 2,630 to 3,950 requests, 53 to 79
  minutes at 1.2 seconds: past `--max-requests` 3000 at the upper end, so plan for two
  invocations of the same command, and for the day's 5,000 shared with production.
- **No database session is open while a source is asked.** One read-only `REPEATABLE READ`
  session reads the catalog and is closed before the first request; a second one reads it
  again after the last, and the plan is made from that, so the report describes the
  database as it is when the report is written, not as it was an hour earlier.
- **It prints progress every 50 works.**
- **If it stops** (`REFUSED: the dry run stopped: ...`): Hardcover failed for three works
  in a row (an outage, the key, a limit), or the request budget was used up. No report is
  written. Every answer so far is in the checkpoint: run the same command again (with a new
  `STAMP` only if a report of that name was written) and it continues from there. A run
  killed by hand or by a dropped connection is continued the same way.
- **If a few works failed** (`REFUSED: Hardcover failed for N of M works; no report was
  written`): run the same command again; only the failed works are asked about. To plan
  without them, add `--allow-failed N`: they are listed under `report_only.hardcover_failed`
  and nothing is planned for them, not even from their title's label.
- **If Open Library fails** the run goes on: after three works in a row it stops asking
  Open Library, and the works not asked about are `not_settled`. The next dry run with the
  same checkpoint asks about them again.
- `--request-interval S` changes the pace. Slower is always safe, and leaves production
  more of the minute.

## 4. Read the report

`gcloud storage cat <uri> | less` (it is JSON; `jq` helps).

- `summary`: `works_by_class`, `hardcover_answers`, `disputes_by_outcome`, `by_operation`,
  the count of every `report_only` list, `run` (requests made, answers reused from the
  checkpoint, the corrections file) and `after_apply` (works with a link, works in more than
  one series, works linked from a label only, links by source, series rows). `after_apply`
  is what section 6 checks against the database.
- **Compare `hardcover_answers.no_record` as a share of the works asked with the trial's.**
  A full run whose share is far above the trial's (or above what you would expect of this
  catalog) means Hardcover's search was not answering properly for part of the run, in a
  way the tool could not tell from "no such book". Do not approve: start a new checkpoint
  for the works in `report_only.hardcover_not_found` (or wait and run again another day).
- `works_linked`: per work, every link the plan decided on: the series, the position, the
  source, who agreed, and `operation` (`link`, `upgrade_link`, `already_stored`,
  `stored_differs`, `suppressed_by_correction`); Hardcover's book id, its own title of the
  record and the contributors the record lists; and `style_note`, what the style scout's
  stored note says of the series (model text, a cross-check only: `agrees`,
  `position_differs`, `says_otherwise`, `says_standalone`).
- `series_created` and `series_adopted`: every series row the apply makes, and every
  id-less row that takes a Hardcover id (with its name and key as they were).
- `disputes`: every disagreement, what each source said, and the outcome.
- `corrections`: what the corrections file does (section 7).
- `report_only` (never applied):
  - `no_two_agree`: **the owner's decisions.**
  - `label_outvoted`: **read every one before approving.** Hardcover's link is planned
    against what the reader's file says, on Open Library's word.
  - `title_bracket_not_read`: works never linked because of how their title ends, with the
    record Hardcover gave and the series it lists. A work is NOT held back when Hardcover's
    own title of the record is the stored title in full, bracket included ("We Are Legion
    (We Are Bob)"). For the ones that are held back there is no reviewed way to change a
    title, so do not edit titles by hand. What can be done: if the record shown is the book
    and another work has already created its series row, a `set` correction (section 7)
    links it; if no row exists yet, a `link` ruling creates it (`series-rulings.md`). If the
    record is not the book (the bracket says "Volume 2" and the record is volume 1), leave
    it.
  - `label_between_series`: a label that could be either of two Hardcover series of its
    name. `linked_to` null: not linked; a `set` correction links it once the owner has
    decided. `linked_to` set: it was linked to that row earlier, when the author had only
    one such series; the link is left as it is, and a `set` or `remove` changes it.
  - `not_settled`, `hardcover_not_found` (with the guard's reason; an `ambiguous` work
    carries a note: a `link` ruling links it), `hardcover_failed`, `no_author_credit`,
    `not_asked`, `stale_answers`;
  - `same_hardcover_book`, `same_position_candidates`: duplicate works, or a wrong match;
  - `same_key_rows`: series rows of one name that hold books of one author, at least one of
    them unknown to Hardcover: one series stored twice, for a `merge` ruling. (It does not
    list every trace of an early apply; see section 2.)
  - `merge_candidates`, `dismissal_candidates`, `merges_blocked`, `held_back_not_a_series`:
    for the owner's rulings, see `series-rulings.md` B3.
  - `stored_link_differs`: a link already stored at another place than the sources now
    give. Never changed by this tool; correct it in section 7 if the stored one is wrong;
  - `links_without_position`, `compilations`;
  - `unread_label_forms`: titles that seem to carry a series in a form the label reader
    does not read (", Dowser #1"). No link is planned from them; fix the title or tell the
    developer the form;
  - `style_note_says_otherwise`, `suppressed_by_correction`.
- `inputs.answers`: every recorded answer, as asked (`asked_at` says when).
- `operations`: every operation as a token that names its rows by id.

The owner approves the report by its SHA-256. Do not edit the file.

## 5. Apply (the owner's go-ahead for this report)

```bash
$RUN python scripts/backfill_series_links.py --apply \
    --report "$B/series-links/plans/plan-$STAMP.json" --expect-report-sha256 <the SHA-256>
```

A report planned through the proxy records the proxy's address as its `database`; the same
address applies it. From another address, add `--accept-report-database '<that value>'`.

One transaction. It takes the tool's lock, locks `series` and `work_series` against writers
(it gives up after 10 seconds behind another writer), re-plans from the report's recorded
answers against the database as it now is, and applies only if the operations are exactly
the reviewed ones, in both directions. It prints the count of each operation.

**What the lock costs, and for how long.** While the apply holds it, nothing else can write
a series link or delete a work that has one.
- How long (arithmetic, not measured): the catalog is read and planned under the lock
  (four reads and under a second of planning at prod's size), then the writes go out kind
  by kind. The two inserts are batched, 500 rows a statement: about 2,000 rows in about six
  statements for the first full run. An adoption and an upgrade are one statement each; a
  first run has none, a later run a handful. Seconds, where one statement a row was a
  minute or two. If the operator's client stalls between two statements, the server ends
  the transaction after 60 seconds idle and everything rolls back (a statement that hangs
  in flight is not covered by that).
- A book added in that time does NOT wait for the apply: its series write waits at most 3
  seconds for the lock (`series.service.SERIES_LOCK_WAIT`), then the book is stored without
  its links and one line is logged: `series links not stored for work <id>: the series
  tables were locked ...`. The next dry run asks about that work like any other and plans
  its links. (A book whose series write gets in before the apply's lock makes the apply
  wait for that book's transaction to commit; the apply refuses only if it has not
  committed within 10 seconds. Then run it again.)
- Pick a quiet moment all the same, and do not run a works-merge apply beside it.

It refuses (`REFUSED: the database has drifted from the report ...`, nothing changed) when
anything the report names changed since the dry run: a work retitled, deleted or given
another Author credit; a series row renamed; a link written; **or a book added in between
whose series the report planned to create** (the most likely one: the row now exists under
another id). Then run section 3 again. With the same checkpoint it makes no request for
works that did not change, and takes seconds. Keep the time between the dry run and the
apply short.

## 6. Verify (read-only)

```bash
$RUN python -c '
from sqlalchemy import create_engine, text
from agentic_librarian.db.session import resolve_database_url
c = create_engine(resolve_database_url()).connect()
q = lambda sql: c.execute(text(sql)).scalar()
print("works_with_a_link:", q("SELECT count(DISTINCT work_id) FROM work_series"))
print("works_in_more_than_one_series:", q("SELECT count(*) FROM (SELECT work_id FROM work_series GROUP BY work_id HAVING count(*) > 1) x"))
print("links:", q("SELECT count(*) FROM work_series"))
print("links by source:", c.execute(text("SELECT source, agreed_with, count(*) FROM work_series GROUP BY 1, 2 ORDER BY 1, 2")).all())
print("series_rows:", q("SELECT count(*) FROM series"), "hardcover knows:", q("SELECT count(*) FROM series WHERE hardcover_series_id IS NOT NULL"))
print("works:", q("SELECT count(*) FROM works"))
c.close()'
```

Pass: each number equals the report's `summary.after_apply` (books added since the apply
can only add to them), and `works` is what it was before. (The snippet's Python was run on
2026-12-25 against the rehearsal's copy, from the host and not through `$RUN`: it printed
39, 7, 48, `[('hardcover', None, 48)]`, 42 and 42, the report's numbers, and `works: 1175`.)

Then run a works-merge dry run (`works-merge.md`): pairs that now sit at different positions
of one series are listed under `works_conflict_blocked`. Each is either two books (leave
it) or a wrong link (section 7).

## 7. Correct or remove one work's link

Two works at different positions of one series are never merged, promoted pair or not, and
neither are a compilation and a single volume of one series. When one of the two links is
wrong, correct it here, through the same report and apply.

A corrections file, one line per link (`#` starts a comment):

```text
set <work_id> <series_id> 3              # the work is book 3 of that series
set <work_id> <series_id> 2.5
set <work_id> <series_id> 1-3            # a volume that holds books 1 to 3
set <work_id> <series_id> 3 compilation  # a compilation whose range is not known
set <work_id> <series_id> -              # in the series, place unknown
remove <work_id> <series_id>             # the work is not in that series
```

The ids are in the works-merge report's `CONFLICT:` line and in this tool's report
(`works_linked[].links[].series_id`). `set` rewrites the link as the operator's (source
`operator`): no scout and no merge changes it for a weaker one from then on. Where the work
has no link to that series, `set` adds one; **the series row must exist**. A correction
cannot create a series row: a work whose series nothing has stored yet (an `ambiguous`
work, a `no_two_agree` book whose series no other work is in) is linked by a `link` ruling in
the same file, which creates the row (`series-rulings.md`). A `set` to a row ruled not a
series refuses.

```bash
gcloud storage cp corrections.txt "$B/series-links/corrections.txt"     # the standing file
$RUN python scripts/backfill_series_links.py --corrections-only \
    --corrections "$B/series-links/corrections.txt" --report "$B/series-links/plans/correction-$STAMP.json"
# read report.corrections: 'before' is the link as stored, 'after' what it becomes
$RUN python scripts/backfill_series_links.py --apply \
    --report "$B/series-links/plans/correction-$STAMP.json" --expect-report-sha256 <the SHA-256>
```

`--corrections-only` asks no source and plans no other link, so it takes seconds. The apply
refuses if the link is no longer what the report showed, if the series row was renamed, or
if the work's title or Author credits changed since.

**Keep one corrections file and add to it.** A line already in force plans nothing
(`already_in_force`, `removal_in_force`), so the whole file can be passed every time. From
the first correction on, set `CORRECTIONS="--corrections $B/series-links/corrections.txt"`
for every full dry run: the database has no way to record "this work is not in that
series", so a link that was removed is planned again by a dry run that is not given the
file (which is why a dry run must be told `--no-corrections` in so many words). With the
file, the link is listed under `report_only.suppressed_by_correction` instead.

What a `remove` holds back: for that work, every link the sources give to the series the
line names. That is the series with the same Hardcover id when the row has one; for a row
with no Hardcover id it is any series of that NAME (the row's key or an alias), Hardcover's
included. So removing a work's link to a label's own row also holds back Hardcover's link
to a series of the same name. Each one is listed under `suppressed_by_correction` on every
dry run. If that is not what you want (you removed a link to a duplicate row and the work
does belong in the series), delete the line once the removal has been applied.

After a works merge has deleted a work, delete that work's lines from the file: a line that
names a work or a series row that no longer exists refuses the dry run (`no such work`),
before any source is asked. The operator's link itself went to the surviving work with the
merge.

## 8. Later runs

Run section 3 again, with the same checkpoint and the corrections file, to:
- ask again about works that failed, went stale, or whose dispute was `not_settled` because
  Open Library did not answer;
- link works added before the tool ran that it could not reach then;
- see drift (`stored_link_differs`).

A kept answer is reused as long as the work's title and Author credits are what was asked,
however old it is (`asked_at`). To ask Hardcover again about everything, start a new
checkpoint file; that is a full run's requests.

## Undo

An apply does four kinds of thing, and the report names every row of each:
- it ADDS series rows (`series_created`, tokens `create_series`) and links (tokens `link`,
  `add_operator_link`);
- it CHANGES a series row when an id-less row takes a Hardcover id (`series_adopted`: the
  row's name, key, alias keys, Hardcover id and size; `was` holds the old name, key and
  alias keys as they were. Do not work the old alias keys out from the new ones: when the
  row answered to the new key through an alias, that alias was dropped);
- it CHANGES a link: an `upgrade_link` (a label's link becomes Hardcover's at the same
  place; the token holds the link before and after) and a `correct_link` (`corrections[]
  .before`);
- it DELETES a link: a `remove_link` (`corrections[].before` holds it in full).

So undoing an apply is not only deleting rows: the added rows are deleted, the changed ones
are put back from the values above, and a removed link is inserted again. That is a
hand-written statement, reviewed, on the owner's go-ahead; no tool does it. Restoring the
backup from step 0 undoes everything since, including what readers did. A correction is
undone by another correction. Nothing outside `series` and `work_series` is touched.

## The owner's rulings and merging two series rows

Since ADR-110 the corrections file also holds the owner's rulings (`link`, `name`, `merge`,
`not_a_series`, `restore`), planned and applied through this same gate: `series-rulings.md`.
That PR adds migration `f2a3b4c5d6e7`; the tool refuses to run without it.

## Not in this tool (later PRs of slice 1)

Whether a series' order matters; the full list of series that share most of their books
(only alternate orders are listed, `dismissal_candidates`); bare titles.
