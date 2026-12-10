# Save from chat and pitch memory (PR 2 of 3) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Librarian stops auto-filing; it records each pitch, shows Save / Not for me rows under its reply, remembers what it pitched for 60 days, and sees what the reader did with those books.

**Architecture:** A new `pitches` service owns every rule about `suggestions` rows (cooldown, dismissal, clearing, row state); both search paths, the new tools and the API go through it. A per-turn `turn_id` set beside the user id in the SSE driver ties pitch rows to the stored assistant message; the `recommendations` SSE event and `/conversations/current` are built by the same query on that id. Before each turn an app note built from the database is prefixed to what the agent receives and is never stored.

**Tech Stack:** FastAPI, SQLAlchemy 2.0, Postgres, google-adk 2.2, claude-agent-sdk (parity only); React + Vite + vitest; QC screenshot harness.

**Spec:** `docs/superpowers/specs/2026-12-10-to-read-list-design.md`, Delivery item 2. Builds on PR 1 (`docs/superpowers/plans/2026-12-10-to-read-list-pr1.md`).

## Decisions on the planner's open questions (made 2026-12-10)

1. A re-pitched book's Save row moves to the newer reply on reload. Accepted.
2. "Not for me" said in words about a book on the list (`update_suggestion_status` Dismissed): remove the entry and mark the pitch dismissed. The tap endpoint returns 409 for a listed book.
3. Row copy: "Reading now" and "Finished".
4. Pitches written in a turn that then errored still cool down. Accepted and documented as a residual.
5. `_resolve_active_pick` keeps writing `Read`. Out of scope here.
6. The "because" line follows the rating (PR 3): 4 or 5 stars "Because you loved", unrated or 3 stars "Because you read", 1 or 2 stars no line.
7. At most three highlighted chips (PR 3).

## Where the spec meets resistance in the code

- **Context variables cannot be set "by the chat endpoint".** The SSE generator runs after the endpoint returns, which is why `as_user` is set inside `drive()` (`chat/stream.py:39-43, 55`). The turn variables must be set in the same place.
- **The mesh is rebuilt every turn from text-only history** (`api/main.py:450-458`, `agents/runtime.py:137-141`). The Librarian never sees earlier tool calls, so it has no work ids for books pitched in previous turns. The app note is therefore the only carrier of those ids and must include them; "save the second one" depends on it.
- **A fresh pitch is inside its own cooldown.** A second `present_recommendations` call in the same turn (retry after one refused pick, or a too-long justification) would be refused. Plan A exempts a pick whose existing row carries the current `turn_id`.
- **One row per (user, work) plus "re-pitch refreshes `turn_id`"** means a re-pitched book's row moves from the older reply to the newer one on reload. This follows from the spec; see open question 1.
- **Pitches written in a turn that then fails** have a `turn_id` no message carries. They are invisible but still cool down. Plan A filters them out of the note and replay and names the residual.
- **ADR-069's `check_justification` / `MAX_JUSTIFICATION_CHARS`** arrived on `main` with PR #181, which also rewrote the last paragraph of both Librarian prompts and `claude_tools.py`. The PR 1 branch merges `main` to pick them up.
- **`two_phase._resolve_active_pick` still writes `Read`** (`two_phase.py:160-177`), although the spec says `Read` stops being written. Plan A leaves it; see open question 5.
- **The one-shot paths call `log_suggestion` directly** (`agents/pipeline.py:55`, `agents/backends/claude.py:117`; CLI only). After PR 2 they record a pitch with no `turn_id` and no list entry. Accepted, and named in the ADR.
- **`claude_tools.py:99` omits `date_completed` and `year`** from `update_reading_status`, an existing parity gap. Plan A fixes it while adding `format`.
- **ADK 2.2.0 converts `list[BaseModel]` tool arguments** (`google/adk/tools/function_tool.py:126-207`). The Claude path passes raw dicts (`claude_tools.py:148`), so the tool must accept both. `pyproject.toml` only pins `>=2.1.0`; a test pins the generated declaration.

## Global Constraints

