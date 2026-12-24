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
print("imported picks resolved in the window, or to review (finding, to_read id, work, state, candidate pick ids, their statuses):", c.execute(text("""
  SELECT CASE WHEN count(*) = 1 THEN $$resolved$$ ELSE $$review$$ END AS finding,
         t.id AS to_read_id, t.work_id, t.state,
         array_agg(s.id ORDER BY s.id) AS candidate_suggestion_ids,
         array_agg(s.status ORDER BY s.id) AS candidate_statuses
  FROM to_read t
  JOIN suggestions s ON s.user_id = t.user_id AND s.work_id = t.work_id
    AND s.suggested_at = t.created_at
    AND s.context LIKE $$imported%$$
    AND (s.context = $$imported:currently-reading$$) = (t.state = $$reading$$)
  WHERE t.source = $$import$$ AND t.suggestion_id IS NULL
    AND t.state IN ($$saved$$, $$reading$$)
    AND t.updated_at = t.created_at
  GROUP BY t.id
  HAVING count(*) > 1 OR bool_and(s.status <> $$Suggested$$)
  ORDER BY 1, t.created_at, t.id""")).all())
c.close()'
```

All three lists empty is the expected result when §2 through §4 took minutes.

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
- **Third list** (the same drift, for imported picks; GH #207). The first two lists cannot
  see these rows: the copy gave an imported pick no `suggestion_id` (ADR-070), so the second
  list's join never returns one, and the first list only reads picks that are still
  'Suggested'. This query finds the pick a row was copied from by what the copy took from
  it: the reader, the work, the import shelf, and `suggested_at`, which became the row's
  `created_at`. It reads only rows nobody has touched since, like the second list.
  - `resolved`: exactly one pick matches and it is no longer 'Suggested'. Same meaning as
    the second list. `candidate_statuses` says what happened to the pick: 'Read' (the book
    is in History and still on the list or under Reading now), 'Dismissed', 'Removed',
    'Accepted' or 'Already Read'. 'Cleared' means the reader dismissed the book and later
    saved it again: leave that row alone.
  - `review`: more than one pick matches (same reader, work, shelf and microsecond; not
    expected in real data). The query does not guess which one was copied. Read the
    statuses: at most one can be 'Suggested', and if none is, the row is stale whichever
    it was.
  - It can be run again at any time. An import made after the migration writes no pick and
    takes its `created_at` from the clock, so it matches nothing. (The first list cannot:
    since GH #163 every pitch is 'Suggested' without being on the list.)

Do not hand-edit prod from this runbook. Send the three lists to a Claude session with
this file: the repair is a handful of rows, and it gets a dry-run listing the exact ids and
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

## Save from chat and pitch memory (GH #163, ADR-071)

A second PR on top of the one above. **No migration**: its columns came with
`e5f6a7b8c9d0`. Merge it only after the To Read PR is merged, deployed and §5 is clean.

### Before merging

1. **Count the dismissals that start to exclude.** From this deploy on, a book whose latest
   pitch row is `Dismissed` is never offered again unless the reader asks for it. That
   applies to rows dismissed before this PR too. Read-only:

   ```bash
   docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
     -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
     python -c '
   from sqlalchemy import create_engine, text
   from agentic_librarian.db.session import resolve_database_url
   c = create_engine(resolve_database_url()).connect()
   print("books newly held back per user (latest pitch row is Dismissed):", c.execute(text("""
     SELECT d.user_id, count(*) FROM suggestions d
     WHERE d.status = $$Dismissed$$ AND NOT EXISTS (
       SELECT 1 FROM suggestions n WHERE n.user_id = d.user_id AND n.work_id = d.work_id
         AND (n.suggested_at, n.id) > (d.suggested_at, d.id))
     GROUP BY d.user_id ORDER BY 2 DESC""")).all())
   print("books held back by the cooldown per user (pitched in the last 60 days):", c.execute(text("""
     SELECT user_id, count(*) FROM suggestions
     WHERE status = $$Suggested$$ AND suggested_at >= now() - interval $$60 days$$
     GROUP BY user_id ORDER BY 2 DESC""")).all())
   c.close()'
   ```

   There is no wrong answer; the numbers are so a reader's "why did it stop suggesting X"
   has an explanation. If a count is large against that reader's catalog, shorten the
   window with `PITCH_COOLDOWN_DAYS`. Set it in the env list in
   `.github/workflows/deploy.yml`, not by hand on the Cloud Run service: the deploy
   replaces the service's whole env (`--set-env-vars`), so a hand-set value silently
   returns to 60 at the next merge (the #89 drift class). Dismissals have no window: the
   reader undoes one by asking for the book.

2. **One smoke turn against a real model.** Nothing in this PR was run against Gemini. The
   new tool's declaration uses a nested object schema that the tests pin but only the model
   API can accept or refuse, and a refused declaration fails every chat turn. With this
   branch checked out and a real `GOOGLE_API_KEY`, run the app locally against the dev
   database (compose) and send one message that asks for recommendations. Pass: the reply
   arrives, and book rows appear under it. If the turn errors with a schema or
   `INVALID_ARGUMENT` message naming `present_recommendations`, do not merge.

### After the deploy

Signed in at https://shelfwright.app, in a **New chat**:

1. Ask for recommendations. Rows appear under the reply, one per book, each with
   **Not for me** and **Save**. Nothing new is on the To Read tab yet.
2. **Save** one: the row says "Saved" with Undo, and the book is on To Read as "Saved from
   chat" with its reason. Reload Chat: the row says "On your list".
3. **Not for me** on another, then **Undo**.
4. Type "save the first one": the Librarian saves it without asking which book (it read
   the work id from the app note) and the row updates on reload.
5. Ask for more recommendations: none of the books from step 1 is offered again.

### Rollback

Roll the service back to the previous revision. No database change to undo. Pitches made
by the new revision stay as `suggestions` rows; the previous revision treats `Suggested`
ones as held back with no expiry and ignores `Cleared`. Books saved from chat rows stay on
the list.
