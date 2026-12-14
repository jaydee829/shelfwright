# Style vocabulary: build plan (four PRs)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement one PR of this plan at a time. Steps use checkbox (`- [ ]`) syntax for tracking. Each PR gets its own branch, its own review and its own merge approval.

**Goal:** Replace free-text style values with tags from a managed vocabulary, tagged from web evidence first and gated memory second, without a day on which readers see worse data than they do now.

**Architecture:** New tables sit beside the legacy `styles` tables. Readers are switched first, with a per-work fallback to the legacy rows; writers are switched second; the catalog is re-scouted by an operator tool; the legacy tables are retired last, from a persisted id list. One service module (`style_vocab/service.py`) is the only writer of the new tables.

**Tech Stack:** FastAPI, SQLAlchemy 2.0, Alembic, Postgres + pgvector; React + Vite + vitest; Gemini (grounded) for the scout; Resend SMTP for the digest.

**Spec:** `docs/superpowers/specs/2026-12-11-style-vocabulary-design.md`. Decision record: ADR-076. Issues: #72, #82, #178.

## Owner decisions this plan is built on

- Merge rule is two of three. Evidence first; memory fills gaps behind the identity gate. Every tag carries `evidence` or `memory`.
- A book can be told in more than one grammatical person. Evidence and memory naming different persons are **both stored and both visible**. Nothing is ever hidden as "disputed". `perspective` holds up to five tags.
- `production_quality` (edition) and `consistency` (narrator) are evidence-only.
- `production_quality` and `performance_type` attach to the audiobook edition; `consistency` to the narrator.
- An author's profile is one scouted career-wide profile, worth two virtual works, blended with the author's tagged works. Scouted and derived values are stored separately, so the weight can change without a re-scout.
- Radar scales are closed. Lists are seeded and grow through `proposed` tags that no consumer sees until accepted.

## Global Constraints

- Read `CLAUDE.md`, `AGENTS.md` and `docs/testing_strategy.md` before starting. TDD. Assert every side effect. Warnings are errors.
- Postgres-only models: unit tests compile SQL with `postgresql.dialect()`; executed DB tests are `db_integration`. The first CI run is a gate.
- No model, search or embedding call in a test. No real call from `style_vocab/service.py`, ever.
- `style_vocab/service.py` is the only writer of `style_vocabulary`, the five tag link tables and `style_scout_records`. Nothing else constructs those rows.
- The app refuses to start when the database is behind the code (ADR-058). A PR with a migration must not merge before the operator migrates prod; say so at the top of the PR description.
- Destructive or paid operator tools follow plan → report → apply (CLAUDE.md rules 6, 7, 11): the report lists ids, apply refuses on any drift, and the tool is rehearsed against the schema that exists when it runs.
- No personal data in committed files. No `[skip ci]`.
- Lint and format before every commit: `uvx ruff check` and `uvx ruff format`; frontend `npm run lint` and `npm test` in `frontend/`.

## What needs the owner's approval

| Step | PR | Why |
|---|---|---|
| Migrate prod to `a7b8c9d0e1f2` | A | A prod schema change (additive). Before the merge. |
| Embed the 151 seeded tags | B | A prod write and about 151 embedding calls (well under a cent). |
| The catalog re-scout | C | The paid step: about 1,200 works, 700 authors, 110 narrators and the audiobook editions, up to seven model calls each. The dry-run report with the measured per-item cost is what is approved. |
| The thin-book sweep's schedule | C | A recurring paid job. |
| Retiring the legacy style tables | C (last step) | Destructive. Its own migration, after a stated wait. |
| The discriminator's schedule and the digest scheduler | D | A recurring paid job and outbound email. |

---

## PR A: data model and service (this PR)

**Scope.** Additive. No reader, enrichment path or prompt changes behaviour. Branch `feat/style-tags-data-model`.

