# Runbook: switch the new cycle on in production (GH #360, GH #347)

Operator-run, plain WSL shell with `gcloud` and `gh` signed in. It changes what production's chat
does, so **the owner runs or approves each step**. Nothing here was run when it was written: the
commands are standard `gh` and `gcloud` ones, written without a rehearsal. Read each before
running it and stop at the first output that is not what the step expects.

```bash
export REPO=jaydee829/shelfwright SERVICE=librarian-api REGION=us-central1
```

## 0. Before you start

- **What turns on.** Two switches, both read when the agents are built:
  - `CHAT_IDEAS=on` (ADR-122, ADR-124): the Librarian has one tool for finding books, `find_books`, in the place of
    the Analyst and the candidate search, and code runs its steps: the Analyst's ideas, the catalog, one grounded web
    request an idea, and a look-up of what the web named.
  - `CHAT_CYCLE_CRITIC=on` (ADR-130, ADR-133): code has the Critic check and rank every set of books `find_books`
    hands over, and the Librarian no longer holds the Critic as a tool. It does nothing without `CHAT_IDEAS`.
- **What was measured** is `evals/configs/ideas-critic.toml` against `series-order.toml` (what production ran before),
  in `key_facts.md`, "Measuring the Critic's step and the finding scouts". Production passes both switches from repo
  Variables of the same names (`deploy.yml`, `off` when unset), so switching on is two Variables and a deploy. The
  models the eval pinned are the app's defaults, which production does not override (the PR that added the
  Variables, GH #360, has the table).
- **What stays off:** `CHAT_FINDING_SCOUTS` (ADR-131). It is not in `deploy.yml` and must stay unset until its
  conditions are met (`key_facts.md`, "The finding scouts").
- **What to expect it to cost.** About $0.10 to $0.11 a turn that searches once, Critic included, by the eval's
  estimate ($0.114 a talking step; the old cycle's was $0.049). Most of it is the grounded web searches: three web
  requests a search, each charged as two searches at least, so six or more grounded searches a `find_books`. Gemini
  3+ grounded searches are free up to 5,000 a month, then $14 per 1,000 (`key_facts.md`). A turn that searches twice
  costs about $0.11 more.
- **The limits to watch:**
  - **Hardcover**: 60 requests a minute and 5,000 a day for the app's key, shared by every reader and by the
    enrichment queue. A search makes 6 to 9 as a rule (2 or 3 a look-up of a book the catalog lacks), so a handful
    of readers searching in the same minute can reach it. The eval ran one case at a time for that reason.
  - **The database pool**: 5 connections plus 2 overflow per instance (`db/session.py`), and a search opens up to
    five sessions. Two searches at once on one instance can use the pool up; `--max-instances=2`.
  - **Time**: a search 30 s at most, 37 with the Critic, a turn's two searches 56 (`ideas/cycle.py`, `Limits`); far
    under Cloud Run's 300 s.

## 1. Switch on

```bash
gh variable set CHAT_IDEAS --body on --repo "$REPO"
gh variable set CHAT_CYCLE_CRITIC --body on --repo "$REPO"
gh variable list --repo "$REPO" | grep '^CHAT_'
# expect: CHAT_CYCLE_CRITIC on, CHAT_IDEAS on, beside CHAT_READER_PROFILE and CHAT_SERIES_ORDER as they were
gh workflow run deploy.yml --ref main --repo "$REPO"
gh run list --workflow deploy.yml --repo "$REPO" --limit 1
gh run watch <the run id> --repo "$REPO"
```

A Variable changes nothing until a deploy: `--set-env-vars` is written at deploy time. Set both before starting the
deploy, or the revision gets one without the other (the Critic's alone changes nothing; the ideas alone run without
the Critic, which the eval did not measure as production's candidate).

## 2. Read back

```bash
REV=$(gcloud run services describe "$SERVICE" --region "$REGION" --format 'value(status.latestReadyRevisionName)')
gcloud run revisions describe "$REV" --region "$REGION" --format json \
  | jq -r '.spec.containers[0].env[] | select(.name | startswith("CHAT_")) | "\(.name)=\(.value)"'
# expect: CHAT_IDEAS=on and CHAT_CYCLE_CRITIC=on; CHAT_READER_PROFILE and CHAT_SERIES_ORDER as before; no CHAT_FINDING_SCOUTS
```

- **Health**: the deploy run's step "Live smoke test (/health + auth enforcement)" is green: `/health` answered 200 on
  the new revision and `/api/history` 401 without a sign-in. A red smoke rolls back by itself (the job's last step).
- **The first chat turn that asks for books** writes one `find_books` line a search (`core/search_log.py`; counts and
  seconds, no reader's text). Its `critic` field shows the Critic ran:

```bash
gcloud logging read "resource.type=\"cloud_run_revision\" AND resource.labels.revision_name=\"$REV\" AND jsonPayload.message=\"find_books\"" \
  --freshness=1h --limit=5 --format json | jq '.[].jsonPayload | {seconds, critic, late, failed}'
```

- **Errors and 5xx for the revision** (expect none new; compare with the revision before):

```bash
gcloud logging read "resource.type=\"cloud_run_revision\" AND resource.labels.revision_name=\"$REV\" AND severity>=ERROR" \
  --freshness=1h --limit=20 --format 'value(timestamp,severity,jsonPayload.message)'
gcloud logging read "resource.type=\"cloud_run_revision\" AND resource.labels.revision_name=\"$REV\" AND httpRequest.status>=500" \
  --freshness=1h --limit=20 --format 'value(timestamp,httpRequest.status,httpRequest.requestUrl)'
```

- **Over the next days**: Hardcover refusals (`scout_request_failed` lines of kind `rate_limited`), grounded searches against
  the month's free 5,000, and the cost per turn against the estimate above. The alert policies
  (`monitoring-alerts.md`) watch 5xx, memory and Hardcover; none watches the cost per turn.

## 3. Roll back

```bash
gh variable set CHAT_IDEAS --body off --repo "$REPO"
gh variable set CHAT_CYCLE_CRITIC --body off --repo "$REPO"
gh workflow run deploy.yml --ref main --repo "$REPO"
```

Then read back as in section 2: both `off`, smoke green, and no `find_books` line from the new revision. For a faster stop than a deploy, route traffic to the revision before the switch-on (`rollback.md`,
section 2); the next deploy then needs both Variables `off`, or it brings the new cycle back.
