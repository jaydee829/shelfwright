# To Read list and Reading now (PR 1 of 3) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the Picks tab with a To Read list that has a Reading now state, backed by a new `to_read` table, without changing what the Librarian does yet.

**Architecture:** A new `to_read` table owns list membership and the reading state; `suggestions` is left intact and keeps its current role until PR 2. A small service module holds every state transition; the API, the import worker, `add_read_event` and the Librarian's existing tools all go through it. Two transitional writes keep today's behavior (the Librarian still auto-adds; Remove still frees the book for search).

**Tech Stack:** FastAPI, SQLAlchemy 2.0, Alembic, Postgres; React + Vite + vitest; existing QC screenshot harness.

**Spec:** `docs/superpowers/specs/2026-12-10-to-read-list-design.md` (read it first, with the mock-up `docs/superpowers/specs/2026-12-10-to-read-list-mockup.html` open in a browser). This plan covers the spec's "Delivery" item 1 only. PR 2 (#163) and PR 3 (#68) get their own plans.

## Global Constraints

- Read `CLAUDE.md`, `AGENTS.md` and `docs/testing_strategy.md` before starting. TDD. Assert every side effect. Warnings are errors.
- States: `saved` | `reading` | `finished` | `removed`. Sources: `chat` | `reader` | `import`. Labels: "Saved from chat", "Added by you", "Imported".
- Formats are exactly `ebook`, `audiobook`, `paperback`, `hardcover`. Never write "Unknown" from the new code paths.
- A tap never calls a model, never adds a `messages` row.
- Saving, removing, starting or putting back never writes `reading_history`.
- The migration never deletes or updates existing `suggestions` or `reading_history` rows.
- Every query is scoped to the authenticated user; another user's entry id is a 404.
- Postgres-only models: unit tests compile SQL with `postgresql.dialect()`; executed DB tests are `db_integration` (CI). The first CI run is a gate.
- Year field: plain numeric text input, no stepper arrows, accepts 1900 through the current year.
- No personal data, real emails or real user names in committed files. No `[skip ci]` anywhere.
- Lint and format before every commit: `uvx ruff check` and `uvx ruff format`; frontend `npm run lint` and `npm test` in `frontend/`.
- The app refuses to start when the DB is behind the code (ADR-058). The PR must not merge before the operator migrates prod; say so at the top of the PR description.

## Review Focus

1. Double tap or two requests saving the same work: one active row, a 200 with the existing entry, never a 500 (unique-violation race). Test in Task 2.
2. Finishing a book whose work and date are already in history (`already_logged`): the entry still becomes `finished`, no duplicate history row. Test in Task 3.
3. "Add a book" with a title that does not resolve to a work: a clear 4xx message, no `to_read` row. Test in Task 5.
4. Finish input: neither year nor date, a year before 1900 or after the current year, a future date: 422 with a readable message; year alone is stored as 1 January; exact date wins over year. Test in Task 5.
5. Illegal transitions (start a `reading` or `finished` entry, put back a `saved` one, restore an entry when another active entry for that work now exists): 409, state unchanged. Test in Task 2.

---

### Task 1: Schema and migration

**Files:**
- Modify: `src/agentic_librarian/db/models.py` (add `ToRead`; add nullable `Suggestions.turn_id`, `Suggestions.because_tropes`, `Suggestions.because_title`, `Message.turn_id`)
- Create: `alembic/versions/e5f6a7b8c9d0_to_read.py` (down_revision `d4e5f6a7b8c9`)
- Test: `test/unit/test_to_read_model.py`, `test/integration/test_to_read_migration.py`

All schema for the three PRs ships in this one revision so prod is migrated once. The four extra columns are unused until PR 2 and PR 3.

**Interfaces:**
- Produces: `ToRead` ORM model, table `to_read`:
  `id UUID pk`, `user_id FK users.id NOT NULL index`, `work_id FK works.id NOT NULL index`, `source String NOT NULL`, `state String NOT NULL default 'saved'`, `suggestion_id FK suggestions.id NULL`, `format String NULL`, `started_at timestamptz NULL`, `resolved_at timestamptz NULL`, `created_at timestamptz NOT NULL default now`.
  CHECK constraints on `source` and `state` values. Partial unique `uq_to_read_active` on `(user_id, work_id) WHERE state IN ('saved','reading')`. Relationships `work`, `suggestion`.
