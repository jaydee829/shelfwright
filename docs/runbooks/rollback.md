# Runbook: rollback and restore (GH #114, ADR-067)

Operator-run, plain WSL shell with `gcloud` signed in. Two different things can be rolled
back, and they are independent:

- **Code** (section 2): route traffic to an earlier Cloud Run revision. Seconds, reversible.
- **Data** (section 5): restore Cloud SQL from a backup or to a point in time. Minutes to
  an hour, loses writes. Almost never the right first move.

Commands were taken from the Cloud Run and Cloud SQL documentation on 2026-12-09
(<https://cloud.google.com/run/docs/rollouts-rollbacks-traffic-migration>,
<https://cloud.google.com/run/docs/managing/revisions>,
<https://cloud.google.com/sql/docs/postgres/backup-recovery/restoring>,
<https://cloud.google.com/sql/docs/postgres/backup-recovery/pitr>). The supporting commands that those pages do not cover (pausing a queue, an on-demand
backup, `alembic`) are standard but were written without a lookup. **None of this has been
rehearsed against prod.** Section 6 lists the rehearsal worth doing once.

```bash
export SERVICE=librarian-api REGION=us-central1
```

## 1. See what is deployed

```bash
# Revisions, newest first. Names look like librarian-api-00123-abc.
gcloud run revisions list --service "$SERVICE" --region "$REGION" --limit 10

# Which revision gets traffic (look at the `traffic:` block; `latestRevision: true` means
# "follow the newest", a `revisionName` with percent 100 means "pinned").
gcloud run services describe "$SERVICE" --region "$REGION" --format export | sed -n '/^  traffic:/,$p'

# Which commit a revision runs: image tags are git SHAs.
gcloud run revisions describe REVISION --region "$REGION" --format 'value(spec.containers[0].image)'
```

Cloud Run keeps old revisions (up to 1000 per service) and their images stay in Artifact
Registry, so any recent revision can serve again.

## 2. Roll back the code

```bash
gcloud run services update-traffic "$SERVICE" --region "$REGION" --to-revisions PREVIOUS_REVISION=100
```

Then check it took effect:

```bash
curl -sS -m 60 -o /dev/null -w '%{http_code}\n' https://shelfwright.app/health   # 200
```

What this does and does not do:

- It takes effect immediately and Cloud Run does **not** re-check the old revision first
  ("does not re-run deployment health checks", per the doc). If the old revision cannot
  start any more, you have moved the outage, not fixed it. The `curl` above is the check.
- A revision is the image **plus** its environment variables and secret references, so the
  old configuration comes back too. Secrets referenced as `:latest` are read when an
  instance starts, so a secret you rotated since stays rotated.
- The SPA is served from the image: the UI rolls back with the API. Browser tabs opened on
  the newer build keep its JavaScript until reloaded.
- The database is untouched. See section 3 before rolling back across a migration.
- Tasks already in the Cloud Tasks queues stay there and will be delivered to the old
  code. If the newer code enqueued a task type the old code has no route for, those attempts
  fail (404) until you roll forward; `tasks-attempt-failures` will say so.

### After a rollback traffic is pinned

"If you ... assigned traffic to a previous revision, all subsequent deployments use that
traffic split pattern going forward" (Cloud Run doc). `deploy.yml` handles this: its "Route
traffic to the new revision" step runs `update-traffic --to-latest` after every successful
deploy, so **the next deploy releases the pin**. Consequences:

- While rolled back, any merge that triggers a deploy puts `main` back in front of users.
  Revert the bad commit on `main` first (or `gh workflow disable deploy.yml` until the fix
  is ready, and `gh workflow enable deploy.yml` after).
- To release the pin by hand (e.g. the newest revision turned out fine):

  ```bash
  gcloud run services update-traffic "$SERVICE" --region "$REGION" --to-latest
  ```

## 3. Rollback and migrations (ADR-058)

Migrations are run by hand **before** the merge that needs them
(`lift1-multi-user-rollout.md` section 3). The startup guard compares the database's
`alembic_version` with the image's migration head:

| Database vs. the revision that is starting | Guard | Meaning for rollback |
|---|---|---|
| equal | starts | normal |
| database **ahead** (its version is unknown to this image) | warns, starts | rolling the code back after a migration ran **works at startup** |
| database **behind** (a known, older version) | refuses to start | a revision that needs a migration cannot serve before the migration ran |
| database unreachable | warns, starts | cold starts survive a database blip |

So "the database is ahead of the code" is tolerated and "behind" is not. That makes a code
rollback startable, but not automatically *correct*:

- **Safe**: the migration only added things (a table, a nullable column, an index). The
  old code never looks at them. Every migration is already required to be like this,
  because between `alembic upgrade head` and the merge the old revision serves against the
  new schema anyway.