- Read `CLAUDE.md`, `AGENTS.md`, `docs/testing_strategy.md` first. TDD. Assert every side effect. Warnings are errors. `uvx ruff check` and `uvx ruff format`; `npm run lint`, `npm test`, `npm run build`. No `[skip ci]`.
- No migration in this PR. Columns used: `suggestions.turn_id`, `messages.turn_id`, plus `suggestions.verdict_at`, `suggestions.turn_position`, `to_read.updated_at` (section A.1).
- `PITCH_COOLDOWN_DAYS`: env, default `60`; invalid or non-positive falls back to 60; read per call.
- Pitch statuses written by new code: `Suggested`, `Dismissed`, `Cleared`. Never `Read`, `Removed`, `Accepted`, `Already Read`.
- Row states: `none` | `saved` | `reading` | `finished` | `dismissed`. A book with an active To Read entry never shows `dismissed`.
- Justification: the ADR-069 contract, `MAX_JUSTIFICATION_CHARS = 500`; over-long text is not stored.
- The app note lists the most recent 20 pitches of the conversation. It is never a `messages` row, never returned by `/conversations/current`, never counted by `budgets.chat_turns_today`.
- A tap never calls a model and never adds a `messages` row. Saving and dismissing never write `reading_history`.
- A row exists only for a pitch row, which has exactly one `work_id`.
- Every query is user-scoped; another user's pitch id is a 404.
- Formats: `ebook`, `audiobook`, `paperback`, `hardcover`. Never "Unknown" from new paths.
- Both Librarian prompts change together; tool descriptions come from the function docstrings on both backends.
- Screenshots (desktop and phone, light and dark) before merge.

## Review Focus

1. **Follow-up on a book just pitched.** A second call in the same turn is not refused; next turn without `reader_asked` is refused with a reason; with `reader_asked: true` it is accepted; a batch with one unknown work id still presents the others. Pinned in Task 4.
2. **Taps that collide.** Double Save by pitch id gives one entry and a 200; Not for me on a book on the list gives 409; Undo of a dismissal when another `Suggested` row exists gives `Cleared`, never a 500 from `uq_suggestions_active`, including the two-session race. Pinned in Task 1 (rules) and Task 6 (HTTP).
3. **Latest verdict and boundaries.** `Dismissed` older than a `Suggested` row does not exclude; latest `Dismissed` excludes with no expiry; 59 days excluded, 61 not; a removed entry is neutral; an active entry beats a dismissal; another user's rows have no effect. Pinned in Task 1.
4. **Turns that half-work.** The reply is stored but the recommendations lookup raises: `text` and `done` still arrive. A failed turn's pitches give no rows and no note lines. A pre-PR 2 message (`turn_id` NULL) gives no rows. Reload shows live state. Pinned in Task 3.
5. **Nothing costs a turn.** The stored user message is byte-identical to what was typed; the note is in no `messages` row; Save, dismiss and undismiss leave `chat_turns_today` and the `messages` count unchanged. Pinned in Task 3 and Task 6.

---

### Task 1: Pitch service and the exclusion rule

**Files:**
- Create: `src/agentic_librarian/pitches/__init__.py`, `src/agentic_librarian/pitches/service.py`
- Modify: `src/agentic_librarian/toread/service.py` (`save` calls `clear_dismissal`)
- Test: `test/unit/test_pitch_rules.py`, `test/integration/test_pitch_service_db.py`

