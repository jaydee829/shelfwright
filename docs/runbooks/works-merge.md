# Runbook: merge duplicate works (GH #141, #285)

Operator-run. Destructive: the apply deletes work rows and moves readers' history. The owner
approves the reviewed report before any apply.

- Tool: `scripts/clean_catalog.py --merge-works` (the dry run), `--merge-works-apply` (the
  apply), `--promote-pair` (hand a pair to the tool). Logic: `etl/dedup_backfill.py`. Design:
  `docs/superpowers/specs/2026-07-14-works-merge-tool-design.md`.
- No migration. The dry run reads in one `REPEATABLE READ, READ ONLY` transaction and writes
  only the report file. `--promote-pair` and the apply write to the database.
- **Run the dry run and the apply from the same version of the code.** The report's token
  block is versioned (`== PLAN TOKENS v3 ==`): this code refuses a report written by older
  code and says to run a new dry run, and older code does not find its marker in a report
  written by this code and refuses it too.
- **Series links (GH #300, since `v3`).** Once migration `e1f2a3b4c5d6` is applied, a work
  can be linked to series. The plan lists each work's series under it (`series of <id>: ...`)
  and, per cluster, what happens to each of a loser's links: `move to` the survivor (it is
  not in that series), `drop` (the survivor keeps its own link to that series), or move
  `replacing its link`. Each line prints both links with where they came from, e.g.
  `at #3 [title_label]: move to <id>, replacing its link (no position [hardcover])`, so you
  can see which link survives. A link the operator wrote or one a second source settled
  (`agreed with ...`) is never deleted in favour of a weaker one; otherwise the link that
  has a position is kept, then the stronger source (operator, settled, Hardcover, label).
  The plan token of each line carries both links as they are, so a link whose position or
  source changes after the review refuses the apply. Two works at
  DIFFERENT positions of one series are two books, and so are a compilation and a single
  volume of one series even when one of the two links has no position (the line then reads
  "are a compilation beside a single volume in the series ...", not "different
  positions"): the cluster is listed under
  `works_conflict_blocked` with a `CONFLICT:` line naming the series and both positions, and
  is never merged, promoted pair or not. If one of the two links is wrong, it has to be
  corrected first: `series-links-backfill.md` section 7 (a corrections file, its own
  reviewed report, its own apply; the work and series ids are in the `CONFLICT:` line).
  Then run a new works-merge dry run. Before the migration the tool runs as before, with
  no series lines.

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
- `works_conflict_blocked`: a cluster the classes above built that must not be merged. Its
  `CONFLICT:` lines say why: it holds two different books of a conflict; or two of its works
  carry different series labels of one title (two volumes, or one book under two label
  spellings); or a feed row that no operator promoted joins two works of one conflict, or
  directly joins two works whose titles differ by a kind-of-book label ("X" / "X: A Novel").
- `works_lookup_rule_other_label`: pairs matched by a part of the lookup's rule this tool does
  not merge on. Today that is the kind-of-book label: "X" beside "X: A Novel" (the `why:`
  line says `without_kind_label` and gives the dropped text). The label can as well name
  another book ("X: Stories", "X: A Memoir"), so read both works; if they are one book,
  `--promote-pair` is what merges them (the cluster then carries a `NOTE:` naming the label).
  A `deep_pass_redirect` row between the two does not: that cluster is listed under
  `works_conflict_blocked` until an operator promotes the pair (step 2).
  These pairs were listed under `works_fuzzy_report_only` before, with no reason.
- `works_same_series_position` (GH #300, ADR-120): works of one author at the same main volume of one
  series, and at different places in no series they share. One book under two titles ("Midnight Riot" /
  "Rivers of London"), or a wrong position at the source. The `why:` line gives the series, the
  position and where each link came from. If they are one book, `--promote-pair` (step 2, its command)
  and a new dry run merge them; if a position is wrong, correct the link
  (`series-links-backfill.md` section 7). Read before promoting:
  - the sources: `[title_label / hardcover]` can be two numberings of one series, so two books;
  - a `NOTE:` that a title names a part of a book: two halves of a long book, or a half and the whole,
    are not one book;
  - a `NOTE:` that the first-publication years differ.

  A pair that is two books stays on the list until one of its links is corrected.
- `works_same_isbn_title_mismatch`, `works_fuzzy_report_only`: triage lists.

### What to check on every applyable cluster

- The works: title, `year` (first publication), justified tropes, `deep_enriched_at`, and each
  edition's format and ISBN. Same title is not the same book: check the author and the year.
- `<- survivor`: the copy that is kept (most justified tropes, then newest deep pass, then
  most editions, then lowest id). Its row is kept as it is: title, year, description, genres
  and moods. The other copies' are dropped with their rows.
- `survivor takes title '...' (was '...')` in the composition: the one exception. A survivor
  whose title has no series label takes the label of its labelled copy, so the series label is
  not lost (until GH #300 it is the only record of the series). The new title is the
  survivor's own title with the label added ("The Stand" + "(Castle Rock, #1)"), and it is
  planned only when the two works are a pair by the lookup's rule (same author, the labelled
  title is the bare one plus the label). Check that the label is this book's.
- `pitch reasons (because_title) naming a title the surviving work's title will not match: N
  (an estimate of how many stop showing, not a bound: ...)`: a pitch's "because you loved X"
  stores a catalog title and is matched to the reader's history by the lookup's title rule. A
  reason that differs from the surviving title only by what that rule sets aside (a series
  label, a kind label, an article, punctuation) keeps showing, so a bare title merged with
  its labelled copy prints no such line. The line appears when the cluster holds another
  title (two works an ISBN or a promotion joined): N stored reasons name it. N is an
  estimate, not a bound. It can be too high: the count is by title across all readers and
  reads no reader's history, so it includes reasons that were not showing and reasons that
  still match another book of that reader's. It can be too low: a reason that names a title
  outside the cluster and showed only through one of the cluster's titles ("X: A Novel"
  through a reader's bare "X", which the merge turns into "X (S, #1)") stops showing and is
  not counted, with or without this line. No wrong book is named; nothing rewrites them.
- `why:` lines: one per pair and class that found it. `MIXED EVIDENCE` marks a cluster joined
  by more than one class (a lookup pair that is also a feed row): read each line.
- `NOTE:` lines:
  - *the works disagree on the first-publication year*: often a reissue; sometimes two books.
  - *the series position ... is not a single whole number* (#0.5, #1-3): a novella or an
    omnibus; check it is the same volume as the bare title.
  - *is also in a works_lookup_rule_conflict group*: the cluster merges two works of a
    conflict, on an operator's promotion. Read the conflict's section before approving.
  - *the survivor keeps its title ... the label is not taken*: a copy with a series label is
    merged into a survivor that is not its pair by the lookup's rule (another author, another
    title). The label goes with the deleted row; retitle the survivor by hand if it is right.
  - *are one title to the lookup only without ': A Novel' (without_kind_label), which this
    tool does not merge on*: the two works differ by a kind-of-book label and were joined by
    something else: a promotion of the pair, or other evidence through a third work of the
    cluster (see "What nothing here can judge" below). Check that the label does not name
    another book. When the labelled copy also carries a series label ("X: A Novel (S, #1)")
    and the bare copy survives, the same note ends *the survivor keeps its title ..., so the
    series label ... is not taken*: this pair gets that one note, not the one above. The note
    is written for pairs of one author only (the lookup's rule needs the same author): two
    works credited to different author rows, promoted, get no such note, so read their
    titles.
- What nothing here can judge: two works alone, "X" and "X (S, #2)", are an applyable pair
  whether the bare copy is volume two or volume one; two different authors whose names fold
  alike ("Ali Smith" / "A. Li Smith") and two titles that fold alike ("The Stand" / "Stand",
  "C++ Primer" / "C Primer") are pairs. And a kind-label pair joined through a third work is
  applyable with no promotion: "X" pairs with "X (S, #1)" by the rule and a
  `deep_pass_redirect` row joins "X (S, #1)" to "X: A Novel"; or two redirect rows join each
  of the two to a work titled otherwise. The block in step 2 looks only at the two works a
  feed row itself names. Such a cluster shows `MIXED EVIDENCE` or more than one `why:` line,
  and the kind-label `NOTE:`: when you see that note, check how the two works were joined.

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

- Only an operator's row resolves a conflict. A `deep_pass_redirect` row between two works of
  a conflict is blocked (`works_conflict_blocked`): it was written when the two titles were
  identical and says nothing about which volume the bare copy is. Promoting that same pair
  makes the row the operator's; the tool says so ("its source is now operator").
- A `deep_pass_redirect` row directly between two works whose titles differ by a
  kind-of-book label ("X" / "X: A Novel") is blocked too, with a `CONFLICT:` line naming the
  label: the deep pass writes that row for two works with the same title, so one of the
  titles was changed afterwards and nobody has judged the label. Promoting that pair merges
  it. A redirect row between two works with the same title, or a title and its
  series-labelled copy, merges them as before. The block is for the row's own two works
  only: the same two works joined through a third are not blocked (step 1, "What nothing
  here can judge").
- Two works that carry different series labels of one title ("X (S, #1)" beside "X (S, #2)",
  or beside "X (The S Saga, #1)") are blocked in any cluster, whichever copy is the best
  enriched. The one way to merge one book stored under two label spellings is to promote
  exactly that pair: a cluster of those two works alone, promoted by an operator, is applied.
- Promoting the bare copy with BOTH volumes is blocked: the two promotions cannot both be
  right. There is no command that takes a promotion back; delete the wrong
  `detected_duplicates` row by hand, with the owner's go-ahead.
- The same goes for a stale redirect row whose label DOES name another book ("X" beside
  "X: Stories"): do not promote it. While the row exists its whole cluster stays in
  `works_conflict_blocked`, including an "X (S, #1)" that would merge with "X" by itself.
  Delete the row by hand, with the owner's go-ahead; the next dry run plans the rest of the
  cluster as usual.

## 3. Apply (owner's go-ahead for this report)

Take an on-demand backup first (`rollback.md` section 5). **Apply with the enrichment queue
idle**: a deep pass that read a survivor's title before the apply persists by exact title
afterwards, and where the survivor took a new title it would create the bare work again.
Pause the queue (`gcloud tasks queues pause librarian-enrich --location us-central1`), give
a task that is already running time to finish (a pause stops new dispatches only), apply, and
resume it (`... queues resume ...`). The pause is a change to prod: ask for it together with
the apply. Step 4's dry run is what shows a bare work that came back.

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python scripts/clean_catalog.py --merge-works-apply --yes --report data/reports/works-merge-<UTC>.txt
```

One transaction. It plans again and refuses, changing nothing, when the fresh plan holds any
operation the report does not: a new cluster, another survivor, a repoint that became a drop,
a title that changed on a survivor or on the copy it takes its label from. It then prints the
new operations and writes a fresh report: review that one and apply it. A plan that lost
operations applies (they are counted as `skipped_stale`). A survivor that is to take a title is
read once more in front of the first write; if its title is no longer the planned one the
apply refuses and changes nothing.

The apply ends with one count per operation. `recompute_author_profile` is the number of
`recompute_author_profile:` tokens in the report, less any that went stale since (an author
or a cluster that is gone): an author is recomputed, and counted, once, after the last
cluster is merged. The composition section lists an author under every cluster that holds
one of their books (`recompute_author_profiles=[...]`), so those lists can add up to more
than the tokens. The prod apply of 2026-12-24 still printed that larger number (23 for a
report with 16 tokens); nothing was recomputed that the report did not name.

What moves to the survivor: editions (a same-format edition is merged: its reads and narrator
links move; a read of the same reader and date is dropped and counted), pitches and To Read
entries (an active one is dropped where that reader already has an active one on the
survivor), trope links, contributor links, style tags and scout records (the survivor keeps
its own; with none it takes the first other copy's). `import_rows.work_id` and
`web_fallback_searches.work_id` are not repointed (no foreign key, by design).

## 4. Verify

Run the dry run again, always: the merged clusters are gone, and no bare copy of a retitled
survivor has come back (see step 3). Then run the author-credit audit
(`author-credit-repair-203.md`): a merge of two copies credited to two spellings of one author
puts both author rows on the survivor, which is what that tool looks for.

## 5. A lookup that used the wrong work (GH #300, ADR-120)

A lookup of a book the catalog holds under its other title is answered with the held work, when the
place in the series and Hardcover's list of titles agree (`enrichment/same_volume.py`). Nothing in the
catalog changes. Each time is one `work_reused` log line.

**Find** (read-only; not run by the author). `title` is the held work's, `hardcover_title` that of the
record the book asked for was found as. Two books in one line is a wrong one:

```bash
gcloud logging read 'jsonPayload.message="work_reused"' --freshness=30d --limit=200 \
  --format='value(timestamp,jsonPayload.work_id,jsonPayload.title,jsonPayload.hardcover_title,jsonPayload.hardcover_book_id,jsonPayload.series_id,jsonPayload.position)'
```

Cloud Logging keeps lines for 30 days unless the project says otherwise. An import is found later too:
`import_rows.raw_title` beside the title of its `work_id`.

**Stop it.** Correct the held work's link to `series_id` (`series-links-backfill.md` section 7):
`set <work_id> <series_id> <its right place>`, also when the stored place is right. The link is then the
operator's, and the lookup takes Hardcover's links only: that work is never used for another title again.
If it is the other book that Hardcover has at the wrong place, correct its link as well once it has a
work of its own, or the two stay on the `works_same_series_position` list.

**Undo it.** Look the missing book up again (Add a book, or an import): it now gets a work of its own. Then
the reader's book has to move, and no tool does that:
- the reader removes the read or the To Read entry on the wrong work in the app and adds the right book; or
- the owner approves a hand-written repair. An import row says exactly which read it made. A To Read entry
  and a pitch have a creation time to hold against the log line; a read has none.

## Rollback

There is no undo tool. The report lists every id it changes; anything larger is the backup
from step 3.
