# Runbook: the owner's series rulings, and merging two series rows (GH #300, ADR-110)

Operator-run. Two parts:

- **Part A, once:** the rollout of migration `f2a3b4c5d6e7` (three columns on `series`) and of
  the code that reads them. **Migrate before merging** (ADR-058).
- **Part B, whenever the owner rules:** the rulings go in the links backfill's corrections
  file and through its gate: a dry run writes a report, the owner reads it and approves its
  SHA-256, the apply does exactly that report or refuses. Tool, environment (`$RUN`, `$B`,
  `STAMP`) and report reading are as in `series-links-backfill.md`; read its sections 0 to 7
  first.

> **NOT EXECUTED against any database but CI's test database.** What has run:
> - the unit tests (`test_series_rulings.py`, `test_series_service.py`,
>   `test_series_backfill.py`, `test_series_rulings_migration.py`), on the developer's host;
> - `test_series_rulings_db.py` (the dry run then apply round trip through the command line,
>   the drift and SHA-256 refusals, a later links dry run, the live write path and a works
>   merge after rulings, and the code on the schema before this migration) and the migration
>   chain up and down: in CI only, on an empty test database.
>
> NOT executed by anyone: every command below against prod or a copy of it (the backup, the
> migration, the verify snippets, a rulings dry run, an apply, the undo statements). Read each
> command before running it and stop at the first output that is not what the step expects.

## Part A: rollout (once; the owner's go-ahead for A1, A2 and A4 each)

Order: A1 back up, A2 migrate prod, A3 verify, A4 merge the PR (auto-deploys) and return the
clone to `main`, A5 check. Between A2 and A4 the old code serves on three columns it never
reads.

> **One migration head.** `down_revision = e1f2a3b4c5d6`. A2 prints what prod is at; if it
> is not `e1f2a3b4c5d6`, stop. If another PR with a migration merges first, re-point this one
> at the new head.

> **A links backfill report written before this PR is refused by its code** (the report
> format is now version 2: it records the rulings). If one was reviewed and not applied,
> apply it before A2's `git checkout`, or run a new dry run with this code.

**A1. Back up.**

```bash
gcloud sql backups create --instance=librarian-sql --description="pre series rulings (#300)"
gcloud sql backups list --instance=librarian-sql --limit=3   # the new one is SUCCESSFUL
```

**A2. Migrate prod** (proxy and `PROD_DB_URL` as `lift1-multi-user-rollout.md` §3 steps 1
and 2, this branch checked out: `git fetch && git checkout feat/300-series-rulings-and-merge && git pull`):

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c 'from sqlalchemy import create_engine, text; from agentic_librarian.db.session import resolve_database_url; c = create_engine(resolve_database_url()).connect(); print("alembic:", c.execute(text("SELECT version_num FROM alembic_version")).scalar()); print("series:", c.execute(text("SELECT count(*) FROM series")).scalar(), "links:", c.execute(text("SELECT count(*) FROM work_series")).scalar()); c.close()'
# expect: alembic: e1f2a3b4c5d6. Write down the two counts.
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest alembic upgrade head
```

One transaction. Adding a column with a constant default takes a brief ACCESS EXCLUSIVE lock
on `series` (no rewrite of the table): a book added in that moment waits for it, at most the
writer's 3 seconds, then is stored without its series and logs `series links not stored for
work`. The migration waits at most 5 seconds for the lock; on `canceling statement due to
lock timeout` nothing changed: run it again.

**A3. Verify.**

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c '
from sqlalchemy import create_engine, text
from agentic_librarian.db.session import resolve_database_url
c = create_engine(resolve_database_url()).connect()
q = lambda sql: c.execute(text(sql)).scalar()
print("alembic:", q("SELECT version_num FROM alembic_version"))
print("series:", q("SELECT count(*) FROM series"), "links:", q("SELECT count(*) FROM work_series"))
print("rulings in force:", q("SELECT count(*) FROM series WHERE cardinality(alias_hardcover_ids) > 0 OR owner_named_at IS NOT NULL OR not_a_series_at IS NOT NULL"))
c.close()'
```

Pass: `alembic: f2a3b4c5d6e7`; the two counts as in A2 (books added since can only add);
`rulings in force: 0`.

**A4. Merge and deploy.** `gh run watch --repo jaydee829/shelfwright`, then
`cd ~/agentic_librarian && git checkout main && git pull`. Nothing a reader sees changes.

**A5. Check** in Cloud Logging that no WARNING `series links not stored for work ... the series
rulings columns do not exist (migration f2a3b4c5d6e7 is not applied)` appears after A2.

**Rollback.** Code: revert the PR; the old code never reads the columns. Columns:
`alembic downgrade e1f2a3b4c5d6` (from a checkout that has the migration file) drops them and
every ruling's mark with them (merged Hardcover ids, owner's names, "not a series"); the rows
and links stay as the rulings left them. The owner's decision for that specific action.

## Part B: rulings

### B1. The file