**Interfaces:**
- Consumes: `toread.service.active_work_ids`, `active_entry`, `save`; `db/get_or_create.insert_or_requery`.
- Produces (all take an open `Session`, never commit; `now` injectable for tests):
  - `class PitchNotFound(Exception)`; `class PitchOnList(Exception)`
  - `pitch_cooldown_days() -> int`
  - `excluded_work_ids(session, *, user_id: UUID, now: datetime | None = None) -> set[UUID]`: union of active To Read work ids; works whose latest suggestion row by `(suggested_at, id)` is `Dismissed`; works with a `Suggested` row where `suggested_at >= now - cooldown`.
  - `block_reason(session, *, user_id, work_id, turn_id: UUID | None = None, now=None) -> Literal["dismissed", "cooldown"] | None`: `None` when the work has an active entry, or when its `Suggested` row carries this `turn_id`.
  - `record_pitch(session, *, user_id, work_id, justification: str | None, conversation_id: UUID | None, turn_id: UUID | None, turn_position: int | None, context: str = "chat", now=None) -> tuple[Suggestions, bool]`: refreshes the existing `Suggested` row (`suggested_at`, `turn_id`, `conversation_id`, `turn_position`; `justification` only when not None), else inserts via `insert_or_requery`. A same-turn refresh keeps its `turn_position`.
  - `clear_dismissal(session, *, user_id, work_id, now=None) -> bool`: when the latest row is `Dismissed`, set it to `Suggested`, or to `Cleared` when another `Suggested` row exists; sets `verdict_at`. The flush runs in a savepoint; an `IntegrityError` on `uq_suggestions_active` retries as `Cleared`.
  - `dismiss(session, *, user_id, pitch_id, now=None) -> Suggestions`: any status except `Dismissed` becomes `Dismissed`; already `Dismissed` is a no-op; `PitchOnList` when the work has an active entry.
  - `undismiss(session, *, user_id, pitch_id, now=None) -> Suggestions`: same rule as `clear_dismissal` on that row; a non-`Dismissed` row is a no-op.
  - `row_state(pitch_status: str, latest_entry_state: str | None) -> str` (pure): `saved` or `reading` when the entry is active; else `dismissed` when the status is `Dismissed`; else `finished` when the work's most recent entry is `finished`; else `none`.
  - `recommendations_for_turns(session, *, user_id, turn_ids: list[UUID]) -> dict[UUID, list[RecItem]]`, ordered by `(turn_position, suggested_at, id)`.
    `RecItem = {"pitch_id": str, "work_id": str, "title": str, "authors": list[str], "state": str, "entry_id": str | None}`; `authors` are contributors with role `Author` (`api/main.py:163`).
  - `thread_state(session, *, user_id, conversation_id, since: datetime | None, limit: int = 20) -> list[{"work_id", "title", "authors", "outcome", "changed": bool}]`: newest first; only pitches whose `turn_id` is on a stored message of this conversation; `changed` when `verdict_at`, `to_read.updated_at` or `suggested_at` is later than `since`.

**Choice:** `clear_dismissal` lives here and `toread.service.save` reaches it by a function-local import (precedent `mcp/server.py:607`). One call site covers Save, Add a book, `save_to_read` and import, and `pitches` depends on `toread`, never the reverse at import time.

Tests and key assertions:
- `test_excluded_work_ids_latest_verdict_wins` (parametrized): Dismissed then newer Suggested outside cooldown is not excluded; Suggested then newer Dismissed is excluded; Dismissed alone, 400 days old, is excluded; a latest `Cleared` row is not excluded.
- `test_cooldown_boundary` at 59 and 61 days; `test_cooldown_env_override` and `test_cooldown_env_invalid_falls_back`.
- `test_removed_entry_is_neutral`; `test_active_entry_is_excluded`; `test_other_users_rows_do_not_exclude`.
- `test_block_reason_same_turn_is_none`, `test_block_reason_active_entry_is_none`.
- `test_record_pitch_refreshes_instead_of_inserting`: one row; every refreshed column asserted; `status`, `context` and `id` unchanged.
- `test_clear_dismissal_sets_cleared_when_suggested_exists`; `test_undismiss_race_never_raises` (two sessions, modelled on `test/integration/test_concurrent_trope_links.py`).
- `test_save_clears_dismissal`: through `toread.service.save`, for each source.
- `test_dismiss_on_list_raises_and_changes_nothing`; `test_dismiss_is_idempotent`.
- `test_row_state` (pure, parametrized over every status and entry state).
- `test_recommendations_for_turns_order_and_scope`; `test_thread_state_skips_orphan_turns_and_marks_changed`.
- The exclusion SQL gets a compile-inspect unit test with `postgresql.dialect()` (CLAUDE.md rule 4).

- [ ] **Step 1:** Write the failing tests. **Step 2:** Implement. **Step 3:** Run the unit suite; DB tests against compose Postgres or CI. **Step 4:** Commit.

### Task 2: Wire the exclusion rule; remove the transitional writes

