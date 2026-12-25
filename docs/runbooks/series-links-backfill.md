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

> **NOT REHEARSED.** The tool's rules are covered by unit tests, and its dry run and apply
> run against Postgres in CI with the two sources replaced by fakes. Nothing in this runbook
> has been executed against prod, against a copy of prod, or against the live sources:
> - §1 the rehearsal on a local copy (its commands were written from the eval suite's notes
>   and not run);
> - §2 and §3 the dry runs (no request has been made to Hardcover or Open Library by this
>   tool; the scouts it calls are the ones production uses);
> - §5 the apply, and §6 the verify snippet (its Python was not run);
> - §7 the corrections, and the undo at the end.
>
> The time and request figures below are arithmetic from the design's estimate, not
> measurements. Read each command before running it, and stop at the first output that is
> not what the step says to expect.

## What is planned and what is only reported

Every work gets exactly one class. The report repeats these definitions (`classes`).

| Class | Meaning | Apply |
| --- | --- | --- |
| `hardcover_links` | Hardcover has a record the wrong-book guard accepts and it lists series; the title has no label, or its label agrees. | All of Hardcover's links. |
| `disputed` | As above, but an entry of the title's label disagrees with Hardcover (another position, or a series Hardcover does not list). Open Library is asked; two of three decide. | What the vote says (`disputes` lists each outcome). `no_two_agree` and `not_settled` store nothing for the book. |
| `label_only` | Hardcover does not know the work (no record, a refused record, or two different books for its credits), or its record lists no series; the title ends in a label the parser reads. | The label's entries, source `title_label`. |
| `no_series_known` | An accepted record that lists no series, and no label. | Nothing. Counted only. |
| `not_found_no_label` | Hardcover does not know the work and the title has no label. | Nothing. Listed. |
| `hardcover_failed` | The request failed, Hardcover answered it with errors, or it came back without its series part. | Nothing, the label included. Asked again by the next run. |
| `no_author_credit` | The work has no Author credit. | Nothing. Listed. |
| `stale_answer` | The title or the Author credits changed since the work was asked about. | Nothing; at apply time this refuses the report. |
| `not_asked` | No answer recorded (beyond `--limit`, or added since). | Nothing. |

Outcomes of a dispute (`disputes[].outcome`):

- `label_outvoted`: Open Library sides with Hardcover. Hardcover's links are stored.
- `hardcover_outvoted`: Open Library sides with the label's position. Hardcover's series is
  stored at the label's position (source `title_label`, `agreed_with` `open_library`).
- `possible_second_name`: the label names a series Hardcover does not list and Open Library
  backs it. Both are stored. **Look at these:** when the two are one series under two names
  ("Rivers of London" / "Peter Grant"), they are two rows until the series merge (a later PR).
- `no_two_agree`: nothing is stored. **The owner's to rule on** (`report_only.no_two_agree`).
  Until the rulings file exists (a later PR), a ruling is a correction (section 7), which
  needs the series row to exist.
- `not_settled`: Open Library gave no usable answer; nothing is stored. `open_library` says
  why: `failed` or `not_asked` are asked again by the next dry run with the same checkpoint;
  `no_record` or `refused` mean Open Library does not know the book, and asking again
  changes nothing.

How a work is matched to its Hardcover book (the part to read twice):

- It is asked about under EACH of its Author credits, in name order, at most three, with
  the stored title. Each answer goes through the scouts' own wrong-book guard
  (`record_guard.judge_record`), unchanged.
- The answers the guard accepts must be one Hardcover book. Two credits that lead to two
  different books make the work `ambiguous`: treated as not found.
- A wrong match can still happen when Hardcover holds another book with the same title by
  an author of the same name. Three lists exist to catch it; read them before approving:
  - `report_only.same_hardcover_book`: works that resolved to one Hardcover book;
  - `report_only.same_position_candidates`: works by one author at the same whole-number
    position of one series;
  - `works_linked[].hardcover.record_title`: Hardcover's own title of the record, beside the
    stored title. Sort by eye for pairs that do not look like one book.

