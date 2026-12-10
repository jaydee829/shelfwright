# Runbook: To Read list rollout (GH #160, #129, ADR-070)

Operator-run. Replaces the Picks tab with the To Read list. One migration
(`e5f6a7b8c9d0`) creates `to_read`, adds six nullable columns for the two follow-up PRs,
and copies every active pick onto its reader's list. Nothing existing is updated or
deleted.

**Where each step runs:** same contexts as `lift1-multi-user-rollout.md`: gcloud and the
Cloud SQL proxy in a plain WSL shell at `~/agentic_librarian`; alembic docker-wrapped.

## §0 Order of operations (read first)

**Migrate BEFORE merging.** The startup migration guard (ADR-058) refuses to start a
revision whose migration head is ahead of the database, so merging first makes the
auto-deploy fail (safely: traffic stays on the old revision, but it fails).

1. §1 back up → 2. §2 migrate prod → 3. §3 verify → 4. §4 merge the PR (auto-deploys) →
   5. §5 post-deploy check.

**Do §2 through §4 in one sitting.** Between the migration and the deploy the OLD code is
still serving, and it knows nothing about `to_read`: a pick the Librarian files in that
window is not on the new list, and a pick resolved in that window stays on it. Minutes are
fine; a day is not. §5 measures exactly this drift and says what to do about it.

> **One migration head.** This revision has `down_revision = d4e5f6a7b8c9`, which is what
> prod is at (2026-12-10). If another PR with a migration merges first, re-point this one
> at the new head before migrating: two heads make `alembic upgrade head` and the guard
> fail loudly. Known parked branch with its own migration: payments
> (`b2c3d4e5f6a7`, `down_revision = a1b2c3d4e5f6`), which must be re-pointed before it is
> ever revived.

## §1 Back up

```bash
gcloud sql backups create --instance=librarian-sql --description="pre to_read (#160)"
gcloud sql backups list --instance=librarian-sql --limit=3   # the new one is SUCCESSFUL
```

Nightly backups and point-in-time recovery also exist; this one is cheap insurance with a
name you can find.

## §2 Migrate prod

Follow `lift1-multi-user-rollout.md` §3 steps 1 and 2 to start the proxy and export
`PROD_DB_URL`, with this branch checked out in `~/agentic_librarian`
(`git fetch && git checkout feat/to-read-list && git pull`). Then:

```bash
# Before: note what prod is at and how many active picks exist.
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); print("alembic:", c.execute(text("SELECT version_num FROM alembic_version")).scalar()); print("suggestions:", c.execute(text("SELECT count(*) FROM suggestions")).scalar()); print("active picks:", c.execute(text("SELECT count(*) FROM suggestions WHERE status = :s"), {"s": "Suggested"}).scalar()); c.close()'
# expect: alembic: d4e5f6a7b8c9. Write down the two counts.

# Upgrade (no stamp step: prod is already stamped).
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest alembic upgrade head
```

The migration is one transaction: it either lands whole or not at all. It waits at most
5 seconds for its table locks; if it stops with `canceling statement due to lock timeout`,
nothing changed — run the same command again. The live (old)
revision keeps serving throughout: its guard sees a newer revision it does not know and
continues (ADR-058 "DB ahead"), and it ignores the new table and columns.

## §3 Verify the migration

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c '
from sqlalchemy import create_engine, text
from agentic_librarian.db.session import resolve_database_url
c = create_engine(resolve_database_url()).connect()
q = lambda sql: c.execute(text(sql)).scalar()
print("alembic:", q("SELECT version_num FROM alembic_version"))
print("suggestions:", q("SELECT count(*) FROM suggestions"))
print("active picks:", q("SELECT count(*) FROM suggestions WHERE status = $$Suggested$$"))
print("active to_read:", q("SELECT count(*) FROM to_read WHERE state IN ($$saved$$, $$reading$$)"))
print("to_read total:", q("SELECT count(*) FROM to_read"))
print("users whose counts differ:", q("""
  SELECT count(*) FROM
    (SELECT user_id, count(*) AS n FROM suggestions WHERE status = $$Suggested$$ GROUP BY user_id) s
    FULL JOIN
    (SELECT user_id, count(*) AS n FROM to_read WHERE state IN ($$saved$$, $$reading$$) GROUP BY user_id) t
    USING (user_id)
  WHERE s.n IS DISTINCT FROM t.n"""))
