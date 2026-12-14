# Runbook: the trope review stage (GH #204, ADR-088)

Operator-run. New scout tropes are `proposed`: linked at once, invisible to readers and
matching until the trope discriminator accepts, aliases or rejects them. Accepted tropes are
live at once; a weekly digest tells the owner what was decided; the owner can remove any
trope afterwards. Every step below that makes a paid model call or writes to prod needs the
owner's approval of that step.

**Where each step runs:** as in `style-rescout.md`: gcloud and the Cloud SQL proxy in a plain
WSL shell at `~/agentic_librarian`, the tools docker-wrapped, with this prefix written `$RUN`:

```bash
RUN='docker run --rm -v '"$PWD"':/app -w /app --add-host=host.docker.internal:host-gateway -e DATABASE_URL='"$PROD_DB_URL"' -e GEMINI_API_KEY -e GOOGLE_SEARCH_API_KEY -e STYLE_RESEARCH_MODEL -e STYLE_CLASSIFY_MODEL agentic_librarian-app:latest'
```

The trope discriminator uses the style discriminator's models (`STYLE_RESEARCH_MODEL` for the
grounded research, `STYLE_CLASSIFY_MODEL` for the decision; both default to the grounding
model, gemini-3.5-flash-lite since ADR-089) and the production Gemini key (`GEMINI_API_KEY`,
falling back to `GOOGLE_SEARCH_API_KEY` until that key is restricted to Custom Search).

## §1 What changes, and what does not

- `standardize_trope` (deep enrichment, the Dagster ETL) creates a NEW trope as `proposed`.
  An exact name or a trope within cosine distance 0.15 still links at once, as before; a
  rejected trope never attracts a near-match, and an exact hit on an aliased trope links its
  target.
- Every existing trope is `approved` by the migration. Genre/mood fallback tropes are created
  `approved` (never proposed); a proposal that some linked work holds as a fallback, or that
  is named like a genre or mood any work carries, is approved by the run without a model
  call. The fallback writer follows an alias, as the scout path does.
- `clean_catalog --tropes` and the #70 fallback repair leave tropes under review alone (not
  approved, referenced by the decisions log, or an alias target).
- Readers see approved tropes only: the works list and detail, To Read cards, the Analysis
  page, the Librarian's tools (trope search, exclusions, `get_work_details`, trope
  preferences, the To Read and recall ranking) and the pitch `because_tropes` check.
- "Has this work a real trope?" (persist's fallback guard, the enrichment queue, the
  enrichment sweep) counts proposed tropes too, so a deep pass whose tropes all wait for a
  decision is not re-bought.

## §2 Migrate before merging (ADR-058)

Migration `a4ff97e8b8da` (on `7178d520873c`): six columns on `tropes` (status, default
`approved`), two new tables (`trope_decisions`, append-only; `trope_digests`). No row is
changed. The previous revision keeps serving on the migrated schema (its inserts take the
default). The startup guard refuses the new code until the database is at the head, so: back
up, migrate, check, then merge.

```bash
gcloud sql backups create --instance=librarian-sql --description="pre trope review status (#204)"
$RUN python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); print(c.execute(text("SELECT version_num FROM alembic_version")).scalar()); c.close()'   # expect 7178d520873c
$RUN alembic upgrade head        # from a checkout of the PR branch
$RUN python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); print(c.execute(text("SELECT version_num FROM alembic_version")).scalar()); print(c.execute(text("SELECT status, count(*) FROM tropes GROUP BY status")).all()); c.close()'   # a4ff97e8b8da; every trope approved
```

Undo before the merge: `$RUN alembic downgrade 7178d520873c`. After the merge, downgrade
refuses while any trope is proposed or rejected (it would make them visible and drop the
decision history); `-e TROPE_DOWNGRADE_DISCARD_DECISIONS=1` overrides it knowingly.

## §3 Cost and the daily cap

Per proposal: 1 to 3 grounded research calls (3 when the search does not fire twice), 1
ungrounded decision call, at most 1 embedding. Estimate, not measured, at the style
discriminator's token counts (`style-rescout.md` §9): about $0.006 per proposal, $0.01-$0.015
with retries, while the free grounding lasts; past it add $0.014 per search query (Gemini 3+,
ADR-089; a research call runs about 2 queries).
The structural screens (a spelling variant of one approved trope; a genre/mood fallback) cost
nothing.

The trope job runs `--max-grounded-calls 50` (at least 16 proposals a day; roughly $1.40 a
day at 2 queries a call if every query were past the free tier). On Gemini 3+ the free
grounding is 5,000 search queries a month across the account, shared: style discriminator
50 calls a day, trope discriminator 50, the style re-scout while it runs, and enrichment.
Each job's cap is its own; nothing enforces the sum. Watch the month's total with the
`grounded_search` log metric (`docs/project_notes/key_facts.md`).

How many proposals to expect (read-only, pre-approved): tropes linked by exactly one work
approximate what new books propose, and `created_at` (set from the migration on) gives the
rate afterwards:

```sql
BEGIN READ ONLY;
SELECT count(*) FROM (SELECT trope_id FROM work_tropes GROUP BY trope_id HAVING count(*) = 1) s;
SELECT date_trunc('day', created_at) AS day, count(*) FROM tropes
 WHERE status = 'proposed' OR decided_by IS NOT NULL GROUP BY 1 ORDER BY 1;
ROLLBACK;
```

## §4 The trial (READ-ONLY: writes nothing)

Every session the trial opens is `READ ONLY`; model and embedding calls are made with no
session open. **It runs before the migration too** (rule 11): when a column probe finds no
`tropes.status`, every trope is read as approved with no alias, and it says so. Before the
migration `--proposed` refuses (nothing can be proposed yet), `list` and `run` report an empty
queue and change nothing, and `decide`, `remove` and `digest` refuse. It prints one line per input and, with `--out`, the evidence per item, the
search summary (research calls, how many fired, misses by grounding record) and the token
usage.