The rulings live in the standing corrections file (`$B/series-links/corrections.txt`, section 7
of `series-links-backfill.md`), beside `set` and `remove` lines. One per line, `#` starts a
comment (so a series name cannot contain `#`), a name is the rest of its line. A series is named
by its row id or as `hardcover:<id>`: the row holding that Hardcover series id, its own or one
a merge folded into it. **Prefer `hardcover:<id>`**: it still names the right row after a
merge, where a row id of a merged-away row refuses the dry run.

```text
# 1. A book whose sources did not agree, and no row exists: the ruling creates it.
link <work_id> hardcover:4521 1 Ember Vow Duet
link <work_id> hardcover:4521 2 Ember Vow Duet
link <work_id> - 3 Tide Tales                 # a series Hardcover does not know
# 2. The owner's name; Hardcover's stays an alias, its id stays the row's.
name hardcover:8800 The Glass Coast
# 3. Two rows that are one series: the first is merged into the second.
merge hardcover:4199 into hardcover:4100      # Hardcover's two "The Condor Trilogy" rows
merge <series_id of "Sinners"> into hardcover:7001
# 4. Not a series for this catalog (an imprint, a list, an adaptation, a typo row).
not_a_series hardcover:6100
# The undo of 4.
restore hardcover:6100
```

What each does, exactly:

- `link <work> <hardcover:ID|-> <place> <name>`: the work is in that series at that place
  (`3`, `2.5`, `1-3`, `-`), written as the operator's link (source `operator`): no scout and
  no merge changes it for a weaker one. The row is the one holding the Hardcover id; with
  `-`, the author's row of that name. When there is none, the ruling **creates** it under the
  name given (marked as the owner's name). The work's own title label then plans nothing (the
  ruling stands in for it), so a later dry run cannot make "Ember Vow" beside "Ember Vow
  Duet". The name of an existing row is not changed by a `link` (the report shows both; use
  `name`). For a compilation of unknown range, add a `set ... compilation` line afterwards.
- `name <series> <name>`: the row's name and key become the owner's, the old key becomes an
  alias (so a label of the old name still finds the row), the Hardcover id stays, and the row
  is marked: a later Hardcover adoption keeps the name. For case 2 with no row yet, write a
  `link` with Hardcover's id and a `name`: kinds are planned in a fixed order (restore, link,
  name, merge, not_a_series), whatever the order of the lines.
- `merge <A> into <B>`: every link of A moves to B. A work in both at the same place keeps one
  link (the stronger, as the works merge decides: the owner's, then a settled one, then
  Hardcover's, then a label's). A's key and aliases and its Hardcover ids become B's aliases
  (A's id becomes B's own when B has none); B keeps its name; A is deleted. Nothing is left
  pointing at A. **Not planned** (listed under `report_only.merges_blocked`, the rest of the
  file is still planned) when: a work is at different places in the two (two volumes; fix the
  wrong link with `set`/`remove` first); both rows carry Hardcover ids and share a work (that
  is an umbrella series and its arc, such as "Red Rising Saga" and "Red Rising": two series);
  or either row is ruled not a series.
- `not_a_series <series>`: every link to the row is **deleted** (each one in full in the
  report, `rulings[].links_removed`), and the row is **kept**, marked. From then on no writer
  links a book to it: not the live write path, not a later backfill, not a correction (refused).
  A link is held back when it carries a Hardcover id the row holds, or, for ANY author's book,
  when its name folds to one of the row's keys (listed under `report_only.held_back_not_a_series`).
  That last part is on purpose: the row has no books left to tie it to an author, and the
  owner's cases (imprints, lists) span authors. A file that both links a work to the row and
  rules it out refuses.
- `restore <series>`: the undo of `not_a_series`: the mark is cleared. The deleted links do
  NOT come back by themselves: the next links dry run plans the sources' links to the row again
  (a label or Hardcover link), and an operator's link that was deleted is put back with a `set`
  line from `links_removed`. Delete the `not_a_series` line when you add `restore`; a file
  with both refuses.

A line already in force plans nothing (`already_in_force`, `merge_in_force`), so keep the
whole file and pass it to every dry run. After a merge, delete or re-point any line that
names the merged row by its row id (the dry run refuses with `no such series row`, before any
source is asked).

### B2. Dry run (read-only, asks no source)

```bash
gcloud storage cp corrections.txt "$B/series-links/corrections.txt"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
$RUN python scripts/backfill_series_links.py --corrections-only \
    --corrections "$B/series-links/corrections.txt" --report "$B/series-links/plans/rulings-$STAMP.json"
```

Takes seconds. The rulings can also ride on a full links dry run (section 3 of
`series-links-backfill.md`, with the same `--corrections`): they are planned first, and the
sources' links are planned against the catalog as the rulings leave it.

### B3. Read the report

- `rulings`: one entry per line, with `operation`. A `link` shows the work, the row (and
  `new_series`), `name_in_file` beside the row's own name, and the link `before`/`after`. A
  `name` shows the row before and after. A `merge` shows `merged` (the row deleted, with its
  ids and keys: what an undo re-creates), `survivor_before`/`survivor_after`, and each link
  with `move`/`drop`/`replace`, both links in full. A `not_a_series` shows the row and every
  link it deletes.