**Files:**
- Modify: `src/agentic_librarian/mcp/server.py` (`search_internal_database` list at L259-264; `get_active_suggestion_work_ids` at L439-452; `log_suggestion`; the docstrings at L243 and L601-602), `src/agentic_librarian/agents/candidates.py` (L11, 58, 97), `src/agentic_librarian/toread/service.py` (`remove`, `restore`)
- Test: `test/unit/test_curate_candidates.py`, `test/unit/test_search_ranking.py`, `test/integration/test_internal_retrieval.py`, `test/integration/test_to_read_service_db.py`, `test/integration/test_to_read_wiring_db.py`, `test/integration/test_mcp_tools.py`

**Interfaces:**
- Produces: `mcp.server.get_excluded_work_ids() -> set[str]`, replacing `get_active_suggestion_work_ids` (the old name would be untrue; no alias kept). `search_internal_database` takes its list from `pitches.service.excluded_work_ids` inside its open session.
- Removed: the `toread.save` call in `log_suggestion`; the `Removed` write in `toread.remove` and its reversal in `restore`.

Behavior to pin:
- `test_search_excludes_dismissed_cooled_and_listed` and `test_search_readmits_after_cooldown` (db_integration).
- `test_curate_candidates_uses_exclusion_helper` (unit; patches the new seam).
- `test_remove_leaves_pitch_untouched`: status and every column unchanged; the work stays excluded only while inside the cooldown.
- `test_log_suggestion_does_not_create_to_read_entry` (the one-shot path).
- Invert or delete PR 1's `transitional` tests. Grep `test/` for patches of `get_active_suggestion_work_ids` before pushing (CLAUDE.md rule 5): `test_curate_candidates.py`, `test_internal_retrieval.py`, `test_constraint_backstops.py`, `test_user_isolation.py`.

- [ ] **Step 1:** Failing tests. **Step 2:** Implement. **Step 3:** Full unit suite. **Step 4:** Commit.

### Task 3: Turn context, transcript, stream and the app note

**Files:**
- Create: `src/agentic_librarian/core/turn_context.py`, `src/agentic_librarian/chat/thread_note.py`
- Modify: `src/agentic_librarian/chat/transcript.py`, `src/agentic_librarian/chat/stream.py`, `src/agentic_librarian/api/main.py` (`_SyncOpener`, `get_current_conversation`, `chat`)
- Test: `test/unit/test_turn_context.py`, `test/unit/test_thread_note.py`, `test/unit/test_chat_stream.py`, `test/integration/test_chat_api.py`, `test/integration/test_transcript_store.py`

**Interfaces:**
- `core/turn_context.py`: `current_conversation_id: ContextVar[UUID | None]`, `current_turn_id: ContextVar[UUID | None]`, `as_turn(conversation_id, turn_id)` context manager, `get_turn() -> tuple[UUID | None, UUID | None]`. `get_turn` never raises: the CLI and the Claude backend have no turn.
- `transcript.append_message(conversation_id, role, content, turn_id: UUID | None = None)`.
- `TurnContext` gains `message_turn_ids: tuple[UUID | None, ...]`, aligned with `history`. `history` keeps its `{role, content}` shape because the mesh seed and existing equality tests read it.
- `transcript.turn_recommendations(turn_id: UUID) -> list[RecItem]`; `transcript.thread_note(conversation_id: UUID) -> str`; `transcript.messages_with_recommendations(ctx: TurnContext) -> list[dict]`. They use transcript's existing `db_manager`, so the lifespan fan-out does not grow.
- `thread_note.build_note(items: list[dict]) -> str` (pure; `""` for no items) and `thread_note.compose_agent_message(note: str, message: str) -> str`. Format:
  ```
  [APP NOTE - written by the app, not by the reader. Never quote or mention it.]
  Books you pitched in this conversation and what the reader did, newest first:
  - "<title>" by <authors> | work_id=<uuid> | <outcome><, changed since your last reply>
  [END APP NOTE]

  <reader message>
  ```
  Outcomes: `no response yet`, `saved to To Read`, `reading now`, `finished`, `marked Not for me`. Titles and authors are whitespace-collapsed and cut to 120 characters, because catalog text is web-derived.