- **Not safe**: the migration removed or renamed something the old code reads, added a
  `NOT NULL` column without a default, or tightened a constraint the old code violates. The
  old revision starts and then fails on those queries. Options, in order of preference:
  fix forward; or downgrade that one migration (`alembic downgrade -1`, same docker-wrapped
  invocation as the upgrade) **after** traffic is on the old revision and only if its
  downgrade is known to be lossless.
- **Do not downgrade the database as part of a routine code rollback.** Leaving it ahead is
  the designed state. A downgrade while the newer revision still has traffic makes that
  revision's next cold start fail the guard.
- Rolling back **more than one** revision can cross several migrations; the additive rule
  is only checked one step at a time. Read the migrations in between
  (`git log --oneline OLD_SHA..NEW_SHA -- alembic/versions`).
- Emergency bypass, for deploying the fix for a bad migration: `MIGRATION_GUARD=off` as an
  env var on that one deploy. Remove it afterwards.

<a id="failure-points"></a>
## 4. What `deploy.yml` does at each failure point

A deploy is triggered by a merge to `main` touching code, the lock, the Dockerfile or the
workflow, or by hand from the Actions tab.

| # | What fails | State of prod | What you do |
|---|---|---|---|
| 1 | Anything before "Push image": missing repo Variable, stale `uv.lock`, a test, the image build, the in-runner smoke, GCP auth | Unchanged. Nothing reached GCP. | Fix on a branch, merge again (or re-run the job if it was a flake). |
| 2 | "Push image" | Unchanged. | Re-run. |
| 3 | "Deploy to Cloud Run": the new revision never becomes ready (migration guard, crash on import, a `--set-secrets` entry that does not exist, cold start over the startup timeout) | **Unchanged and still serving.** Cloud Run only moves traffic to a revision that became ready. The failed revision stays in the list with no traffic. The `run-revision-failed` alert emails. | Read that revision's logs. Guard: run the migration, then re-run the workflow. Nothing to roll back. |
| 4 | "Route traffic to the new revision" (`update-traffic --to-latest`) | The new revision is ready. If traffic was following the newest revision (the normal case) it is **already serving, unverified**; if traffic was pinned by an earlier rollback, the old revision is still serving. No rollback happens. The last step adds an error saying the deploy was not verified. | Section 1 to see which it is, then the two smoke `curl`s by hand; `--to-latest` by hand if still pinned. |
| 5 | "Mint identity token" | New revision is live and **unverified**. No rollback happens (a token failure says nothing about the revision); the last step adds an error saying so. | Run the two smoke `curl`s from the workflow by hand, or re-run the job. |
| 6 | "Live smoke test": the revision is ready but `/health` fails or `/api/history` does not answer 401, three attempts each | Before this change: the broken revision kept 100% of traffic and the job was red. **Now: the last step routes 100% back to the revision recorded before the deploy, then probes `/health` on it**; the job is still red and names the serving revision. Traffic stays pinned (section 2). | Read the failed revision's logs, fix forward, merge. If the step reports **ROLLBACK FAILED**, "no single previous revision was recorded" or "does not answer /health either", do section 2 by hand now. |
| 7 | Nothing fails, but the release is broken in a way the smoke cannot see (it checks only liveness and that auth is enforced - no database, no real user flow) | Broken revision serving. | This is what the alerts are for (`run-5xx-ratio`, `uptime-health`). Section 2 by hand. |
| 8 | The job is cancelled or hits its 20-minute timeout mid-deploy | Depends on where; steps after the cancellation, including the rollback, do not run. | Section 1 to see the state, then decide. |

The automatic rollback in row 6 is deliberately narrow: only a deployed revision that fails
its smoke. It never touches the database, and it cannot help with row 7.

### Known limits of the automatic rollback

These were checked by reasoning and by running the last step's script against stub
`gcloud`/`curl` (`test/unit/test_deploy_rollback_wiring.py`); none has happened in prod.

- **No target recorded.** The target is "the one revision serving 100% before the deploy".
  If traffic was split between revisions, or the lookup failed, there is none: the workflow
  prints a warning at the start, and on a failed smoke it refuses to guess and leaves the
  failed revision serving. Traffic pinned to one old revision is fine - that revision is the
  target.
- **The rollback command can fail** (permissions, an API error). The step then says
  ROLLBACK FAILED and the failed revision keeps serving.
- **The target is only probed after traffic has moved.** Cloud Run does not verify a rollback
  target. The step probes `/health` afterwards and reports "probably DOWN" if it does not
  answer; it cannot undo that.
- **A migration that already ran is not a problem for the target.** Migrations are applied
  before the merge, so the recorded revision was serving against the current schema until
  the moment of the deploy, and the guard lets it cold-start with the database ahead. The
  exception is a migration applied by hand *during* the deploy that the old code cannot
  live with (section 3).
- **A flaky revision can pass.** Each probe gets three attempts so one transient error does
  not roll back a good deploy; a revision that fails two requests in three still goes green.