- Produces: `suggestions.turn_id UUID NULL`, `suggestions.because_tropes JSONB NULL`, `suggestions.because_title Text NULL`, `messages.turn_id UUID NULL`.

- [ ] **Step 1:** Unit test `test_to_read_partial_unique_compiles` : compile `CreateIndex` for `uq_to_read_active` with `postgresql.dialect()` and assert the WHERE clause names both active states. Run, expect fail.
- [ ] **Step 2:** Add the model and columns. Run, expect pass.
- [ ] **Step 3:** Integration test `test_upgrade_copies_active_suggestions` (`db_integration`): at revision `d4e5f6a7b8c9` (the true pre-state schema, per CLAUDE.md rule 11) seed one user with suggestions: `Suggested` with context `"recommendation"`; `Suggested` with `imported:to-read`; `Suggested` with `imported:currently-reading`; `Dismissed`; `Removed`; `Read`. Upgrade to head. Assert exactly three `to_read` rows: (`chat`, `saved`, `suggestion_id` set), (`import`, `saved`, `suggestion_id` NULL), (`import`, `reading`, `started_at == suggested_at`, `format` NULL). Assert every `suggestions` row is byte-for-byte unchanged in its original columns. Assert downgrade drops the table and columns and leaves `suggestions` intact.
- [ ] **Step 4:** Write the migration (raw SQL `INSERT ... SELECT` for the copy; `context LIKE 'imported%'` decides `import`). Run the integration test against the compose Postgres if available (`POSTGRES_HOST=localhost`); otherwise CI is the gate, and say so in the PR.
- [ ] **Step 5:** Confirm `test/unit/test_migration_guard.py` still passes with the new head. Commit.

### Task 2: To Read service

**Files:**
- Create: `src/agentic_librarian/toread/__init__.py`, `src/agentic_librarian/toread/service.py`
- Test: `test/unit/test_to_read_service.py` (pure rules), `test/integration/test_to_read_service_db.py`

**Interfaces:**
- Produces (all take an open `Session`, never commit):
  - `class InvalidTransition(Exception)`; `class EntryNotFound(Exception)`
  - `save(session, *, user_id: UUID, work_id: UUID, source: str, suggestion_id: UUID | None = None) -> tuple[ToRead, bool]` : get-or-create the active entry via `insert_or_requery` (`db/get_or_create.py`); an existing entry keeps its `source`, and gains `suggestion_id` if it had none.
  - `start(session, *, user_id, entry_id, fmt: str) -> ToRead` : `saved` → `reading`, sets `format`, `started_at`.
  - `put_back(session, *, user_id, entry_id) -> ToRead` : `reading` → `saved`, clears `started_at`; keeps `format`.
  - `remove(session, *, user_id, entry_id) -> ToRead` : active → `removed`, sets `resolved_at`. Transitional: if `suggestion_id` points at a `Suggested` suggestion, set it to `Removed` (frees the book for search until PR 2).
  - `restore(session, *, user_id, entry_id) -> ToRead` : `removed` → its previous active state (`reading` if `started_at` is set, else `saved`); reverses the transitional suggestion write; `InvalidTransition` if another active entry for the work exists.
  - `mark_finished(session, *, user_id, work_id) -> bool` : active entry for the work → `finished`, `resolved_at` set; returns whether one was resolved.
  - `list_entries(session, *, user_id, states: tuple[str, ...] = ("saved", "reading")) -> list[ToRead]` : eager-loads work, contributors, tropes, suggestion; `reading` first, then newest first.
  - `active_work_ids(session, *, user_id) -> set[UUID]`
  - `VALID_FORMATS = ("ebook", "audiobook", "paperback", "hardcover")`

- [ ] **Step 1:** Write failing DB tests, one per function, asserting every column the function promises to touch and that no `reading_history` row is ever created. Include Review Focus 1 (`test_save_twice_returns_same_entry`, and a two-session race test following `test/integration/test_concurrent_trope_links.py`) and Review Focus 5 (parametrized illegal transitions, each asserting state unchanged). Include `test_other_users_entry_is_not_found`.
- [ ] **Step 2:** Implement. Run unit tests; integration in CI or compose.
- [ ] **Step 3:** Commit.

### Task 3: History writes, imports, exclusion and the Librarian's existing tools

