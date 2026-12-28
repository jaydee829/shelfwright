# Runbook: style tags for new books, and the catalog re-scout (GH #72, #82, #178; ADR-078)

Operator-run. PR C of the style vocabulary (`docs/superpowers/plans/2026-12-12-style-vocabulary-build.md`).
After it merges nothing changes in production: `STYLE_SCOUT_MODE` is `legacy` until the
owner sets the repo Variable. **Since ADR-087 the only modes are `tags` (default) and `off`;
`legacy` and `both` are refused at startup.** §4 below is history. Every step below that makes a paid model call or writes to
prod needs the owner's approval of that step.

**Where each step runs:** as in `style-tags-rollout.md`: gcloud and the Cloud SQL proxy in
a plain WSL shell at `~/agentic_librarian`, the tools docker-wrapped. With the proxy up and
`PROD_DB_URL` exported (`lift1-multi-user-rollout.md` §3 steps 1 and 2), every command here
has this prefix, written `$RUN` below:

```bash
RUN='docker run --rm -v '"$PWD"':/app -w /app --add-host=host.docker.internal:host-gateway -e DATABASE_URL='"$PROD_DB_URL"' -e GEMINI_API_KEY -e STYLE_RESEARCH_MODEL -e STYLE_CLASSIFY_MODEL agentic_librarian-app:latest'
```

`GEMINI_API_KEY` must be the production Gemini key (Secret Manager `librarian-gemini-key`,
ADR-089). The old `GOOGLE_SEARCH_API_KEY` fallback is deprecated and its secret is being
retired with Custom Search (ADR-090): do not pass it. The estimates below assume
the re-scout shares the grounding allowance with production. A dry run needs no key.
Reports go under `data/reports/` (git-ignored), or in Cloud Storage: every `--report` and
`--ids` also takes `gs://bucket/object` (§8), with the same never-overwrite rule.

## §0 Order of operations

1. §1 Prerequisites (PR merged and deployed; tag embeddings stored).
2. §2 Back up.
3. §3 Choose the models (cost findings below).
4. §4 Switch new books to `both`.
5. §5 Pilot: about 50 entities, report reviewed, stored tags read by a person.
6. §6 Batches under a grounded-call budget until the catalog is covered.
7. §7 The thin-book sweep (manual; a schedule only with approval).
   §6 and §7 can run as Cloud Run jobs instead of from this shell: §8 (ADR-081).
8. Later, separate approvals: `tags` mode, the fallback removal, the legacy retirement
   (build plan, PR C cut-over steps 5 and 6). All three are one procedure since ADR-087:
   "Retiring the legacy style tables" at the end of this runbook.
9. PR D (ADR-085): proposed tags decided by the discriminator, a weekly digest, removal by the
   owner: §9. Its two migrations go in before its merge.

## §1 Prerequisites

- This PR merged and deployed (no migration; prod stays at `a7b8c9d0e1f2`).
- **The prompt-versions PR (ADR-079) migrated and merged**, so every record the catalog run
  writes names its prompt versions: prod at `b8c9d0e1f2a3` ("Prompt files and versions"
  below). The re-scout tool needs that revision.
