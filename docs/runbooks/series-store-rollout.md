# Runbook: series tables rollout (GH #300, ADR-104)

Operator-run. First PR of "Slice 1: store it". One migration (`e1f2a3b4c5d6`) creates two new
tables, `series` and `work_series`. Nothing existing is altered, updated or deleted: no
existing table gains a column, an index or a constraint, and no row is read or moved. After
the deploy, a book that is ADDED gets its series links; books already in the catalog get
theirs from the backfill tool, which is a later PR.

> **NOT REHEARSED.** This runbook was written by reading the earlier rollout runbooks and the
> code. None of its steps has been executed, by anyone, against any database:
> - §1 the backup commands;
> - §2 the pre-check snippet and `alembic upgrade head`;
> - §3 the verify snippet (its Python was not run; only the migration itself runs in CI, on
>   an empty database, up and down);
> - §4 the deploy watch;
> - §5 the post-deploy snippet and the three log checks (the log strings are asserted by unit
>   tests; the Cloud Logging queries were not tried);
> - the rollback's `alembic downgrade`, and the return of the clone to `main`.
>
> Read each command before running it, and stop at the first output that is not what the
> step says to expect.

**Where each step runs:** same contexts as `lift1-multi-user-rollout.md`: gcloud and the
Cloud SQL proxy in a plain WSL shell at `~/agentic_librarian`; alembic docker-wrapped.

## §0 Order of operations (read first)

**Migrate BEFORE merging.** The startup migration guard (ADR-058) refuses to start a
revision whose migration head is ahead of the database, so merging first makes the
auto-deploy fail (safely: traffic stays on the old revision, but it fails).

1. §1 back up → 2. §2 migrate prod → 3. §3 verify → 4. §4 merge the PR (auto-deploys), then
   return the clone to `main` → 5. §5 post-deploy check.

Each of §1, §2 and §4 needs the owner's go-ahead for that step.

Between the migration and the deploy the OLD code keeps serving on two tables it never
reads, so there is no hurry between §2 and §4 and no drift to measure afterwards.

> **One migration head.** This revision has `down_revision = a4ff97e8b8da`. §2 prints what
> prod is at; if it is not `a4ff97e8b8da`, stop. If another PR with a migration merges
> first, re-point this one at the new head before migrating: two heads make
> `alembic upgrade head` and the guard fail loudly.

> **A works-merge report from before this PR is refused by this PR's code.** The works-merge
> report's token block is now `v3` (the merge gained series operations), and the refusal
> starts the moment the clone at `~/agentic_librarian` is moved to this branch in §2, not
> at the merge. If a `--merge-works` dry run was reviewed and not yet applied: apply it
> BEFORE §2's `git checkout`, or apply it from a separate checkout of `main` as it was
> before this PR; otherwise run a new dry run with this code and review that report. See
> `works-merge.md`.

## §1 Back up

```bash
gcloud sql backups create --instance=librarian-sql --description="pre series tables (#300)"
gcloud sql backups list --instance=librarian-sql --limit=3   # the new one is SUCCESSFUL
```

## §2 Migrate prod

Follow `lift1-multi-user-rollout.md` §3 steps 1 and 2 to start the proxy and export
`PROD_DB_URL`, with this branch checked out in `~/agentic_librarian`
(`git fetch && git checkout feat/300-series-store && git pull`). Then:

```bash
# Before: note what prod is at and how many works it holds.
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); print("alembic:", c.execute(text("SELECT version_num FROM alembic_version")).scalar()); print("works:", c.execute(text("SELECT count(*) FROM works")).scalar()); c.close()'
# expect: alembic: a4ff97e8b8da. Write down the works count.

# Upgrade (no stamp step: prod is already stamped).
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest alembic upgrade head
```