- `stream.sse_turn(message, conversation, on_persist, user_id, *, conversation_id: UUID | None = None, turn_id: UUID | None = None, collect_recommendations: Callable[[], list[dict]] | None = None)`. Event order: `activity`*, `text`, `recommendations` `{"items": [RecItem]}` only when non-empty, `done`.
- `GET /api/conversations/current` → `{"id", "messages": [{"role", "content", "recommendations"?: [RecItem]}]}`; the key is present only on assistant messages with at least one item.

**Choices:**
- **`turn_id` is a `uuid4()` made in `main.chat`** and passed to `sse_turn`, which enters `as_turn(...)` in the same `with` as `as_user` inside `drive()`. Why: that is the only frame whose context the ADK run inherits; `make_async_tool`'s `asyncio.to_thread` copies it (`agents/services.py:29-43`), which is how the user id already reaches tools.
- **The assistant message gets `turn_id` through the `on_persist` closure in `main.chat`**; the user message gets None. `on_persist` keeps two arguments, so existing stream tests stand.
- **The recommendations list is collected by a database query on `turn_id` after the reply is stored**, not by a context-held list the tool appends to. Why: the live event and the reload path share one query and cannot disagree.
- **The note is prefixed in `_SyncOpener.asend`** (`_SyncOpener(user_id, ctx, on_event, note="")` sends `compose_agent_message(note, message)`). `sse_turn` keeps persisting the raw `message`. Why: the stored row, the length check (`main.py:481`) and the budget count are untouched. Seeding the note as an extra history event would put two user events in a row.
- The note is built in `main.chat` before the stream starts, failing open to `""` with a warning (the `budgets.py:75` precedent). `since` is the `created_at` of the conversation's latest assistant message.
- A failure in `collect_recommendations` is logged and the event is skipped; `text` and `done` still go out.

Tests and key assertions:
- `test_turn_context_reaches_to_thread`: a function run through `make_async_tool` inside `as_turn` sees both ids; outside, `get_turn()` returns `(None, None)`.
- `test_stream_sets_turn_context_during_asend`; `test_stream_emits_recommendations_between_text_and_done`; `test_stream_omits_recommendations_when_empty`; `test_stream_survives_recommendations_failure`; `test_stream_emits_no_recommendations_on_error`.
- `test_build_note_*`: empty; 20-item cap; changed marker; a newline in a title cannot start a new line.
- `test_note_reaches_agent_but_is_not_stored` (db_integration): the fake conversation records what it received; assert it starts with `[APP NOTE`, the stored user row equals the typed text exactly, `messages` holds exactly two rows, `/conversations/current` contains no "APP NOTE", and `budgets.chat_turns_today` rose by exactly 1.
- `test_new_conversation_note_is_empty`; `test_note_failure_does_not_block_the_turn`.
- `test_assistant_message_carries_turn_id` (user row has NULL).
- `test_current_conversation_returns_live_recommendations`: seed a pitch with the turn's id, save it, re-GET, state is `saved` with `entry_id`.
- `test_message_without_turn_id_has_no_recommendations_key`. Existing `test_current_conversation_then_chat_then_resume` must pass unchanged.

- [ ] **Step 1:** Failing tests. **Step 2:** Implement. **Step 3:** Run. **Step 4:** Commit.

### Task 4: Librarian tools

**Files:**
- Modify: `src/agentic_librarian/mcp/server.py`
- Test: `test/unit/test_mcp_tools.py`, `test/unit/test_present_recommendations.py` (new), `test/unit/test_write_authorization.py`, `test/integration/test_mcp_tools.py`, `test/integration/test_user_isolation.py`

**Interfaces** (all `@mcp.tool()`, user from `get_required_user_id()`, turn from `turn_context.get_turn()`):
- `class RecommendationPick(BaseModel)`: `work_id: str`, `justification: str`, `reader_asked: bool = False`. Defined in `mcp/server.py`.
- `present_recommendations(picks: list[RecommendationPick]) -> dict`: accepts model instances (ADK) and plain dicts (Claude). At most 10 picks per call. Returns
  `{"presented": [{"work_id", "title", "state", "note"?}], "refused": [{"work_id", "reason", "message"}]}`.
  Reasons: `invalid_work_id`, `unknown_work`, `dismissed`, `cooldown`, `too_many`. `note` carries the `check_justification` problem text when the justification was not stored. With `reader_asked` true, `clear_dismissal` runs before `record_pitch`. `turn_position` continues from the count of pitches already on this turn.