**Files:**
- Modify: `src/agentic_librarian/enrichment/two_phase.py` (`add_read_event`), `src/agentic_librarian/imports/worker.py`, `src/agentic_librarian/mcp/server.py` (`log_suggestion`, `update_suggestion_status`, `get_active_suggestion_work_ids`, the exclusion list in `search_internal_database`)
- Test: extend the existing tests for each of those (find them with `grep -rn "_resolve_active_pick\|_upsert_suggestion\|get_active_suggestion_work_ids" test/`), plus `test/integration/test_to_read_wiring_db.py`

**Interfaces:**
- Consumes: Task 2 functions.
- Produces: `add_read_event(...)` result gains `to_read_resolved: bool`; `pick_resolved` keeps its meaning.

Behavior to pin with tests:
- `add_read_event` calls `mark_finished` for the work in addition to `_resolve_active_pick`, including when `already_logged` is true (Review Focus 2).
- Import worker: `to-read` and `currently-reading` rows call `toread.save(source="import")` and no longer create suggestions; `currently-reading` entries are then moved to `reading` with `started_at` set and `format` NULL. Re-import is idempotent.
- `log_suggestion` (transitional): after creating or finding the suggestion, `toread.save(source="chat", suggestion_id=...)`.
- `update_suggestion_status`: `Removed` and `Dismissed` also remove the work's active entry; the suggestion status is written as today.
- Exclusion: both `get_active_suggestion_work_ids` and the `search_internal_database` list become the union of `Suggested` suggestions and `active_work_ids`. Grep the integration suites for patches of the old seams (CLAUDE.md rule 5).

- [ ] **Step 1:** Failing tests for each bullet. **Step 2:** Implement. **Step 3:** Full unit suite green. Commit.

### Task 4: Works-merge support in the dedup gate

**Files:**
- Modify: `src/agentic_librarian/etl/dedup_backfill.py` (the work-merge plan and apply near the existing suggestions repoint/drop, ~L1863-1889 and ~L2335-2350)
- Test: `test/integration/test_dedup_backfill.py`, `test/unit/test_dedup_apply_gate.py`

Mirror the suggestions rule: a loser-work active entry is dropped when the user already has an active entry on the survivor, otherwise repointed; non-active entries are always repointed. The dry-run report lists every affected `to_read` id tagged with its operation, and apply refuses on any drift (CLAUDE.md rules 6 and 7). The gate must also run against a schema where `to_read` does not exist (pre-migration prod): guard with a table-existence check and add the fixture test that drops the table (rule 11).

- [ ] **Step 1:** Failing tests: repoint, drop-on-collision, report contents, drift refusal including an operation flip on the same row, pre-migration schema. **Step 2:** Implement. **Step 3:** Commit.

### Task 5: API

**Files:**
- Create: `src/agentic_librarian/api/to_read.py`
- Modify: `src/agentic_librarian/api/main.py` (register router), remove `api/recommendations.py` and its router and tests once the frontend no longer calls it (Task 6)
- Test: `test/unit/test_api_to_read.py`, `test/integration/test_api_to_read_db.py`

**Interfaces (all under `/api`, authenticated):**
- `GET /to-read` → `{"reading": [Entry], "saved": [Entry]}`.
  `Entry = {id, work_id, title, authors: string[], genres: string[], source, state, format, started_at, created_at, justification: string | null, because_tropes: string[] | null, because_title: string | null, tropes: string[] (top 5 by main.py `_ranked_tropes`), read_status: "new" | "reread", last_read: string | null, rating: number | null}`. `justification` and `because_*` come from the linked suggestion; `because_*` are always null in this PR.
- `POST /to-read` body `{work_id}` or `{title, author}` → `Entry`, source `reader`. Title and author resolve through the same fast-enrichment path `POST /api/books` uses (`api/books.py`), without writing history; unresolved → 422 `{"detail": "We couldn't find that book. Check the title and author."}` (Review Focus 3).
- `POST /to-read/{id}/start` body `{format}` → `Entry`; `POST /to-read/{id}/put-back`; `/remove`; `/restore` → `Entry`.
- `POST /to-read/{id}/finish` body `{date_completed?: "YYYY-MM-DD", year?: int, rating?: 1-5, format?: string}` → `{entry: Entry, history_id, read_number, already_logged}`. Date: exact date wins, else 1 January of `year`, else 422. `format` required when the entry has none, else the entry's. Calls `add_read_event`. Validation per Review Focus 4.
- Errors: `EntryNotFound` → 404, `InvalidTransition` → 409, bad format or source → 422.