**Where it runs:** as the other prod data tools (`narrator-repair.md`): a plain WSL shell at
`~/agentic_librarian` with the Cloud SQL proxy running and `PROD_DB_URL` set
(`lift1-multi-user-rollout.md` §3 steps 1 and 2), the tool docker-wrapped, from a checkout
that contains it. With the Hardcover key read into the shell only:

```bash
export HARDCOVER_API_KEY="$(gcloud secrets versions access latest --secret=librarian-hardcover-key --project=agentic-librarian-prod)"
RUN='docker run --rm -v '"$PWD"':/app -w /app --add-host=host.docker.internal:host-gateway -e DATABASE_URL='"$PROD_DB_URL"' -e HARDCOVER_API_KEY -e OPEN_LIBRARY_CONTACT agentic_librarian-app:latest'
B=gs://agentic-librarian-prod-style-reports
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
CHECKPOINT=data/reports/series-links-answers.jsonl
```

Never echo `PROD_DB_URL` or `HARDCOVER_API_KEY`. `OPEN_LIBRARY_CONTACT` is optional (with it
Open Library allows three requests a second instead of one). Reports may be local paths
under `data/reports/` (git-ignored) or `gs://` objects, and are never overwritten. **The
checkpoint is always a local file**: `data/reports/` is inside the mounted checkout, so it
survives the container. It holds catalog data only (titles, authors, series, positions).

## 0. Before you start

- **The Hardcover key is the app's own.** Hardcover documents 60 requests a minute and 5,000
  a day on the free plan (read in its docs on 2026-12-24; not measured). A full dry run is
  about 2,400 requests, so it uses about half of the day's allowance, and production looks
  books up on the same key. Run it when few imports are expected, once a day at most, and
  do not raise `--max-requests` (default 3000) without a reason. If the limit is reached
  every Hardcover request fails for the rest of the day, for this tool and for the app (the
  app then falls back to Google Books and Open Library; new books get no series that day).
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
    --checkpoint "$CHECKPOINT" --limit 50
uv run python scripts/backfill_series_links.py --apply --report data/reports/rehearsal-$STAMP.json \
    --expect-report-sha256 <the SHA-256 it printed>
uv run python scripts/clean_catalog.py --merge-works    # the works merge still plans on linked works
dropdb series_rehearsal
```

The rehearsal's requests are real ones on the same key. Its answers are not wasted: the
copy holds the same works under the same ids, so the prod dry run can use the same
checkpoint with `--accept-checkpoint-database '<the rehearsal's database>'` (the value is
the `database` in the checkpoint's first line). An answer is used only for a work with the
same id, the same title and the same Author credits.

## 2. Trial on prod (read-only; about 40 requests)

```bash
$RUN python scripts/backfill_series_links.py --report "$B/series-links/plans/trial-$STAMP.json" \
    --checkpoint "$CHECKPOINT" --limit 20
```

Expect: `Hardcover: 20 works to ask about`, a count of works whose label disagrees, the
summary, the report location and its SHA-256. Read the report as in section 4. The trial's
answers stay in the checkpoint; the full run does not ask about those works again.

## 3. Full dry run on prod (read-only)

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
$RUN python scripts/backfill_series_links.py --report "$B/series-links/plans/plan-$STAMP.json" \
    --checkpoint "$CHECKPOINT"
