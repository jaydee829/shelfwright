# Runbook: the reason of a Not for me (GH #372 slice 1, ADR-138)

Operator-run, once. One migration, `c5d6e7f8a9b0`: two nullable columns on `suggestions`
(`dismiss_reason`, `dismiss_about`) and four CHECK constraints on them. No row is read, written or moved.

> **NOT EXECUTED against any database but CI's test database.** There the migration chain runs from an
> empty database, the migrated schema is compared with the models, `test_dismiss_reason_db.py` runs the
> statements and the CHECKs, and takes the migration back down and up again. Nobody has run a command
> below against prod. Stop at the first output that is not what the step expects.

## Order: the migration runs FIRST

**A1 back up, A2 migrate prod, A3 verify, A4 merge (auto-deploys), A5 check.** The owner's go-ahead is
needed for A1, A2 and A4 each.

- **Merging before the migration does not break the app, but the deploy fails:** every new pitch row names
  the new columns, so the startup guard (ADR-058) refuses a database without them and traffic stays on the
  old revision. Do A2, then run the deploy again.
- **After the migration the old code runs unchanged:** it never reads the columns, and no row can hold a
  reason before the new code is serving, so its status changes never meet the CHECKs. No hurry between A2
  and A4.

> **One migration head.** `down_revision = a3b4c5d6e7f8`. A2 prints what prod is at; if it is not
> `a3b4c5d6e7f8`, stop. If another PR with a migration merges first (PR #402's `b4c5d6e7f8a9`), re-point
> this one at the new head and update this line.

**A1. Back up.**

```bash
gcloud sql backups create --instance=librarian-sql --description="pre Not for me reason (#372)"
gcloud sql backups list --instance=librarian-sql --limit=3   # the new one is SUCCESSFUL
```

**A2. Migrate prod** (proxy and `PROD_DB_URL` as `lift1-multi-user-rollout.md` §3, this branch checked out:
`git fetch && git checkout feat/372-reason-store && git pull`):

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); q = lambda sql: c.execute(text(sql)).scalar(); print("alembic:", q("SELECT version_num FROM alembic_version")); print("pitches:", q("SELECT count(*) FROM suggestions"), "dismissed:", q("SELECT count(*) FROM suggestions WHERE status = '"'"'Dismissed'"'"'")); c.close()'
# expect: alembic: a3b4c5d6e7f8. Write down the two counts.
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest alembic upgrade head
```

One transaction. The columns change the catalog only; each ADD CONSTRAINT scans `suggestions` once (a few
hundred rows, all NULL in the new columns, so all pass). It needs a brief exclusive lock on `suggestions`,
which every chat turn reads, and waits at most 5 seconds for it; on `canceling statement due to lock
timeout` nothing changed: run it again.

**A3. Verify.**

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); q = lambda sql: c.execute(text(sql)).scalar(); print("alembic:", q("SELECT version_num FROM alembic_version")); print("pitches:", q("SELECT count(*) FROM suggestions"), "dismissed:", q("SELECT count(*) FROM suggestions WHERE status = '"'"'Dismissed'"'"'")); print("with reason:", q("SELECT count(*) FROM suggestions WHERE dismiss_reason IS NOT NULL OR dismiss_about IS NOT NULL")); print("checks:", sorted(r[0] for r in c.execute(text("SELECT conname FROM pg_constraint WHERE conrelid = '"'"'suggestions'"'"'::regclass AND contype = '"'"'c'"'"'")))); c.close()'
```

Pass: `alembic: c5d6e7f8a9b0`; the two counts as in A2 (pitches made since can only add); `with reason: 0`;
`checks:` lists `ck_suggestions_dismiss_about_shape`, `ck_suggestions_dismiss_about_with_one_thing`,
`ck_suggestions_dismiss_reason` and `ck_suggestions_dismiss_reason_only_dismissed`.

**A4. Merge the PR** and watch the deploy: `gh run watch --repo jaydee829/shelfwright`. No new environment
variable or secret. Return the clone to `main` (`git checkout main && git pull`).

**A5. Check**, signed in at https://shelfwright.app. Nothing on screen changes in this slice: in the chat,
tap **Not for me** on a book row, then **Undo**; both work as before. (The reason is given by the card of
slice 2.)

## Undo

- **The code:** `rollback.md`. The old revision runs on the migrated database.
- **The columns:** `alembic downgrade a3b4c5d6e7f8`, from a checkout that has the migration file and only
  when the old code is serving. Every reason is lost; every Not for me stays. The owner's decision for that
  specific action.

## Local databases

A dev database and the eval's template and run databases need `alembic upgrade head` (or, for the eval, a
new restore of its template, which migrates to head): code from this PR on names the columns whenever it
records a pitch.
