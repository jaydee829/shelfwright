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

> **NOT EXECUTED against any database but CI's test database.** What has run:
> - the unit tests (`test_series_order.py`, `test_series_order_scout.py`,
>   `test_series_order_tool.py`, `test_scout_prompt_files.py`) on the developer's host, with a
>   fake model; no model was called;
> - `test_series_order_db.py` (the dry run then apply round trip through the command line;
>   refusals on a flag decided in between, on an owner's ruling in between, on a report name
>   already used; the apply with every outside source patched to raise; the owner's `clear`;
>   the writer's statements): in CI only, on an empty test database;
> - 13 read-only Hardcover requests on 2026-12-26 from the developer's host, with the app's
>   key, to check the series-side request (ADR-111 lists them).
>
> NOT executed by anyone: every command below against prod or a copy of it, any call to the
> real grounded model for this question, a stopped run continued from its checkpoint outside
> the unit tests, `--allow-failed` on real data, and the undo. Read each command before running
> it and stop at the first output that is not what the step expects.

## What it decides, and what it only lists

Every series row nobody has decided, that is not ruled not a series and whose answers are not
kept yet, is put to two deciders, once:

1. **The data rule** (Hardcover's series-side request, one request a series with a Hardcover
   id): a **universe list** has at least 4 main volumes and more than half of them are also
   main volumes of a smaller series. Otherwise it says nothing. A series with no Hardcover
   id, one Hardcover marks as a duplicate, or one without a main-book count gets no verdict.
2. **The scout** (one model call a series): shown the series' name, its Author credits and the
   titles and positions known; never the rule's verdict. It answers `matters`,
   `does_not_matter` or `unsure`, with one line of reason.

| Data rule | Scout | Operation | Flag in force | Decided by | Listed for the owner |
| --- | --- | --- | --- | --- | --- |
| universe list | does not matter | `set_order` off | order does not matter | `data` | no |
| universe list | matters | `keep_answers` | order matters | nobody | **yes** (`data_and_scout_disagree`) |
| nothing | does not matter | `set_order` off | order does not matter | `scout` | no |
| nothing | matters | `set_order` on | order matters | `scout` | no |
| either | unsure | `keep_answers` | order matters | nobody | **yes** (`scout_unsure`) |
| either | no valid answer, or a failed request | nothing | order matters | nobody | no; asked again next run |

A `keep_answers` row is not asked again: both answers stay in `order_evidence` until the owner
rules. A row decided by anyone, or ruled not a series, is never planned.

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
  every answer); it holds catalog data and the model's one-line answers only.
- **Hardcover:** one request a series that has a Hardcover id, at one every 1.2 seconds by
  default, on the app's own key (60 a minute and 5,000 a day, shared with production). Prod had
  441 series rows after the links backfill (ADR-110): at most about 441 requests, under ten
  minutes.
- **The model:** one call a series asked, at most `--max-model-calls` (default 600) in one
  run. Searches are offered, not required; the report counts the ones the model ran
  (`summary.run.searches`), and Gemini 3+ grounded searches past the free monthly allowance
  are charged (`key_facts.md`). The price per call is not assumed anywhere: section 2 measures
  it.
- Take an on-demand backup before the APPLY:
  `gcloud sql backups create --instance=librarian-sql --description="pre series order (#300)"`.

## 1. Rehearsal on a local copy (first; no prod write)

As the links backfill's section 1: a throwaway database made from a catalog snapshot taken
AFTER the links backfill was applied on prod (so the series rows are there), never a database
a reader's data is used from. The rehearsal asks the real sources, so it costs: run it with
`--limit 20`, which is section 2's trial on the copy.

```bash
createdb -T eval_base_<date> series_order_rehearsal
export DATABASE_URL=postgresql://<local user>@localhost:5432/series_order_rehearsal
uv run python scripts/decide_series_order.py --report data/reports/order-rehearsal-$STAMP.json \
    --checkpoint "$CHECKPOINT" --limit 20
uv run python scripts/decide_series_order.py --apply --report data/reports/order-rehearsal-$STAMP.json \
    --expect-report-sha256 <the SHA-256 it printed>
uv run python scripts/decide_series_order.py --report data/reports/order-rehearsal-again-$STAMP.json \
    --checkpoint "$CHECKPOINT" --limit 20      # expect: 0 requests, 0 model calls, operations []
dropdb series_order_rehearsal
REHEARSAL_DB="$(head -1 "$CHECKPOINT" | python -c 'import json,sys; print(json.load(sys.stdin)["database"])')"
```

Drop the new `eval_base_<date>` template afterwards too, as the links runbook says (the eval
suite would otherwise use it). The copy holds the same series under the same ids, so the
prod runs reuse these answers with `--accept-checkpoint-database "$REHEARSAL_DB"`: a kept
answer is used only for the same series id, the same Hardcover id and the same question text.

## 2. Trial on prod: the first 20 series (read-only; the price of the full run)

```bash
$RUN python scripts/decide_series_order.py --report "$B/series-order/plans/trial-$STAMP.json" \
    --checkpoint "$CHECKPOINT" --limit 20 ${REHEARSAL_DB:+--accept-checkpoint-database "$REHEARSAL_DB"}
```