- [ ] **Step 1:** Failing tests per route, including auth scoping, Review Focus 3 and 4 (parametrized), and a test that no route creates a `messages` row. **Step 2:** Implement with thin handlers over the service. **Step 3:** Commit.

### Task 6: Frontend

**Files:**
- Modify: `frontend/src/api/client.ts`, `frontend/src/components/Nav.tsx`, `Nav.css`, `LineIcon.tsx` (add `bookmark`), `frontend/src/App.tsx` (route `/to-read`; `/recommendations` redirects to it), `frontend/src/views/HistoryView.tsx` and `.css`, `frontend/src/views/AddBookView.tsx` (drop the `suggestionId` prefill path), `frontend/qc.tsx`, `docs/frontend-visual-qc.md`
- Create: `frontend/src/views/ToReadView.tsx` and `.css`, `frontend/src/components/ToReadCard.tsx`, `FinishStep.tsx`, `FormatStep.tsx`, `AddToReadForm.tsx` (each with a test file)
- Delete: `frontend/src/views/RecommendationsView.*`

The mock-up is the visual reference; copy its new CSS (the block marked "NEW FOR THIS MOCK-UP" in the mock-up source) into the component stylesheets using existing tokens only. Use `lib/useLoad`, `components/LoadError` and `lib/retry` for loading and errors, as the other views do.

Behavior to pin with vitest tests (use `...Once` mock variants; see memory of the vitest rejection pitfall in `docs/project_notes/bugs.md`):
- To Read: "Reading now" and "On the list" sections; count; empty state copy from the mock-up; provenance labels; reason and trope chips (all five rendered; CSS hides beyond three under 768px, highlighted first; no highlight yet).
- Actions: Start reading opens `FormatStep` (four formats, Cancel); Finished opens `FinishStep` with today's date and no format field unless the entry has none; I read this opens `FinishStep` with an empty year, optional exact date, required format; Put back; Remove with a "Removed · Undo" line that calls `/restore`. A failed call leaves the card in place with the existing inline error pattern.
- Year input: `type="text" inputMode="numeric"`, no stepper; client-side message "A year is enough — add one, or pick the exact date." when both are empty.
- Add a book form; the 422 message is shown inline.
- "New since last visit": `lib/lastVisit` key `toread`, keyed by entry id.
- History: in-progress entries (from `GET /to-read`'s `reading`) listed first with an "In progress" tag and a Finished button using `FinishStep`.
- Nav: label "To Read", bookmark icon, `white-space: nowrap` on labels and padding tightened so six tabs fit at 360px wide without wrapping.

- [ ] **Step 1:** Client functions and types with tests. **Step 2:** Components test-first. **Step 3:** View, nav, history. **Step 4:** QC harness stubs for `/to-read` (GET fixtures with every source and state; POSTs return a plausible `Entry`). **Step 5:** Screenshots with the harness: To Read and History at 1280x800 and 390x844, light and dark, plus the format step, both finish steps and the empty state on desktop light and phone light. Put them in the scratchpad folder named in the task brief and look at each one. **Step 6:** `npm run lint`, `npm test`, `npm run build`. Commit.

### Task 7: Docs and PR

**Files:** `docs/project_notes/decisions.md` (next free ADR number: storage choice B, reading state on `to_read`, the two transitional writes and when they are removed), `docs/project_notes/key_facts.md`, `docs/project_notes/issues.md`, `docs/runbooks/to-read-rollout.md` (backup, `alembic upgrade head` before merge, post-migration row-count check: active `to_read` rows equals `Suggested` suggestions per user, and the rollback path).

- [ ] **Step 1:** Write the docs. **Step 2:** Run one adversarial pass per CLAUDE.md rule 8 over the whole branch ("assume something was missed; hunt runtime failure modes tests can't see": the save race, the transitional writes interacting with `uq_suggestions_active`, restore after a re-save, import re-runs). Fix what it finds with tests. **Step 3:** Open the PR ("Part of #160, #129"; not "Closes", since PR 2 completes #160's chat half), wait for CI and the `review` check, resolve every finding.