**Files.**
- Create: `alembic/versions/a7b8c9d0e1f2_style_tags.py` (down_revision `f6a7b8c9d0e1`)
- Modify: `src/agentic_librarian/db/models.py` (eight models)
- Create: `src/agentic_librarian/style_vocab/service.py`
- Modify: `src/agentic_librarian/style_vocab/merge.py`, `vocabulary.py`, `trial.py` (the disputed-person rule is removed; `perspective` max is 5; thin is capped at an entity's field count)
- Modify: `src/agentic_librarian/etl/format_cleanup.py` (tolerates the two new foreign keys to `editions`; refuses a merge that would delete an edition holding style tags)
- Modify: `test/conftest.py` (the per-test reset puts the seeded vocabulary back)
- Test: `test/unit/test_style_tags_migration.py`, `test/unit/test_style_tags_service.py`, `test/integration/test_style_tags_migration_db.py`, `test/integration/test_style_tags_service_db.py`
- Docs: this plan, ADR-076, `key_facts.md`, `issues.md`, `docs/runbooks/style-tags-rollout.md`, the spec's revision

**Migration `a7b8c9d0e1f2`.** Eight tables; two are seeded.

| Table | Holds |
|---|---|
| `style_fields` | (entity scope, field, kind). 23 rows. Scopes: `book` (works and authors), `narrator`, `edition`. |
| `style_vocabulary` | One row per tag: scope, field, kind, name, match key, definition, scale position, status, alias, audit columns, created at, embedding `Vector(1536)`. 151 seeded rows, all `approved`, `decided_by = seed`. |
| `work_style_tags` | A work's tags. |
| `author_scouted_style_tags` | An author's scouted, career-wide profile (the prior). |
| `author_style_tags` | An author's blended profile. Derived; no provenance. |
| `narrator_style_tags` | A narrator's tags. |
| `edition_style_tags` | An audiobook edition's tags. |
| `style_scout_records` | One row per scouted entity: when, whether the search fired, queries, sources, verified, outcome and reason, memory gate and reason, field counts by source, thin, the research note, attempts, last failure. |

What the database enforces and what only the service does is listed in the migration's docstring and in ADR-076. In short: free text cannot be a tag (name shape CHECK), two spellings of one tag cannot both exist, a tag cannot be linked under another field or to another kind of entity (composite foreign keys plus a per-table entity CHECK), provenance is required, one scale step per owner per field, and the two evidence-only fields cannot hold `memory`. The service adds the per-field maximum, Title Case, "an edition with tags is an audiobook", alias targets being approved, and replacing as a whole.

**This supersedes #178.** That issue asked for a unique constraint on legacy `styles (category, name)`. There is no such pair in the new model: a tag belongs to a field, and `uq_style_vocabulary_entity_field_match_key` makes it unique there, form-insensitively. The legacy table gets no constraint; it is retired in PR C. Close #178 when PR C's retirement step has run.

**Decisions made in this PR.**
- **The research note is kept**, in `style_scout_records.research_note`, for the latest scout of each entity only. It is replaced by a re-scout, so it does not grow: a few KB times about 3,200 entities is on the order of 10 MB. It is what lets a person see why a book has a tag, and it lets a vocabulary change (a new tag, a redefinition) be re-classified from the stored note without paying for the grounded search again, which is the expensive call. It is text about books from public web pages; there is no reader data in it.
- **The blended author profile is stored** (`author_style_tags`), not computed at read time. PR B's search arm scores tag overlap in SQL across the whole catalog; a profile that exists only as a Python function over every one of an author's works cannot be joined. The cost is staleness, which the service bounds: it recomputes under the author's lock on every store that can change the blend, reads filter on `approved`, and `recompute_all_author_profiles` covers a weight change or a vocabulary decision. `compute_author_profile` is the same blend without the write, and a test asserts the stored rows equal it.
- **`perspective` holds up to five tags**: two grammatical persons, one viewpoint count (Single, Dual, Rotating, Ensemble) and the two modifiers (Unreliable Narrator, Present Tense).
- **Thin is capped at the entity's field count.** An edition has two fields and could never reach the threshold of five; it is thin until both rest on evidence.
- **A failed re-scout does not wipe tags.** If a re-scout finds too little evidence for an entity an earlier scout tagged, the tags and the record's coverage stay, and `attempts`, `last_failed_at` and `last_failure_reason` note the failure.
- **Foreign keys to `works`, `authors`, `narrators` and `editions` have no ON DELETE action**, like every other foreign key in the schema. See the gate in PR C.

**Tests.** Unit: the seed and every CHECK are compared between the vocabulary module, the migration and the models; the planner's rules with an in-memory vocabulary; statement compile-inspection. `db_integration`: upgrade from `f6a7b8c9d0e1` on a scratch database holding legacy style rows (legacy rows and columns unchanged, seed complete), downgrade and upgrade round trip, each constraint tried with raw SQL, replace-not-append, proposed tags invisible, alias resolution, the blend on real rows, and three two-connection races.

**Prod steps.** `docs/runbooks/style-tags-rollout.md`: back up, migrate to `a7b8c9d0e1f2`, verify (8 tables, 23 fields, 151 tags, legacy counts unchanged), then merge. Needs the owner's approval.

**Rollback.** Before the merge: `alembic downgrade f6a7b8c9d0e1` drops the eight tables; nothing else changed. After the merge and before PR C nothing has written to them, so the same downgrade (with the previous image) loses nothing.

- [ ] Migration, models, drift tests
- [ ] Service and its tests
- [ ] Docs, runbook, ADR
- [ ] Owner migrates prod, then merges

---

## PR B: readers

**Scope.** Every reader of style data reads tags when a work has them and the legacy rows when it does not. No writer changes. Has visible frontend changes, so desktop and mobile, light and dark screenshots are part of the PR.

**The fallback rule, stated once and used everywhere:** a work is "tagged" when it has a `style_scout_records` row with `outcome = 'tagged'`. A tagged work is read from the tag tables only. Any other work is read from the legacy tables exactly as today. The rule lives in one function in a new read module; no caller re-implements it.

**Files.**
- Create: `src/agentic_librarian/style_vocab/reads.py` (the fallback rule; tag-overlap scoring; radar and cloud aggregation over tags)
- Modify: `src/agentic_librarian/mcp/server.py` (search style arm, negative targets, `get_work_details`, `_vibe_score`)
- Modify: `src/agentic_librarian/api/analysis.py`, `api/analysis_style.py` (radar from scale position; cloud counts every tag of the cloud fields)
- Modify: `src/agentic_librarian/api/main.py` (`GET /api/works`: one `styles` entry per tag)
- Create: `scripts/embed_style_vocabulary.py` (operator: embed approved tags that have no embedding; dry run prints the count)
- Modify: `frontend/src/` Analysis components and the work detail view
- Test: unit tests per reader with fakes; `db_integration` for the SQL; vitest; QC screenshots

**Reader by reader.**

| Reader | Tagged works | Untagged works |
|---|---|---|
| Search style arm | Map each target to approved book tags (exact match on the tag's match key first; nearest tag by embedding within a field otherwise). Score a work by the sum over matched tags it carries, an evidence tag counting more than a memory tag (`EVIDENCE_WEIGHT = 1.0`, `MEMORY_WEIGHT = 0.6`, named constants; the owner sets the numbers). | Today's minimum-distance arm over legacy rows. The two arms' results are ranked into the same pool by rank, not by raw score, because the scores are not comparable. |
| Negative targets | A work carrying an excluded tag is penalised. | Today's minimum distance. |
| To Read ranking | Mean of the work's approved tag embeddings. | Today's mean of style embeddings. |
| `get_work_details` | `{field: [tags]}`; no author overlay. | Today's `{field: name}` wrapped as a one-item list, so the shape is one shape. |
| Analysis radar | Mean of `scale_position ÷ (steps − 1)` over the reader's tagged works. No embedding, no API key. | Today's projection, for those works only. The two are averaged weighted by work count. |
| Analysis style cloud | Every tag of `tone`, `style`, `dialogue_style`, `perspective`, `narrative_structure`. | Today's one value per field. |
| `GET /api/works` | One `{attribute, name}` per tag. | Unchanged. |

**Migrations.** None expected. If tag-overlap search needs an index beyond `ix_work_style_tags_vocabulary_id`, measure first.

**Prod steps.** After merge and deploy: run `scripts/embed_style_vocabulary.py` (dry run, then apply). Owner approval. Until PR C has scouted something, every work is untagged and every reader takes the legacy path, so this PR is behaviour-neutral on prod the day it ships. That is also its rollback: revert the PR.

**Tests that matter.** A catalog with tagged and untagged works side by side through every reader; a work whose scout was `not_enough_evidence` (untagged: legacy path); proposed and rejected tags never returned by any reader; the radar with zero tagged works equals today's output exactly.

**As built (ADR-077).** Where this differs from the table above, this is what the code does.

- **Weights.** Evidence 1.0, memory 0.6, and the author's blended profile 0.3, the last only in fields where the book has no tag of its own (`reads.py`: `EVIDENCE_WEIGHT`, `MEMORY_WEIGHT`, `AUTHOR_PROFILE_WEIGHT`). Exclusions ignore provenance and never use the author's profile.
- **One pool by distance, not by rank.** A tagged work's score is the mean over the requested styles of `1 − similarity × weight` (1 for a style it does not carry). That is a cosine distance, the scale the trope arm and the legacy style arm already use, so tagged and untagged works merge by score and the exclusion rule still compares distances. Rank interleaving was dropped because it needs a second, intrinsic scale anyway once no untagged work is left, and it puts the weakest tagged match above strong untagged ones while few works are tagged. The residual is in `reads.py`'s docstring: the two kinds of work are not measured the same way.
- **Request to tag.** An exact tag name in any spelling maps without an embedding; anything else maps to the single nearest approved book tag. No similarity floor (the legacy arm has none).
- **Tag embeddings.** `scripts/embed_style_vocabulary.py` is the planned way. The search tools also fill missing book-tag embeddings before opening their session, but only once a work is tagged, so nothing is embedded or written before PR C. If they cannot (no key, quota), free-text requests use the legacy arm for every work.
- **`get_work_details`, untagged work.** The legacy shape is kept as it is (`{field: one name}`), not wrapped in a list, so an untagged work's answer is byte-for-byte what it was.
- **To Read ranking.** A tagged work's vector is the mean of its tag embeddings weighted as in matching.
- **Radar.** Evidence and memory tags count alike.
- **Analyst prompt.** Lists the approved book tags from the seed (a constant); a tag accepted later is not in the prompt until PR D reads the list from the database.
- **Tie order.** Works with equal scores are returned in id order; before, their order was whatever the rows arrived in.
- **Word cloud.** A label too long for the box at its frequency's size is shrunk to fit (it used to be dropped; "Third-Person Limited" was). On a phone a 20-word cloud can still drop two or three small words for lack of room.

**Operator tools found that PR C must change before the first tag is written** (not changed here): `etl/dedup_backfill.py` (deletes works, editions, authors, narrators; knows only the legacy style tables), `etl/contributor_dedup.py` (deletes authors and narrators; does not recompute a profile), `etl/format_cleanup.py` (refuses an edition merge that holds tags), `etl/concurrent_create_audit.py` (audits duplicate legacy styles only), and the writers `etl/persist.py`, `enrichment/two_phase.py` and `scouts/style_manager.py`, which keep giving new books legacy rows.

- [x] Read module and the fallback rule
- [x] Search arm, negative targets, To Read ranking
- [x] `get_work_details`, `/api/works`
- [x] Analysis radar and cloud; frontend; screenshots
- [x] Embedding script; runbook
- [ ] Owner: run the embedding command on prod after deploy

---

## PR C: writers, the re-scout, and retirement

**Scope.** New books are tagged by the evidence scout. An operator tool re-scouts the existing catalog. Thin books are re-scouted on a schedule. The legacy tables are retired last.

**Gate before the first tag is written.** The tag tables hold foreign keys to `works`, `authors`, `narrators` and `editions` with no ON DELETE action. Every tool that deletes one of those rows must carry or drop the tags first, in the same PR that starts writing them:
- `etl/dedup_backfill.py` (works merge: deletes works, editions, authors, narrators). On a merge the survivor keeps its own tags and scout record; the loser's are deleted; if only the loser had them they are moved. The report lists each by id.
- `etl/contributor_dedup.py` (deletes authors and narrators): same rule, then `recompute_author_profile` for the survivor.
- `etl/format_cleanup.py` (edition merge): already refuses when a doomed edition holds style tags (PR A); leave it refusing or teach it the move.
- Any writer that changes a work's authors must call `recompute_author_profile` for the old and the new author.
Each gets a `db_integration` test with tags on the rows it deletes.

**Files.**
- Modify: `src/agentic_librarian/enrichment/two_phase.py`, `etl/persist.py` (deep enrichment calls `EvidenceStyleScout` and `service.store_scout`; the legacy `StyleScout` call and `StyleManager` writes stop for new books)
- Create: `src/agentic_librarian/style_vocab/pipeline.py` (research → classify ×3 → merge → probe → gate → memory classify → `store_scout`, for each of the four entities; the one place the steps are sequenced)
- Create: `src/agentic_librarian/etl/style_rescout.py`, `scripts/rescout_styles.py` (the operator tool)
- Create: `src/agentic_librarian/etl/style_thin_sweep.py` and its Cloud Scheduler entry
- Modify: the three dedup and merge tools above
- Create: `alembic/versions/<next>_retire_legacy_styles.py` (the last step, its own PR section)

**The re-scout tool** (plan → report → apply, resumable, with a call budget).
- `--plan`: lists every work, author, narrator and audiobook edition with no `tagged` scout record, by id, and writes the list to a JSON report with a hash. It makes no model call. It prints the worst-case call count (seven per entity) and a cost estimate from the trial's per-phase token counts.
- `--apply --report <file> --max-calls N`: refuses unless the report's hash matches and every listed id still exists. Scouts from the list, committing one entity at a time, so a stopped run loses at most one entity. Stops cleanly when the next entity could exceed `N`. Re-running the same report skips entities scouted since (a `tagged` record newer than the report). Entities added to the catalog after the report are not scouted by it; the next `--plan` picks them up.
- A first `--apply --max-calls` small enough for about twenty works is the smoke test: read the stored tags before approving the full run.
- It writes only through `service.store_scout`.

**The thin sweep.** Re-scouts entities from `service.list_thin` whose last scout is older than the interval (30 days for a thin book published within a year, 180 for an older one, 7 after "search did not fire"), bounded per run by a call budget. Same pipeline as the first scout.

**Cut-over order (how legacy and tag data coexist).**
1. PR A: tag tables exist, empty. Everything reads and writes legacy.
2. PR B: readers prefer tags per work. Nothing is tagged, so nothing changes.
3. PR C deploy: new books are tagged; they are no longer given legacy rows. Existing books still have only legacy rows and still read from them.
4. Re-scout applied in budgeted runs: each scouted book moves from the legacy path to the tag path the moment its record is `tagged`. A book with not enough evidence stays on the legacy path. The catalog is mixed for as long as the re-scout takes; every reader handles that by construction.
5. After the re-scout report shows the catalog covered: the owner decides what a reader sees for a book with no evidence (legacy rows, or nothing). Then the legacy fallback is removed from the readers in a small PR.
6. Retirement: a migration that refuses unless a persisted id list of `styles` rows matches the table (count and hash), then drops `work_styles`, `author_styles`, `narrator_styles` and `styles`. Run no sooner than a stated period after step 5 (proposed: 30 days), after a named backup. `StyleManager`, the legacy scout prompts and the style paths in the dedup tools are deleted in the same PR. #178 closes here.

**Prod steps needing approval.** The re-scout apply (each budgeted run is the same approved report); the sweep's schedule; the retirement migration.

**Rollback.** Steps 3 and 4 are reversible by flag: `STYLE_TAGS_WRITE=off` returns enrichment to the legacy scout, and readers fall back per work if the `tagged` records are deleted (an operator statement in the runbook). Step 6 is not reversible except from the backup, which is why it waits.

**As built (ADR-078).** Where this differs from the text above, this is what the code does.

- **The switch** is `STYLE_SCOUT_MODE` = `legacy` (default) | `both` | `tags`, not
  `STYLE_TAGS_WRITE`. deploy.yml reads it from a repo Variable defaulting to `legacy`
  (the model settings are not in deploy.yml; add them there to change them in prod).
  `both` keeps the legacy `StyleScout` and adds the evidence scout; `tags` drops the legacy
  scout from the deep tier and from the edition completion. Rollback step 1 is setting it
  back to `legacy`.
- **Where the scout runs.** Not inside the deep pass: a deep pass that returns `done` or
  `redirected` (and an audiobook edition completion) enqueues its own Cloud Tasks request,
  `POST /internal/style-scout/{work_id}`. It scouts the work, its audiobook editions, its
  authors and its narrators that have no scout record, so an author is scouted once. It
  always answers 200; failures are noted on the scout record (`service.record_scout_failure`),
  an outage stops the request, no subject starts after 150 s (a started one may go on 60 s
  more), at most 3 rounds and 2 redeliveries. An `empty` deep pass requests nothing: it is
  redelivered up to 8 times, and the re-scout finds the work as never scouted.
  `etl/persist.py` and `scouts/style_manager.py` are unchanged: in `tags` mode they simply
  receive no legacy style data.
- **Pipeline** `style_vocab/pipeline.py` as planned, with call counts by phase for budgets.
  A research call that raised is counted as the attempts it made (worst case when unknown).
- **Models.** `STYLE_RESEARCH_MODEL` and `STYLE_CLASSIFY_MODEL`, both defaulting to the
  grounding model. Pricing checked 2026-12-12 on https://aistudio.google.com/docs/pricing and
  https://aistudio.google.com/docs/google-search: Gemini 2.5 grounding is billed per
  grounded prompt (1,500 a day free, shared by 2.5 Flash and Flash-Lite, then $35 per 1,000);
  Gemini 3 and newer per search query (5,000 a month free, shared by all 3+ models, then $14
  per 1,000; one request can run several queries, and `webSearchQueries` omits uncited
  ones). Not verified: 2.5 Flash's own token row, whether the allowances are per project or
  per billing account, queries per research call, and token sizes per call. Recommended:
  research stays on `gemini-2.5-flash`; classify stays there for the pilot, with
  `gemini-2.5-flash-lite` to be compared on the pilot's notes. Estimate for 2,184 entities:
  about $35 of tokens plus $0 to $76 of grounding depending on pacing (runbook table).
- **Re-scout tool** as planned, with: reasons `never_scouted`, `failed_due`, `thin_due`,
  `explicit` (`--ids`), `--only`, `--limit` (round-robin across kinds), a cost estimate per
  billing unit, `--max-calls` and `--max-grounded-calls` both required, worst case reserved
  per entity in flight, bounded concurrency and pacing, one pause then stop on a transient
  outage, immediate stop on a rejected key. Resume = a scout record attempted at or after the
  report's time. A vanished entity is skipped and reported. One apply at a time (session
  advisory lock, namespace 173). A tagged, not-thin entity is never due; a re-scout that
  again finds too little evidence waits the thin interval, not the 7-day one.
- **Thin sweep** is `rescout_styles.py --sweep` (plan what is due, apply at once under the
  budgets), not a separate module. No Cloud Scheduler entry: the runbook describes one for
  the owner to approve.
- **Rollback tool** `scripts/rollback_style_tags.py`: plan the entities whose scout record
  was written in a window, review, apply exactly that list through the service, recompute
  blends; refuses on drift and while a re-scout runs.
- **Maintenance tools.** Works merge, contributor dedup and the constraint dedup gate carry
  or drop tags (`etl/style_tag_merge.py`), list each operation by id, tokenise it (a move
  that became a drop refuses the apply) and recompute blends. `format_cleanup` keeps
  refusing (it cannot plan an edition merge once the tag tables exist); `isbn_repair`
  deletes nothing; `etl/concurrent_create_audit.py` still audits legacy styles only (it
  deletes nothing). No writer in this PR changes a work's authors except the merges, which
  recompute.

**Legacy retirement, not in this PR** (cut-over steps 5 and 6 above): once the re-scout
report shows the catalog covered and the owner has decided what a reader sees for a book
with no evidence, a small PR removes the legacy fallback from `reads.py`. No sooner than 30
days later (owner to confirm), after a named backup: a migration that refuses unless a
persisted id list of `styles` rows matches the table by count and hash, then drops
`work_styles`, `author_styles`, `narrator_styles` and `styles`; the same PR deletes
`StyleManager`, the legacy `StyleScout` prompts, `STYLE_SCOUT_MODE`'s `legacy` and `both`,
and the legacy style paths of the dedup tools. #178 closes there.

**Follow-up, deferred by the owner:** a similarity floor for mapping a free-text style
request to the nearest tag (`reads.py`), to be set from real requests once works are tagged.

- [x] Merge and dedup tools carry tags (the gate)
- [x] Pipeline; enrichment switch behind a flag
- [x] Re-scout tool, with an e2e test of plan → apply → resume and of every refusal
- [x] Thin sweep (manual); scheduler described, not created
- [x] Runbook
- [ ] Owner: mode switch, pilot, batches (runbook)
- [ ] Fallback removal (small PR)
- [ ] Retirement migration (separate approval)

---

## PR D: the discriminator and the digest

**Scope.** `proposed` tags get decided by an agent; the operator gets a periodic email.

**Files.**
- Create: `alembic/versions/<next>_style_vocabulary_decisions.py` (the append-only decisions log the spec describes: vocabulary id, decision, decided by, decided at, reason, alias, evidence JSON)
- Create: `src/agentic_librarian/style_vocab/discriminator.py` (one grounded call per proposal; `accept`, `alias` or `reject`; the search must be shown to have fired)
- Modify: `src/agentic_librarian/style_vocab/service.py` (`decide(vocabulary_id, decision, ...)`: sets status and audit columns, re-points links on an alias, appends to the log, then `recompute_all_author_profiles`; `remove(...)` for the owner)
- Create: `scripts/style_vocabulary.py` (operator: list proposed, decide by hand, remove a tag)
- Create: `src/agentic_librarian/style_vocab/digest.py` (through `access/mailer.py` to `ACCESS_REQUEST_NOTIFY_TO`)
- Create: the two Cloud Scheduler entries

**Rules the tests pin.** A discriminator failure leaves the tag `proposed`. An `alias` whose target is not an approved tag of the same field is a failure, not a write (the database already refuses another field). A scale is never touched. Accepting makes existing links visible with no re-scout. Removal without an alias keeps the links, so re-approving undoes it.

**Prod steps needing approval.** The migration; turning on the two schedulers.

**Rollback.** Turn the schedulers off; proposed tags stay invisible, which is the state before this PR.

**As built (ADR-085).** Where this differs from the text above, this is what the code does.

- **Two migrations.** `c9d0e1f2a3b4`: `style_vocabulary_decisions` (append-only by trigger;
  decision `accept` / `alias` / `reject` / `remove` / `deferred`, decided_by, decided_at,
  reason, alias_to, the accepted definition, the previous status, evidence JSON) and
  `style_vocabulary_digests` (each digest sent and its window). `d0e1f2a3b4c5`: the four
  `performance_type` tags (owner, 2026-12-13) and Dual Narration's "Two narrators..." wording.
- **The discriminator** makes a grounded research call (line format, no tag list) and an
  ungrounded decision call (JSON), because one call can have neither the field's context nor a
  provable search on 2.5 Flash. Its answer is checked in code; any failed check is a
  `deferred` log row and the tag stays proposed.
- **`decide`** recomputes only the affected authors, after commit, each in its own
  transaction (not `recompute_all_author_profiles` inside the decision), and refreshes the
  affected scout records' coverage. The owner's `decide accept` on a rejected tag re-approves it.
- **The classify and memory prompts read the database's vocabulary** (owner: an accepted tag
  is live at once). Byte-identical to the seed's with the seeded tags (golden tests).
