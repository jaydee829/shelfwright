# Runbook: style tag tables rollout (GH #72, #82, #178; ADR-076)

Operator-run. One migration (`a7b8c9d0e1f2`) creates eight new tables and seeds two of
them with the style vocabulary (23 fields, 151 tags). Nothing existing is altered, updated
or deleted, and nothing in the application reads or writes the new tables yet: this is the
first of four PRs (`docs/superpowers/plans/2026-12-12-style-vocabulary-build.md`).

**Where each step runs:** same contexts as `lift1-multi-user-rollout.md`: gcloud and the
Cloud SQL proxy in a plain WSL shell at `~/agentic_librarian`; alembic docker-wrapped.

## §0 Order of operations (read first)

**Migrate BEFORE merging.** The startup migration guard (ADR-058) refuses to start a
revision whose migration head is ahead of the database, so merging first makes the
auto-deploy fail (safely: traffic stays on the old revision, but it fails).

1. §1 back up → 2. §2 migrate prod → 3. §3 verify → 4. §4 merge the PR (auto-deploys) →
   5. §5 post-deploy check.

There is no rush between §2 and §4 this time. The old code neither reads nor writes the
new tables, so prod can sit migrated and unmerged for as long as the review takes.

> **One migration head.** This revision has `down_revision = f6a7b8c9d0e1`, which is what
> prod is at (2026-12-11). If another PR with a migration merges first, re-point this one
> at the new head before migrating: two heads make `alembic upgrade head` and the guard
> fail loudly.

## §1 Back up

```bash
gcloud sql backups create --instance=librarian-sql --description="pre style tags (#72)"
gcloud sql backups list --instance=librarian-sql --limit=3   # the new one is SUCCESSFUL
```

## §2 Migrate prod

Follow `lift1-multi-user-rollout.md` §3 steps 1 and 2 to start the proxy and export
`PROD_DB_URL`, with this branch checked out in `~/agentic_librarian`
(`git fetch && git checkout feat/style-tags-data-model && git pull`). Then:

```bash
# Before: note what prod is at and how many legacy style rows exist.
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); print("alembic:", c.execute(text("SELECT version_num FROM alembic_version")).scalar()); [print(t + ":", c.execute(text("SELECT count(*) FROM " + t)).scalar()) for t in ("styles", "work_styles", "author_styles", "narrator_styles")]; c.close()'
# expect: alembic: f6a7b8c9d0e1. Write down the four counts.

# Upgrade (no stamp step: prod is already stamped).
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest alembic upgrade head
```

The migration is one transaction: it lands whole or not at all. Creating the foreign keys
takes a brief lock on `works`, `authors`, `narrators` and `editions`; it waits at most five
seconds for it (`lock_timeout`) and fails cleanly if a long transaction is in the way. If
it does, nothing changed: run it again.

## §3 Verify

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); print("alembic:", c.execute(text("SELECT version_num FROM alembic_version")).scalar()); [print(t + ":", c.execute(text("SELECT count(*) FROM " + t)).scalar()) for t in ("style_fields", "style_vocabulary", "work_style_tags", "author_scouted_style_tags", "author_style_tags", "narrator_style_tags", "edition_style_tags", "style_scout_records", "styles", "work_styles", "author_styles", "narrator_styles")]; print("by scope:", c.execute(text("SELECT entity, count(*) FROM style_vocabulary GROUP BY entity ORDER BY entity")).all()); print("not approved:", c.execute(text("SELECT count(*) FROM style_vocabulary WHERE status <> :s"), {"s": "approved"}).scalar()); c.close()'
```

Pass:

- `alembic: a7b8c9d0e1f2`
- `style_fields: 23`, `style_vocabulary: 151`
- the five link tables and `style_scout_records`: `0`
- `by scope: [('book', 108), ('edition', 9), ('narrator', 34)]`, `not approved: 0`
- `styles`, `work_styles`, `author_styles`, `narrator_styles`: the four counts from §2,
  unchanged

## §4 Merge

Merge the PR. The deploy starts by itself; the migration guard passes because prod is
already at the image's head.

## §5 Post-deploy check

- The deploy workflow is green and the live smoke passed.
- Open a book's detail and the Analysis page: both look exactly as before. Nothing reads
  the new tables in this PR, so any visible change is a bug.
- Re-run §3: the six tag tables are still `0`. Nothing writes them until the enrichment PR.

## Rollback

Before the merge: `alembic downgrade f6a7b8c9d0e1` (same docker wrapper) drops the eight
tables. Nothing else was changed, so nothing else needs restoring.

After the merge: roll the service back first (`docs/runbooks/rollback.md`), because the
merged image refuses to start against a database older than its head, then downgrade.
While the tables are empty (until the enrichment PR ships) the downgrade discards only the
seed, which the upgrade recreates with the same ids.

## What an operator may notice afterwards

- `scripts/cleanup_formats.py` still runs (it plans nothing on prod). It now tolerates the
  two new foreign keys to `editions`, and would refuse an edition merge that deletes an
  edition holding style tags.
- The works-merge and contributor-dedup tools are unchanged. They delete works, editions,
  authors and narrators, which the new foreign keys would block once tags exist. None
  exist until the enrichment PR, and teaching those tools about tags is that PR's first
  task.

## PR B (readers): embed the vocabulary after deploy

PR B has no migration. Merge it when CI is green; while no work is tagged every reader is
on the legacy path, so nothing changes for readers.

After the deploy, embed the tags (about 151 embedding calls, well under a cent; a prod
write, so it needs the owner's approval). With the proxy up and `PROD_DB_URL` exported as
in §2, and the real `GEMINI_API_KEY` in the container's environment (`GOOGLE_SEARCH_API_KEY`
is the fallback until it is restricted to Custom Search, ADR-089):

```bash
# Dry run: prints the count, embeds nothing.
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" -e GEMINI_API_KEY -e GOOGLE_SEARCH_API_KEY agentic_librarian-app:latest \
  python scripts/embed_style_vocabulary.py
# expect: approved tags without an embedding: 151 (book: 108, edition: 9, narrator: 34)

# Apply.
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" -e GEMINI_API_KEY -e GOOGLE_SEARCH_API_KEY agentic_librarian-app:latest \
  python scripts/embed_style_vocabulary.py --apply
# expect: embedded and stored: 151; still without an embedding: 0
```

It is all or nothing and idempotent: a failed run stores nothing, a second run embeds
nothing. If it is skipped, the search tools embed the 108 book tags themselves on the first
style requests after a work is tagged (PR C), spending at most about 15 seconds per request
on it; until the fill completes, free-text style requests use the legacy arm.

Rollback: revert the PR. The stored embeddings are harmless to the old code.
