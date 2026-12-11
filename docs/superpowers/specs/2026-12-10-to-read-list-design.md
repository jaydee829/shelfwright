# To Read list, Save from chat, Reading now, and "why this rec"

Date: 2026-12-10. Issues: #160, #163, #129, #68 (milestone 2). Follow-up: #182.
Mock-up: `2026-12-10-to-read-list-mockup.html` beside this file (open it in a browser). It
is the approved visual reference for layout, inline steps, Undo lines and chat rows. Where
the mock-up and this document disagree on behavior, this document wins.

## Intent

Today the Librarian files every book it recommends onto the reader's Picks tab. That
throws away the refinement a conversation does: ten candidates are discussed, ten land on
the list. The owner wants a **To Read** list that holds only books someone decided to keep,
and wants the Librarian to remember what it pitched without showing it.

## Goals

- One list, **To Read**, replacing the Picks tab. A book lands there only by an explicit
  act: Save tapped in chat, the reader asks the Librarian to add it, the reader adds a book
  themselves, or an import.
- One-tap **Save** and **Not for me** under each book the Librarian recommends in chat. No
  extra chat turn, no model call.
- The Librarian stops auto-filing. It keeps a hidden record of each pitch and does not
  re-offer a pitched book for 60 days, unless the reader asks for it back.
- A **Reading now** state, visible on To Read and History, that ends with a date and rating
  step.
- Trope chips on To Read cards, with the trope that drove a Librarian recommendation
  highlighted (`.chip--special`).
- The Librarian sees, on every turn, what happened to the books it pitched in this
  conversation.

## Non-goals

- General context management for the Librarian (history window, summaries, constraint
  state): #182.
