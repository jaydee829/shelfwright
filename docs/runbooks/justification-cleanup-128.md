# Runbook: blank the pre-fix group justifications (GH #128)

Operator-run, one time. Before PR #181 (ADR-069), `log_suggestion` could store a reason
written for a whole group of recommendations as one pick's justification. The per-book reason
was never recorded, so the repair is to set those justifications to NULL. A pick with no
justification simply shows none.

- Tool: `scripts/cleanup_long_justifications.py` (logic in
  `src/agentic_librarian/etl/justification_cleanup.py`).
- The only write is `justification = NULL` on the selected rows. No row is deleted and no
  other column is touched.
- It needs no migration of its own and runs on a database on either side of the `to_read`
  migration (`e5f6a7b8c9d0`), which adds columns to `suggestions`.

## Which mode

The tool selects rows in one of two ways.

- **Length mode** (no `--ids-file`): every active pick whose justification is longer than
  the 500-character bound that `log_suggestion` now enforces:
  `status = 'Suggested' AND justification IS NOT NULL AND char_length(btrim(justification)) > 500`.
- **Ids mode** (`--ids-file`): exactly the suggestion ids you list, each of which must be
  `Suggested` and hold a justification.

**Production needs ids mode.** The length-mode dry run on 2026-12-10 selected 0 rows: every
active justification is 500 characters or shorter (the longest is 332). The damage there is
short group-style reasons ("Selected these three because…", one reason repeated on three
picks, a reason about a different book). No rule on the row tells those from good reasons,
so a person reads the active justifications and lists the ids to blank. Length mode stays for
a database that does hold whole-reply justifications.

**Where it runs:** same as the other prod data tools (`phase6-3-schema-rollout.md` step 1):
a plain WSL shell at `~/agentic_librarian` with the Cloud SQL proxy running and
`PROD_DB_URL` set, docker-wrapped Python. The checkout in that directory must contain this
tool (pull `main` after the PR merges, or check out the PR branch).

## 1. Back up first

Take an on-demand backup and note its ID and time (`rollback.md` section 5 has the commands
and what a restore costs). The report from step 2 also holds every old text, so a backup is
the second line of recovery, not the only one.

## 2. Dry run

### Ids mode

Write the reviewed ids to a file under the gitignored `data/reports/`, one suggestion UUID
per line. Blank lines are ignored, and so is everything from a `#` to the end of its line.

```text
# reviewed 2026-12-10
0b8f6c1e-0000-4000-8000-000000000001   # shared reason
0b8f6c1e-0000-4000-8000-000000000002
```

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/cleanup_long_justifications.py --dry-run \
  --ids-file data/reports/justification-cleanup-128-ids.txt \
  --report "data/reports/justification-cleanup-128-$STAMP.json"
```

It refuses (exit code 1, no report written, nothing changed) and names every offending line
or id when:

- a line is not one hyphenated UUID, an id is listed twice, or the file lists no ids;
- a listed id does not exist, is not `Suggested`, or already has a NULL justification.

Fix the file and run again. Do not work around a refusal by dropping an id without
understanding why it was refused: "not Suggested" means the user has acted on that pick
since the review.

### Length mode

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/cleanup_long_justifications.py --dry-run \
  --report "data/reports/justification-cleanup-128-$STAMP.json"
```

### Both modes

`--dry-run` is the default; the flag is there to make the command say what it does. The run
uses a READ ONLY transaction, so Postgres itself would reject a write. `data/reports/` is
gitignored — the report and the ids file concern users' picks, so keep them out of the
repository and out of chat.

It refuses (exit code 1, nothing written) if the report path already exists. Pick a new
path; reports are never overwritten.

It prints: the selection mode, rows selected, rows per user id, min / median / max length,
and how many active justifications are left alone (ids mode: active justifications that are
not listed; length mode: those at or under 500 characters).

## 3. Review the report

Open the JSON file. Check:

- `database` is the database you meant, `generated_at` is this run, and `selection_mode` is
  the mode you ran (`ids` or `length`).
- Ids mode: `summary.rows_selected` equals the number of ids you listed, and each row's
  `justification` and `work_title` are the text and book you decided to blank. The report
  is the tool's reading of your list; this is the check that the list holds the ids you
  meant.
- Length mode: `summary.rows_selected` is a plausible number. Read a good sample of `rows`
  and every row near the low end of `justification_length` (just over 500). A row that
  reads as a genuine reason for its `work_title` is a reason to stop and reconsider the
  bound, not to edit the report.
- `summary.untouched_active_rows` is what you expect to be left.
- Do not edit the file. Apply re-checks each row's hash against the text in the report and
  against the database, and refuses a report that was changed.

## 4. Apply

Use the exact report path from step 2. Apply takes only the report, in both modes; passing
`--ids-file` with `--apply` is a usage error.

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/cleanup_long_justifications.py --apply \
  --report "data/reports/justification-cleanup-128-$STAMP.json"
```

One transaction. It prints the database address it is connected to and the report's
selection mode; a `NOTE:` line appears if the report was generated against a different
address (expected only if the proxy port or host name changed between the two commands). On
success it prints `APPLIED: set justification = NULL on N suggestion row(s)` and every id;
`N` must equal `summary.rows_selected`.

It refuses, changing nothing (exit code 1, `REFUSED: ...` with every id involved), when:

- a row in the report no longer exists, is no longer `Suggested`, already has a NULL
  justification, or holds text whose SHA-256 differs from the report;
- length mode only: a row matches the selection now but is not in the report. An ids-mode
  report is a reviewed list, so there is no rule for another row to match, and apply says
  that this check does not apply. Rows that are not in the report are never written in
  either mode;
- the report is unreadable or was edited, or (length mode) was written for a different limit.

Any refusal means: run a new dry run to a new path, review that report, apply that one.
Users keep using the app between the two commands (one reported pick marked read or
dismissed in between is enough to cause a refusal), so run them close together.

Running apply a second time with the same report refuses with "already NULL" for every
row. That is the expected answer, not a fault.

If a reported row is locked by another session for more than 10 seconds, apply fails with a
lock-timeout error and rolls back. Run it again.

## 5. Verify

- Ids mode: run the same dry-run command again with a new report path. It must refuse with
  every listed id under "justification is already NULL" and write no report.
- Length mode: run the dry run again to a new path. It must print `Rows selected: 0`.

Then open the Picks screen for an account that had affected rows: those picks show no
justification text.

## Rollback

- **A few rows, or all of them, from the report:** the report holds each row's
  `suggestion_id` and full `justification`. Restore by id, only where the row is still NULL
  so that nothing written since is overwritten:
  `UPDATE suggestions SET justification = :text WHERE id = :id AND justification IS NULL`.
  There is no tool for this; it is a short script over the report's `rows`.
- **Anything larger or uncertain:** restore from the backup taken in step 1
  (`rollback.md` section 5). Point-in-time recovery into a new instance and copying
  `suggestions.justification` back by id avoids losing other writes.
