# Runbook: easy rating rollout (GH #334, ADR-121)

Operator-run, once. One migration, `a3b4c5d6e7f8`: one nullable column,
`reading_history.rating_skipped_at`. No row is read, written or moved.

> **NOT EXECUTED against any database but CI's test database.** There the migration chain runs
> from an empty database, the migrated schema is compared with the models, and
> `test_unrated_books_db.py` runs the statements. Nobody has run a command below against prod.
> Stop at the first output that is not what the step expects.

## Order: the migration runs FIRST

**A1 back up, A2 migrate prod, A3 verify, A4 merge (auto-deploys), A5 check.** The owner's go-ahead
is needed for A1, A2 and A4 each.

- **Merging before the migration does not break the app, but the deploy fails:** the new code writes
  the column, so its startup guard (ADR-058) refuses a database without it, and traffic stays on the
  old revision. Do A2, then run the deploy again.
- **After the migration the old code runs unchanged** on a column it never reads. There is no hurry
  between A2 and A4.

> **One migration head.** `down_revision = f2a3b4c5d6e7`. A2 prints what prod is at; if it is not
> `f2a3b4c5d6e7`, stop. If another PR with a migration merges first, re-point this one at the new head.

**A1. Back up.**

```bash
gcloud sql backups create --instance=librarian-sql --description="pre easy rating (#334)"
gcloud sql backups list --instance=librarian-sql --limit=3   # the new one is SUCCESSFUL
```

**A2. Migrate prod** (proxy and `PROD_DB_URL` as `lift1-multi-user-rollout.md` §3 steps 1 and 2, this
branch checked out: `git fetch && git checkout feat/334-easy-rating && git pull`):

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); print("alembic:", c.execute(text("SELECT version_num FROM alembic_version")).scalar()); print("reads:", c.execute(text("SELECT count(*) FROM reading_history")).scalar(), "rated:", c.execute(text("SELECT count(user_rating) FROM reading_history")).scalar()); c.close()'
# expect: alembic: f2a3b4c5d6e7. Write down the two counts.
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest alembic upgrade head
```

One transaction. Adding a nullable column without a default changes the catalog only, not the rows. It
needs a brief exclusive lock on `reading_history`, which every page reads, and waits at most 5 seconds
for it; on `canceling statement due to lock timeout` nothing changed: run it again.

**A3. Verify.**

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); q = lambda sql: c.execute(text(sql)).scalar(); print("alembic:", q("SELECT version_num FROM alembic_version")); print("reads:", q("SELECT count(*) FROM reading_history"), "rated:", q("SELECT count(user_rating) FROM reading_history")); print("skipped:", q("SELECT count(*) FROM reading_history WHERE rating_skipped_at IS NOT NULL")); c.close()'
```

Pass: `alembic: a3b4c5d6e7f8`; the two counts as in A2 (reads logged since can only add); `skipped: 0`.

**A4. Merge the PR** and watch the deploy: `gh run watch --repo jaydee829/shelfwright`. No new
environment variable or secret. Return the clone to `main` (`git checkout main && git pull`).

**A5. Check**, signed in at https://shelfwright.app:

1. History shows five stars in each row, and, with five or more books without a rating, the line
   "N books have no rating." above the books.
2. Tap a star on one book: "Saved" with **Undo**. Press **Undo**: the row is as it was.
3. **Rate past books** opens the rating screen with the newest unrated book. Press **Done**.

## Undo

- **The code:** `rollback.md`. The old revision runs on the migrated database; ratings given meanwhile
  are ordinary ratings and stay.
- **The column:** `alembic downgrade f2a3b4c5d6e7`, from a checkout that has the migration file and only
  when the old code is serving. Every skip is lost, so skipped books come up again if the feature
  returns. No rating is touched. The owner's decision for that specific action.

## Local databases

A dev database and the eval's template and run databases need `alembic upgrade head` (or, for the
eval, a new restore of its template, which migrates to head): code from this PR on writes the column
whenever it logs a read.
