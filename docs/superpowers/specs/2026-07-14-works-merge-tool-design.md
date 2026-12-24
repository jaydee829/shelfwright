# Works-Merge Tool + Duplicate-Work Prevention (Design)

**Date:** 2026-07-14 · **Issues:** #141 (unpinned deep pass) #142 (comma-joined authors) +
the dup triage backlog · **Spec status:** self-approved per ground rules (user directive
2026-07-14: "spec the works merge tool").

## Goal

One book = one Work row. Merge the known duplicate clusters (with live user history split
across copies), and close the two mechanisms that mint new duplicates so the merge isn't a
treadmill.

## Verified findings (prod forensics 2026-07-14)

1. **Known duplicate clusters:** *Beware of Chicken* pair `9e9cfc45` (slug-only, malformed
   author `'Casualfarmer, CasualFarmer'`, Justin's 2026-06-19 read) / `a5e56605` (15
   justified tropes, clean author, suggested 2026-06-12) — **same ISBN 9781039452275**;
   *We Are Legion* pair `14c8f3b5`/`7fc21c9e` (punctuation-variant titles); the 6.3
   report-only trio (*Calling Bullshit*, *Yellowface*, and what was then a Beware pair);
   *Wrath of Poseidon* duplicated contributor rows (related but a contributor-level fix).
   Note: *Beware of Chicken 2* is the sequel, NOT a dup — title-prefix matching must not
   collapse series entries.
2. **Why dups mint:** creation-time work matching is identity-based (normalized title +
   author); VARIANT identity defeats it — dirty author strings (#142's comma-joined
   artifact) and punctuation-variant titles. The 6.3 machinery (advisory lock,
   insert_or_requery, normalized-title re-check) prevents same-identity RACE dups only.
3. **Live bug (#141):** the deep-enrichment pass does not pin the invoked work id — its
   persist-side dedup re-check re-resolves by scout-canonical identity and can land
   tropes + the `deep_enriched_at` stamp on a DIFFERENT row (observed: sweep enqueued
   `9e9cfc45`, stamp+tropes landed on `a5e56605` at 21:03:05Z). The invoked row stays
   `never_deep_enriched` forever → requeue loop burning a paid pass per sweep.
4. **Reusable machinery already exists:** `etl/dedup_backfill.py` detects
   `duplicate_works` as a REPORT-ONLY class and owns the proven op-tagged-token gate
   (plan → persisted report → re-plan-fresh apply refusing on any drift, END-marker
   fail-closed parser). The 6.3 rollout also proved the cross-class composition hazard
   (narrator×edition, edition×reading-history cascades lose rows when composed from one
   snapshot) and the deferred-intersections loop discipline — a works merge triggers
   exactly those cascades and must own them internally.

## Delivery shape: two PRs + gated ops

### PR-1 `fix/enrich-pins-work-id` (#141 + #142 — prevention first, it's live)

1. **Pin the invoked work.** The deep pass persists tropes/styles/stamp against the work
   id it was invoked with, full stop. If the persist-side dedup re-check resolves the
   scout-canonical identity to a DIFFERENT existing work: do NOT write there; stamp the
   invoked row (the pass DID complete), and record the detection — insert into a small
   `detected_duplicates` side table (work_id_a, work_id_b, detected_at, source) or, if a
   table feels heavy, log at WARNING with a stable grep token AND surface it in the merge
   tool's plan as a high-confidence input. Recommended: the table — the merge tool then
   has a queryable feed, and the #97 sweep stops re-listing the row. (Migration: one
   table, nullable-free, no backfill.)