Before its first request it prints:
`Before asking: 20 series in scope. Hardcover requests: H (...); model calls: M (...)`.
At most 20 and 20 (fewer when the rehearsal's answers are reused). Then the report's
`summary.run`:

- `model_calls`, `hardcover_requests`, `searches`;
- `usage`: per model, `calls`, `input_tokens`, `output_tokens`, as the usage rows would have
  counted them (an operator run has no signed-in user, so the run tallies them instead of
  writing rows);
- `answers_reused`.

**The owner's go-ahead for the full run** is given on these numbers: the full run makes at most
one model call per series still undecided (the trial's answers are kept and not paid for
again), so its tokens are about `usage` × (series in scope ÷ 20). The series in scope is
`summary.measures.after_apply.decided_by.nobody` minus `waiting_for_owner` in the trial's
report. Convert to money with the provider's current price list, not a number from memory.

Read the trial's lists too (section 4): a scout that is often `unsure`, or that disagrees with
the rule on series you know, is worth a look before paying for the rest.

A trial's report may be applied on its own: each series' decision depends only on its own
answers, so applying 20 first and the rest later ends where one run would. (There is no
cross-series dependency here, unlike the links backfill.)

## 3. Full dry run on prod (read-only; the paid run, on the owner's go-ahead)

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
$RUN python scripts/decide_series_order.py --report "$B/series-order/plans/plan-$STAMP.json" \
    --checkpoint "$CHECKPOINT" ${REHEARSAL_DB:+--accept-checkpoint-database "$REHEARSAL_DB"}
```

If it stops (`the dry run stopped: ...`; the budget, three failures in a row of either source,
or a key that does not work), nothing is lost: every answer is in the checkpoint, and the same
command asks only what is missing. No report is written by a stopped run. A Hardcover failure
for some series refuses the report unless `--allow-failed N`; those series are then listed
under `hardcover_failed`, nothing is planned for them, and the next run asks them again.

## 4. Read the report (the owner)

`gcloud storage cat <uri> | jq .` — the lists, in the order to read them:

- `for_owner_ruling`: **the owner's rulings.** Each series where the rule and the scout
  disagree, or the scout is unsure, with both answers and reasons and the line to rule with.
  "Order matters" is in force for each until he rules. `waiting_from_earlier_runs`: the same,
  from earlier applied reports.
- `order_does_not_matter`: **every series planned as "order does not matter"**, with who decided
  (`data` or `scout`) and the reason. The owner strikes the wrong ones with a ruling (`on`):
  set "off" wrongly, a later volume is offered to a reader. `already_does_not_matter`: rows
  already stored as off.
- `sample_order_matters`: 20 of the series the scout marked "order matters" (the same 20 for
  the same answers), for the other direction: a universe list wrongly left on refuses good
  entry points.
- `shared_books`: pairs of series where more than half of EACH one's catalog works are in both
  (two numberings of one series, or a duplicate). Both refuse each other's first book while
  both are on: switch one off with a ruling if so. An umbrella and its arc are not listed.
- `no_valid_answer`, `hardcover_failed`, `stale` (the row's Hardcover id changed since it was
  asked), `not_planned_now` (decided or ruled out since), `gone` (deleted since): nothing is
  planned for them.
- `summary.measures`: how many the scout marked each way, the rule's verdicts, how often they
  disagreed, how many wait for the owner, `owner_reversals_in_force` (the owner's rulings that
  contradict a model's answer), and `after_apply` (where every row ends).

The owner approves the report by its SHA-256. Do not edit the file.

## 5. Apply (the owner's go-ahead for this report)

```bash
$RUN python scripts/decide_series_order.py --apply \
    --report "$B/series-order/plans/plan-$STAMP.json" --expect-report-sha256 <the SHA-256>
```

One transaction: the tool's advisory lock (class 302), the rows the report names locked
`FOR UPDATE` (a live write waiting on one of them waits for the apply; at prod's size, a few
hundred single-row updates, arithmetic not measured), a re-plan from the recorded answers, and
the writes only if the operations equal the reviewed ones in both directions. Each write must
change exactly its row: a model decision is written only to a row nobody decided and not ruled
out, the owner's only over the decision he replaced.

It refuses (`REFUSED: the database has drifted from the report ...`, nothing changed) when a
named row was renamed, decided, ruled not a series, given other answers, or deleted since the
dry run. Then run section 3 again: with the same checkpoint it asks only the rows that changed.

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

Pass: each number equals the report's `summary.measures.after_apply` (series added since can
only add to `nobody` and `order matters in force`). Not run anywhere yet.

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
- `clear`: the row as a new row starts (order matters, no decider, no evidence); the next full
  dry run asks both deciders again (one Hardcover request and one model call).
- A ruling already in force plans nothing; a series ruled twice in one run, a row that does
  not exist, or a row ruled not a series refuses before anything is asked.
- `--rulings-only` asks nothing and takes seconds. Rulings can also ride along with a full
  dry run: the series ruled on is then not asked.

## 8. Later runs

Run section 3 again (same checkpoint) to ask the series added since, the ones whose answer was
not valid, and the ones whose request failed. A series is never asked twice once both answers
are stored, whatever they were; `clear` is how to ask again.

## Undo

The report names every row an apply changed, with the row as it was (`row_state` in each
token: the decider, the flag, the reason, a hash of the evidence) and what it became. Undo is
the owner's ruling, through the same gate: `clear` puts a row back as new (the next run asks
again), `on`/`off` sets it. No hand-written statement is needed, and none touches anything but
the five order columns. Restoring the backup from section 0 undoes everything since, readers'
changes included.

## Not in this tool

- Deciding the order of a series first stored by a lookup, in a task of its own after the pass
  that created it (#300's live path, the next PR). Until then such a series has no decision,
  which counts as "order matters", until the next run of this tool.
- Using the flag: the Librarian's tools (slice (b)) read it later, behind their own switch.