- **Schedulers**: Cloud Run jobs and paused Cloud Scheduler triggers in
  `infra/12-style-vocabulary-jobs.sh` (discriminator daily 03:00, digest Mondays 08:00 Pacific).
- **Trial**: `scripts/style_vocabulary.py trial --input <json>` decides proposals from a file
  and writes nothing; legacy styles can be its inputs (never comparison targets).

- [x] Decisions log migration
- [x] `decide` and `remove` in the service
- [x] Discriminator agent
- [x] Operator command
- [x] Digest and schedulers (created paused)
- [ ] Owner: migrate prod, merge, trial on the waiting proposals, run infra/12, resume triggers

---

## Open questions for the owner, by the PR that needs the answer

**Before PR B**
1. Evidence against memory in matching: the plan proposes weights 1.0 and 0.6. Confirm or set the numbers. Should the reader ever see which tags came from memory?
2. Should `humor_style` count in the style cloud?
3. For a work with tags, `get_work_details` stops overlaying the author's values. Confirm that an empty field is shown as empty.
4. Should the Analyst be given the approved tag list so that reader requests become exact tags?

**Before PR C**
5. The re-scout budget, and whether the Claude backend (no grounding record) may ever run the style scout.
6. The thin intervals (30, 180 and 7 days) and the threshold of five evidence fields.
7. A re-scout that succeeds with fewer evidence fields than the stored scout replaces it today. Keep the richer one instead?
8. What a reader sees for a book with not enough evidence once the fallback is removed.
9. How long the legacy tables are kept after the switch (proposed: 30 days).

**Before PR D**
10. ~~Digest frequency, and whether an accepted tag waits for a digest before entering classify prompts.~~
    Decided 2026-12-13: weekly; an accepted tag is live at once and the owner removes afterwards (ADR-085).
11. ~~Whether `performance_type` is open to proposals.~~ Decided 2026-12-13: closed, like a scale,
    completed with Multicast, Dramatized, AI Narration and Abridged, maximum 4 (ADR-085).