```bash
# What would be screened and what would reach the model; no model or embedding call. Free.
$RUN python scripts/trope_vocabulary.py trial --existing 20 --estimate
# The proposed live trial: 20 existing tropes linked by one work each (not fallbacks), decided
# as if each were proposed now, compared with every OTHER approved trope. Paid: at most 60
# grounded calls (3 per trope), 20 ungrounded calls; usually about 25-30 grounded.
$RUN python scripts/trope_vocabulary.py trial --existing 20 --max-grounded-calls 60 --out data/reports/trope-trial-existing.json
# The proposed queue after the deploy, without deciding it:
$RUN python scripts/trope_vocabulary.py trial --proposed --out data/reports/trope-trial-proposed.json
# Names from a file (a JSON list of names or of {"name", "description"}):
$RUN python scripts/trope_vocabulary.py trial --input data/reports/trope_names.json --estimate
```

Outcomes: `already_a_trope`, `would_link_to_existing` (within 0.15 of an approved or proposed
trope: never proposed), `alias_spelling` / `accept_fallback` (the screens), `accept` / `alias`
/ `reject` with the reason, `deferred` with why, `would_discriminate` (estimate or over the
cap). `--existing` picks a stable pseudo-random sample, so a re-run tries the same tropes.

## §5 Run, list, decide by hand

```bash
$RUN python scripts/trope_vocabulary.py list
$RUN python scripts/trope_vocabulary.py run --dry-run                 # what would be screened and tried; no call
$RUN python scripts/trope_vocabulary.py run --max-grounded-calls 50   # paid
$RUN python scripts/trope_vocabulary.py decide --name "Chosen Family" accept \
  --definition "Unrelated people become a family of their own." --reason "..."
$RUN python scripts/trope_vocabulary.py decide --name "Found-Family" alias --alias-to "Found Family" --reason "..."
$RUN python scripts/trope_vocabulary.py decide --name "Plot Twist" reject --reason "..."
```

A run screens first (free), then tries proposals never tried first, then the least recently
deferred; one deferred less than three days ago waits (`--retry-after-days`). It stops trying
at the cap (each proposal reserves three grounded calls; screens continue), stops on a
provider outage (exit 2), and refuses if another run holds the lock (exit 1). Each decision
is its own transaction. An accept of a trope with no embedding embeds its name first.

## §6 Remove a trope, and undo a removal

```bash
$RUN python scripts/trope_vocabulary.py remove --name "Chosen Family" --reason "Same as Found Family." --alias-to "Found Family"
$RUN python scripts/trope_vocabulary.py remove --name "Feelings" --reason "Too vague."
$RUN python scripts/trope_vocabulary.py decide --name "Feelings" accept --reason "Removed by mistake."
```

Without an alias the links are kept and stop being read at once; `decide accept` re-approves
and they are read again. With an alias the links move to the target (a work that had both
keeps one link: the higher relevance, the target's justification unless it had none) and
cannot move back; rejected tropes that aliased the removed one now alias the target. Any
approved trope can be removed, including one that existed before #204 and a genre/mood
fallback (that one stops serving genre-as-trope matching for its works).

## §7 The jobs (infra/13)

`bash infra/13-trope-vocabulary-jobs.sh` from the WSL shell, after infra/12 (its service
accounts are reused), when no deploy is in flight. It refuses unless the live service has its
mail settings and mounts `librarian-smtp-password`, which it copies to the digest job.

| | `trope-vocab-discriminator` | `trope-vocab-digest` |
|---|---|---|
| Runs | `run --max-grounded-calls 50` | `digest` |
| Service account | `style-vocab-job@` (infra/12) | `style-digest-job@` (infra/12) |
| Trigger (created PAUSED) | `trope-vocab-discriminator-daily`, 03:30 America/Los_Angeles | `trope-vocab-digest-weekly`, Mondays 08:15 |
| Timeout | 2 h | 10 min |

Both: one task, `--max-retries 0`, 1 vCPU, 1 GiB, unbuffered. The only new grant: the
scheduler SA `style-vocab-scheduler@` gets `roles/run.jobsExecutor` on these two jobs.
deploy.yml moves both to each verified image (skipped while they do not exist).

```bash
gcloud run jobs execute trope-vocab-discriminator --region=us-central1 --wait \
  --args=-u,-m,agentic_librarian.etl.trope_vocabulary,run,--dry-run
gcloud run jobs execute trope-vocab-discriminator --region=us-central1 --wait \
  --args=-u,-m,agentic_librarian.etl.trope_vocabulary,trial,--existing,20
gcloud run jobs execute trope-vocab-digest --region=us-central1 --wait \
  --args=-u,-m,agentic_librarian.etl.trope_vocabulary,digest,--dry-run
gcloud scheduler jobs resume trope-vocab-discriminator-daily --location=us-central1
gcloud scheduler jobs resume trope-vocab-digest-weekly --location=us-central1
```

**Digest windows** are the style digest's: each covers the decisions since the end of the
last digest that was sent; a failed send records nothing; a week with no decision sends
nothing. It is its own email ("Shelfwright tropes: weekly digest") and its own record.

## §8 Rollback

Pause both triggers. Proposed tropes stay invisible (new books keep proposing). To make every
waiting trope visible without a discriminator, the owner accepts them by hand (`decide ...
accept`). As a last resort: redeploy the previous image FIRST (it runs on the migrated
schema), then downgrade the migration (§2; in that order, because this code needs the status
column). Accepted tropes are undone with `remove`; the decisions log keeps the history.