print("by source/state:", c.execute(text("SELECT source, state, count(*) FROM to_read GROUP BY 1, 2 ORDER BY 1, 2")).all())
c.close()'
```

Pass:

- `alembic: e5f6a7b8c9d0`
- `suggestions:` the same number as in §2 (no suggestion was added or removed)
- `active to_read` = `active picks` = `to_read total`
- `users whose counts differ: 0` (every reader has exactly as many books on the list as
  they had active picks)
- `by source/state` shows only `chat/saved`, `import/saved` and `import/reading`

If the per-user check is not 0 a moment after migrating, stop and do not merge: the copy
did not do what the tests say it does. (If you ran §3 late, a nonzero number can be the §0
window drift instead; §5's query tells the two apart.)

## §4 Merge and deploy

Merge the PR. The deploy needs no new env vars or secrets. Watch it:

```bash
gh run watch --repo jaydee829/shelfwright   # pick the deploy run; wait for green
```

Then, signed in at https://shelfwright.app:

1. The third tab says **To Read** and lists what Picks listed. Imported books say
   "Imported"; books that were on a currently-reading shelf are under **Reading now**.
2. Old address `https://shelfwright.app/recommendations` lands on To Read.
3. On a throwaway book: **Add a book** → **Start reading** (pick a format) → it appears
   first in **History** as "In progress" → **Finished** → it is a normal history row.
   Delete that history row afterwards from its ⋮ menu.
4. **Remove** a book, then **Undo**: it comes back.

## §5 Post-deploy: measure the window drift

Read-only. Run once the new revision is serving:

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c '
from sqlalchemy import create_engine, text
from agentic_librarian.db.session import resolve_database_url
c = create_engine(resolve_database_url()).connect()
print("picks filed in the window (Suggested, not on the list):", c.execute(text("""
  SELECT s.id, s.user_id, s.work_id, s.suggested_at FROM suggestions s
  WHERE s.status = $$Suggested$$ AND NOT EXISTS (
    SELECT 1 FROM to_read t WHERE t.user_id = s.user_id AND t.work_id = s.work_id
      AND t.state IN ($$saved$$, $$reading$$))
  ORDER BY s.suggested_at""")).all())
print("picks resolved in the window (on the list, pick no longer Suggested):", c.execute(text("""
  SELECT t.id, t.user_id, t.work_id, s.status FROM to_read t
  JOIN suggestions s ON s.id = t.suggestion_id
  WHERE t.state IN ($$saved$$, $$reading$$) AND s.status <> $$Suggested$$
    AND t.updated_at = t.created_at AND t.created_at = s.suggested_at
  ORDER BY t.created_at""")).all())
c.close()'
```

Both lists empty is the expected result when §2 through §4 took minutes.

What a non-empty list means, and what NOT to do:

- **First list** (a pick the old code filed after the copy): the book is not on the
  reader's list, and the Librarian will not re-offer it while the pick stays 'Suggested'.
  It heals itself if the Librarian pitches the book again. Otherwise it needs a one-row
  insert per pick.
- **Second list** (a pick the old code resolved after the copy): the book is still on the
  reader's list although they dismissed, removed or read it in the window. The reader can
  remove it themselves.
- The second list is only what the migration made and nobody has touched since: copied
  rows carry the pick's own `suggested_at` as both timestamps, and `updated_at` moves on
  every transition.

Do not hand-edit prod from this runbook. Send the two lists to a Claude session with this
file: the repair is a handful of rows, and it gets a dry-run listing the exact ids and
your approval first, like every other prod backfill.

## Rollback

- **Before §4 (migrated, not merged):** `alembic downgrade d4e5f6a7b8c9` (same docker
  wrapper as the upgrade) drops `to_read` and the six columns. `suggestions` is exactly as
  it was, so nothing is lost: the old code never wrote to the new table.
- **After §4:** roll the service back to the previous revision (`docs/runbooks/rollback.md`),
  and leave the database alone. The old code runs fine on the new schema. Do NOT downgrade
  the database after readers have used the new tab: books they added, started or imported
  since exist only in `to_read`, and a downgrade deletes them. On the old revision the
  Picks tab shows 'Suggested' suggestions again, so it will not show those newer books
  until the new revision is back.
- **Restoring the backup** from §1 is the last resort and loses everything written since.

## Operator tooling against a database that has not been migrated

`scripts/clean_catalog.py --merge-works` / `--merge-works-apply` from this branch still run
against a database at `d4e5f6a7b8c9` (they skip `to_read` and load suggestions with the old
columns only; `test_works_merge_to_read.py` runs them on the downgraded schema). The API
itself does not: it refuses to start until the migration has run, which is the point of §0.