- Using the To Read list as a taste signal for recommendations.
- Mobile app or share-menu import (#161, #162). The API here is what they will call.
- Token streaming, Responses API migration, changes to the Claude CLI backend beyond
  keeping prompts and tool descriptions in parity.
- Sharing a list between accounts.

## Anti-goals

- A tap must never cost a model turn or count against chat limits.
- Saving, removing or starting a book must never write reading history or record a dislike.
- A Save row must never appear for a book the app cannot tie to exactly one catalog work.
- No existing pick may disappear from a user's list in the migration.
- No destructive change to existing `suggestions` or `reading_history` rows.

## Constraints (how things work today)

- `suggestions` (user, work, status, justification, context, suggested_at, conversation_id
  with no FK). `status='Suggested'` currently means three things at once: shown on Picks,
  excluded from candidate search (`search_internal_database`, `get_active_suggestion_work_ids`
  used by `agents/candidates.py`), and the input to `get_unacted_suggestions`. Partial unique
  `uq_suggestions_active` on (user_id, work_id) WHERE status='Suggested'.
- `Dismissed` is not read by any retrieval or ranking code. Dismissing a pick today only
  makes the row inactive, which frees the book to be offered again. The prompt calls it a
  negative signal; the code has none.
- `reading_history.date_completed` is NOT NULL and part of a unique index. There is no
  in-progress representation. Every history write goes through `two_phase.add_read_event`,
  which flips the work's active suggestion to `Read`.
- Imports route `to-read` and `currently-reading` shelves into `suggestions` with context
  `imported:to-read` / `imported:currently-reading`.
- Web chat always runs the ADK mesh (`agents/runtime.py`). A turn is one SSE stream:
  `activity` events, one `text` event, `done`. User and assistant messages are stored
  together after the reply. `messages` has no metadata column. Tools never receive the
  conversation id; `suggestions.conversation_id` is NULL in practice.
- Chat limits count `messages` rows with role `user` (`core/budgets.py`).
- No code computes which trope drove a match; candidate search returns work-level results.
- ADR-058: the app refuses to start when the database is behind the code. Migrate prod
  before merging.

## Approaches

Storage for the list:

- **A. Stretch `suggestions`** with more statuses and a source column. One table, but every
  status filter in the search and dedup code hardened in #125 has to be re-derived, and
  reader-added books become "suggestions".
- **B. New `to_read` table; `suggestions` becomes the pitch log. Chosen by the owner.**
  Search code keeps its shape and gains a time window. Cost: a migration and two tables
  that must agree when a book is saved or undone.

Where "reading" lives (my call, not discussed as options with the owner):

- Nullable `reading_history.date_completed` was rejected: it touches the unique index and
  every history reader.
- **Chosen: a state on the `to_read` row.** History shows in-progress books by reading
  them from `to_read`.

How chat rows know their books (my call):

- Parsing titles out of prose was rejected (guessing).
- **Chosen: the Librarian calls a tool with the work ids it is presenting.** That one call
  writes the pitch log and yields the rows.

## Design

### Data

New table `to_read`:

- `id`, `user_id` FK, `work_id` FK, `created_at`.
- `source`: `chat` | `reader` | `import`. Shown as "Saved from chat", "Added by you",
  "Imported".
- `state`: `saved` | `reading` | `finished` | `removed`.
- `suggestion_id` nullable FK to `suggestions` (the pitch it came from; carries the reason
  and the "why" data).
- `format` nullable (set by Start reading), `started_at` nullable, `resolved_at` nullable.
- Partial unique on (user_id, work_id) WHERE state IN ('saved','reading').
- If both paths lead to the same work there is one row. A reader-added row that is later
  matched to a pitch gains `suggestion_id`; `source` keeps the first origin.

`suggestions` changes:

- Add `turn_id` UUID nullable (see Chat), `because_tropes` JSONB nullable,
  `because_title` text nullable.
- Meaning from now on: one row per (user, work) pitch. `Suggested` = pitched, no verdict.
  `Dismissed` = not for me. A re-pitch of an existing `Suggested` row refreshes
  `suggested_at`, `justification`, `turn_id` and `conversation_id` rather than inserting.
- `Read`, `Removed`, `Accepted`, `Already Read` stop being written by new code. Existing
  rows are left as they are.

Migration (non-destructive, one Alembic revision on top of `d4e5f6a7b8c9`):

- Create `to_read`, add the three columns.
- Copy every `status='Suggested'` suggestion into `to_read`: `source='import'` when context
  starts with `imported`, else `chat`; `state='reading'` (with `started_at = suggested_at`)
  when context is `imported:currently-reading`, else `saved`; `suggestion_id` set for the
  non-import rows.
- Nothing is deleted or updated in `suggestions`. Misclassifying a row's source only
  changes a label, so the context prefix is an acceptable distinguisher here.

### Exclusion rule (one helper, used by both search paths)

A work is excluded from fresh candidates for a user when any of:

- it has an active `to_read` row (`saved` or `reading`);
- its latest suggestion row for that user (by `suggested_at`) is `Dismissed` (no expiry);
- it has a `Suggested` suggestion with `suggested_at` within 60 days
  (`PITCH_COOLDOWN_DAYS`, env-tunable, default 60).

Dismissed-means-excluded is new behavior and applies to existing `Dismissed` rows.
Removing a book from To Read is neutral: only the pitch cooldown, if any, still applies.

Dismissal rules (my calls):

- The latest verdict wins. A `Dismissed` row older than a `Suggested` row for the same
  work does not exclude it (prod can hold such pairs today).
- An active To Read entry always beats a dismissal.
- Any explicit act by the reader to keep the book clears the dismissal: Save, Add a book,
  `save_to_read`, an import, or the Librarian re-presenting it at the reader's request.
  Clearing sets the `Dismissed` row back to `Suggested`, or to the inert status `Cleared`
  when another `Suggested` row for that work already exists (the unique index allows one).
  A book saved and later removed is therefore not excluded forever.
- `/undismiss` (the Undo on a chat row) follows the same rule.
- A chat row for a book that is on the list shows the list state, never `dismissed`.

### Librarian tools and prompt (ADK; Claude prompt and descriptions kept in parity)

- `present_recommendations(picks)` replaces `log_suggestion` in chat. Each pick:
  `work_id`, `justification` (the ADR-069 one-book contract and 500-char rule carry over),
  optional `because_tropes` (kept only where they match tropes on the work), optional
  `because_title` (kept only if that title is in the reader's history). Unknown work ids are
  rejected per pick. A pick whose work is inside the cooldown or dismissed is refused
  with a reason, unless that pick carries `reader_asked: true`. This is the only gate that
  also covers books the Explorer rediscovers, since `enrich_and_persist_work` returns the
  existing work id with no pitch awareness. The prompt allows `reader_asked` only when the
  reader named or described the book in this conversation.
- `recall_pitches(description)`: ranks the reader's past pitches, including ones inside the
  cooldown, against a description. Used for "you recommended a book about X a while back".
  Dismissed pitches are returned flagged, so the Librarian can say so rather than silently
  re-offer.
- `save_to_read(work_id)`: only at the reader's explicit request (same rule as history
  writes). Source `chat`.
- `get_unacted_suggestions` is re-pointed at `to_read` rows in state `saved` and renamed in
  the prompt accordingly.
- `update_reading_status` accepts `reading` (creates or moves the `to_read` row; asks format
  if unknown) as well as `read`.
- `update_suggestion_status`: `Dismissed` marks the pitch; `Removed` removes the To Read
  entry.
- Prompt: present with the tool in the same turn as the reply; a book not presented gets no
  Save row; never claim a book was saved unless `save_to_read` succeeded; on a "not for me"
  note, ask one short follow-up when the reason is not clear from the conversation.

The conversation id and a per-turn `turn_id` reach tools through context variables set by
the chat endpoint, the same way the user id does.

### Chat

- The stored assistant message gains a nullable `turn_id` column on `messages`. Pitches
  written during the turn carry the same id.
- The SSE stream gains a `recommendations` event after `text`. `/conversations/current`
  returns the same list per assistant message, built by joining on `turn_id`, so rows
  survive a reload. Each item: pitch id, work id, title, authors, and a live `state`
  (`none` | `saved` | `reading` | `finished` | `dismissed`).
- Row UI: compact rows directly below the reply. **Save** becomes "Saved · Undo". A book
  already on the list shows "On your To Read list". **Not for me** is a quiet link kept
  apart from Save and becomes "Not for me · Undo". Saving, error and retry states.
- Thread state: before each turn the server builds a short app note from the database: the
  pitches of this conversation (most recent 20) with their current outcome, and marks which
  changed since the previous turn. It is passed to the agent with the reader's message and
  is not stored as a message, so the visible transcript and the turn count are unchanged.
  New chat starts a new conversation, so its note starts empty.

### To Read tab (replaces Picks; route and nav label change, bookmark icon)

- Header with count and **Add a book** (title and author; resolves through the existing
  fast-enrichment path; source `reader`).
- **Reading now** section above **On the list**.
- Card: genre icon, provenance label, title, authors, re-read badge, the reason and
  "Because you loved …" line when the entry came from a pitch, trope chips (top-ranked
  tropes; at most three under 768px, highlighted ones first), availability and links.
- Actions on a saved card: **Start reading** (asks format inline), **I read this**,
  **Remove** (text link, with Undo). On a reading card: **Finished**, **Put back**,
  **Remove**.
- Finish step, shared: **Finished** defaults the date to today and asks format only when
  the row has none (imported currently-reading books). It never writes "Unknown".
  **I read this** has no default date, accepts a year alone (stored as 1 January, the
  existing rule), and requires a format (the mock-up marks it optional; it is not). When
  both a year and an exact date are given, the exact date wins. Rating optional in both.
  The year field is a plain numeric text field with no stepper arrows (the mock-up's number
  input steps from 1900, which the owner rejected); it accepts 1900 through the current year. Both go through
  `add_read_event`, which now also moves the active `to_read` row to `finished`.
- Formats are the app's existing four: ebook, audiobook, paperback, hardcover.
- The "new since last visit" marker and header count carry over, keyed by `to_read` id.

### History

- In-progress books (from `to_read`, state `reading`) are listed first with an
  **In progress** tag and a **Finished** button that opens the same finish step.

### API (all user-scoped, under `/api`)

`GET /to-read`, `POST /to-read` (by work id, by pitch id, or by title and author),
`POST /to-read/{id}/start`, `/finish`, `/put-back`, `/remove`, `/restore` (undo),
`POST /pitches/{id}/dismiss`, `/undismiss`. `/api/recommendations` is removed once the
frontend no longer calls it. None of these calls a model or adds a message.

## Delivery

Three PRs, in order. Each visual PR needs screenshots (desktop and phone, light and dark)
before merge.

1. **To Read and Reading now** (#160, #129): table and migration, API, To Read tab,
   History in-progress, imports write `to_read`. Two transitional writes keep behavior
   matching today until PR 2 lands: `log_suggestion` also creates a `to_read` row, and
   Remove also sets the linked suggestion to `Removed` so the book is freed for search.
2. **Save from chat and pitch memory** (#163): `present_recommendations`, cooldown and
   dismissed exclusion, `recall_pitches`, chat rows, thread state. Removes both
   transitional writes.
3. **Why this rec** (#68): `because_*` capture and the highlighted chips.

## Left to the builder

- Exact endpoint and payload shapes, component breakdown, and whether `/remove` keeps the
  row as `removed` or deletes it (the pitch-to-read chain must survive for finished rows).
- How `turn_id` is generated and threaded through the ADK tool context.
- The wording of the app note and of the prompt additions.
- `etl/dedup_backfill.py` work-merge: `to_read` rows must be repointed or collapsed the way
  suggestions are. This must ship in PR 1.
- QC harness stubs for the new routes.

## Known residuals

- Calling `present_recommendations` is a prompt rule. If the Librarian recommends in prose
  without calling it, no rows appear and no pitch is recorded.
- `reader_asked` is set by the model. A wrong `true` re-offers a cooled-down or dismissed
  book.
- `because_tropes` and `because_title` are the model's own account of its reasoning,
  checked only for existence, not for truth.
- A pitch made before PR 2 has no `turn_id`, so old conversations show no rows.
