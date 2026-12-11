# Why this rec (PR 3 of 3) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A To Read card that came from a pitch shows which tropes drove it and which loved book it echoes, and shows nothing extra when that data is absent.

**Architecture:** `present_recommendations` accepts two optional fields per pick, validates them against the catalog and the reader's history, and stores the survivors on the pitch row. `GET /api/to-read` returns them from the linked pitch and orders `tropes` with the highlighted ones first; the card renders them with `.chip--special` and a "Because you loved …" line.

**Tech Stack:** as Plan A.

**Spec:** `docs/superpowers/specs/2026-12-10-to-read-list-design.md`, Delivery item 3. Builds on PR 1 and PR 2.

## Global Constraints

- No migration: `suggestions.because_tropes` (JSONB) and `suggestions.because_title` (Text) exist from PR 1.
- `because_tropes`: kept only where they match a trope linked to that work; stored as the catalog's trope names; at most 3; stored as NULL, never `[]`, when none survive.
- `because_title`: kept only when the reader's history contains a work with that title and their latest rating of it is not 1 or 2 stars; stored as the catalog title; else NULL.
- Owner decision (2026-12-10): many imported books have no rating, so unrated books qualify. The wording follows the rating: 4 or 5 stars reads "Because you loved <title>"; unrated or 3 stars reads "Because you read <title>"; 1 or 2 stars drops the line. `Entry` gains `because_kind: "loved" | "read" | null`, computed at read time from the reader's current rating (not stored), so the line follows later rating changes. Task 1 validation, Task 2 serializer tests and Task 3 card tests must each cover all three rating cases; wherever this plan says "Because you loved", read it as governed by this rule.
- Both are the model's account, checked for existence only. A bad value drops that field, never the pick.
- Highlight class is `.chip--special` (`frontend/src/styles/primitives.css:31`). At most three chips under 768px, highlighted first.
- A card with no `because_*` data renders exactly as in PR 1.
- TDD, ruff check and format, `npm run lint`, `npm test`, `npm run build`, screenshots desktop and phone, light and dark.

## Review Focus

1. **Paraphrased or wrongly cased trope names** ("found family" for "Found Family", or a trope the work does not have): the catalog name is stored; non-matches are dropped; all dropped stores NULL. Task 1.
2. **`because_title` that is not this reader's**: a title only in another user's history, a title never read, casing or article differences. Task 1.
3. **Entries with nothing to show**: reader-added, imported, or pitched before PR 3. No empty line, no empty element, no highlight. Task 2 (API) and Task 3 (card).
4. **A highlighted trope outside the work's top five, and the phone cap**: it must still appear, first, with no duplicate chip. Task 2 and Task 3.
5. **Stale reasons after a re-pitch, and malformed input** (a string where a list belongs, 50 tropes, a 2,000-character title): the fields follow the latest pitch; bad shapes drop the field and the pick is still presented. Task 1.

---

### Task 1: Capture and validation

**Files:**
- Modify: `src/agentic_librarian/pitches/service.py`, `src/agentic_librarian/mcp/server.py` (`RecommendationPick`, `present_recommendations`), `src/agentic_librarian/agents/backends/claude_tools.py`, `src/agentic_librarian/agents/services.py`, `src/agentic_librarian/agents/prompts.py`
- Test: `test/unit/test_because_validation.py`, `test/unit/test_present_recommendations.py`, `test/integration/test_pitch_service_db.py`, `test/unit/test_prompts.py`, `test/unit/test_claude_tools.py`