The migration is one transaction: it lands whole or not at all. Creating the tables locks
nothing that exists; adding `work_series`'s foreign key takes a brief lock on `works` that
makes writes to it wait until the migration commits (a moment: the tables are empty). It
waits at most 5 seconds for that lock; if it stops with `canceling statement due to lock
timeout`, nothing changed: run the same command again. The live (old) revision keeps serving
throughout: its guard sees a newer revision it does not know and continues (ADR-058 "DB
ahead").

## §3 Verify the migration

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c '
from sqlalchemy import create_engine, inspect, text
from agentic_librarian.db.session import resolve_database_url
e = create_engine(resolve_database_url())
c = e.connect()
q = lambda sql: c.execute(text(sql)).scalar()
print("alembic:", q("SELECT version_num FROM alembic_version"))
print("works:", q("SELECT count(*) FROM works"))
print("tables:", sorted(t for t in inspect(c).get_table_names() if t in ("series", "work_series")))
print("series rows:", q("SELECT count(*) FROM series"), "work_series rows:", q("SELECT count(*) FROM work_series"))
print("work_series foreign keys:", sorted((fk["name"], fk["options"].get("ondelete")) for fk in inspect(c).get_foreign_keys("work_series")))
c.close()'
```

Pass:

- `alembic: e1f2a3b4c5d6`
- `works:` the same number as in §2
- `tables: ['series', 'work_series']`
- `series rows: 0 work_series rows: 0`
- `work_series foreign keys: [('fk_work_series_series_id', None), ('fk_work_series_work_id', None)]`
  (no ON DELETE action on either)

If any line differs, stop and do not merge.

## §4 Merge and deploy

Merge the PR. The deploy needs no new env vars or secrets. Watch it:

```bash
gh run watch --repo jaydee829/shelfwright   # pick the deploy run; wait for green
```

Nothing a reader sees changes: no screen, prompt or tool reads the new tables yet, and
stored titles are not changed.

Then return the clone to `main`, so the next tool run from it is not left on this branch:

```bash
cd ~/agentic_librarian && git checkout main && git pull
git log --oneline -1   # the merge commit of this PR
```

## §5 Post-deploy check

Read-only. After the new revision has served for a while (an import, or a few books added
in chat):

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c '
from sqlalchemy import create_engine, text
from agentic_librarian.db.session import resolve_database_url
c = create_engine(resolve_database_url()).connect()
q = lambda sql: c.execute(text(sql)).scalar()
print("series:", q("SELECT count(*) FROM series"), "of which Hardcover knows:", q("SELECT count(*) FROM series WHERE hardcover_series_id IS NOT NULL"))
print("links by source:", c.execute(text("SELECT source, agreed_with, count(*) FROM work_series GROUP BY 1, 2 ORDER BY 1, 2")).all())
print("works with a link:", q("SELECT count(DISTINCT work_id) FROM work_series"), "in more than one series:", q("SELECT count(*) FROM (SELECT work_id FROM work_series GROUP BY work_id HAVING count(*) > 1) x"))
print("links with no position:", q("SELECT count(*) FROM work_series WHERE position IS NULL"))
c.close()'
```

Catalog counts only. Zero rows right after the deploy is expected: only books added from
then on get links.

In Cloud Logging, for the `librarian-api` service since the deploy:

- Two different lines begin with `series links not stored for work`. Tell them apart by
  severity:
  - **ERROR, with a trace** (logger `agentic_librarian.etl.persist`, ending "the rest of the
    book is kept"): the writer failed and the book was kept without its series. Not
    expected. Send the trace to a Claude session.
  - **WARNING, no trace** (logger `agentic_librarian.series.service`, ending "the series
    tables do not exist (migration e1f2a3b4c5d6 is not applied)"): the code ran against a
    database without the migration. Not expected after §2.
- `series dispute(s) left open`: a title's label disagreed with Hardcover and Open Library
  did not settle it, so that book has no series for now. Expected for some import rows; the
  count is what the backfill's first dry run will have to settle.

## Rollback

- **Code:** revert the PR (or roll back the revision, `rollback.md`). The old code never
  reads the two tables.
- **Tables:** they are inert when nothing writes them and need not be dropped. Dropping them
  (`alembic downgrade a4ff97e8b8da`) deletes every stored series and link, and is the owner's
  decision for that specific action. The downgrade only works from a checkout that still
  has the migration file (`alembic/versions/e1f2a3b4c5d6_series_tables.py`): from a `main`
  on which the PR was reverted, Alembic does not know the revision the database is at and
  stops. Check out this PR's merge commit (or the branch) first.
- **A works merge after this deploy** must run from a checkout that contains this PR: older
  code does not move a loser's series links, and its delete of the work then fails on the
  foreign key (loudly, with nothing merged).
