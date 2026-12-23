# Runbook: merge duplicate works (GH #141, #285)

Operator-run. Destructive: the apply deletes work rows and moves readers' history. The owner
approves the reviewed report before any apply.

- Tool: `scripts/clean_catalog.py --merge-works` (the dry run), `--merge-works-apply` (the
  apply), `--promote-pair` (hand a pair to the tool). Logic: `etl/dedup_backfill.py`. Design:
  `docs/superpowers/specs/2026-07-14-works-merge-tool-design.md`.
- No migration. The dry run reads in one `REPEATABLE READ, READ ONLY` transaction and writes
  only the report file. `--promote-pair` and the apply write to the database.
- **Run the dry run and the apply from the same version of the code.** The tokens in a report
  are that version's. A newer apply refuses an older report (it plans tokens the report does not
  hold). An OLDER apply given a newer report can apply without what the newer plan added (for
  example without `survivor takes title`): do not do that.

**Where it runs:** as the other prod data tools (`phase6-3-schema-rollout.md` step 2): a WSL
shell at `~/agentic_librarian`, the Cloud SQL proxy running, `PROD_DB_URL` set, docker-wrapped
Python, a checkout that contains this version of the tool.

## 1. Dry run (read-only)

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/clean_catalog.py --merge-works
```

The terminal prints every cluster that would be merged, with its operations; a report-only
class with more than 20 clusters prints 20 and says how many more are in the report. **Review
the report file** (`data/reports/works-merge-<UTC>.txt`), not the terminal.

### What the classes mean

Applied by the apply:

- `works_same_isbn`: a shared ISBN and equal titles.
- `works_same_identity`: equal titles (punctuation aside) and an author word in common.
- `works_lookup_rule`: the catalog lookup's rule (GH #285): the same author once case, spacing,
  punctuation and accents are folded, and the same title, or one title that is the other
  without its trailing series label ("Fourth Wing" / "Fourth Wing (The Empyrean, #1)").
- `works_detected_duplicates`: a feed row (`source=deep_pass_redirect`, written by the deep
  pass, or `source=operator`, written by `--promote-pair`).

Never applied (each section says so):

- `works_lookup_rule_conflict`: works connected by the lookup's rule where two of them are
  different books: a bare "X" beside "X (S, #1)" and "X (S, #2)". Listed whole, with a
  `CONFLICT:` line naming the two different books.
- `works_conflict_blocked`: a cluster the classes above built that must not be merged: it
  holds two different books of a conflict, or its survivor has no series label and the other
  copies carry two different ones.
- `works_lookup_rule_other_label`: pairs matched by a part of the lookup's rule this tool does
  not merge on. Empty unless the lookup's rule has grown.
- `works_same_isbn_title_mismatch`, `works_fuzzy_report_only`: triage lists.

### What to check on every applyable cluster

- The works: title, `year` (first publication), justified tropes, `deep_enriched_at`, and each
  edition's format and ISBN. Same title is not the same book: check the author and the year.
- `<- survivor`: the copy that is kept (most justified tropes, then newest deep pass, then
  most editions, then lowest id). Its row is kept as it is: title, year, description, genres
  and moods. The other copies' are dropped with their rows.
- `survivor takes title '...' (was '...')` in the composition: the one exception. A survivor
  whose title has no series label takes the one labelled title among the other copies, so the
  series label is not lost (until GH #300 it is the only record of the series). Check that the
  label is this book's.
- `why:` lines: one per pair and class that found it. `MIXED EVIDENCE` marks a cluster joined
  by more than one class (a lookup pair that is also a feed row): read each line.
- `NOTE:` lines:
  - *the works disagree on the first-publication year*: often a reissue; sometimes two books.
  - *the series position ... is not a single whole number* (#0.5, #1-3): a novella or an
    omnibus; check it is the same volume as the bare title.
  - *is also in a works_lookup_rule_conflict group*: the cluster merges two works of a
    conflict. Read the conflict's section before approving.
- What nothing here can judge: two works alone, "X" and "X (S, #2)", are an applyable pair
  whether the bare copy is volume two or volume one; two different authors whose names fold
  alike ("Ali Smith" / "A. Li Smith") and two titles that fold alike ("The Stand" / "Stand",
  "C++ Primer" / "C Primer") are pairs.

## 2. Resolve a conflict (optional; writes one row per pair)

When you know which volume the bare copy is, promote that pair:

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/clean_catalog.py --promote-pair <WORK_ID_A> <WORK_ID_B> --yes
```

Then run the dry run again. The pair is now a `works_detected_duplicates` cluster with a note
that it stands in a conflict; the conflict is still listed whole. After its apply the survivor
carries the volume's label, so the next dry run does not pair it with the other volume.
Promoting the bare copy with BOTH volumes makes a `works_conflict_blocked` cluster: nothing is
merged until one of the rows is removed.

## 3. Apply (owner's go-ahead for this report)

Take an on-demand backup first (`rollback.md` section 5).

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/clean_catalog.py --merge-works-apply --yes --report data/reports/works-merge-<UTC>.txt
```

One transaction. It plans again and refuses, changing nothing, when the fresh plan holds any
operation the report does not: a new cluster, another survivor, a repoint that became a drop,
a title that changed on a survivor or on the copy it takes its title from. It then prints the
new operations and writes a fresh report: review that one and apply it. A plan that lost
operations applies (they are counted as `skipped_stale`).

What moves to the survivor: editions (a same-format edition is merged: its reads and narrator
links move; a read of the same reader and date is dropped and counted), pitches and To Read
entries (an active one is dropped where that reader already has an active one on the
survivor), trope links, contributor links, style tags and scout records (the survivor keeps
its own; with none it takes the first other copy's). `import_rows.work_id` and
`web_fallback_searches.work_id` are not repointed (no foreign key, by design).

## 4. Verify

Run the dry run again: the merged clusters are gone. Then run the author-credit audit
(`author-credit-repair-203.md`): a merge of two copies credited to two spellings of one author
puts both author rows on the survivor, which is what that tool looks for.

## Rollback

There is no undo tool. The report lists every id it changes; anything larger is the backup
from step 3.