- **A re-run after a rollback serves the failed revision again** for the length of the smoke:
  if nothing changed, the re-run creates no new revision, `--to-latest` points traffic at the
  one that failed, and the smoke (and rollback) repeat.
- **It cannot turn the job green.** The step runs only after a failure, nothing in the job
  uses `continue-on-error`, and every path through it leaves an error annotation.
- **Cancelling the run or hitting the timeout skips it** (row 8).
- **The first run is the merge of this change itself.** That deploy ships the same
  application code as the revision before it, so a mistake in the new steps shows up as a
  red job, not as a broken site.

## 5. Restore the database

Backups: automated nightly at 09:00 UTC, plus point-in-time recovery from write-ahead logs
(enabled 2026-07-12, `infra/02-cloudsql.sh`). Instance: `librarian-sql`.

First decide what you are recovering from:

- **A bad deploy** - not a database problem. Section 2.
- **A bad migration or a destructive script** - you want the state from just before it.
  Use point-in-time recovery (5b) into a **new** instance and copy back what you need.
- **The instance itself is lost or corrupt** - restore the latest backup (5a) or PITR.

Before either: stop writes so nothing lands in a database you are about to replace.

```bash
gcloud tasks queues pause librarian-enrich --location "$REGION"
gcloud tasks queues pause librarian-import --location "$REGION"
```

Users can still write through the app; there is no maintenance mode. For a same-instance
restore (5a) that window is short. Say so in the announcement rather than improvising a
way to take the service down.

### 5a. Restore a backup onto the same instance

```bash
gcloud sql backups list --instance=librarian-sql          # note the ID and its time
gcloud sql backups restore BACKUP_ID --restore-instance=librarian-sql
```

This **overwrites all current data on the instance, including its point-in-time-recovery
logs** - after it, you can no longer recover to a moment between that backup and now. Take
an on-demand backup first if the current state has any value:
`gcloud sql backups create --instance=librarian-sql`. Everything written since the chosen
backup is lost (up to 24 hours with nightly backups).

The app reconnects on its own (`pool_pre_ping`); the connection name, user, password and
therefore the `librarian-db-url` secret are unchanged.

### 5b. Point-in-time recovery (always into a new instance)

"A point-in-time recovery always creates a new instance; you cannot perform a PITR to an
existing instance."

```bash
# Timestamp in UTC, RFC 3339. Pick the last moment the data was good.
gcloud sql instances clone librarian-sql librarian-sql-pitr --point-in-time '2026-12-09T16:19:00.094Z'
```

This costs a second instance (about the same monthly rate as the first, pro-rated) until
you delete it. Then either:

- **Copy back selectively** (a table was damaged, the rest is fine): connect to
  `librarian-sql-pitr` through the Cloud SQL proxy, `pg_dump` the affected tables, load
  them into `librarian-sql`. Keeps everything written elsewhere since.
- **Switch the app to the clone** (the original is beyond repair). The clone has a new
  connection name, and three things hold the old one:
  1. Secret `librarian-db-url` (the unix-socket path contains the connection name): add a
     new version with the clone's connection name
     (`gcloud sql instances describe librarian-sql-pitr --format='value(connectionName)'`).
     Users and passwords are copied by the clone.
  2. GitHub repo Variable `GCP_CLOUDSQL_CONNECTION` (used by `--add-cloudsql-instances`).
  3. Then run the deploy workflow by hand so a new revision picks both up.
  Re-enable backups and PITR on the clone if `gcloud sql instances describe` shows them
  off (`infra/02-cloudsql.sh` has the `patch` command), and point `SQL_INSTANCE` in
  `infra/00-config.sh` at it.

If the error says "The timestamp for point-in-time recovery is after the latest recovery
time", pick an earlier timestamp.

### After any restore

1. `alembic current` against the restored database (docker-wrapped as in
   `lift1-multi-user-rollout.md`). A restore can put the schema **behind** the serving
   code; the guard then fails the next cold start. Run `alembic upgrade head` before
   resuming.
2. Resume the queues (`gcloud tasks queues resume ...`). Tasks that refer to rows which no
   longer exist answer 404 and are retried until the queue's attempt limit; purge them if
   they are noisy (`gcloud tasks queues purge QUEUE --location "$REGION"` drops **all**
   waiting tasks in that queue).
3. Tell users what window of changes was lost.

## 6. Rehearse once

Worth an hour before it is needed, on a quiet evening:

1. `gcloud run services update-traffic ... --to-revisions PREVIOUS=100`, `curl /health`,
   then `--to-latest`. Proves section 2 and that the old revision still starts.
2. `gcloud sql instances clone librarian-sql librarian-sql-rehearsal --point-in-time '<10 minutes ago>'`,
   connect, count rows in `works`, then `gcloud sql instances delete librarian-sql-rehearsal`.
   Proves PITR is really on and how long it takes.

Record the timings here when done.
