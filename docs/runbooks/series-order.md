# Runbook: decide whether each series' order matters (GH #300, ADR-111)

Operator-run, after the PR that adds the tool is merged and after the links backfill has run
(every series row must exist). It writes to prod (the `order_*` columns of `series` only), so
the owner approves the reviewed report, by its SHA-256, before any apply. **The full dry run
is a paid run**: it asks the grounded model once per series, and it needs the owner's
go-ahead with the trial's numbers in front of him (section 2).

- Tool: `scripts/decide_series_order.py` (logic, rules and residuals in
  `src/agentic_librarian/etl/series_order.py`; the data rule, the table and the only writer
  of the columns in `src/agentic_librarian/series/order.py`; the scout's question in
  `src/agentic_librarian/scouts/series_order_scout.py`). Also runnable as
  `python -m agentic_librarian.etl.series_order`.
- No migration. The columns (`order_matters`, `order_decided_by`, `order_decided_at`,
  `order_reason`, `order_evidence`) came with `e1f2a3b4c5d6`, and `ck_series_order_decided_by`
  holds the decider to `data`, `scout` or `owner`. The tool also needs the rulings columns of
  `f2a3b4c5d6e7` and refuses without either.
- Only the dry run talks to Hardcover and the model. The apply re-plans from the answers
  recorded in the report and calls nothing.
- **A series that a new book brings is decided by itself** (section 9, ADR-119). This tool is then
  for the owner's rulings, for reading what was decided that way, and for the few series whose
  task was lost.

> **NOT EXECUTED against any database but CI's test database.** What has run:
> - the unit tests (`test_series_order.py`, `test_series_order_scout.py`,
>   `test_series_order_tool.py`, `test_scout_prompt_files.py`) on the developer's host, with a
>   fake model; no model was called;
> - `test_series_order_db.py` (the dry run then apply round trip through the command line;
>   `--settle-check` before and after the apply; the trial then the full run, with the
>   usage of reused answers stated; refusals on a flag decided, a ruling, a dismissal and a
>   merge in between, and on a report name already used; the apply with every outside source
>   patched to raise; the owner's `clear` asking afresh with the same checkpoint; the writer's
>   statements): in CI only, on an empty test database;
> - 13 read-only Hardcover requests on 2026-12-26 from the developer's host, with the app's
>   key, to check the series-side request (ADR-111 lists them).
>
> NOT executed by anyone: every command below against prod or a copy of it, any call to the
> real grounded model for this question, a stopped run continued from its checkpoint outside
> the unit tests, `--allow-failed` on real data, and the undo. Read each command before running
> it and stop at the first output that is not what the step expects.

## What it decides, and what it only lists

Every series row nobody has decided, that is not ruled not a series, whose answers are not
kept yet and that holds at least one work, is put to two deciders, once:

