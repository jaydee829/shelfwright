# Runbook: merge name-variant narrators and backfill Hardcover narrators (GH #193, #236)

Operator-run, after the PR that adds the tool is merged and deployed. Destructive: the owner
approves the reviewed report, by its SHA-256, before any apply (ADR-091).

- Tool: `scripts/repair_narrators.py` (logic in `src/agentic_librarian/etl/narrator_repair.py`,
  the merge and gate machinery it shares with the author repair in `etl/merge_repair.py`).
  Also runnable as `python -m agentic_librarian.etl.narrator_repair`.
- One run plans two things:
  - **Merge** narrator rows that are one person. Names with the same words in the same order,
    ignoring case, accents and punctuation (basis `punctuation`: "Kobna Holdbrook-Smith" /
    "Kobna Holdbrook Smith"), merge anywhere in the catalog. Every looser basis merges ONLY
    when both rows are on the same audiobook edition: `word_order` ("Lee James" / "James
    Lee"), `set_collapse` ("R. R. Smith" / "R. Smith") and `near_duplicate` (`initials`, one
    `spelling` edit). The row on more editions survives. Edition links move to it (dropped
    where it is already on that edition); style tags and the scout record follow the merge
    rule (the survivor keeps its own, with none it takes the merged row's).
  - **Backfill** every audiobook edition (`format ILIKE '%audio%'`) from Hardcover: asked for
    the work's title and an Author-credited name, as an audiobook, with the edition's ISBN.
    No narrators stored and Hardcover's are verified (the credits of the edition Hardcover
    selected, which Hardcover labels English and which has this edition's ISBN or, with no
    ISBN stored, is a reading and not a dramatisation or abridgement): `fill`, added. An
    edition Hardcover gives no language is never verified (GH #304). Anything else needs your
    approval:
    `fill_unverified` (no narrators stored, names not verified that way), `replace` (none of
    the stored names in Hardcover's list) or `add` (Hardcover has more). Length filled only
    where NULL, and never from an edition Hardcover gives no language (those are listed
    under `audio_minutes_from_unlabelled_edition` and left alone). ISBN and edition never
    touched. No record, or a record the guard refuses: the
    edition is left alone.
- A narrator a replace leaves on no edition is deleted only when it has no style tags and no
  scout record; otherwise it stays and is listed (`unlinked_narrators_kept`).
- No migration. Every statement names its columns. **No Gemini key is needed**: only Hardcover
  is called, and only by the dry run. The apply re-plans from the Hardcover answers recorded
  in the report and makes no network call.

**Where it runs:** as the other prod data tools (`style-rescout.md`, `author-credit-repair-203.md`):
a plain WSL shell at `~/agentic_librarian` with the Cloud SQL proxy running and `PROD_DB_URL`
set (`lift1-multi-user-rollout.md` §3 steps 1 and 2), the tool docker-wrapped, from a checkout
that contains it. With the Hardcover key read into the shell only:

```bash
export HARDCOVER_API_KEY="$(gcloud secrets versions access latest --secret=librarian-hardcover-key --project=agentic-librarian-prod)"
RUN='docker run --rm -v '"$PWD"':/app -w /app --add-host=host.docker.internal:host-gateway -e DATABASE_URL='"$PROD_DB_URL"' -e HARDCOVER_API_KEY agentic_librarian-app:latest'
B=gs://agentic-librarian-prod-style-reports
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
```

Never echo either variable. Reports may be local paths under `data/reports/` (git-ignored) or
`gs://` objects (`$B/narrator-repair/...`), and are never overwritten.

## 0. Before you start

- **Check no style re-scout execution is running** (`gcloud run jobs executions list
  --job=style-rescout-apply --region=us-central1`, and the thin sweep). The apply refuses on
  its own while a re-scout apply holds its lock, but a scout stored on a listed narrator after
  the dry run turns the apply into a drift refusal.
- Take an on-demand backup and note its ID (`rollback.md` section 5):
  `gcloud sql backups create --instance=librarian-sql --description="pre narrator repair (#193/#236)"`.

## 1. Dry run (read-only; asks Hardcover)

Optional first: a trial on the first 10 editions (`--limit 10`) to see the shape.

```bash
$RUN python scripts/repair_narrators.py --report "$B/narrator-repair/plans/audit-$STAMP.json"
```

Hardcover is asked at most one request a second (`--request-interval`, default 1; two requests
per edition), so about 130 audiobook editions take about 4-5 minutes. The database
transaction is closed before the first request. The run prints the counts, the number of
Hardcover requests made, the report location and its SHA-256.

If any Hardcover request failed (an outage, a timeout, a wrong `HARDCOVER_API_KEY`), the run
refuses and writes no report (`REFUSED: Hardcover failed for N of M editions ...`). Check the
key and Hardcover's status and run it again. `--allow-failed N` writes the report anyway when
up to N failed; those editions are listed under `report_only.hardcover_failed` and left alone.

Read the report (`gcloud storage cat <uri> | less`):

- `summary.hardcover_answers` and `hardcover_requests`.
- `merges`: each survivor and the rows merged into it, with the `basis` (`punctuation`,
  `word_order`, `set_collapse`, `initials`, `spelling`, `near_duplicate`), its `class`
  (`punctuation`, `word_order`, `set_collapse`, `near_duplicate`) and **every edition of every
  row**. A merge moves all of a row's editions: check none belongs to a different person with
  the same name.
  `survivor.name_after` is the name it keeps (an ALL-CAPS or oddly spaced survivor takes a
  well-formed variant's name, as a `rename_narrator` operation).
- `fills`: editions that had no narrator, with Hardcover's names.
- `audio_minutes_filled`, `narrators_created`, `orphans_retired`.
- `style_archive`: the full content of every style row the merges delete (owner rule: style
  data is test material). Not part of the hash.
- `report_only` (never applied):
  - `disagreements_not_approved`: `class` `fill_unverified`, `replace` or `add`, the stored
    names, Hardcover's names, `hardcover_provenance` (where Hardcover's names came from, the ISBN
    of the edition it selected beside the stored one, whether that edition is a production,
    whether Hardcover gives it no language),
    and an `approve_line`. **The owner's decisions.**
  - `excluded_narrators_left_alone`: editions whose change would touch an excluded narrator;
    never offered for approval.
  - `merge_needs_decision`: a spelling pair with equal edition counts (choose with
    `--survivor <narrator_id>`), or a group whose names are not all one person (leave one out
    with `--exclude-narrators`).
  - `hardcover_no_record`, `hardcover_refused`, `hardcover_failed`, `hardcover_no_author`,
    `hardcover_no_narrators`: left alone.
  - `stored_names_hardcover_lacks`: the edition credits someone Hardcover does not; kept.
  - `audio_minutes_from_unlabelled_edition`: Hardcover's length comes from an edition it
    gives no language; the stored length stays empty. Set it by hand if the edition is right.
  - `stale_answers`, `editions_not_asked` (with `--limit`), `unlinked_narrators_kept`.

## 2. Approve, then plan again

Write the approvals as a file: copy each `approve_line` you approve, unchanged
(`<edition_id> <fill_unverified|add|replace> <digest>`; `#` starts a comment), only for
editions you checked at a source you trust (the publisher's or Audible's page). The digest
binds the line to what you reviewed: the class, the stored narrator ids and Hardcover's names.
Optional: `exclude.txt` with narrator UUIDs to leave alone (never merged, retired, relinked,
removed or reused for a Hardcover name), `--survivor`.

```bash
gcloud storage cp approve.txt "$B/narrator-repair/inputs/approve-$STAMP.txt"
$RUN python scripts/repair_narrators.py --report "$B/narrator-repair/plans/plan-$STAMP.json" \
  --approve "$B/narrator-repair/inputs/approve-$STAMP.txt" [--exclude-narrators <file>] [--survivor <narrator_id>]
```

This asks Hardcover again. The plan refuses (exit 1, nothing written), naming the edition,
when an approval no longer matches: Hardcover's new answer or the stored narrators give another
class or digest, the edition was not asked, its title, author or ISBN changed, or the change
would touch an excluded narrator. Review this report as in step 1
(`approved_changes` now lists what the approvals do). The owner approves it by its SHA-256.
Do not edit the file.

## 3. Apply (owner's go-ahead for this report)

```bash
$RUN python scripts/repair_narrators.py --apply \
  --report "$B/narrator-repair/plans/plan-$STAMP.json" --require-report-sha256 <the SHA-256>
```

A planned report read through the proxy records the proxy's address as its `database`; the
same address applies it. From another address, add `--accept-report-database '<that value>'`.

One transaction. It takes the tool's lock, refuses if a style re-scout apply holds its lock,
locks `narrators`, `edition_narrators` and `editions` against writers (enrichment waits; it
gives up after 10 seconds behind another writer), takes every listed narrator's style lock,
re-plans from the report's recorded inputs against the database as it now is, and applies only
if the operations are exactly the reviewed ones. It prints the count of each operation and
every deleted narrator id; the counts must equal the report's `summary.by_operation`.

It refuses, changing nothing (exit 1, `REFUSED:` with every differing operation listed both
ways), when anything moved since the dry run: a narrator credited on an edition the report
fills (the fill became an add), a length stored where the report fills one, a merged row's
edition credited to the survivor (a repoint became a drop), a style scout stored on a listed
narrator, a retired narrator linked again. Plan again to a new path, review, approve that
one. Applying an applied report again also refuses (its plan no longer exists).

## 4. Verify

Run the dry run again to a new path. Expect `merges`, `fills` and `audio_minutes_filled` to be
empty, except editions Hardcover had no length for. Disagreements you did not approve stay
listed. Read-only spot checks (`BEGIN TRANSACTION READ ONLY; ... ROLLBACK;`):

```sql
-- Narrator rows whose names are the same words in order (expect none after the apply).
SELECT lower(regexp_replace(name, '[^[:alnum:]]+', ' ', 'g')) AS words, count(*), string_agg(name, ' | ')
FROM narrators GROUP BY 1 HAVING count(*) > 1;

-- Audiobook editions with no narrator, and with no length.
SELECT count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM edition_narrators en WHERE en.edition_id = e.id)) AS no_narrator,
       count(*) FILTER (WHERE e.audio_minutes IS NULL) AS no_length
FROM editions e WHERE e.format ILIKE '%audio%';
```

(The SQL groups by lower-cased words in order like the tool's `punctuation` basis, but does
not fold accents. Looser bases merge only on a shared audiobook edition, so rows such as "Lee
James" / "James Lee" on different books are expected to remain.)

The merged and created narrators are picked up by the next style re-scout plan as
`never_scouted` where they have no scout record.

## Rollback

There is no undo tool. The report holds every narrator, edition and link id it changed and
the Hardcover answers it acted on, and `style_archive` holds the full content of every style
row a merge deleted, so all of it can be put back by hand from the report. Anything larger:
restore the backup from step 0 (`rollback.md` section 5).