- `report_only.merges_blocked`: merges not planned, with the reason and the conflicting links.
- `report_only.merge_candidates` (nothing planned from it): pairs that look like one series.
  `same_name`: one key and an author in common, unless both rows carry Hardcover ids and share
  a book (an umbrella and its arc). `name_with_kind_word`: a row Hardcover does not know whose
  key equals another row's of the same author once a trailing Duet, Duology, Trilogy, Quartet,
  Saga or Series is dropped ("Sinners" beside "Sinners Duet"). Never across authors. This list
  only proposes; no key and no row is changed by that rule.
- `report_only.dismissal_candidates` (nothing planned from it): `no_position` (no link has a
  position: imprints, universes, a typo row), `alternate_order` (the name says
  "chronological", "publication order", "reading order"..., and another row holds more than
  half of its works: whether to dismiss or keep these is the owner's call), `no_work` (no
  work is linked, such as a row left behind by a `remove`; the tool never deletes such a row,
  and dismissing it is a `not_a_series` line).
- Both candidate lists are ruling-ready: every listed row shows its id, name, Hardcover id,
  the Author credits of its works, how many works it holds and the rows it shares works with
  (`shares_works_with`), and every entry carries `ruling`: the exact line to copy into the
  file (`merge <A> into <B>`, the row Hardcover does not know into the one it knows, else the
  row with fewer works into the one with more; or `not_a_series <row>`). Copy the lines the
  owner ticks, and nothing else. An alternate-order row with no plain counterpart that the
  owner keeps gets a `name` line instead.
- `operations`: the tokens; each names its rows by id and carries the rows and links as they
  were reviewed.

The owner approves the report by its SHA-256.

### B4. Apply (backup first; the owner's go-ahead for this report)

```bash
gcloud sql backups create --instance=librarian-sql --description="pre series rulings apply (#300)"
$RUN python scripts/backfill_series_links.py --apply \
    --report "$B/series-links/plans/rulings-$STAMP.json" --expect-report-sha256 <the SHA-256>
```

One transaction under the tool's lock and the table lock (section 5 of
`series-links-backfill.md`): a re-plan, a refusal unless the operations are exactly the
reviewed ones, then one statement a row, each refused unless it changes exactly that row. It
refuses (nothing changed) when anything a ruling names moved since the dry run: a link
written to or removed from a row it merges or dismisses, a row renamed, a work retitled or
re-credited, a row a `link` would create that a book added meanwhile created.

### B5. Verify (read-only)

```bash
$RUN python -c '
from sqlalchemy import create_engine, text
from agentic_librarian.db.session import resolve_database_url
c = create_engine(resolve_database_url()).connect()
q = lambda sql: c.execute(text(sql)).scalar()
print("series_rows:", q("SELECT count(*) FROM series"), "not a series:", q("SELECT count(*) FROM series WHERE not_a_series_at IS NOT NULL"))
print("links to a row ruled not a series:", q("SELECT count(*) FROM work_series ws JOIN series s ON s.id = ws.series_id WHERE s.not_a_series_at IS NOT NULL"))
print("owner named:", q("SELECT count(*) FROM series WHERE owner_named_at IS NOT NULL"), "merged ids kept:", q("SELECT coalesce(sum(cardinality(alias_hardcover_ids)), 0) FROM series"))
print("links:", q("SELECT count(*) FROM work_series"), "works:", q("SELECT count(*) FROM works"))
c.close()'
```

Pass: `series_rows` and `links` equal the report's `summary.after_apply` (books added since can
only add), `links to a row ruled not a series: 0`, `works` unchanged.

### B6. Undo

Nothing outside `series` and `work_series` is touched. Per kind, from the applied report:

- `link`: a `remove` correction deletes the owner's link; a created row (`create_ruled_series`)
  left with no work is then listed under `dismissal_candidates` as `no_work`.
- `name`: a later `name` line with the old name gives the name back; the owner's mark stays.
  To clear the mark, a reviewed hand-written `UPDATE series SET owner_named_at = NULL WHERE id = ...`.
- `merge`: not undone by a ruling. A reviewed hand-written statement re-creates the merged row
  from `merged`, takes its keys and Hardcover id out of the survivor's aliases, and re-points the
  moved links (`links[]`, operation `move`/`replace`) and re-inserts the dropped ones; or restore
  the backup from B4, which also undoes everything since.
- `not_a_series`: a `restore` line (B1).

## Also in this PR: a label that differs from Hardcover only by a kind word

Approved by the owner on 2026-12-25. When a book's own title label and Hardcover's series for
that same book differ only by a trailing Duet, Duology, Trilogy, Quartet, Saga or Series, and
the position is EQUAL (a label's "#0" against Hardcover's 0.5 is not), they agree: Hardcover's
link is stored under Hardcover's name, no dispute, no second row. The live write path and the
backfill both get it (`series/compare.py`). It renames no row, joins no two rows, and never
compares rows of different authors. A later links dry run therefore settles some books the
first run listed as `no_two_agree` (a label "Ember Vow, #1" against Hardcover's "Ember Vow
Duet" #1) with no ruling.

## What is not in this PR

Whether a series' order matters; bare titles; the full list of series that share most of
their books (only the alternate-order list is here).
