# Runbook: blank the pre-fix multi-book justifications (GH #128)

Operator-run, one time. Before PR #181 (ADR-069), `log_suggestion` could store the
Librarian's whole multi-book chat reply as one pick's justification. New picks are bounded
at 500 characters; the old rows are still there, and the per-book reason was never recorded,
so the repair is to set those justifications to NULL. A pick with no justification simply
shows none.

- Tool: `scripts/cleanup_long_justifications.py` (logic in
  `src/agentic_librarian/etl/justification_cleanup.py`).
- Rows it selects, across all users, and the only rows it can write:
  `status = 'Suggested' AND justification IS NOT NULL AND char_length(btrim(justification)) > 500`.
- The only write is `justification = NULL` on those rows. No row is deleted and no other
  column is touched.
- It needs no migration and runs on the schema as it is today and on the schema after the
  picks migration adds columns to `suggestions`.

**Where it runs:** same as the other prod data tools (`phase6-3-schema-rollout.md` step 1):
a plain WSL shell at `~/agentic_librarian` with the Cloud SQL proxy running and
`PROD_DB_URL` set, docker-wrapped Python. The checkout in that directory must contain this
tool (pull `main` after the PR merges, or check out the PR branch).

## 1. Back up first

Take an on-demand backup and note its ID and time (`rollback.md` section 5 has the commands
and what a restore costs). The report from step 2 also holds every old text, so a backup is
the second line of recovery, not the only one.

## 2. Dry run

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/cleanup_long_justifications.py --dry-run \
  --report "data/reports/justification-cleanup-128-$STAMP.json"
```

`--dry-run` is the default; the flag is there to make the command say what it does. The run
uses a READ ONLY transaction, so Postgres itself would reject a write. `data/reports/` is
gitignored — the report contains users' pick text, so keep it out of the repository and out
of chat.

It refuses (exit code 1, nothing written) if the report path already exists. Pick a new
path; reports are never overwritten.

It prints: rows selected, rows per user id, min / median / max length, and how many active
justifications are at or under 500 characters (those are left alone).

## 3. Review the report

Open the JSON file. Check:

- `database` is the database you meant, and `generated_at` is this run.
- `summary.rows_selected` is a plausible number, and `summary.untouched_active_rows` is not
  zero unless you expect every active pick to be affected.
- Read the `justification` of a good sample of `rows`, and every row near the low end of
  `justification_length` (just over 500). Each should be a multi-book reply or otherwise
  not a one-book reason. A row that reads as a genuine reason for its `work_title` is a
  reason to stop and reconsider the bound, not to edit the report.
- Do not edit the file. Apply re-checks each row's hash against the text in the report and
  against the database, and refuses a report that was changed.

## 4. Apply

Use the exact path from step 2.

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/cleanup_long_justifications.py --apply \
  --report "data/reports/justification-cleanup-128-$STAMP.json"
```

One transaction. It prints the database address it is connected to; a `NOTE:` line appears
if the report was generated against a different address (expected only if the proxy port or
host name changed between the two commands). On success it prints `APPLIED: set justification = NULL on N suggestion
row(s)` and every id; `N` must equal `summary.rows_selected`.

It refuses, changing nothing (exit code 1, `REFUSED: ...` with every id involved), when:

- a row in the report no longer exists, is no longer `Suggested`, already has a NULL
  justification, or holds text whose SHA-256 differs from the report;
- a row matches the selection now but is not in the report;
- the report is unreadable, was edited, or was written for a different limit.

Any refusal means: run a new dry run to a new path, review that report, apply that one.
Users keep using the app between the two commands (one reported pick marked read or
dismissed in between is enough to cause a refusal), so run them close together.

Running apply a second time with the same report refuses with "already NULL" for every
row. That is the expected answer, not a fault.

If a reported row is locked by another session for more than 10 seconds, apply fails with a
lock-timeout error and rolls back. Run it again.

## 5. Verify

Run the dry run again to a new path. It must print `Rows selected: 0`. The untouched count
matches step 2 unless picks were logged, read or dismissed in between. Then open the Picks
screen for an account that had affected rows: those picks show no justification text.

## Rollback

- **A few rows, or all of them, from the report:** the report holds each row's
  `suggestion_id` and full `justification`. Restore by id, only where the row is still NULL
  so that nothing written since is overwritten:
  `UPDATE suggestions SET justification = :text WHERE id = :id AND justification IS NULL`.
  There is no tool for this; it is a short script over the report's `rows`.
- **Anything larger or uncertain:** restore from the backup taken in step 1
  (`rollback.md` section 5). Point-in-time recovery into a new instance and copying
  `suggestions.justification` back by id avoids losing other writes.