- **Tag embeddings stored** (PR B's step, `style-tags-rollout.md` "PR B"): run
  `scripts/embed_style_vocabulary.py` dry run, then `--apply`, BEFORE the first tag is
  written. Free-text style requests map onto tags through these embeddings; without them
  the search tools try to embed on the first request after a work is tagged.
  Check: the dry run prints `approved tags without an embedding: 0`.

## §2 Back up

```bash
gcloud sql backups create --instance=librarian-sql --description="pre style re-scout (#72)"
gcloud sql backups list --instance=librarian-sql --limit=3   # the new one is SUCCESSFUL
```

## §3 Models and cost

Two settings, both optional: `STYLE_RESEARCH_MODEL` (the one grounded call per entity)
and `STYLE_CLASSIFY_MODEL` (three classify calls, the memory probe and the memory classify,
all ungrounded). Unset, both are the grounding model (`GROUNDING_MODEL`, default
`gemini-3.5-flash-lite` since ADR-089). The 2026-12 trials asked for `gemini-2.5-flash`, but
Google had retired it on 2026-12-01 and was answering with `gemini-3.5-flash-lite`, so that
is what they really ran on. The 2.5 columns below are kept as the record of that analysis.

**Pricing, checked 2026-12-12** on the Gemini API pricing page
(https://aistudio.google.com/docs/pricing, which `ai.google.dev/gemini-api/docs/pricing`
now redirects to) and the grounding page (https://aistudio.google.com/docs/google-search):

| | Gemini 2.5 Flash / Flash-Lite | Gemini 3 and newer |
|---|---|---|
| Billed unit | per grounded **prompt** (a request whose answer cites at least one web source) | per search **query** the model runs; one request can run several, including uncited ones |
| Free allowance | 1,500 prompts **per day**, shared by 2.5 Flash and Flash-Lite | 5,000 queries **per month**, shared by every Gemini 3+ model |
| Then | $35 per 1,000 prompts | $14 per 1,000 queries; 1,500 requests per day per project rate limit |

Token prices per 1M tokens (input / output): 2.5 Flash-Lite $0.10 / $0.40; 3 Flash
Preview $0.50 / $3.00; 3.1 Flash-Lite $0.25 / $1.50; 3.6 and 3.8 Flash $0.75 / $3.75
through 2026-12-31, then $1.50 / $7.50. These are in `style_vocab/settings.py`
(`TOKEN_PRICES`, `grounding_billing`), which the dry run's estimate uses.

**Not verified:**
- 2.5 Flash's own token price ($0.30 / $2.50): its row was not readable on the
  first-party page; the figure is from a secondary listing of that page.
- Whether the free allowances are per project or per billing account. The pages say
  "shared across models"; only the 3+ rate limit is stated per project.
- How many search queries a 3+ research call runs. The provider's
  `webSearchQueries` leaves out uncited queries, so the count the tool prints is a lower
  bound; the estimate assumes 3. The 50-entity pilot (pre-#209 prompt, 2.5 Flash) recorded
  about 1.9 queries per entity (author 2.2, narrator 2.1, work 1.8, edition 1.6); those are
  `webSearchQueries` counts, so also a lower bound. #209's prompt asks for at least two per
  call.
- Token sizes: the estimate assumes 1,500 in / 1,500 out per research call (output
  includes thinking) and 4,500 / 400 per ungrounded call. No trial measured them. The
  pilot prints the real totals ("Tokens <model>: ...") and replaces them.
- The owner's figure of "$14 per 1,000 on Gemini 3 and 4" matches the page; the 5,000
  free are per month. On 2.5 the unit and the allowance are different (above).

**Estimate for the whole catalog** (1,184 works, 790 authors, 130 audiobook editions,
80 narrators = 2,184 entities; typical = one research call per entity):

| Research / classify model | Tokens | Grounding, no allowance | Grounding inside the free allowance | Typical total |
|---|---|---|---|---|
| 2.5 Flash / 2.5 Flash | $35 | $76 | $0 if paced under the daily allowance (2 days of 1,500; 3 days at 1,000) | **$35 to $111** |
| 2.5 Flash / 2.5 Flash-Lite | $16 | $76 | $0 (same pacing) | $16 to $92 |
| 3 Flash Preview / same | $49 | $92 (6,552 queries) | $22 with one month's 5,000 unused | $71 to $141 |
| 3.8 Flash / 3.1 Flash-Lite | $34 | $92 | $22 | $55 to $125 |

Worst case (every research call retried twice because the search did not fire) is about
3 times the grounding figure, but a call whose search did not fire cites no source and on
2.5 is not billed as a grounded prompt. A 50-entity pilot is about $1 to $3.

> **Superseded 2026-12-14 (ADR-089):** both models are pinned to `gemini-3.5-flash-lite`
> (the model that was answering anyway). Grounding is billed per search query: 5,000 a month
> free across the account, then $14 per 1,000. Count queries with the `grounded_search` log
> metric (`docs/project_notes/key_facts.md`). The recommendation below is the 2026-12-12 one.

**Recommendation.**
- Research: keep **`gemini-2.5-flash`** (leave `STYLE_RESEARCH_MODEL` unset). Its per-prompt
  billing and 1,500 free a day make the grounded half of the re-scout close to free when
  paced at about 1,000 grounded calls a day, and it is what the trials validated.
- Classify: stays on `gemini-2.5-flash`. The Flash vs Flash-Lite comparison once planned
  here is dropped (owner, 2026-12-12): the direction is an upgrade, not a downgrade.
- Budgets: the per-user and global daily grounded budgets (`core/budgets.py`) count usage
  rows by MODEL NAME. With the defaults every style-scout call of a new book (up to eight
  per entity, four or more entities for an audiobook) counts as a grounded call against
  the reader who added it (free tier: 300 a day) and the global governor (1,400). The
  re-scout tool writes no usage rows (it has no user) and is bounded by its own flags.
- The $25 monthly cost budget will be exceeded by a full re-scout (about $35 of tokens).

**After the re-scout (owner, 2026-12-12).** The catalog re-scout runs on 2.5 Flash and
becomes the baseline. Moving the scouts to Gemini 3/4 is evaluated afterwards under GH #193,
with a split pilot of about 30 items: research model × classification model, 2.5 Flash vs
the candidate. Re-classifying stored notes tests only the classification step, because the
grounded model writes the note. The candidate-research runs cost about 75–90 queries,
inside the free allowance. Full design:
https://github.com/jaydee829/shelfwright/issues/193#issuecomment-7664828970

## §4 Switch new books to `both`

`both` keeps the legacy style scout exactly as before and also runs the evidence scout,
as its own Cloud Tasks request (`POST /internal/style-scout/{work_id}`) after a deep pass
that returns `done` or `redirected`, and after an audiobook edition completion. It scouts
only the work's subjects with no scout record (an author once, not per book).

1. GitHub repo Settings → Variables → `STYLE_SCOUT_MODE = both`. A `gcloud run services
   update` would be undone by the next deploy, which sets every env var. To run enrichment
   on other style models, add `STYLE_RESEARCH_MODEL=...` / `STYLE_CLASSIFY_MODEL=...` to
   deploy.yml's `--set-env-vars` in a PR (they are left out so that nothing renders an
   empty value); the re-scout tool takes them from the operator's shell instead.
2. Actions → "Deploy to Cloud Run" → Run workflow (`workflow_dispatch`).
3. Check: `gcloud run services describe librarian-api --region=us-central1 --format=yaml | grep -A1 STYLE_SCOUT_MODE`
   shows `both`. Add one book; within minutes it has a scout record (§5 query 1).

`tags` (no legacy style rows for new books) is a later decision: once a book with no
evidence has no legacy rows, readers show it no style at all (build plan, open question 8).
Taken with the legacy retirement: "Retiring the legacy style tables" below.

## §5 Pilot (about 50 entities)

```bash
$RUN python scripts/rescout_styles.py --dry-run --limit 50 \
  --report data/reports/style-rescout/pilot-$(date -u +%Y%m%dT%H%M%SZ).json
```

`--limit` takes entities round-robin across works, authors, editions and narrators. Read
the printed summary and the report: every entity by kind, id, reason and label, the
worst-case and typical calls by phase, and the estimate with its assumptions. The owner
approves this file. Then, with the real key in the environment:

```bash
$RUN python scripts/rescout_styles.py --apply --report data/reports/style-rescout/pilot-<stamp>.json \
  --max-calls 400 --max-grounded-calls 150 --concurrency 2
```

(50 × 8 worst-case calls and 50 × 3 grounded.) The run prints each entity as it lands,
then counts, calls by phase, the search queries the provider reported, the tokens per
model, recomputed author profiles and catalog coverage. Exit 0 = done or stopped at the
budget; 2 = stopped by a provider outage; 1 = refused (nothing scouted).

Read the result (queries below), and replace the estimate's token assumptions with the
printed token totals before approving §6.

**Verification queries** (`$RUN python -c '...'` as in `style-tags-rollout.md` §3, or psql):

```sql
-- 1. Scout records by kind and outcome
SELECT CASE WHEN work_id IS NOT NULL THEN 'work' WHEN author_id IS NOT NULL THEN 'author'
            WHEN edition_id IS NOT NULL THEN 'edition' ELSE 'narrator' END AS kind,
       outcome, count(*), sum(CASE WHEN thin THEN 1 ELSE 0 END) AS thin,
       sum(evidence_fields) AS evidence, sum(memory_fields) AS memory
FROM style_scout_records GROUP BY 1, 2 ORDER BY 1, 2;
-- 2. The tags of the pilot's works, with provenance (read these against the books)
SELECT w.title, v.field, v.name, v.status, t.provenance
FROM work_style_tags t JOIN style_vocabulary v ON v.id = t.vocabulary_id JOIN works w ON w.id = t.work_id
ORDER BY w.title, v.field, v.name;
-- 3. Why entities had no evidence
SELECT outcome_reason, count(*) FROM style_scout_records WHERE outcome <> 'tagged' GROUP BY 1;
-- 4. Proposed tags (invisible until PR D's discriminator or a person accepts them)
SELECT field, name, created_at FROM style_vocabulary WHERE status = 'proposed' ORDER BY created_at;
```

Open three or four tagged books in the app (detail view, Analysis): tagged works now read
from their tags (ADR-077).

### Pilot findings (2026-12-12, report `pilot-20261212T194645Z`)

50 entities: 42 tagged, 8 not enough evidence, 0 failed; 258 calls (55 grounded). What it
found, fixed in the follow-up PR before the catalog run:

- Four of 13 works ran ONE search (`<title> <author> publication date series`), verified the
  book and answered every style point "not found". Every work whose searches also asked for
  reviews got evidence. The research prompts now ask for a separate review search, and a
  verified note with no style findings is researched once more, asking for reviews (inside
  the same three-call budget). Live on the four: each ran the review search on the first
  call; findings 0 -> 11, 5, 11, 3.
- The memory gate failed Death on the Nile on series position (memory 17, research 18):
  positions now pass within one.
- Memory added Third-Person Omniscient beside the evidence's Third-Person Limited (Origin):
  memory now adds only a grammatical person the evidence lacks.
- Output tokens left out thinking, which is billed as output (the pilot printed 32k out).
  Gemini usage now counts `thoughts_token_count` as output and
  `tool_use_prompt_token_count` as input, in the re-scout tally and in the app's `usage` rows.

Thin counts: works 8 of 13 thin or empty, authors 3 of 13, audiobook editions 10 of 12
(reviews rarely discuss production; most get only a casting tag), narrators 9 of 12.

## §6 Batches until the catalog is covered

One report for the rest of the catalog, applied in daily runs; a run stops cleanly at its
budget and the next run of the same report continues where it stopped (entities scouted
since the report, by this tool or by enrichment, are skipped).

```bash
$RUN python scripts/rescout_styles.py --dry-run \
  --report data/reports/style-rescout/catalog-$(date -u +%Y%m%dT%H%M%SZ).json
# owner approves the report; then once a day:
$RUN python scripts/rescout_styles.py --apply --report data/reports/style-rescout/catalog-<stamp>.json \
  --max-calls 8000 --max-grounded-calls 1000 --concurrency 2
```

`--max-grounded-calls 1000` a day was sized to leave about 500 of 2.5 Flash's 1,500 free
grounded prompts for production enrichment. The research model is Gemini 3+ now (ADR-089),
so set it from the monthly budget instead (5,000 queries free a month at about 3 queries a call: about 1,600 calls a
month before paid queries). `--only works authors` etc. narrows a plan.

Each run ends with coverage per kind. The catalog is covered when the plan's
`never_scouted` count is 0; what remains is entities with no evidence (thin), which §7
retries on its intervals.

## §7 The thin-book sweep

```bash
$RUN python scripts/rescout_styles.py --sweep --limit 200 \
  --report data/reports/style-rescout/sweep-$(date -u +%Y%m%dT%H%M%SZ).json \
  --max-calls 1600 --max-grounded-calls 300
```

It plans only `failed_due` and `thin_due` (never `never_scouted`) and applies at once:
the one mode with no review between plan and apply, so its budgets are its bound.
Intervals (settings, days): `STYLE_RESCOUT_THIN_RECENT_DAYS` 30 for a thin work first
published within `STYLE_RESCOUT_RECENT_WORK_YEARS` (1); `STYLE_RESCOUT_THIN_OLDER_DAYS` 180
otherwise; `STYLE_RESCOUT_SEARCH_FAILED_DAYS` 7 after a search that did not fire or a scout
that raised. A re-scout that again finds too little evidence waits the thin interval, and a
tagged, not-thin entity is never due.

The scheduled form is the `style-thin-sweep` Cloud Run job and its weekly trigger, created
paused by `infra/11-style-rescout-jobs.sh` (§8). Its report goes to the reports bucket
(`.../style-rescout/sweep/sweep-<stamp>.json`) and its summary to the job's logs.

## §8 Running in Google Cloud: the Cloud Run jobs (ADR-081)

The tool runs as two Cloud Run jobs on the app's image, so no run depends on this machine's
memory or shell, and reports live in `gs://agentic-librarian-prod-style-reports` (its own
bucket; the backups bucket holds database dumps). Each step below needs the owner's approval.

| | `style-rescout-apply` | `style-thin-sweep` |
|---|---|---|
| Runs | `--apply` of `gs://.../style-rescout/approved/catalog.json`, `--require-report-sha256` | §7's `--sweep`, report `gs://.../style-rescout/sweep/sweep-{stamp}.json` |
| Budget per run | 1,200 grounded, 9,600 calls, concurrency 2 | 300 grounded, 1,600 calls, 200 entities |
| Task timeout | 20 h (see ADR-081) | 4 h |
| Trigger (created PAUSED) | `style-rescout-apply-daily`, 00:30 America/Los_Angeles | `style-thin-sweep-weekly`, Mondays 01:30 |

Both: one task, no retries (a retry would spend a second budget), 1 vCPU, 1 GiB, unbuffered
output. Shell variables below: `B=gs://agentic-librarian-prod-style-reports`,
`M=agentic_librarian.etl.style_rescout`.

**Setup (once):** `bash infra/11-style-rescout-jobs.sh` from the WSL shell (it enables Cloud
Scheduler, creates the bucket, the two service accounts, the jobs and the paused triggers,
and prints the commands below). Run it when no deploy is in flight. After it, each deploy
moves both jobs to the deployed image (deploy.yml's last step).

**Approving a report** means pinning its exact bytes. The apply job refuses until its pin
(`STYLE_RESCOUT_EXPECT_REPORT_SHA256`, created as `unapproved`) is a SHA-256 and matches the
object at the fixed path, so a different file copied there later is refused before any call.

```bash
# 1. Plan. Either in Google Cloud (free, no model call; the address matches the job's):
gcloud run jobs execute style-rescout-apply --region=us-central1 --wait \
  --args=-u,-m,$M,--dry-run,--report,$B/style-rescout/plans/catalog-{stamp}.json
#    ...the log prints "Report written to: <uri>" and "Report SHA-256: <sha>". Or upload a
#    report planned here (§6): gcloud storage cp data/reports/style-rescout/<file>.json $B/style-rescout/plans/
# 2. Review it: gcloud storage cat <uri> | less ; its SHA-256: gcloud storage cat <uri> | sha256sum
# 3. Approve: copy it to the fixed path and pin it (--update-env-vars merges; never use
#    --set-env-vars here, it would wipe the pin and the job would refuse)
gcloud storage cp <uri> $B/style-rescout/approved/catalog.json
gcloud run jobs update style-rescout-apply --region=us-central1 \
  --update-env-vars=STYLE_RESCOUT_EXPECT_REPORT_SHA256=<sha>
#    A report planned through the proxy records the proxy's address (its "database" field,
#    e.g. localhost:5433/agentic_librarian); the job reaches the same database through
#    /cloudsql/..., so name that address too:
#    --update-env-vars=STYLE_RESCOUT_EXPECT_REPORT_SHA256=<sha>,STYLE_RESCOUT_ACCEPT_REPORT_DATABASE=<database>
```

**The gate pilot** (`gate-pilot-20261213T050437Z.json`, 21 of 50 stored before the PC run was
killed): upload it and run it once with its own arguments; the 21 already stored are skipped.

```bash
gcloud storage cp data/reports/style-rescout/gate-pilot-20261213T050437Z.json $B/style-rescout/plans/
sha256sum data/reports/style-rescout/gate-pilot-20261213T050437Z.json
jq -r .database data/reports/style-rescout/gate-pilot-20261213T050437Z.json
gcloud run jobs execute style-rescout-apply --region=us-central1 --wait \
  --args=-u,-m,$M,--apply,--report,$B/style-rescout/plans/gate-pilot-20261213T050437Z.json,--require-report-sha256,--expect-report-sha256,<sha>,--accept-report-database,<database>,--max-calls,400,--max-grounded-calls,150,--concurrency,2
```

(An `--args` override replaces the job's arguments for that execution only; overrides need
`run.jobs.runWithOverrides`, which the owner has and the scheduler's account does not.)

**Catalog batches:** approve the catalog report as above, then run once by hand to watch the
first batch, and resume the daily trigger once it looks right:

```bash
gcloud run jobs execute style-rescout-apply --region=us-central1
gcloud scheduler jobs resume style-rescout-apply-daily --location=us-central1
```

Each run takes up to 1,200 grounded calls and stops cleanly at the budget; the next day's run
of the same report continues (entities with a scout attempt since the report's
`generated_at` are skipped; progress lives in the scout records, not the report). When a
run's summary says "Nothing remains in this report", pause the daily trigger. Resume the
weekly sweep only after that: with both enabled the Monday runs would contend for the apply
lock (the later one refuses, spending nothing) and could use much of the free grounding allowance.

**Stop, pause, logs:**

```bash
gcloud scheduler jobs pause style-rescout-apply-daily --location=us-central1    # stop the schedule
gcloud run jobs executions list --job=style-rescout-apply --region=us-central1   # what ran
gcloud run jobs executions cancel <execution> --region=us-central1               # stop a run now
gcloud logging read 'resource.type="cloud_run_job" AND resource.labels.job_name="style-rescout-apply"' \
  --freshness=2d --order=asc --format='value(textPayload)'                       # progress and summary
```

A cancelled or timed-out run loses only the entities in flight (each entity is stored in one
transaction); the next run continues. Exit code 1 = refused (nothing scouted: no pin, a
changed file, another apply running, budgets too small); 2 = stopped by a provider outage.
In the console: Cloud Run → Jobs → the job → Executions → Logs.

## Prompt files and versions (GH #14, ADR-079)

The style scout's thirteen prompts, and the discriminator's three (§9), are files in `src/agentic_librarian/style_vocab/prompt_files/`,
each with `version: N` in its front matter. Four more, `research_*_json`, are kept there but
not sent (see "Active and preserved research prompts" below). Every scout record stores the
versions its scout sent, in `style_scout_records.prompt_versions` (for example
`{"research_work": 1, "classify": 1, "probe_work": 1, "memory_classify": 1}`). NULL means the
record was written before versioning, or by a scout that raised before producing a result.
Superseded versions are kept in `prompt_files/history/<name>.v<N>.md`: today
`discriminator_decide` v1, `discriminator_research` v1 (ADR-085), and `research_narrator` v1,
`research_edition` v1 and `research_edition_json` v1 (GH #214, ADR-086).

### Migrate before merging the prompt-versions PR (ADR-058)

Migration `b8c9d0e1f2a3` adds that one nullable column; no row is changed and no backfill
runs. The startup guard refuses a revision whose head is ahead of the database, so the
order is: back up (§2's command, description "pre prompt versions (#14)"), migrate, check,
merge.

```bash
# 1. Where prod is (expect a7b8c9d0e1f2)
$RUN python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); print(c.execute(text("SELECT version_num FROM alembic_version")).scalar()); c.close()'
# 2. Migrate, from a checkout of the PR branch ($RUN mounts the checkout over /app)
$RUN alembic upgrade head
# 3. Check: b8c9d0e1f2a3, and the column exists with every existing row NULL
$RUN python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); print(c.execute(text("SELECT version_num FROM alembic_version")).scalar()); print(c.execute(text("SELECT count(*), count(prompt_versions) FROM style_scout_records")).one()); c.close()'
```

Then merge; the deploy passes the guard. The code still serving between the migration and
the deploy ignores the column. Undo before the merge: `$RUN alembic downgrade a7b8c9d0e1f2`
(drops the column and any versions recorded since). If another migration lands on `main`
first, re-point `down_revision` before migrating.

### Changing a prompt

1. Copy the file, unchanged, to `prompt_files/history/<name>.v<current version>.md` (for
   example `cp research_work.md history/research_work.v1.md`). The retired copy keeps the
   old text renderable: `prompt_store.load(name, version)` reads it, and the golden test
   renders the old version from it. The guard fails if a retired copy is not byte-identical
   to what the manifest pinned for its version, or if a superseded version has no copy.
2. Edit the file. The body after the closing `---` is sent byte for byte, including
   whether it ends with a newline. Placeholders are `{lower_case}` names the builder fills
   in; adding or removing one needs the matching change in the builder
   (`research.py`, `prompts.py` or `memory.py`), which refuses a mismatch.
3. Bump `version:` in its front matter (to the manifest's latest for that file plus one).
4. `uv run python -m agentic_librarian.style_vocab.prompt_store --update-manifest`, and
   commit the manifest with the file. `test_style_prompt_files.py` fails until both are done;
   the tool never re-pins a version that is already pinned.
5. The golden case(s) for that file keep rendering the old version through the retired copy
   (`prompt_store.pinned`). Python-side wording (the series line, "unknown" for no names) is
   shared by every version, so a change there now fails the golden cases of the old
   versions too: make it version-aware in the builder instead. Content tests for the new
   text go in `test_style_vocab_prompts.py` or beside it. A research prompt and its
   `_json` twin must list the same style points (a test fails otherwise): change both.
6. After it deploys, find what the old text produced and re-scout only those:

```sql
-- records by research prompt version, per kind (the apply summary prints the same counts)
SELECT prompt_versions->>'research_work' AS version, count(*)
FROM style_scout_records WHERE work_id IS NOT NULL GROUP BY 1 ORDER BY 1;
-- works scouted with classify below version 2: write their ids to an --ids file
SELECT 'works:' || work_id FROM style_scout_records
WHERE work_id IS NOT NULL AND (prompt_versions->>'classify')::int < 2;
```

`--ids` takes the `kind:id` lines (§6's tool, `--dry-run --ids <file>`); the report and the
dry run print the prompt versions the run will use.

For the commonest case, thin entities after their research prompt changed, the plan has a
reason of its own, with no SQL and no ids file: `--reasons thin_older_prompt` selects every
entity whose record is `thin` and whose `prompt_versions` names an older research prompt
version than the checkout's (or none). It ignores the thin interval, but not the
failed-search backoff: an entity whose latest attempt failed outright (search did not fire,
or the scout raised) less than `STYLE_RESCOUT_SEARCH_FAILED_DAYS` ago waits. It is never in the
default plan or the sweep, and an entity re-scouted with the new prompt drops out of the next
plan. One case stays in: an entity that held tags and whose new-prompt attempt found too
little evidence keeps its old record and old version, so the next plan lists it again (the
plan is reviewed, so it is visible).

### Thin narrators and editions on the GH #214 prompts

`research_narrator` v2 and `research_edition` v2 open with an exact search aimed at the Kirkus
audiobook reviews (AudioFile's archive moved there in January 2026: `audiofilemagazine.com`
review URLs now 301 to a generic Kirkus page, and the reviews live at
`kirkusreviews.com/audiobook-reviews/<author>/<title>/`, titled "by <author> ; read by
<narrator>"). They also run a general review search, and quote the pages. `research_edition` v2
also asks about three or more narrators, an audio drama, an AI voice and an abridged recording,
the `performance_type` tags PR #218 adds. A narrator's or edition's retry
(`research_retry_narration` v1) names an exact search. Run this after #218's migration is in
prod, so those four tags are approved rather than proposed:

```bash
# Plan (free, read-only): the thin narrators and editions scouted with research v1
$RUN python scripts/rescout_styles.py --dry-run --only narrators editions --reasons thin_older_prompt \
  --report data/reports/style-rescout/thin-audio-$(date -u +%Y%m%dT%H%M%SZ).json
# A trial first: the same with --limit 20 (round-robin, so about 10 narrators and 10 editions)
# owner approves the report; then
$RUN python scripts/rescout_styles.py --apply --report data/reports/style-rescout/thin-audio-<stamp>.json \
  --max-calls <8 x entities> --max-grounded-calls <3 x entities> --concurrency 2
```

In Google Cloud, plan with the apply job's `--args` override (§8 step 1) adding
`--only,narrators,editions,--reasons,thin_older_prompt`, then approve and apply as §8 says.
Measure it against v1 by research prompt version, from the apply summary or:

```sql
SELECT CASE WHEN narrator_id IS NOT NULL THEN 'narrator' ELSE 'edition' END AS kind,
       prompt_versions->>CASE WHEN narrator_id IS NOT NULL THEN 'research_narrator' ELSE 'research_edition' END AS version,
       count(*), sum(CASE WHEN thin THEN 1 ELSE 0 END) AS thin, sum(evidence_fields) AS evidence,
       sum(CASE WHEN search_queries::text ILIKE '%kirkus%' THEN 1 ELSE 0 END) AS kirkus_search
FROM style_scout_records WHERE narrator_id IS NOT NULL OR edition_id IS NOT NULL GROUP BY 1, 2 ORDER BY 1, 2;
```

The records keep the queries, not which pages grounded the answer, so whether a Kirkus page
was cited is not measured yet (#214 item 1).

### Active and preserved research prompts (ADR-080)

- **Active:** `research_work`, `research_author`, `research_narrator`, `research_edition`
  (the line format: `- Point: finding` bullets ending in `VERIFIED:` / `SOURCES:` / identity
  lines). These are what the scout sends and what `prompt_versions` names.
- **Preserved, inactive:** `research_*_json` (one JSON object per answer, no URLs requested).
  These are pinned and tested but never sent: in the ADR-080 trials a JSON answer came back with
  no `grounding_metadata`, so it cannot pass the evidence gate (those calls asked for
  gemini-2.5-flash and were answered by 3.5 Flash-Lite, ADR-089). GH #193 part B tests them
  with an enforced schema (issues.md has the exact test). Render one with
  `research.build_work_research_prompt(..., as_json=True)` (and the author, narrator and
  edition builders).
- Either kind of answer reads back with `research.parse_research_note` (JSON first, the line
  parser otherwise). The classifier always reads `note.evidence_text`: a line note as stored, a
  JSON answer rendered in the line format. To re-classify stored notes after a vocabulary
  change, parse each with `parse_research_note(record.research_note, record.search_queries,
  ["stored"] * record.source_count)` (the record keeps the provider's source count, not the
  addresses) and pass the note to `classify_style_evidence`.

### Missed searches in the apply output (ADR-080)

A research call whose search did not fire is a *missed search*. The apply shows each one on
the entity's progress line, for example
`scouted editions:<id> tagged  missed search: call 1 record absent, lines, 0 redirect links`.
The summary then tallies them by kind:

```
Missed searches (research calls with no search record), by kind:
  editions: 3 missed calls in 2 entities; record absent 2, empty 1, unreported 0; with redirect links 1; answers fenced_json 1, lines 1, prose 1
```

- **Record absent:** the provider sent no grounding metadata at all. With redirect links in
  the answer, the model did search, and the record went missing.
- **Record empty:** metadata came back with no search queries. As far as the provider says,
  no search ran.

Deep enrichment logs the same thing, one WARNING line per miss:
`style research missed search {"subject": ..., "entity": ..., "attempt": ..., "grounding_record": ..., "answer_format": ..., "redirect_links": ..., "other_urls": ..., "answer_chars": ...}`.
To find them in Cloud Logging, search for `"style research missed search"`. Nothing is stored
in the database; a run's console output and the logs are the whole record.

## §9 The vocabulary: the discriminator, the weekly digest and removal (ADR-085)

PR D of the build plan. Proposed tags (a scout's new tag for a pick-several field) are linked
at once and invisible until decided. The discriminator decides them; an accepted tag is live
at once (readers see it, the next classify prompt offers it); the owner reads a weekly digest
and can remove any tag afterwards. Each step below needs the owner's approval.

**What the discriminator compares.** Only the vocabulary: the approved tags of the proposal's
field (with definitions and embedding distances within that field), and exact, spelling and
alias lookups. Legacy free-text styles are never a comparison target; they are only sample
inputs for the trial ("what if this were proposed?").

**Per proposal:** one grounded research call (up to three when the search does not fire),
one ungrounded decision call, and two embeddings at most. Estimate, not measured, at
$0.30 / $2.50 per 1M input / output tokens (thinking billed as output; 2.5 Flash's price,
which the pinned 3.5 Flash-Lite shares): research about 2,000 input (with search results)
and 1,500 output tokens, about $0.004; decision about 1,500 in and 600 out, about $0.002;
embeddings under $0.0001. **About $0.006 per proposal ($0.01-$0.015 when the research is
retried)** while the free grounding lasts. On Gemini 3+ (ADR-089) that is 5,000 search
queries a month across the account; past it add $0.014 per query.

**First prod trial (2026-12-13, research v1, one generic retry):** 43 proposals, 67 research
calls, the search fired on 24 (36%); 24 decided (9 accept, 4 alias, 11 reject), 19 deferred
"search did not fire", almost all short common adjectives (Warm, Cozy, Spooky...). Research v2
opens with the exact search to run and asks for quotes from the pages; each of two retries
names a different exact query (`discriminator_retry_search`). The trial now prints, and its
`--out` JSON stores (`searches`, and `missed_attempts` per item), every miss with its grounding
record: `absent` (no grounding metadata) or `empty` (metadata, no query). v1 did not record it. The 43 proposals waiting on 2026-12-13:
about $0.25-$0.45. A tag is decided once, however many works suggested it.

### Migrate before merging PR D (ADR-058)

Two migrations: `c9d0e1f2a3b4` (the decisions log and the digest record: two new tables) and
`d0e1f2a3b4c5` (four `performance_type` tags, Dual Narration's definition). No existing row is
deleted; a scout proposal with the same key as a new tag (say "Abridged") is approved in place.
The startup guard refuses code whose head is ahead of the database, and the nightly re-scout
job moves to every deployed image, so: back up, migrate, check, then merge.

```bash
gcloud sql backups create --instance=librarian-sql --description="pre style vocabulary decisions (#72)"
$RUN python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); print(c.execute(text("SELECT version_num FROM alembic_version")).scalar()); c.close()'   # expect b8c9d0e1f2a3
$RUN alembic upgrade head        # from a checkout of the PR branch
$RUN python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); print(c.execute(text("SELECT version_num FROM alembic_version")).scalar()); print(c.execute(text("SELECT name, status FROM style_vocabulary WHERE field = '"'"'performance_type'"'"' ORDER BY name")).all()); c.close()'   # d0e1f2a3b4c5; ten approved
```

Then embed the four new tags (a migration cannot call the embedder; the next discriminator
run would also fill them, see "Every approved tag gets an embedding" below):

```bash
$RUN python scripts/embed_style_vocabulary.py           # expect: approved tags without an embedding: 4 (edition: 4)
$RUN python scripts/embed_style_vocabulary.py --apply   # expect: embedded and stored: 4; still without an embedding: 0
```

Between the migration and the deploy the old code keeps serving: it reads the four new tags
as approved (readers) and does not offer them to the scout yet (its prompt uses the seed).
Undo before the merge: `$RUN alembic downgrade b8c9d0e1f2a3` (refuses while a link or a
decision points at a new tag).

### What changes for the scout at deploy

The classify and memory prompts are built from the database's approved tags, read for each
subject (deep enrichment) or entity (re-scout). With the seeded tags they are byte-identical
to before for works, authors and narrators (golden tests). The edition prompt changes only in
its `performance_type` block: four more tags, "choose up to 4; a closed list: never add a tag
of your own", and Dual Narration's new definition. A new `performance_type` value is refused
(`closed_field`) instead of proposed.

### The trial (no database writes)

```bash
# Screen only: what the validator and the vocabulary settle, and what would reach the model. Free.
$RUN python scripts/style_vocabulary.py trial --input data/reports/proposed_tags.json --estimate
# Decide them (paid: grounded calls, under the cap), reading the live vocabulary read-only:
$RUN python scripts/style_vocabulary.py trial --input data/reports/proposed_tags.json --from-db \
  --max-grounded-calls 100 --out data/reports/trial-proposed.json
# Legacy styles as "what if this were proposed?" inputs; they name no field, so give one:
$RUN python scripts/style_vocabulary.py trial --input data/reports/legacy_styles_sample.json --legacy-field tone --estimate
```

Without `--from-db` the trial uses the seed vocabulary and opens no session at all. Each line
prints the outcome: `already_a_tag`, `refused_by_validator` (the rule), `needs_a_field`,
`accept` / `alias` / `reject` with the reason, or `deferred` with why.

### Run, list, decide by hand

```bash
$RUN python scripts/style_vocabulary.py list
$RUN python scripts/style_vocabulary.py run --dry-run                 # what would be tried; no call
$RUN python scripts/style_vocabulary.py run --max-grounded-calls 50   # paid
$RUN python scripts/style_vocabulary.py decide --scope book --field tone --name Cozy accept \
  --definition "Comfortable, safe and gentle." --reason "..."
$RUN python scripts/style_vocabulary.py decide --scope book --field tone --name "Emotional Intense" alias \
  --alias-to "Emotionally Intense" --reason "..."
```

A run tries proposals never tried first, then the least recently deferred; one deferred less
than three days ago waits (`--retry-after-days`). It stops at the cap (each proposal reserves
three grounded calls), on a provider outage (exit 2), or refuses if another run holds the lock
(exit 1). Decisions land one per transaction; affected authors' blends are recomputed after.

### Every approved tag gets an embedding (ADR-085 amendment, 2026-12-14)

A free-text style request ("something cozy") reaches tags through each approved tag's
embedding, and one approved book tag without one leaves every such request unmapped. On
2026-12-14 prod had 7 (three hand accepts, the four `performance_type` tags of
`d0e1f2a3b4c5`), backfilled by hand. Now:

- **Accept embeds.** `decide ... accept` and the run's accepts embed the tag from its stored
  row once the decision has committed. `decide` prints `embedding stored` (or `embedding
  already stored` for a re-approval that kept its definition). A re-approval with a NEW
  `--definition` re-embeds it.
- **A failed embedding does not undo the decision.** The tag is approved and live; the output
  has a line `WARNING: N approved tag(s) still have no embedding (<error>): <scope/field:
  Name>...`, the exit status is unchanged. Fill it now with
  `$RUN python scripts/embed_style_vocabulary.py --apply`, or leave it to the next run.
- **Each run embeds first.** Before trying any proposal, `run` embeds every approved tag that
  has none and prints `embedded N approved tag(s) that had no embedding` (a `WARNING` line for
  any it could not). `run --dry-run` prints `would embed N ...` and makes no call. The summary
  line ends with `tags embedded before the run N, left without one M, accepted without one K`.
  Normally all three are 0.
- **After any migration that inserts or approves tags**, run the embed command (dry run, then
  `--apply`), as for `d0e1f2a3b4c5` above. A migration that rewrites a definition must also set
  that row's `embedding` to NULL, or the backfill keeps the old vector.

Check (read-only; expect 0; `$RUNI` and `$Q` are defined under "Retiring the legacy style
tables" below):

```bash
$RUNI python -c "$Q" <<'SQL'
SELECT count(*) FROM style_vocabulary WHERE status = 'approved' AND embedding IS NULL
SQL
```

### Remove a tag, and undo a removal

```bash
$RUN python scripts/style_vocabulary.py remove --scope book --field tone --name Cozy --reason "Too vague."
$RUN python scripts/style_vocabulary.py remove --scope book --field tone --name Gritty --alias-to Grim --reason "..."
$RUN python scripts/style_vocabulary.py decide --scope book --field tone --name Cozy accept --reason "Removed by mistake."
```

Without an alias the links are kept and stop being read at once; `decide accept` re-approves
and they are read again. With an alias the links move to the target (and cannot move back).
Scale steps cannot be removed. Seeded tags are removed the same way.

### The jobs (infra/12)

`bash infra/12-style-vocabulary-jobs.sh` from the WSL shell, after infra/11 (which enabled
Cloud Scheduler), when no deploy is in flight. It refuses unless the live service has its mail
settings and mounts `librarian-smtp-password`, which it copies to the digest job (no address
is written anywhere in the repository).

| | `style-vocab-discriminator` | `style-vocab-digest` |
|---|---|---|
| Runs | `run --max-grounded-calls 50` | `digest` |
| Service account | `style-vocab-job@`: Cloud SQL client; `librarian-db-url`, `librarian-gemini-key` | `style-digest-job@`: Cloud SQL client; `librarian-db-url`, `librarian-smtp-password` |
| Trigger (created PAUSED) | `style-vocab-discriminator-daily`, 03:00 America/Los_Angeles | `style-vocab-digest-weekly`, Mondays 08:00 |
| Timeout | 2 h | 10 min |

Both: one task, `--max-retries 0`, 1 vCPU, 1 GiB, unbuffered. The scheduler SA
`style-vocab-scheduler@` holds `roles/run.jobsExecutor` on these two jobs only; the deployer
can act as both job SAs so deploy.yml moves them to each verified image.

```bash
gcloud run jobs execute style-vocab-discriminator --region=us-central1 --wait \
  --args=-u,-m,agentic_librarian.etl.style_vocabulary,run,--dry-run
gcloud run jobs execute style-vocab-digest --region=us-central1 --wait \
  --args=-u,-m,agentic_librarian.etl.style_vocabulary,digest,--dry-run
gcloud scheduler jobs resume style-vocab-discriminator-daily --location=us-central1
gcloud scheduler jobs resume style-vocab-digest-weekly --location=us-central1
```

**Digest windows.** Each digest covers decisions since the end of the last digest that was
sent; a failed send (exit 1) records nothing, so the next one covers both weeks. A week with no
decision sends nothing.

**Rollback.** Pause both triggers. Proposed tags stay invisible, as before PR D. To undo
accepted tags, remove them (above); the decisions log keeps the history.

## Rollback

1. **Stop new tags:** set the repo Variable `STYLE_SCOUT_MODE = off` and redeploy
   (§4). Queued style-scout tasks then answer `mode_off` and do nothing. (`legacy` was the
   stop lever until ADR-087; it is now refused at startup.)
2. **Take back a window of scouts** (a rolled-back work has no style until it is scouted
   again; before ADR-087 it fell back to its legacy rows):

```bash
$RUN python scripts/rollback_style_tags.py \
  --since 2027-01-05T00:00:00+00:00 --until 2027-01-06T00:00:00+00:00 \
  --report data/reports/style-rescout/rollback-$(date -u +%Y%m%dT%H%M%SZ).json
# owner approves the report (every entity it clears, by kind and id); then:
$RUN python scripts/rollback_style_tags.py --apply --report data/reports/style-rescout/rollback-<stamp>.json
```

It selects by `style_scout_records.scouted_at` in `[since, until)`, deletes those
entities' tag links and records through the service, and recomputes the blended profile of
every author they touch, in one transaction. It refuses, changing nothing, when the window
no longer holds exactly the reviewed entities or while a re-scout apply runs. Proposed
vocabulary rows created in the window stay (invisible to readers).

Since ADR-087 no reader falls back to legacy rows: every rolled-back work shows no style
until it is scouted again (`scripts/rescout_styles.py --ids`). The whole-database fallback is
the §2 backup.

## What the maintenance tools now do with tags

The tag tables reference works, authors, narrators and editions with no ON DELETE action,
so a delete that forgot them fails on a foreign key instead of losing rows silently.

- **Works merge** (`clean_catalog.py --merge-works` / `--merge-works-apply`, `etl/dedup_backfill.py`): for the
  work and each merged audiobook edition, the survivor keeps its own tags and scout
  record; if it has none it takes the loser's; otherwise the loser's are deleted. The
  report lists each operation by id (`style tags of work <id> (...): move to <id>` or
  `drop; kept on <id>`), and the blended profile of every author of the cluster is
  recomputed when any of its works holds tags (`recompute_author_profiles=[...]`). They
  are tokens of the reviewed plan: a move that became a drop refuses the apply.
- **Contributor dedup** (`clean_catalog.py --contributors`): same rule for authors and
  narrators; the survivor author's blend is recomputed. The dry run prints each operation.
- **Constraint dedup gate** (`--dedup-for-constraints`): same rule for duplicate authors,
  narrators and editions; an orphan author's tags are dropped with it. Planned and
  tokenised like its other operations.
- **Format cleanup** (`scripts/cleanup_formats.py`): still refuses an edition merge that
  would delete an edition holding tags. It cannot plan one in a database that has the tag
  tables (the format CHECK constraints came first), so teaching it the move would be dead
  code.
- **ISBN repair** (`scripts/repair_shared_isbns.py`): only blanks `isbn_13`; deletes nothing.

## Retiring the legacy style tables (ADR-087, GH #72/#82/#178; Tuesday 2026-12-15)

The PR that retires the legacy free-text style system ships code that reads and writes tags
only, refuses `STYLE_SCOUT_MODE=legacy`/`both` at startup, and migration `7178d520873c`, which
moves `styles`, `author_styles`, `narrator_styles` and `work_styles` to the `archive` schema
(data intact; nothing is dropped; retention until **2027-06-15**, GH #223). The migration is
**post-deploy**: the code is deployed FIRST, on the schema before it, and the migration runs
after (the startup guard tolerates exactly this one pending revision). Every step that
writes to prod needs the owner's go-ahead for that step; the read-only checks are
pre-approved (SELECT only, read-only transaction, through the proxy).

Read-only query runner (one statement per run, SQL on stdin):

```bash
RUNI="${RUN/docker run --rm/docker run --rm -i}"
Q='import sys, sqlalchemy as s; from agentic_librarian.db.session import resolve_database_url as u; c = s.create_engine(u()).connect(); c.exec_driver_sql("SET TRANSACTION READ ONLY"); [print(*r, sep=" | ") for r in c.exec_driver_sql(sys.stdin.read())]'
# usage: $RUNI python -c "$Q" <<'SQL' ... SQL
```

### Order (do not reorder)

1. **Catalog finished.** The last catalog apply (§6/§8) ends with `never_scouted` 0, and a
   fresh `--dry-run` plans no `never_scouted` entity. Stop the re-scout jobs' schedules if
   any were created.
2. **Coverage check** (read-only). Every kind must have `never_scouted = 0`; the owner reads
   `no_evidence` (those works will show no style until a sweep finds evidence):

```bash
$RUNI python -c "$Q" <<'SQL'
WITH subjects AS (
  SELECT 'work' AS kind, w.id, r.outcome FROM works w LEFT JOIN style_scout_records r ON r.work_id = w.id
  UNION ALL SELECT 'author', a.id, r.outcome FROM authors a LEFT JOIN style_scout_records r ON r.author_id = a.id
  UNION ALL SELECT 'narrator', n.id, r.outcome FROM narrators n LEFT JOIN style_scout_records r ON r.narrator_id = n.id
  UNION ALL SELECT 'audiobook edition', e.id, r.outcome FROM editions e
            LEFT JOIN style_scout_records r ON r.edition_id = e.id WHERE e.format = 'audiobook'
)
SELECT kind, count(*) AS total,
       count(*) FILTER (WHERE outcome = 'tagged') AS tagged,
       count(*) FILTER (WHERE outcome = 'not_enough_evidence') AS no_evidence,
       count(*) FILTER (WHERE outcome IS NULL) AS never_scouted
FROM subjects GROUP BY kind ORDER BY kind
SQL
```

   Then: works that read a legacy style today and will read none after the switch (no
   `tagged` record, but a legacy row of their own or of an author). Expect about the
   `no_evidence` work count:

```bash
$RUNI python -c "$Q" <<'SQL'
SELECT count(*) FROM works w
WHERE NOT EXISTS (SELECT 1 FROM style_scout_records r WHERE r.work_id = w.id AND r.outcome = 'tagged')
  AND (EXISTS (SELECT 1 FROM work_styles x WHERE x.work_id = w.id)
       OR EXISTS (SELECT 1 FROM work_contributors c JOIN author_styles x ON x.author_id = c.author_id
                  WHERE c.work_id = w.id AND c.role = 'Author'))
SQL
```

   Free-text style requests need every approved book tag embedded (expect 0):

```bash
$RUNI python -c "$Q" <<'SQL'
SELECT count(*) FROM style_vocabulary WHERE entity = 'book' AND status = 'approved' AND embedding IS NULL
SQL
```

   Record the legacy row counts as the pre-repair record. Step 3 changes them, so step 7 does
   not compare the archive against these; it compares against the snapshot taken in step 6:

```bash
$RUNI python -c "$Q" <<'SQL'
SELECT 'styles', count(*) FROM styles UNION ALL SELECT 'author_styles', count(*) FROM author_styles
UNION ALL SELECT 'narrator_styles', count(*) FROM narrator_styles UNION ALL SELECT 'work_styles', count(*) FROM work_styles
SQL
```

3. **#217 apply, BEFORE the deploy.** The author-credit repair (`author-credit-repair-203.md`)
   moves and deletes legacy `author_styles` rows of the authors it merges or deletes. Run its
   reviewed dry run and apply from the CURRENT image (main before this PR). The new code no
   longer handles legacy rows: its apply refuses (changing nothing) while a live legacy row
   references an author it would delete, so after step 4 the repair can only run once the
   migration is in.
4. **Switch to `tags`, merge, deploy.**
   - GitHub repo Settings → Variables → `STYLE_SCOUT_MODE = tags`.
   - Merge this PR (it merges after #218 and #221, re-pointed onto #221's head; its
     `down_revision` must equal prod's `alembic_version`). The deploy runs with the Variable.
     A revision started with `legacy` or `both` exits at startup (`StyleScoutModeError`) and
     traffic stays on the previous revision: fix the Variable and redeploy.
   - Check: `gcloud run services describe librarian-api --region=us-central1 --format=yaml | grep -A1 STYLE_SCOUT_MODE`
     shows `tags`, and the new revision's log has `post-deploy migration(s) 7178d520873c only`.
   - If the style re-scout Cloud Run jobs (§8) will run again, update them to this release's
     image before the migration.
   - From here until step 6 is done, run no maintenance tool that deletes works, authors or
     narrators (works merge, contributor dedup, dedup gate, author-credit repair): each
     refuses if legacy rows are involved, so it is safe, just not useful.
5. **Back up.**

```bash
gcloud sql backups create --instance=librarian-sql --description="pre legacy style archive (#72)"
gcloud sql backups list --instance=librarian-sql --limit=3   # the new one is SUCCESSFUL
```

6. **Apply the migration** from a checkout of `main` after the merge (`$RUN` mounts it).
   First, take the four legacy counts again (the last query of step 2). This second snapshot,
   after step 3's repair, is what step 7 compares the archive against. Take it only when
   nothing can still write a legacy row: updating a Cloud Run job to the new image (step 4)
   does not stop an execution that was already running, so check that every execution of
   `style-rescout-apply` and `style-thin-sweep` has finished
   (`gcloud run jobs executions list --job=<job> --region=us-central1`), and take the
   snapshot immediately before the migration.

   Then, the migrating role must be able to create the `archive` schema (expect `t`):

```bash
$RUNI python -c "$Q" <<'SQL'
SELECT current_user, has_database_privilege(current_user, current_database(), 'CREATE')
SQL
$RUN alembic upgrade head        # expect: Running upgrade <#221 head> -> 7178d520873c
```

7. **Verify.**

```bash
# revision is 7178d520873c
$RUNI python -c "$Q" <<'SQL'
SELECT version_num FROM alembic_version
SQL
# no legacy table left in the live schema (expect four NULLs)
$RUNI python -c "$Q" <<'SQL'
SELECT to_regclass('public.styles'), to_regclass('public.author_styles'), to_regclass('public.narrator_styles'), to_regclass('public.work_styles')
SQL
# the archive holds exactly the counts of step 6's snapshot (not step 2's: step 3 moves and
# deletes author_styles rows, so a correct archive can be smaller than the pre-repair record)
$RUNI python -c "$Q" <<'SQL'
SELECT 'styles', count(*) FROM archive.styles UNION ALL SELECT 'author_styles', count(*) FROM archive.author_styles
UNION ALL SELECT 'narrator_styles', count(*) FROM archive.narrator_styles UNION ALL SELECT 'work_styles', count(*) FROM archive.work_styles
SQL
# each table names its archive day and the retention date
$RUNI python -c "$Q" <<'SQL'
SELECT c.relname, obj_description(c.oid, 'pg_class') FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'archive' AND c.relkind = 'r' ORDER BY 1
SQL
```

   A difference from step 2's counts alone is not a loss. Explain it from the repair's apply
   report (`gs://agentic-librarian-prod-style-reports/author-credit-203/`): its
   `style_archive` holds every legacy row the repair deleted, and a merge of two authors that
   both carried one style turns two links into one. If the archive was applied without a
   second snapshot, reconcile the same way, and flag any difference the report does not
   explain. (Prod, 2026-12-14: the archive matched the counts recorded that day exactly,
   1168 / 6525 / 850 / 6215 in the query's order, so there was nothing to reconcile.)

   Then in the app: the library list shows style tags for a tagged book, the Analysis page
   loads (radar and cloud from tags), and a chat request with a style ("something
   fast-paced") returns books. The service's 5xx alert stays quiet.

### Undo

- Before step 6: nothing to undo in the database. To go back to the old code, set the
  Variable to `both` and roll back to the previous revision (the old code needs the live
  legacy tables, which are still there).
- After step 6: `$RUN alembic downgrade <#221 head>` moves the tables back with their rows and
  restores the foreign keys (NOT VALID where an archived row's work, author or narrator was
  deleted meanwhile). Only then can an image older than this PR serve again; it also needs
  the Variable back at `both`. A running image of this PR is unaffected by the downgrade.
- The whole-database fallback is step 5's backup.

### Changing the retention date

The date lives in the migration (`RETENTION_UNTIL`), ADR-087 and GH #223. After the
migration has run, the database copy is the table comment; to extend it (owner decision),
for each of the four tables:

```sql
COMMENT ON TABLE archive.styles IS 'Legacy free-text style data (GH #72), archived <day>, retention until <new date>; drop only with the owner''s approval (ADR-087).';
```

and update the ADR and the issue title. Nothing drops the tables on that date; dropping them
is its own reviewed migration with the owner's approval (GH #223).