- `recall_pitches(description: str, limit: int = 5) -> list[dict]`: the user's latest pitch per work, any status, newest 200, ranked against the embedded description. Items: `{"work_id", "title", "authors", "justification", "pitched_at", "status": "pitched" | "dismissed", "on_list": bool}`. Warm the embedding before opening the session (`_warm_embeddings`, GH #123).
- `save_to_read(work_id: str) -> str`: `toread.save(source="chat", suggestion_id=<latest pitch row for the work or None>)`. Messages: saved; already on the list; error for an invalid or unknown id.
- `get_to_read_list(target_tropes: list[str], target_styles: list[str] = None, limit: int = 5) -> list[dict]`: replaces `get_unacted_suggestions`; reads `to_read` rows in state `saved`. Items: `{"id" (work id), "title", "justification", "saved_at"}`.
- `_vibe_score(work, trope_vec, style_vec) -> float`: the scoring closure at `server.py:400-424`, lifted to module level and shared by the two tools above.
- `update_reading_status(title, author, status, notes=None, date_completed=None, year=None, format: str | None = None)`; `_READING_STATUSES = ("read", "reading")`. For `reading`: use `format`, else the entry's format; with neither, return "Ask the reader which format (ebook, audiobook, paperback, hardcover), then call again with format." and write nothing. Otherwise `save(source="chat")` when no active entry, then `start`. Never writes history.
- `update_suggestion_status(work_id, status)`; `_SUGGESTION_STATUSES = ("Dismissed", "Removed")`. `Removed` removes the active entry and writes nothing to `suggestions`. `Dismissed` marks the latest pitch and also removes an active entry (open question 2). With no pitch row and no entry, it says so and writes nothing.

**Choices:** the tool is renamed to `get_to_read_list` rather than keeping a name that describes the old meaning. `picks` is a typed model list rather than `list[dict]`, so Gemini receives a schema with named fields.

Tests and key assertions:
- `test_present_same_turn_recall_is_not_refused` (Review Focus 1): two calls under one `as_turn`; one row; position kept.
- `test_present_refuses_cooldown_and_dismissed_without_reader_asked`: asserts `suggested_at` and `turn_id` were not touched.
- `test_present_reader_asked_clears_dismissal_and_repitches`.
- `test_present_mixed_batch`: one garbage id, one unknown UUID, one valid; exactly one row written.
- `test_present_accepts_dicts_and_models`; `test_present_without_turn_context_writes_null_turn`.
- `test_present_overlong_justification_not_stored_and_noted`; `test_present_on_list_book_reports_saved_state`.
- `test_present_never_creates_to_read_entry`.
- `test_adk_declaration_names_pick_fields`: `FunctionTool(make_async_tool(present_recommendations))._get_declaration()` exposes `work_id`, `justification` and `reader_asked` under `picks` items.
- `test_recall_pitches_includes_cooled_down_and_flags_dismissed`; `test_recall_pitches_is_user_scoped`.
- `test_save_to_read_links_pitch_and_clears_dismissal`; `test_save_to_read_twice_is_one_entry`.
- `test_get_to_read_list_reads_saved_entries_only` (not `reading`, not bare pitches).
- `test_update_reading_status_reading_asks_format_then_starts`: no `reading_history` row at any point.
- `test_update_suggestion_status_rejects_legacy_statuses`; `test_removed_touches_no_suggestion_row`.

- [ ] **Step 1:** Failing tests. **Step 2:** Implement. **Step 3:** Run. **Step 4:** Commit.

### Task 5: Prompts and backend parity

**Files:**
- Modify: `src/agentic_librarian/agents/services.py` (imports L14-26, `ADK_LIBRARIAN_INSTRUCTION`, Librarian tools L230-242), `src/agentic_librarian/agents/prompts.py` (`LIBRARIAN_INSTRUCTION`; Critic wording at L48), `src/agentic_librarian/agents/backends/claude_tools.py`, `frontend/src/api/activityLabels.ts` (labels for the new tool names)
- Test: `test/unit/test_prompts.py`, `test/unit/test_agent_services.py`, `test/unit/test_claude_tools.py`, `test/unit/test_claude_backend.py`

