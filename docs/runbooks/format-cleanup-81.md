# Runbook: collapse stored book formats to the four canonical values (GH #81)

Operator-run, one time, after the PR for #81 is merged and deployed. The catalog has four
formats: `ebook`, `audiobook`, `paperback`, `hardcover` (ADR-074). Rows written before every
writer used the shared normaliser hold variants. On 2026-12-11 production had: `e-book` 174,
`trade paperback` 7, `audio drama` 1, `mass market paperback` 1, and 16 works with both an
`ebook` and an `e-book` edition.

- Tool: `scripts/cleanup_formats.py` (logic in `src/agentic_librarian/etl/format_cleanup.py`,
  vocabulary in `src/agentic_librarian/core/formats.py`).
- It renames a variant edition in place when it is the work's only edition in that format.
- It merges editions of one work that collapse to the same format: one survives, the others
  are deleted, and their reading history and narrators move to the survivor.
- It renames variant values in `to_read.format` and `import_rows.raw_format`.
- It leaves a NULL format alone.
- It does not guess at a format it cannot map (`Unknown`, `graphic novel`). The dry run lists
  each such row by table and id, and apply refuses until every one has been corrected
  (step 3).
- No migration. It needs the `to_read` table (migration `e5f6a7b8c9d0`, already on prod).

**Deploy first.** Run this only after the code from the PR is serving. Until then the app can
still write new variants, and the cleanup would need running again.

**Where it runs:** same as the other prod data tools (`phase6-3-schema-rollout.md` step 1): a
plain WSL shell at `~/agentic_librarian` with the Cloud SQL proxy running and `PROD_DB_URL`
set, docker-wrapped Python. The checkout in that directory must contain this tool (pull
`main` after the PR merges).

## 1. Back up first

Take an on-demand backup and note its ID and time (`rollback.md` section 5 has the commands
and what a restore costs). This tool deletes rows (merged editions, duplicate reads), so the
backup is the recovery path for anything the report does not let you rebuild by hand.

## 2. Dry run

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/cleanup_formats.py --dry-run \
  --report "data/reports/format-cleanup-81-$STAMP.json"
```

`--dry-run` is the default; the flag is there to make the command say what it does. The run
uses a READ ONLY transaction, so Postgres itself would reject a write. `data/reports/` is
gitignored. The report holds work titles, user ids and, for duplicate reads only, readers'
ratings and notes, so keep it out of the repository and out of chat. The terminal output
holds counts and format strings only.

It refuses (exit code 1, nothing written) if:

- the report path already exists. Pick a new path; reports are never overwritten;
- a table it does not know references `editions` or `reading_history` (a foreign key added
  since this tool was written). The tool needs updating before it can run.

## 3. Review the report

Open the JSON file. Check `database` is the database you meant and `generated_at` is this run.

`summary`, against the 2026-12-11 census (numbers will have moved a little):

- `edition_renames` + `editions_deleted_by_merge` + survivors that needed renaming should
  account for every variant edition; `editions_by_format_change` lists them by spelling
  (expect `e-book -> ebook` near 174).
- `edition_merges` should be near 16, all `ebook`.
- `unmappable_rows` must be empty, and the terminal must not have printed `BLOCKED`. The
  2026-12-11 census had no such value, so expect none. If there are any, apply will refuse.
  For each row (the list gives `table`, `id` and `value`), decide what it is:
  - a spelling of one of the four that the vocabulary does not know: add it to `_VARIANTS`
    in `core/formats.py` through a PR, deploy, and start again from step 2;
  - a mistake: set the row to the right one of the four, by hand, for example
    `UPDATE editions SET format = 'paperback' WHERE id = :id AND format = :value`. If the
    work already has an edition in that format, that UPDATE fails on the unique index. Set
    the row to a variant spelling of the format instead (`e-book`, `audio book`,
    `trade paperback`, `hardback`); the next dry run then plans the merge of the two
    editions like any other.
  Then start again from step 2 with a new report path.

`operations.edition_merges`, every one:

- `survivor` is the edition that stays: the one already spelled canonically, or the lowest
  id when none is. `losers` are deleted.
- `survivor_after` is what the survivor will hold. It keeps each of its own values and takes
  a loser's only where its own is null. If a loser has the better ISBN or page count and the
  survivor already has one, the loser's is dropped: that is the rule, and this is the place
  to see it.
- `history` lists each read event the merge touches. `repoint` moves a read to the survivor.
  A `keep` / `delete` pair is one reader with the same completion date on two of the merged
  editions: the same read recorded twice. The kept row takes the deleted row's rating, notes
  and start date only where its own are null (`set`).
- **Read every `delete` entry whose `discarded` is not empty.** That is a rating, note or
  start date that differs from the kept row's and will be gone after apply.
  `summary.history_rows_deleted_with_discarded_values` counts them. If one matters, stop,
  copy the value into the kept read through the app (History, edit), and start again from
  step 2.

`operations.edition_renames` and `operations.format_renames`: skim the `from` / `to` pairs.

Do not edit the file. Apply plans again and refuses unless the new plan equals the file.

## 4. Apply

Use the exact report path from step 2.

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/cleanup_formats.py --apply \
  --report "data/reports/format-cleanup-81-$STAMP.json"
```

One short transaction. For its length, anything but a plain read of `editions`,
`reading_history`, `edition_narrators`, `to_read` and `import_rows` waits. Run it at a quiet
time: a request caught mid-write can deadlock with the lock, and Postgres then aborts either
the apply (it refuses, run it again) or that one request. It prints the database address and a `NOTE:` line if the report was generated
against a different address (expected only if the proxy port or host name changed between
the two commands). On success it prints `APPLIED exactly the reported plan` and the same
counts as the dry run.