```

- **Cost (arithmetic, not measured).** Two Hardcover requests a work and two more for each
  further Author credit (at most three credits are asked under): about 2,400 requests for
  1,175 works. At the default pace of one request every 1.2 seconds that is about 50
  minutes. Open Library is asked only about the works whose label disagrees with Hardcover:
  two requests each, three when the work's subjects are wanted; the design guessed 50 to 150
  such works. Nobody has counted them: the run prints the number before it asks. No charge.
- **No database session is open while a source is asked.** One read-only `REPEATABLE READ`
  session reads the catalog and is closed before the first request; a second one reads it
  again after the last, and the plan is made from that, so the report describes the
  database as it is when the report is written, not as it was an hour earlier.
- **It prints progress every 50 works.**
- **If it stops** (`REFUSED: the dry run stopped: ...`): Hardcover failed for three works
  in a row (an outage, the key, the daily limit), or the request budget was used up. No
  report is written. Every answer so far is in the checkpoint: run the same command again
  (with a new `STAMP` only if a report of that name was written) and it continues from
  there. A run killed by hand or by a dropped connection is continued the same way.
- **If a few works failed** (`REFUSED: Hardcover failed for N of M works; no report was
  written`): run the same command again; only the failed works are asked about. To plan
  without them, add `--allow-failed N`: they are listed under `report_only.hardcover_failed`
  and nothing is planned for them, not even from their title's label.
- **If Open Library fails** the run goes on: after three works in a row it stops asking
  Open Library, and the works not asked about are `not_settled`. The next dry run with the
  same checkpoint asks about them again.
- `--request-interval S` changes the pace. Slower is always safe.

## 4. Read the report

`gcloud storage cat <uri> | less` (it is JSON; `jq` helps).

- `summary`: `works_by_class`, `hardcover_answers`, `disputes_by_outcome`, `by_operation`,
  the count of every `report_only` list, `run` (requests made, answers reused from the
  checkpoint) and `after_apply` (works with a link, works in more than one series, works
  linked from a label only, links by source, series rows). `after_apply` is what section 6
  checks against the database.
- `works_linked`: per work, every link the plan decided on: the series, the position, the
  source, who agreed, and `operation` (`link`, `upgrade_link`, `already_stored`,
  `stored_differs`, `suppressed_by_correction`); Hardcover's book id and its own title of
  the record; and `style_note`, what the style scout's stored note says of the series
  (model text, a cross-check only: `agrees`, `position_differs`, `says_otherwise`,
  `says_standalone`).
- `series_created` and `series_adopted`: every series row the apply makes, and every
  id-less row that takes a Hardcover id.
- `disputes`: every disagreement, what each source said, and the outcome.
- `corrections`: what the corrections file does (section 7).
- `report_only` (never applied):
  - `no_two_agree`: **the owner's decisions.**
  - `not_settled`, `hardcover_not_found` (with the guard's reason), `hardcover_failed`,
    `no_author_credit`, `not_asked`, `stale_answers`;
  - `same_hardcover_book`, `same_position_candidates`: duplicate works, or a wrong match;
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
(a book being added waits; the apply gives up after 10 seconds behind another writer),
re-plans from the report's recorded answers against the database as it now is, and applies
only if the operations are exactly the reviewed ones, in both directions. It prints the
count of each operation.

The lock is held until the apply commits, and the apply sends one statement per series row
and per link through the proxy: about 2,000 statements for the first full run, so a minute
or two (arithmetic, not measured). A book added in that time waits at the moment its series
links are written. If the app gives up waiting, that book is stored without its links (the
write path keeps the book and logs `series links not stored for work`); the next dry run
asks about it like any other work and plans its links. Pick a quiet moment.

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
can only add to them), and `works` is what it was before.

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
has no link to that series, `set` adds one; the series row must exist.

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
(`already_in_force`, `removal_in_force`), so the whole file can be passed every time. Pass
it to every later full dry run too (`--corrections ...` in section 3): the database has no
way to record "this work is not in that series", so a link that was removed is planned
again by a dry run that is not given the file. With the file, it is listed under
`report_only.suppressed_by_correction` instead.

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
- ask again about works that failed or whose dispute was `not_settled` because Open
  Library did not answer;
- link works added before the tool ran that it could not reach then;
- see drift (`stored_link_differs`).

A kept answer is reused as long as the work's title and Author credits are what was asked,
however old it is (`asked_at`). To ask Hardcover again about everything, start a new
checkpoint file; that is a full run's requests.

## Undo

The backfill only adds rows to `series` and `work_series` and changes none elsewhere, so
undoing an apply is deleting the rows it added (the report's `operations` name every one by
id), or restoring the backup from step 0. Either needs the owner's go-ahead and a reviewed
statement; no tool does it. A correction is undone by another correction.

## Not in this tool (later PRs of slice 1)

Merging two series rows; the owner's rulings file for `no_two_agree` books and for works
Hardcover does not know; whether a series' order matters; the list of series that share
most of their books; bare titles.