**Interfaces:**
- `RecommendationPick` gains `because_tropes: list[str] | None = None` and `because_title: str | None = None`.
- `pitches.service.MAX_BECAUSE_TROPES = 3`.
- `pitches.service.validate_because(session, *, user_id, work_id, because_tropes, because_title) -> tuple[list[str] | None, str | None]`. Tropes are matched case-insensitively and whitespace-trimmed against `work.tropes[*].trope.name`, de-duplicated, capped at 3 in the order given. The title is matched with `_normalized_col(Work.title) == _normalize(title)` (`enrichment/two_phase.py`) joined through `Edition` and `ReadingHistory` for this user. Non-list or non-string input yields None for that field.
- `record_pitch(...)` gains `because_tropes: list[str] | None = None, because_title: str | None = None`. On insert and on refresh it writes both, so NULL replaces older values.
- Each `presented` item gains `"because_tropes": list[str]` and `"because_title": str | None` (what was kept), so the Librarian does not claim a reason that was dropped.
- Claude schema: `because_tropes` as a string array, `because_title` as a string, neither required.
- Both prompts' PRESENTING block gains one sentence. Parity phrases to add: `because_tropes`, `because_title`, `only tropes the tools returned for that book`, `only a book from the reader's history`.

**Choice:** a re-pitch replaces both fields even with NULL, rather than keeping old values. Why: they travel with the justification, which is also refreshed.

Tests and key assertions:
- `test_validate_because_tropes` (parametrized): exact; case and whitespace variants; a trope not on the work; duplicates; five given, three kept; work with no tropes gives None; a string instead of a list gives None.
- `test_validate_because_title` (db_integration, parametrized): in this user's history gives the catalog title; only in another user's history gives None; in the catalog but unread gives None; case variant matches; a 2,000-character string gives None.
- `test_present_stores_validated_because_fields`: asserts the row's `because_*` and that `justification`, `turn_id` and `status` are as in Plan A.
- `test_present_bad_because_does_not_refuse_pick`.
- `test_repitch_replaces_because_fields_with_null`.
- `test_present_reports_kept_because_fields`.
- `test_adk_declaration_names_because_fields`; `test_claude_present_schema_has_optional_because_fields`.
- The prompt parity test covers the four new phrases.

- [ ] **Step 1:** Failing tests. **Step 2:** Implement. **Step 3:** Run. **Step 4:** Commit.

### Task 2: Return the fields on `Entry`

**Files:**
- Modify: `src/agentic_librarian/api/to_read.py` (the `Entry` serializer)
- Test: `test/unit/test_api_to_read.py`, `test/integration/test_api_to_read_db.py`

**Interfaces:**
- `Entry.because_tropes: string[] | null` and `Entry.because_title: string | null` come from the linked suggestion (`to_read.suggestion_id`); null when there is no link or the columns are NULL.
- `Entry.tropes`: highlighted tropes that are still linked to the work come first, in `_ranked_tropes` order, then the remaining ranked tropes; five in total, no duplicates. `because_tropes` in the response is filtered to names still linked to the work, so a trope removed by later enrichment is not highlighted and does not appear.

Tests and key assertions:
- `test_entry_returns_because_fields_from_linked_pitch`.
- `test_entry_because_fields_null_without_pitch` (parametrized over `reader` and `import` entries and a pitch with NULL columns): `tropes` equals the PR 1 top five exactly.
- `test_highlighted_trope_outside_top_five_is_first`: length still 5; no duplicates.
- `test_because_trope_no_longer_on_work_is_dropped`.
- `test_reader_added_entry_later_linked_to_pitch_gets_because_fields` (`source` is still `reader`).

- [ ] **Step 1:** Failing tests. **Step 2:** Implement. **Step 3:** Run. **Step 4:** Commit.

### Task 3: Card

**Files:**
- Modify: `frontend/src/components/ToReadCard.tsx`, its stylesheet and test (created in PR 1), `frontend/qc.tsx`, `docs/frontend-visual-qc.md`

**Interfaces:**
- Consumes `Entry.because_tropes`, `Entry.because_title`, `Entry.tropes` (already typed in PR 1's `client.ts`).
- Markup from the mock-up's "why" block: `<div class="why-block">` holding `<span class="because">Because you loved <em>{because_title}</em></span>` and the `.chip-row`. A chip whose name is in `because_tropes` gets `chip chip--special`. Chips at index 3 and above get `chip--extra`, hidden under 768px.

**Choice:** the highlight and the line are gated on the data being present, not on `source === 'chat'` as the mock-up script does. Why: a reader-added entry later matched to a pitch keeps `source: 'reader'` but does have a reason.

Behavior to pin (vitest):
- With both fields: the line reads "Because you loved" followed by the title in `<em>`; exactly the named chips carry `chip--special`; they are the first chips.
- With `because_tropes` only: no line; chips highlighted. With `because_title` only: line; no highlighted chip.
- With both null: no `.because` element and no `chip--special` in the document; a snapshot equal to PR 1's card.
- Four highlighted-plus-plain chips: index 3 carries `chip--extra`; no highlighted chip does.
- An empty `tropes` array with a `because_title`: the line renders; no empty `.chip-row`.

- [ ] **Step 1:** Failing tests. **Step 2:** Implement. **Step 3:** QC fixtures: one entry with both fields, one with tropes only, one with none. **Step 4:** Screenshots of To Read at 1280x800 and 390x844, light and dark; check the highlighted chip's contrast in dark and that the phone shows three chips with the highlighted ones first. **Step 5:** `npm run lint`, `npm test`, `npm run build`. Commit.

### Task 4: Docs and PR

**Files:** `docs/project_notes/decisions.md` (ADR: existence-only validation; replace-on-re-pitch; highlighted-first ordering; the residual that the fields are the model's own account), `docs/project_notes/key_facts.md`, `docs/project_notes/issues.md`.

- [ ] **Step 1:** Docs. **Step 2:** One adversarial pass (trope names with punctuation or slashes such as "Enemies / Lovers"; a work whose tropes land from background enrichment after the pitch; very long titles in the line on a 360px screen). **Step 3:** Open the PR ("Closes #68"), wait for CI and the `review` check.