It refuses, changing nothing (exit code 1, `REFUSED: ...`), when:

- the plan for the database now differs from the report in any way. Every differing
  operation is named. Typical causes between the two commands: a reader logged, edited or
  deleted a read on an edition that is being merged; an enrichment pass filled a field on
  one; an edition was added to an affected work;
- the report is unreadable or was edited;
- another session holds a conflicting lock for more than 10 seconds, or deadlocks with it
  (`could not lock the tables`). Run it again;
- a foreign key it does not know references `editions` or `reading_history`;
- any stored format cannot be mapped (`N stored format(s) cannot be mapped`, with each row),
  whether it was in the report or appeared since. Correct the rows as in step 3.

A refusal for drift means: run a new dry run to a new path, review that report, apply that
one. Run the two commands close together.

Running apply a second time with the same report refuses with every operation "in the report
but not planned now". That is the expected answer, not a fault.

## 5. Verify

Run the dry run again to a new path. It must print:

```text
Editions to rename in place: 0
Edition merges (one survivor each): 0
```

and `0` for both `values to rename` lines. Then, with the proxy still up:

```sql
SELECT format, count(*) FROM editions GROUP BY format ORDER BY 2 DESC;
```

shows only the four formats. In the app: the Analysis page's format breakdown has no
`e-book` segment, and editing a history entry that used to be `e-book` shows Ebook selected.

Then comment on issue #81 with the counts and close it.

## Follow-up: the CHECK constraint

The cleanup ran on production on 2026-12-11. After it, `editions.format` held 888 `ebook`,
129 `audiobook`, 114 `hardcover`, 87 `paperback` and no NULL, and `to_read.format` held no
variant. Migration `f6a7b8c9d0e1` makes the database enforce that: on `editions.format`
(`ck_editions_format_canonical`) and on `to_read.format` (`ck_to_read_format_canonical`),
`CHECK (format IS NULL OR format IN ('ebook', 'audiobook', 'paperback', 'hardcover'))`. It
changes no row. `import_rows.raw_format` gets no constraint (ADR-074).

**Migrate BEFORE merging the PR** (ADR-058): the startup guard refuses to start a revision
whose migration head is ahead of the database, so merging first makes the deploy fail
(traffic stays on the old revision). The code serving in between is the code from #198,
which already writes only the four formats, so there is no window to hurry through.

> **One migration head.** This revision has `down_revision = e5f6a7b8c9d0`, which is what
> prod is at. If another PR with a migration merges first, re-point this one before
> migrating.

Same shell as the cleanup: WSL at `~/agentic_librarian`, proxy up, `PROD_DB_URL` set, and
the PR's branch checked out there (`git fetch && git checkout feat/format-check-constraint
&& git pull`).

1. **Back up.**

   ```bash
   gcloud sql backups create --instance=librarian-sql --description="pre format CHECK (#81)"
   gcloud sql backups list --instance=librarian-sql --limit=3   # the new one is SUCCESSFUL
   ```

2. **Migrate.**

   ```bash
   docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
     -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest alembic current
   # expect: e5f6a7b8c9d0 (head is shown only after the upgrade)

   docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
     -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest alembic upgrade head
   ```

   One transaction, well under a second of work at this size (about 1,200 editions, a few
   hundred To Read rows). It locks the two tables for that long. Two ways it can stop, both
   changing nothing:

   - `canceling statement due to lock timeout`: another transaction held one of the tables
     for more than 5 seconds. Run the same command again.
   - `RuntimeError: Refusing to add the book format CHECK constraints; nothing was changed.
     editions.format: N row(s) outside the four formats: 'e-book' (N) ...`: a variant was
     written since the cleanup. The message gives each value and its row count per table.
     Run the cleanup again from step 2 of this runbook (its dry run lists the rows by id),
     then this migration again. Also find out what wrote it: after #198 nothing should.

3. **Verify.**

   ```bash
   docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
     -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
     python -c '
   from sqlalchemy import create_engine, text
   from agentic_librarian.db.session import resolve_database_url
   c = create_engine(resolve_database_url()).connect()
   print("alembic:", c.execute(text("SELECT version_num FROM alembic_version")).scalar())
   print(c.execute(text("SELECT conrelid::regclass::text, conname, convalidated FROM pg_constraint WHERE conname LIKE $$ck_%_format_canonical$$ ORDER BY 1")).all())
   print(c.execute(text("SELECT format, count(*) FROM editions GROUP BY 1 ORDER BY 2 DESC")).all())
   c.close()'
   ```

   Pass: `alembic: f6a7b8c9d0e1`; two constraints, `editions` and `to_read`, both `True`
   (validated); the edition counts are the same four formats as before.

4. **Merge the PR** (it auto-deploys; the guard passes because the database is at the new
   head), watch the deploy go green, then close #81.

**Undo:** `alembic downgrade e5f6a7b8c9d0` drops the two constraints and nothing else. A
revision built from this PR will then refuse to start (database behind the code), so roll
the service back first (`rollback.md` section 3) or leave the constraints in place: they do
not affect code that writes only the four formats.

## Rollback

- **A rename** (`edition_renames`, `format_renames`): the report holds each row's id and its
  old value. `UPDATE editions SET format = :from WHERE id = :edition_id AND format = :to`.
  There is rarely a reason to.
- **A merge:** the report holds each deleted edition's id, fields and narrator ids, which
  reads were repointed (and from which edition), and each deleted read's values. Rebuilding
  one merge by hand from that is possible; the deleted read's id and the pre-merge values of
  the kept read (`before`) are all there.
- **Anything larger or uncertain:** restore from the backup taken in step 1 (`rollback.md`
  section 5). Point-in-time recovery into a new instance and copying rows back by id avoids
  losing other writes.