**Interfaces:**
- Librarian tool set on both backends: add `present_recommendations`, `recall_pitches`, `save_to_read`, `get_to_read_list`; remove `log_suggestion` and `get_unacted_suggestions`. The `log_suggestion` function stays for the one-shot pipeline only.
- `claude_tools._TOOL_SCHEMAS`: descriptions from `inspect.getdoc(fn)` for the four new tools and the two changed ones. `present_recommendations` gets a nested object schema (`picks` items: `work_id`, `justification` required; `reader_asked` boolean). `update_reading_status` gains `date_completed`, `year`, `format`.
- Both prompts replace the "LOGGING PICKS" paragraph with a "PRESENTING" block, add a "TO READ AND PITCH MEMORY" block and extend FEEDBACK HANDLING. Add these phrases to `CHARTER_PARITY_PHRASES`, each present whitespace-normalized in both:
  - `call 'present_recommendations' in the same turn as your reply`
  - `A book you did not present gets no Save row`
  - `Never say a book was saved unless 'save_to_read' succeeded`
  - `only when the reader explicitly asks`
  - `reader_asked`
  - `named or described the book in this conversation`
  - `'recall_pitches'`
  - `'get_to_read_list'`
  - `APP NOTE`
  - `ask one short follow-up`
  - `'update_reading_status' (reading)`
- Replace "the candidate tools already exclude actively suggested works" with wording that names recently pitched books, dismissed books and books on the To Read list. Do not put the number 60 in the prompt; it is env-tunable.

Tests and key assertions:
- The parametrized parity test covers every new phrase on both backends.
- `test_librarian_prompts_drop_log_suggestion` (both backends).
- `test_adk_and_claude_expose_the_same_librarian_tools`: ADK Librarian function-tool names equal the Claude short names the Librarian is allowed.
- `test_claude_tool_descriptions_are_the_docstrings`.
- `test_claude_present_schema_requires_work_id_and_justification`.
- Update `test_agent_mesh_delegation_structure` (`test_agent_services.py:15`), `test_librarian_instruction_delegates_to_the_mesh` (`test_prompts.py:65-74`), and `test_claude_tools.py:11`.

- [ ] **Step 1:** Failing tests. **Step 2:** Edit both prompts side by side. **Step 3:** Run. **Step 4:** Commit.

### Task 6: API