1. **The data rule** (Hardcover's series-side request, one request a series with a Hardcover
   id): a **universe list** has at least 4 main volumes and more than half of them are also
   main volumes of a smaller series (a series with a main-book count above 0 and below this
   one's). Otherwise it says nothing. The spec's blind spot stays: the same books under
   another, smaller row (a near-duplicate list, an unmarked duplicate) count as a smaller
   series; `shared_books` and the scout are the checks. A series with no Hardcover id, one
   Hardcover marks as a duplicate, or one without a main-book count gets no verdict.
2. **The scout** (one question a series, at most two billed calls: see section 0): shown the
   series' name, its Author credits and the titles and positions known; never the rule's
   verdict. It answers `matters`, `does_not_matter` or `unsure`, with one line of reason.

| Data rule | Scout | Operation | Flag in force | Decided by | Listed for the owner |
| --- | --- | --- | --- | --- | --- |
| universe list | does not matter | `set_order` off | order does not matter | `data` | no |
| universe list | matters | `keep_answers` | order matters | nobody | **yes** (`data_and_scout_disagree`) |
| nothing | does not matter | `set_order` off | order does not matter | `scout` | no |
| nothing | matters | `set_order` on | order matters | `scout` | no |
| either | unsure | `keep_answers` | order matters | nobody | **yes** (`scout_unsure`) |
| either | no valid answer, or a failed request | nothing | order matters | nobody | no; asked again next run |

A `keep_answers` row is not asked again: both answers stay in `order_evidence` until the owner
rules (unless it had no Hardcover id when asked and has one now: then it is asked again). A
row decided by anyone, or ruled not a series, is never planned. A row with no work is listed
(`no_works_not_asked`) and not asked; a later run asks it once a work is linked.

## 0. Before you start

- Same shell, proxy and container as the links backfill (`series-links-backfill.md`, "Where it
  runs"), plus the grounded model's key for the dry runs that ask:

```bash
export HARDCOVER_API_KEY="$(gcloud secrets versions access latest --secret=librarian-hardcover-key --project=agentic-librarian-prod)"
export GEMINI_API_KEY="$(gcloud secrets versions access latest --secret=librarian-gemini-key --project=agentic-librarian-prod)"
ADC="$HOME/.config/gcloud/application_default_credentials.json"
RUN='docker run --rm -v '"$PWD"':/app -w /app --add-host=host.docker.internal:host-gateway -v '"$ADC"':/home/appuser/.config/gcloud/application_default_credentials.json:ro -e GOOGLE_CLOUD_PROJECT=agentic-librarian-prod -e DATABASE_URL='"$PROD_DB_URL"' -e HARDCOVER_API_KEY -e GEMINI_API_KEY agentic_librarian-app:latest'
B=gs://agentic-librarian-prod-style-reports
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
CHECKPOINT=data/reports/series-order-answers.jsonl
```

  Never echo a URL or a key. The `RUN` line is the links backfill's with one more key; it has
  not been run as written. The checkpoint is always a local file (it is appended to after
  every answer); it holds catalog data, the model's one-line answers and what each cost.
- **The backend.** Run with the default (Gemini): it enforces the answer shape. Under
  `AGENT_BACKEND=claude` the dry run refuses unless `--allow-prompt-json-scout` is given (the
  shape is then only checked after the fact). Every answer records the backend and the model
  that answered, and an answer from one backend is never reused under another.
- **Hardcover:** one request a series that has a Hardcover id, at one every 1.2 seconds by
  default, on the app's own key (60 a minute and 5,000 a day, shared with production). Prod had
  441 series rows after the links backfill (ADR-110): at most about 441 requests, under ten
  minutes.
- **The model:** one QUESTION a series asked, but up to two BILLED calls a question: the
  grounded call asks once more when the reply is empty or does not fit the shape. A series
  with no valid answer is asked again by every run, so it can cost up to two calls on every
  run. `--max-model-calls` (default 600) bounds billed calls in one run: a question is asked
  only while the calls billed so far plus two fit. Searches are offered, not required; the
  report counts the ones the model ran (`summary.run.searches`), and Gemini 3+ grounded
  searches past the free monthly allowance are charged (`key_facts.md`). The price per call
  is not assumed anywhere: section 2 measures it.
- Take an on-demand backup before the APPLY:
  `gcloud sql backups create --instance=librarian-sql --description="pre series order (#300)"`.

## 1. Rehearsal on a local copy (first; no prod write; paid)

As the links backfill's section 1: a throwaway database made from a catalog snapshot taken
AFTER the links backfill was applied on prod (so the series rows are there), never a database
a reader's data is used from. The rehearsal asks the real sources, so it costs what a trial of
the same size costs.

**Use a checkpoint of its own** (`REHEARSAL_CHECKPOINT`, not `$CHECKPOINT`): prod's trial must
pay for its own answers, or its report has no price of this run in it (its
`usage_reused_paid_earlier` would still show what the rehearsal paid, but section 2 wants a
measurement on prod's own rows and backend).

```bash
REHEARSAL_CHECKPOINT=data/reports/series-order-rehearsal-answers.jsonl
createdb -T eval_base_<date> series_order_rehearsal
export DATABASE_URL=postgresql://<local user>@localhost:5432/series_order_rehearsal
uv run python scripts/decide_series_order.py --report data/reports/order-rehearsal-$STAMP.json \
    --checkpoint "$REHEARSAL_CHECKPOINT" --limit 20
# Before asking, it prints the 20 series it will ask (id and name), the Hardcover requests, the
# questions and the worst-case billed calls (2 a question).
uv run python scripts/decide_series_order.py --apply --report data/reports/order-rehearsal-$STAMP.json \
    --expect-report-sha256 <the SHA-256 it printed>
uv run python scripts/decide_series_order.py --settle-check --report data/reports/order-rehearsal-$STAMP.json
# expect: "0 operation(s) still planned; nothing was asked", exit code 0. FREE: it asks nothing.
dropdb series_order_rehearsal
```

Do NOT re-check with the same `--limit 20` dry run: the 20 just applied are decided, so it asks
the NEXT 20 (20 more questions, up to 40 billed calls). `--settle-check` is the free check: it
re-plans the report's recorded answers against the database and asks nothing.

Drop the new `eval_base_<date>` template afterwards too, as the links runbook says (the eval
suite would otherwise use it).

## 2. Trial on prod: the first 20 series (read-only; the price of the full run)

```bash
$RUN python scripts/decide_series_order.py --report "$B/series-order/plans/trial-$STAMP.json" \
    --checkpoint "$CHECKPOINT" --limit 20
```

Before its first request it prints:
`Before asking: 20 series in scope. Hardcover requests: H (...); questions to the scout: Q (...), up to 2Q billed model calls (...)`,
then the 20 series by id and name. With a fresh checkpoint H is at most 20 and Q is 20.

**Where the owner's go-ahead number comes from:** the trial report's `summary.run`:

- `questions_asked`, `billed_model_calls`, `hardcover_requests`, `searches`, `scout_backend`;
- `usage_this_run`: per model, `calls`, `input_tokens`, `output_tokens` billed by this run;
- `usage_reused_paid_earlier`: the same for answers reused from the checkpoint, as recorded when
  they were asked (empty with a fresh checkpoint);
- `usage_pricing_these_answers`: the two together, what the report's answers cost.

The full run asks one question per series still to be asked. The trial report prints that
number itself: `Series still to ask after this report is applied: N` (in the dry run's summary,
and as `summary.measures.still_to_ask_after_apply`). It already leaves out the trial's own series
(answered, so decided or kept for the owner), the series with no work, the decided ones and the
ones ruled out; it counts series whose answer failed or was not valid, which the next run asks
again. The full run's cost is about `usage_pricing_these_answers` ÷ 20 × N, and at worst
2 × N billed calls. Convert tokens to money with the provider's current price
list, not a number from memory, and give the owner that figure with the worst case beside it.

Read the trial's lists too (section 4): a scout that is often `unsure`, or that disagrees with
the rule on series you know, is worth a look before paying for the rest.

A trial's report may be applied on its own: each series' decision depends only on its own
answers, so applying 20 first and the rest later ends where one run would (no cross-series
dependency, unlike the links backfill). After it is applied, `--settle-check --report <trial>`
must say 0.

## 3. Full dry run on prod (read-only; the paid run, on the owner's go-ahead)

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
$RUN python scripts/decide_series_order.py --report "$B/series-order/plans/plan-$STAMP.json" \
    --checkpoint "$CHECKPOINT"
```

If it stops (`the dry run stopped: ...`; the billed-call budget, three failures in a row of
either source, or a key that does not work), nothing is lost: every answer is in the
checkpoint, and the same command asks only what is missing. No report is written by a stopped
run. A Hardcover failure for some series refuses the report unless `--allow-failed N`; those
series are then listed under `hardcover_failed`, nothing is planned for them, and the next run
asks them again. To ask a few named series only: `--only <series id> ...` or `--only-file`.

## 4. Read the report (the owner)

`gcloud storage cat <uri> | jq .`, the lists in the order to read them:

- `for_owner_ruling`: **the owner's rulings.** Each series where the rule and the scout
  disagree, or the scout is unsure, with both answers and reasons and the line to rule with.
  "Order matters" is in force for each until he rules. `waiting_from_earlier_runs`: the same,
  from earlier applied reports.
- `order_does_not_matter`: **every series planned as "order does not matter"**, with who decided
  (`data` or `scout`) and the reason. The owner strikes the wrong ones with a ruling (`on`):
  set "off" wrongly, a later volume is offered to a reader. `already_does_not_matter`: rows
  already stored as off.
- `decided_by_new_series_tasks`: every series decided as it arrived (section 9), newest first,
  with the flag, who decided and why. **No report was reviewed before these**, so read the new
  ones here and strike a wrong one with a ruling. A series the owner rules on leaves the list.
- `sample_order_matters`: 20 of the series the scout marked "order matters" (the same 20 for
  the same answers), for the other direction: a universe list wrongly left on refuses good
  entry points.
- `shared_books`: pairs of series where more than half of EACH one's catalog works are in both
  (two numberings of one series, or a duplicate). Both refuse each other's first book while
  both are on: switch one off with a ruling if so. An umbrella and its arc are not listed.
- `no_valid_answer`, `hardcover_failed`, `stale` (the row's Hardcover id changed, or the owner
  cleared it, since it was asked), `not_planned_now` (decided or ruled out since), `gone`
  (deleted since), `no_works_not_asked`: nothing is planned for them.
- `summary.measures`: how many the scout marked each way, the rule's verdicts, how often they
  disagreed, how many wait for the owner, `owner_reversals_in_force` (the owner's rulings that
  reverse a definite scout answer), and `after_apply` (where every row ends).

The owner approves the report by its SHA-256. Do not edit the file.

## 5. Apply (the owner's go-ahead for this report)

```bash
$RUN python scripts/decide_series_order.py --apply \
    --report "$B/series-order/plans/plan-$STAMP.json" --expect-report-sha256 <the SHA-256>
$RUN python scripts/decide_series_order.py --settle-check --report "$B/series-order/plans/plan-$STAMP.json"
```

One transaction, its locks in this order (`etl/series_order.py`, `LOCK_SERIES`): the tool's
advisory lock (class 302), `series` in ROW EXCLUSIVE mode, then the rows the report names, in id
order, FOR NO KEY UPDATE; then a re-plan from the recorded answers, and the writes only if the
operations equal the reviewed ones in both directions. Each write must change exactly its row: a
model decision is written only to a row nobody decided and not ruled out, the owner's only over
the decision he replaced.

**What a book add sees meanwhile** (reasoned from the lock modes and settings, not measured):
the apply holds its locks for its re-plan and a few hundred single-row updates; how long that
takes has not been measured, and through the Cloud SQL proxy it can be seconds. Only a book add
that ADOPTS a named row waits, and at most 3 seconds. A book whose links go to a named series is stored with its links: the link insert's
foreign-key check (FOR KEY SHARE) does not wait for FOR NO KEY UPDATE. A book whose write would
ADOPT a named row (an id-less row taking a Hardcover id: an UPDATE of a unique column) waits for
the apply to commit, at most 3 seconds (`SERIES_LOCK_WAIT`); past that it is stored without its
series links, logs `series links not stored for work`, and the next links backfill links it. A
links or rulings apply (class 301, SHARE ROW EXCLUSIVE on `series`) and this apply wait for each
other, at most 10 seconds, and do not deadlock with each other: each takes its table lock before
any row lock. Do not run the two at once all the same. One case CAN deadlock: a single book add
that adopts two named id-less rows, the higher id first, while the apply locks them in id order.
Postgres then aborts one of the two after about a second: either that book is stored without its
links (and the next links backfill links it), or the apply refuses with nothing changed and is
run again.

It refuses (`REFUSED: the database has drifted from the report ...`, nothing changed) when a
named row was renamed, decided, cleared, ruled not a series, given other answers, or merged away
since the dry run. Then run section 3 again: with the same checkpoint it asks only the rows that
changed.

## 6. Verify (read-only)

```bash
$RUN python -c '
from sqlalchemy import create_engine, text
from agentic_librarian.db.session import resolve_database_url
c = create_engine(resolve_database_url()).connect()
q = lambda sql: c.execute(text(sql)).scalar()
print("series (not ruled out):", q("SELECT count(*) FROM series WHERE not_a_series_at IS NULL"))
print("order matters in force:", q("SELECT count(*) FROM series WHERE not_a_series_at IS NULL AND order_matters"))
print("order does not matter:", q("SELECT count(*) FROM series WHERE not_a_series_at IS NULL AND NOT order_matters"))
print("decided by:", c.execute(text("SELECT coalesce(order_decided_by, '"'"'nobody'"'"'), count(*) FROM series WHERE not_a_series_at IS NULL GROUP BY 1 ORDER BY 1")).all())
print("waiting for the owner:", q("SELECT count(*) FROM series WHERE not_a_series_at IS NULL AND order_decided_by IS NULL AND order_evidence ? '"'"'scout'"'"' AND order_evidence ? '"'"'data'"'"'"))
c.close()'
```

Pass: `--settle-check` says 0, and each number equals the report's `summary.measures.after_apply`
once the series added since are taken off. Those can add to any of the numbers: they are decided as
they arrive (section 9). Not run anywhere yet.

## 7. The owner's rulings

```bash
$RUN python scripts/decide_series_order.py --rulings-only --report "$B/series-order/plans/rulings-$STAMP.json" \
    --set-order <series_id | hardcover:ID> off "Each book stands alone." \
    --set-order <series_id | hardcover:ID> on "The trilogies are read in order."
# or many at once: --rulings <file> with lines '<series> on|off|clear <reason>' (# starts a comment)
$RUN python scripts/decide_series_order.py --apply \
    --report "$B/series-order/plans/rulings-$STAMP.json" --expect-report-sha256 <the SHA-256>
```

- `on` / `off`: the owner's decision. It overrides any earlier decision, and nothing but
  another ruling changes it (the deciders never plan a row the owner decided, and the writer
  refuses a model decision on it). What the deciders said stays in `order_evidence` beside the
  owner's word.
- `clear`: "undo this decision and decide it afresh". The row goes back as a new row starts
  (order matters, no decider), stamped with the time of the clear. The next dry run asks both
  deciders AGAIN, even with the same checkpoint: answers kept from before the clear are not
  reused, so it costs one Hardcover request and one question (up to two billed calls), and
  its "Before asking" line counts it. Nothing else asks: a new book of a cleared series does not
  (section 9), so you see the next decision in a report before it is written.
- A ruling already in force plans nothing; a series ruled twice in one run, a row that does
  not exist, or a row ruled not a series refuses before anything is asked (restore the row
  first, through the links backfill's rulings).
- `--rulings-only` asks nothing and takes seconds. Rulings can also ride along with a full
  dry run: the series ruled on is then not asked.

## 8. Later runs

Run section 3 again (same checkpoint) to ask the series nobody has answered yet: those whose own
task was lost (section 9), the ones whose answer was not valid, the ones whose request failed, and
the ones the owner cleared. A series is never
asked twice once both answers are stored, whatever they were, except after a `clear` or when it
was kept with no Hardcover id and has one now.

## 9. New series, decided as they arrive (ADR-119)

The pass that stores a new book queues a task for each of its series that has no answer
(`POST /internal/series-order/<series_id>`, on the `librarian-enrich` queue): one a series a day,
however many books arrive, due one to two hours later. The task asks the same two deciders the same
way as section 3 and writes the same columns. Nothing has to be started, and it needs no queue,
permission or variable of its own. A series you cleared (section 7) is left for section 3.

**What the owner does:** now and then, run section 3. With nothing lost it asks nothing and costs
nothing, and its report holds the two lists to read: `waiting_from_earlier_runs` (his to rule on,
section 7) and `decided_by_new_series_tasks`. In the full run 18 of 415 series needed a ruling, all of
them umbrellas made of smaller series.

**Without a run**, read-only and free (not run anywhere yet):

```bash
$RUN python -c '
from sqlalchemy import create_engine, text
from agentic_librarian.db.session import resolve_database_url
c = create_engine(resolve_database_url()).connect()
rows = c.execute(text("SELECT id, name, order_evidence FROM series WHERE order_decided_by IS NULL AND not_a_series_at IS NULL ORDER BY name"))
for r in rows:
    said = r.order_evidence or {}
    if "scout" in said and "data" in said:
        print("RULE ON", r.id, r.name, "| rule:", said["data"]["reason"], "| scout:", said["scout"]["answer"], "-", said["scout"]["reason"])
    else:
        print("no answer yet", r.id, r.name)
c.close()'
```

A series with "no answer yet" that is more than two hours old, and that holds a book, lost its task, was
put off to the next day (over budget), or was cleared: section 3 asks it. A new book of that series on a
later day does too, unless it was cleared.

**What one run did** is one log line (the series id and the result, no reader):
`gcloud logging read 'jsonPayload.message="series_order"' --freshness=7d --limit=50 --format='value(timestamp,jsonPayload.series_id,jsonPayload.status,jsonPayload.reason)'`

| `status` | The series | The task |
| --- | --- | --- |
| `decided` | decided by the rule or the scout | done |
| `for_owner` | both answers kept, order matters, listed for the owner (`reason` says why) | done |
| `hardcover_unavailable`, `series_locked` | as it was; the scout was not asked | comes back, at most five times |
| `gave_up` | as it was; `reason` is what the last run met (none: the runs before it crashed) | done |
| `no_valid_answer`, `scout_failed` | as it was | done: a task asks once |
| `not_stored` | as it was: the answer could not be written (`reason`: the kind of error) | done |
| `changed_meanwhile` | as someone else left it (a ruling, a clear, a Hardcover id) | done |
| `being_asked` | another task is asking, or this one's request was cut off while it asked | done |
| `not_configured` | as it was: a key is missing, or the backend does not enforce the answer shape | done |
| `gone` | merged away while it was asked about | done |

Whatever is done and left the series as it was is found again as above.

**With an operator's run at the same time:** a series both ask about is paid for twice (0.02 cents) and
written once. If the task writes first, the apply of a report that names the series refuses; section 3
plans it again from the checkpoint, free. A task that is only asking does not make an apply refuse.

## Undo

The report names every row an apply changed, with the row as it was (`row_state` in each token:
the decider, the flag, the reason, a hash of the evidence) and what it became. Undo is the
owner's ruling, through the same gate: `on`/`off` sets a row, free; `clear` sends it back to be
decided afresh, and the next run pays for the question again. No hand-written statement is
needed, and none touches anything but the five order columns. Restoring the backup from section
0 undoes everything since, readers' changes included.

## Not in this tool

- Using the flag: the Librarian's tools (slice (b)) read it later, behind their own switch.