2. **Author-cell parsing (#142):** split/normalize comma-joined author fields at import
   parse time. Disambiguation rule: one comma + both tokens re-case-match a single
   plausible name ("Last, First") → single author; otherwise split on commas/`&`/" and ".
   When genuinely ambiguous, single-author wins (fail-safe: a wrong single author is
   mergeable; a wrongly-split author mints entities). Parametrized table of the real
   Goodreads/Libby author-cell shapes. Include a one-off repair query for EXISTING
   comma-joined author rows in the dup triage (report class in the merge tool, not
   auto-fixed).
3. Rehearsal rule 11 applies to the `detected_duplicates` migration: the merge tool (PR-2)
   must not entity-load any model this PR alters when run pre-migration.

### PR-2 `feat/works-merge` — the gated merge tool

Extend `etl/dedup_backfill.py` (same module, same gate, same CLI home in
`scripts/clean_catalog.py`) — do NOT build a parallel tool:

**Detection (plan classes), strongest-evidence first:**
1. `works_same_isbn`: two+ works sharing an `editions.isbn_13` (non-null). Highest
   confidence (catches the Beware pair).
2. `works_same_identity`: normalized(title) equal AND author-token-set overlap ≥ one
   full token (catches exact-title dups with dirty author variants). Normalization =
   the existing `_normalize` PLUS punctuation folding (`[;:()\[\]&.,!?'"-]` → space,
   whitespace collapse) so the *We Are Legion* pair matches. Series guard: works whose
   titles differ by a trailing number/volume token NEVER match (Beware of Chicken 2).
3. `works_detected_duplicates`: rows from #141's detection feed.
4. `works_fuzzy_report_only`: high-similarity title pairs (trigram or token-set ratio)
   — REPORT ONLY, never auto-applied; operator promotes pairs by hand if real.

*Added 2026-12-23 (GH #285; revised the same day after the review of PR #303), ranked between
`works_same_identity` and `works_detected_duplicates`:*

- `works_lookup_rule` (applyable): two works that are one book under the RULE of the catalog
  lookup (`two_phase.find_existing_work`): an Author credit on each with the same name under
  the lookup's author fold, and titles equal under `fold_title`, or one, in full, equal to the
  other without its trailing series label ("Fourth Wing" / "Fourth Wing (The Empyrean, #1)").
  The class calls the lookup's functions; it holds no copy of the rule. It is the rule, not the
  lookup's answers: the lookup takes a credit in any role and returns one best match; the class
  takes Author credits and every pair. Prod held 21 such pairs that no class above found (the
  fold keeps the label's words, and the token overlap is under the fuzzy threshold), so the
  only way in was `--promote-pair`, a write.
- Only the two parts of the rule named above are merged on (`APPLYABLE_LOOKUP_KINDS`;
  `two_phase.title_match` says which part matched). A pair matched by any other part is listed
  under `works_lookup_rule_other_label` (REPORT ONLY) with the part and the dropped text. The
  lookup's third part is one: a kind-of-book label ("X" / "X: A Novel",
  `two_phase.WITHOUT_KIND_LABEL`). The lookup attaches one request on it; this tool would
  delete a work on it, and the label can name another book ("X: Stories"). An operator's
  promotion merges such a pair through the feed class, with a `NOTE:` naming the label.
- `works_lookup_rule_conflict` (REPORT ONLY): the lookup's rule is not transitive ("X" is one
  book with "X (S, #1)" and with "X (S, #2)"; the two volumes are not one book) and the tool
  joins pairs transitively. A group of works connected by lookup pairs in which some two works
  are not a pair is listed whole: every work, every pair, and which two works are different
  books. It is never shortened because a feed row already joins some of its works, and its
  lookup pairs are not applyable edges.
- `works_conflict_blocked` (REPORT ONLY): a cluster the applyable classes built that must not
  be merged, decided on the cluster's works and never on which of them survives: it holds two
  works a conflict says are different books; or two of its works carry different series labels
  of one title (the one exemption: a cluster of exactly two works that is itself an
  operator-promoted pair, the way to merge one book stored under two label spellings); or a
  feed row no operator promoted joins two works of one conflict, or two works whose titles
  are one title only by a part of the rule this tool does not merge on ("X" / "X: A Novel":
  the redirect row was written for two equal titles, so one was edited since, and nobody
  judged the label). Listed with how it was joined and why.
- Only an operator's feed row resolves a conflict (`"operator" in sources`, an allow-list). A
  redirect row is written when persist's exact title-and-author match lands on another row;
  it carries no judgement about the volume, and inside a conflict it can only be stale.
  `--promote-pair` on a pair that already has a redirect row makes that row the operator's
  (`ON CONFLICT ... DO UPDATE SET source`), and says so.
- Every pair states why it was joined (`why:` lines: one per pair and class that found it; a
  lookup pair with the part of the rule, the two titles and the author spellings; a feed pair
  with its source and titles). A cluster joined by more than one class is marked `MIXED
  EVIDENCE`. The reasons are not part of the apply gate's tokens: the gate checks operations.
- **The survivor's title (the one exception to "the survivor's row is kept as it is").** The
  survivor rule is unchanged, so the survivor is whichever copy is better enriched. When its
  title has no recognised series label and a loser is its labelled copy, the survivor takes
  that LABEL: its own title with the label appended ("The Stand" + "(Castle Rock, #1)"), not
  the loser's string. Planned only when (survivor, that loser) is itself a lookup pair of the
  kind "without series label"; a labelled loser reached any other way (another author through
  `works_same_identity`, a hand-promoted pair) leaves the title as it is, with a `NOTE:`. An
  operation of its own (`survivor takes title`, token `retitle_survivor:(survivor id, title
  now, new title)`), applied in the merge's transaction and refused on drift like every other;
  the survivor's title is read again in front of the first write. Otherwise the title the
  survivor keeps is a token too (`keep_title:`). Why: until series are stored (GH #300) the
  label is the only record of the series, and without it the next dry run offers the bare
  survivor and ANOTHER volume as a clean pair. Nothing else of a loser's work row is carried
  over: the survivor's first-publication year, description, genres and moods win.
- What goes stale: `suggestions.because_title` (a pitch's "because you loved X") stores a
  catalog title and is matched to the reader's history by the lookup's title rule
  (`pitches.history_titles`), so a reason stops showing when it names a title of the
  cluster that the survivor's final title does not match; no wrong book is named. Each
  composition counts those in the plan and the report (display only; an estimate, by title
  across readers, not a bound: a reason that names a title outside the cluster and showed
  only through one of the cluster's titles is not counted). A reason naming a bare title
  still matches its labelled copy. The availability
  cache is keyed by title and
  author strings too: a retitled survivor is looked up under its new title and the old rows
  expire.
- The token block is versioned (`== PLAN TOKENS v2 ==`): a report and the apply must come from
  the same version of the code, and either mismatch refuses.
- Per work the report shows the first-publication year and each edition's format and ISBN, and
  notes a cluster whose works disagree on the year or whose series position is not one whole
  number (#0.5, #1-3). Display only.
- The terminal plan prints every applyable cluster and composition; a report-only class past 20
  clusters says how many more and names the report.
- `--merge-works` plans inside a `REPEATABLE READ, READ ONLY` transaction on Postgres.
- Residuals, for the reader of the report: two authors whose names fold alike and two titles
  that fold alike ("The Stand" / "Stand", "C++ Primer" / "C Primer") are pairs; two works alone,
  "X" and "X (S, #2)", are an applyable pair nothing here can judge; classes still chain through
  one union-find (blocked only as `works_conflict_blocked` says); and a deep pass in flight on
  a survivor that takes a title persists by exact title and can recreate the bare work, so the
  apply is run with the enrichment queue idle and followed by a dry run (see the runbook).

**Survivor selection (deterministic, stated in the report):** most justified trope links,
then `deep_enriched_at` newest, then most editions, then lowest UUID (tie determinism).

**Merge composition (single transaction per cluster, internally ordered):**
1. Editions: repoint loser editions to survivor; on `uq_editions_work_format` collision,
   merge the edition pair — keep survivor's edition row, repoint the loser edition's
   `reading_history` and `edition_narrators` to it (reading_history collisions on
   `uq_reading_history_user_edition_date` = the same read event recorded twice → keep
   survivor's row, drop the loser's; COUNT and report as `dropped_duplicate_reads`).
2. Suggestions: repoint to survivor; on `uq_suggestions_active` collision keep the
   survivor's active row (drop loser's; count).
3. Trope/style links: union — insert loser links missing on survivor (carry
   justification/relevance), drop the rest.
4. Contributors: union by (author_id, role); the #142 malformed-author rows do NOT get
   copied when a clean equivalent exists on the survivor (report them).
5. Availability cache/user_libraries: keyed by title/author strings, not work id — no
   action (state this in the module docstring so nobody "fixes" it later).
6. Loser Work row deleted last; orphaned Authors reported via the existing
   `_plan_orphan_authors` loop discipline (re-run dry-run until clean, the 6.3 pattern).
   Deleting a work must first delete its `detected_duplicates` rows on BOTH sides
   (`work_id_a` and `work_id_b`) — the FKs deliberately have no ON DELETE behavior (a
   dangling detection referencing a now-gone work is a plan bug, and the deliberate choice
   is to fail loud on the FK rather than silently cascade). PR-2 must also treat the
   `detected_duplicates` feed as UNORDERED pairs: both `(A, B)` and `(B, A)` rows can exist
   for the same cluster (the composite PK is `(work_id_a, work_id_b)`, not order-normalized),
   so detection/planning must de-duplicate by the unordered pair, not assume a single
   canonical row per cluster.

**Gate:** identical to dedup/repair: op-tagged tokens per action (repoint/drop/link-copy
tagged with their op + ids), report under `data/reports/works-merge-<UTC>.txt` with the DB
target header, apply re-plans fresh and refuses on ANY addition or op-flip, single
transaction, per-class applied counts, convergence loop (steps 2→3 of the 6.3 runbook).
The deferred-intersections lesson applies WITHIN this tool: a cluster whose merge
composition would touch a reading_history row twice in one plan defers the second
composition to the next dry-run loop rather than composing from one snapshot.

**Tests (the 6.3 bar):** parametrized unit tables for detection (incl. the series guard,
the sequel non-match, punctuation folding) and survivor selection; e2e-shaped
db_integration round-trips: full merge of a Beware-shaped cluster (split read events →
one work, both reads preserved, no constraint violations), collision classes
(same-format editions, same-day duplicate reads, double active suggestions), drift-gate
refusal with zero mutations, convergence re-plan. Fixture test that DROPS
`detected_duplicates` to mirror pre-migration prod (rule 11) if PR-1's migration hasn't
been applied when the tool runs.

### Ops (after both PRs, the usual gate)

Deploy → dry-run → operator reviews the cluster report (expected: Beware pair,
We Are Legion pair, Calling Bullshit, Yellowface; fuzzy class report-only) → approval →
apply → convergence dry-run. Then one `--requeue-unenriched` check: `9e9cfc45` disappears
from the plan (merged away), closing the #141 requeue loop for good.

## Out of scope

- Wrath of Poseidon's duplicated CONTRIBUTOR rows (same author twice on one work) — a
  contributor-level dedup, add as a small report class if cheap, else separate.
- Retroactive global fuzzy dedup beyond the known clusters — the fuzzy class stays
  report-only until the operator has seen a few reports' precision.