**Files:**
- Create: `src/agentic_librarian/api/pitches.py` (module `db_manager` and `set_db_manager`, like PR 1's `api/to_read.py`)
- Modify: `src/agentic_librarian/api/to_read.py` (`POST /to-read` accepts `{pitch_id}`), `src/agentic_librarian/api/main.py` (register the router; add `set_db_manager` to the lifespan block at L87-102)
- Test: `test/unit/test_api_pitches.py`, `test/integration/test_api_pitches_db.py`, `test/integration/test_api_to_read_db.py`

**Interfaces (under `/api`, authenticated):**
- `POST /pitches/{id}/dismiss` → `{"pitch_id", "state": "dismissed"}`. 404 `PitchNotFound`; 409 `{"detail": "That book is on your To Read list."}` on `PitchOnList`.
- `POST /pitches/{id}/undismiss` → `{"pitch_id", "state"}`; `state` is the live `row_state`.
- `POST /to-read` body `{"pitch_id"}` → `Entry` (PR 1 shape), `source="chat"`, `suggestion_id` set to the pitch. 404 for an unknown or foreign pitch. Exactly one of the three body shapes, else 422.

Tests and key assertions:
- `test_save_by_pitch_twice_returns_same_entry` (Review Focus 2).
- `test_save_by_pitch_clears_dismissal_and_links_pitch`.
- `test_dismiss_on_listed_book_is_409_and_changes_nothing`.
- `test_undismiss_with_other_suggested_row_sets_cleared`.
- `test_foreign_pitch_is_404` for all three routes.
- `test_pitch_routes_add_no_message_and_no_history` (Review Focus 5): counts of `messages` and `reading_history` unchanged; `chat_turns_today` unchanged.
- `test_post_to_read_rejects_two_shapes`.

- [ ] **Step 1:** Failing tests. **Step 2:** Thin handlers over the services. **Step 3:** Run. **Step 4:** Commit.

### Task 7: Frontend chat rows

**Files:**
- Modify: `frontend/src/api/client.ts`, `frontend/src/views/ChatView.tsx`, `frontend/src/views/ChatView.test.tsx`, `frontend/qc.tsx`, `docs/frontend-visual-qc.md`
- Create: `frontend/src/components/ChatBookRows.tsx`, `ChatBookRows.css`, `ChatBookRows.test.tsx`
- Test: also `frontend/src/api/client.test.ts` (or the existing client test file)

**Interfaces:**
- `client.ts`: `export interface ChatRec { pitch_id: string; work_id: string; title: string; authors: string[]; state: 'none' | 'saved' | 'reading' | 'finished' | 'dismissed'; entry_id: string | null }`; `ChatMessage.recommendations?: ChatRec[]`; `ChatHandlers.onRecommendations?: (items: ChatRec[]) => void`; `saveToReadByPitch(pitchId): Promise<Entry>`; `dismissPitch(pitchId)` and `undismissPitch(pitchId): Promise<{ pitch_id: string; state: ChatRec['state'] }>`. `dispatchFrame`'s payload type (`client.ts:498`) widens from `Record<string, string>`.
- `ChatBookRows({ items }: { items: ChatRec[] })`, rendered under the assistant bubble (`ChatView.tsx:186-191`), container `aria-label="Books in this reply"`, rows keyed by `pitch_id`. Markup and CSS come from the mock-up block "chat: compact book rows" (`.chat-books`, `.book-row*`, `.is-dismissed`, `.is-choice`), existing tokens only.

Behavior to pin (vitest, `...Once` mocks):
- `none`: a "Not for me" link and a "Save" button with `aria-label="Save <title> to To Read"`.
- Tap Save: the button reads "Saving…" and both actions are disabled; a second tap sends no second request. Success shows "Saved" and Undo; Undo calls PR 1's remove with the entry id and returns the row to `none`.
- Save failure: "Couldn't save. Try again." with a retry control; the row keeps both actions.
- Loaded with `saved`: "On your To Read list", no Undo. `reading`: "Reading now". `finished`: "Finished".
- Not for me: "Not for me" and Undo with `is-dismissed`; Undo calls `undismissPitch`. A 409 on dismiss switches the row to "On your To Read list".
- `streamChat` delivers `recommendations` and the rows appear under that reply; a turn with no event renders no container; messages loaded with `recommendations` render rows.
- No row action calls `streamChat`.

- [ ] **Step 1:** Client functions and frame parsing, test-first. **Step 2:** Component, test-first. **Step 3:** ChatView wiring. **Step 4:** QC harness: conversation fixture with one row per state; stubs for `/pitches/*` and `POST /to-read`; extend the path filter at `qc.tsx:101`. **Step 5:** Screenshots of Chat at 1280x800 and 390x844, light and dark, plus saving, error and dismissed states on phone light; look at each. **Step 6:** `npm run lint`, `npm test`, `npm run build`. Commit.

### Task 8: Docs and PR

**Files:** `docs/project_notes/decisions.md` (next free ADR after ADR-069), `docs/project_notes/key_facts.md`, `docs/project_notes/issues.md`, `docs/runbooks/to-read-rollout.md`.

The ADR records: `turn_id` threading; the note's injection point; the same-turn exemption; `Cleared`; the tool rename; and the residuals (prompt-only presentation rule, `reader_asked` set by the model, orphan pitches from failed turns still cool down, row moves on re-pitch, one-shot pitches, `_resolve_active_pick` still writing `Read`). The runbook notes that existing `Dismissed` rows start excluding at deploy, with a per-user count query to run beforehand.

- [ ] **Step 1:** Docs. **Step 2:** One adversarial pass per CLAUDE.md rule 8 (undismiss against present; Save against dismiss; a turn cancelled by client disconnect after pitches were written; the note for a conversation with 200 pitches; two tabs sending at once). Fix findings with tests. **Step 3:** Open the PR ("Closes #163; completes #160"), wait for CI and the `review` check.
